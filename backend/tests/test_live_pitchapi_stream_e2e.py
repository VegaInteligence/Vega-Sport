"""E2E tests for the PitchAPI live push stream and immediate application (GH #360 / VI-192, PL-31..PL-46).

Failure modes documented FIRST in backend/vega/live/FAILURE_MODES.md (PL-31..PL-46). No provider request is made:
a local HTTP/1.1 server speaks PitchAPI's documented routes over a real socket (chunked text/event-stream for
GET /v1/matches/{id}/live/stream, JSON for GET /v1/matches/{id}/live), and the real PitchClient reaches it through
its real urllib3 stream path. Every PostgreSQL step runs on a dedicated local database.

  VEGA_V2_LIVE_TEST_DSN="postgresql://...:5432/vega_v2_live_test" PYTHONPATH=backend:backend/tests \\
    python3 -m unittest backend/tests/test_live_pitchapi_stream_e2e.py

The suite clones its own base `vega_v2_live_stream_test` on the server of VEGA_V2_LIVE_TEST_DSN. Set
VEGA_LIVE_LATENCY_EVIDENCE=<file.json> to keep the measured local timings (synthetic local wire, not provider latency).
"""

from collections import deque
import contextlib
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import random
import re
import socket
import statistics
import sys
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from template_base import fresh  # noqa: E402

DSN = os.environ.get("VEGA_V2_LIVE_TEST_DSN")
STREAM_DSN = (
    DSN
    if (DSN and urlparse(DSN).path.startswith("/vega_v2_td_"))
    else (urlparse(DSN)._replace(path="/vega_v2_live_stream_test").geturl() if DSN else None)
)
EVIDENCE = os.environ.get("VEGA_LIVE_LATENCY_EVIDENCE")
KEY = "pk_test_stream_e2e_0001"
FORBIDDEN = ('"provider"', "provider_event_id", "pa:", "rating", "pk_test_", "pitchapi", "stream")


def _utc():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _doc(mid, *, status="started", live=True, stale=False, home=0, away=0, minute=10, period="1H",
         events=None, stats=None, fetched_at=None, drop=()):
    """A complete LiveSnapshot (every key the OpenAPI schema requires)."""
    body = {
        "match_id": mid,
        "status": status,
        "live": live,
        "stale": stale,
        "score_home": home,
        "score_away": away,
        "home_team": {"id": "t_strh01", "name": "Home Club"},
        "away_team": {"id": "t_stra01", "name": "Away Club"},
        "clock": {"period": period, "minute": minute, "added": 0},
        "events": events if events is not None else [],
        "stats": stats if stats is not None else [],
        "fetched_at": _iso(fetched_at) if isinstance(fetched_at, datetime) else fetched_at,
        "age_seconds": 1,
    }
    for key in drop:
        body.pop(key, None)
    return body


def _goal(minute, team="t_strh01", player="p_strk01"):
    return {"type": "goal", "minute": minute, "team_id": team, "player": {"player_id": player, "name": "S. Striker"}}


def _sse(doc=None, *, event="snapshot", eid=None, eol="\n", raw=None):
    lines = []
    if event:
        lines.append("event: " + event)
    if eid is not None:
        lines.append("id: " + str(eid))
    data = raw if raw is not None else (json.dumps(doc, ensure_ascii=False) if doc is not None else None)
    if data is not None:
        lines += ["data: " + part for part in data.split("\n")]
    return (eol.join(lines) + eol + eol).encode("utf-8")


class _Wire:
    """One open chunked text/event-stream response of the fake server, driven by a test script."""

    def __init__(self, handler, server):
        self.h, self.srv, self.closed = handler, server, False
        self.stamps = []

    def chunk(self, data):
        if data:
            self.h.wfile.write(b"%X\r\n" % len(data) + data + b"\r\n")
            self.h.wfile.flush()

    def frame(self, doc=None, *, splits=(), gap=0.0, **kw):
        payload = _sse(doc, **kw)
        stamp = time.monotonic()
        self.stamps.append(stamp)
        pos = 0
        for cut in [*sorted(splits), len(payload)]:
            self.chunk(payload[pos:cut])
            pos = cut
            if gap:
                time.sleep(gap)
        return stamp

    def keepalive(self):
        self.chunk(b": keepalive\n\n")

    def end(self, doc=None):
        self.chunk(_sse(doc, event="end") if doc is not None else b"event: end\n\n")
        self.finish()

    def finish(self):
        if not self.closed:
            self.closed = True
            self.h.wfile.write(b"0\r\n\r\n")
            self.h.wfile.flush()

    def abort(self):
        self.closed = True
        with contextlib.suppress(OSError):
            self.h.connection.shutdown(socket.SHUT_RDWR)

    def hold(self, until=None, seconds=60.0, keepalive_every=None):
        """Keep the response open until `until` is set, `seconds` pass or the server stops."""
        deadline = time.monotonic() + seconds
        while not self.srv.stopping.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            step = min(keepalive_every or 0.05, left)
            if until is not None:
                if until.wait(step):
                    return True
            else:
                time.sleep(step)
            if keepalive_every:
                self.keepalive()
        return False


class FakePitchApi:
    """Local HTTP/1.1 stand-in for PitchAPI's documented live routes. Records every request (never the key)."""

    def __init__(self, key=KEY):
        self.key = key
        self.lock = threading.Lock()
        self.requests = []
        self.rest = {}
        self.scripts = {}
        self.default_script = None
        self.concurrent_limit = None
        self.limit_retry_after = "40"
        self.open_now = 0
        self.max_open = 0
        self.wires = set()
        self.stopping = threading.Event()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                owner._handle(self)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.base = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self._thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    def add(self, mid, *scripts):
        with self.lock:
            self.scripts.setdefault(mid, deque()).extend(scripts)

    def count(self, *, stream, mid=None):
        with self.lock:
            return sum(1 for r in self.requests if r["stream"] == stream and (mid is None or r["match"] == mid))

    def close(self):
        self.stopping.set()
        with self.lock:
            wires = list(self.wires)
        for wire in wires:
            wire.abort()
        self.httpd.shutdown()
        self.httpd.server_close()

    def _json(self, h, status, body, headers=None):
        raw = json.dumps(body).encode()
        h.send_response(status)
        h.send_header("Content-Type", "application/json; charset=utf-8")
        h.send_header("Content-Length", str(len(raw)))
        for name, value in (headers or {}).items():
            h.send_header(name, value)
        h.end_headers()
        h.wfile.write(raw)

    def _handle(self, h):
        m = re.fullmatch(r"/v1/matches/(m_[A-Za-z0-9]{6})/live(/stream)?", h.path)
        rec = {
            "path": h.path,
            "match": m.group(1) if m else None,
            "stream": bool(m and m.group(2)),
            "key_ok": h.headers.get("X-API-KEY") == self.key,
            "accept": h.headers.get("Accept"),
            "at": time.monotonic(),
        }
        with self.lock:
            self.requests.append(rec)
        if m is None:
            return self._json(h, 404, {"error": {"code": "RESOURCE_NOT_FOUND", "message": "unknown route"}})
        if not rec["key_ok"]:
            return self._json(h, 401, {"error": {"code": "UNAUTHORIZED", "message": "bad key"}})
        if rec["stream"]:
            return self._stream(h, m.group(1))
        spec = self.rest.get(m.group(1))
        result = spec(m.group(1)) if callable(spec) else spec
        if result is None:
            return self._json(h, 404, {"error": {"code": "RESOURCE_NOT_FOUND", "message": "no match"}})
        status, body, headers = result if isinstance(result, tuple) else (200, {"data": result}, {})
        return self._json(h, status, body, headers)

    def _stream(self, h, mid):
        with self.lock:
            refused = self.concurrent_limit is not None and self.open_now >= self.concurrent_limit
            script = None
            if not refused:
                queue = self.scripts.get(mid)
                script = queue.popleft() if queue else (self.default_script(mid) if self.default_script else None)
                if callable(script):
                    self.open_now += 1
                    self.max_open = max(self.max_open, self.open_now)
        if refused:
            return self._json(h, 429, {"error": {"code": "RATE_LIMIT_EXCEEDED", "message": "eight streams"}},
                              {"Retry-After": self.limit_retry_after})
        if script is None:
            return self._json(h, 404, {"error": {"code": "RESOURCE_NOT_FOUND", "message": "no stream"}})
        if isinstance(script, tuple):
            if script[0] == "refuse":
                _, status, code, headers = script
                return self._json(h, status, {"error": {"code": code, "message": code.lower()}}, headers)
            return self._json(h, 200, {"data": script[1]})
        wire = _Wire(h, self)
        try:
            h.send_response(200)
            h.send_header("Content-Type", "text/event-stream; charset=utf-8")
            h.send_header("Cache-Control", "no-store")
            h.send_header("Transfer-Encoding", "chunked")
            h.end_headers()
            with self.lock:
                self.wires.add(wire)
            script(wire)
            wire.finish()
        except OSError:
            pass
        finally:
            h.close_connection = True
            with self.lock:
                self.open_now -= 1
                self.wires.discard(wire)


def _client(srv, **kw):
    """The real PitchClient; its two transports only swap the documented host for the local server."""
    import urllib3
    from vega import pitchapi

    pool = urllib3.PoolManager(num_pools=2, maxsize=32, retries=False)
    local = srv.base + "/v1"

    def rest(req, timeout):
        url = req.full_url.replace(pitchapi.BASE_URL, local, 1)
        assert url.startswith(local + "/matches/"), url
        r = pool.request("GET", url, headers=dict(req.header_items()), timeout=timeout, redirect=False, retries=False)
        return r.status, r.headers, r.data

    def stream(url, headers, connect_timeout, read_timeout):
        target = url.replace(pitchapi.BASE_URL, local, 1)
        assert target.startswith(local + "/matches/") and target.endswith("/live/stream"), target
        return pitchapi.open_http_stream(pool, target, headers, connect_timeout=connect_timeout, read_timeout=read_timeout)

    return pitchapi.PitchClient(srv.key, interval=0, retries=0, timeout=8, transport=rest, stream_transport=stream, **kw)


class TimedPublisher:
    def __init__(self):
        self.lock = threading.Lock()
        self.sent = []

    def publish(self, match, messages):
        with self.lock:
            self.sent.append((time.monotonic(), match, json.loads(json.dumps(messages))))

    def of(self, match):
        with self.lock:
            return [(t, m) for t, mm, msgs in self.sent if mm == match for m in msgs]


def _stream_threads():
    return [t for t in threading.enumerate() if t.name.startswith("pitchapi-stream") and t.is_alive()]


def _keep(name, value):
    """Merge one measurement into the evidence file named by VEGA_LIVE_LATENCY_EVIDENCE (if set)."""
    if not EVIDENCE:
        return
    path = Path(EVIDENCE)
    data = json.loads(path.read_text()) if path.exists() else {}
    data[name] = value
    path.write_text(json.dumps(data, indent=2, sort_keys=True))


def _stats_ms(values):
    ms = sorted(v * 1000.0 for v in values)
    p95 = ms[min(len(ms) - 1, max(0, int(round(0.95 * len(ms))) - 1))]
    return {"n": len(ms), "median_ms": round(statistics.median(ms), 2), "p95_ms": round(p95, 2), "max_ms": round(ms[-1], 2), "min_ms": round(ms[0], 2)}


class SseWireContractTest(unittest.TestCase):
    """PL-34: the incremental parser (isolated test, failure modes documented first)."""

    def _events(self, parser_cls, chunks, **kw):
        parser = parser_cls(max_line_bytes=kw.get("max_line_bytes", 1 << 20), max_event_bytes=kw.get("max_event_bytes", 1 << 20))
        out = []
        for chunk in chunks:
            out.extend(parser.feed(chunk))
        return parser, [(e.event, e.data, e.id) for e in out]

    def test_stop_does_not_discard_a_quota_response_behind_a_snapshot(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamSlot
        from vega.pitchapi import PitchError

        base = _utc()
        store = MemoryStore()
        adapter = PitchApiLiveAdapter(client=object(), store=store, clock=lambda: base, log=lambda _: None)
        first = Fixture("m_st0001", base, "Home", "Away")
        second = Fixture("m_st0002", base, "Home", "Away")
        active = StreamSlot(1, first.key, first.key, first, base, generation=1)
        active.state = "open"
        retired = StreamSlot(2, second.key, second.key, second, base)
        adapter._streams[first.key] = active
        try:
            adapter._mailbox.frame(active, {"data": _doc(first.key, fetched_at=base)}, base, time.monotonic())
            error = PitchError("DAILY_QUOTA_EXCEEDED", 429, retry_after=600)
            adapter._mailbox.control(retired, "failed", error=error)
            adapter.service_streams(base, on_snapshot=lambda *_: False)
        finally:
            adapter.close()
        self.assertEqual((store.get_quota_account() or {}).get("provider_paused_until"),
                         (base + timedelta(seconds=600)).timestamp())

    def test_retired_handshake_holds_capacity_and_honours_late_rate_limit(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchError

        base = _utc()
        clock = {"now": base}
        opening, release = threading.Event(), threading.Event()

        class Client:
            supports_streams = True

            def open_stream(self, path):
                if "m_hs0001" in path:
                    opening.set()
                    release.wait(5)
                    raise PitchError("RATE_LIMIT_EXCEEDED", 429, retry_after=45)
                raise PitchError("RESOURCE_NOT_FOUND", 404)

        def pair(key):
            kickoff = base - timedelta(minutes=5)
            state = {"match": key, "provider_match": key, "status": "in_play", "kickoff_at": _iso(kickoff)}
            return state, Fixture(key, kickoff, "Home", "Away", core_status="in_play")

        store = MemoryStore()
        adapter = PitchApiLiveAdapter(client=Client(), store=store, clock=lambda: clock["now"], max_streams=1,
                                      daily_budget=100, log=lambda _: None)
        try:
            self.assertEqual(adapter.sync_streams([pair("m_hs0001")], base), 1)
            self.assertTrue(opening.wait(3))
            clock["now"] += timedelta(seconds=1)
            self.assertEqual(adapter.sync_streams([pair("m_hs0002")], clock["now"]), 0)
            release.set()
            deadline = time.monotonic() + 3
            while adapter._embargo_until is None and time.monotonic() < deadline:
                adapter.wait_for_input(0.1)
                adapter.service_streams(clock["now"], on_snapshot=lambda *_: True)
            self.assertEqual(adapter._embargo_until, clock["now"] + timedelta(seconds=45))
            self.assertEqual(store.get_quota_account()["provider_paused_until"], adapter._embargo_until.timestamp())
        finally:
            release.set()
            adapter.close()

    def test_supported_poll_floor_and_explicit_configuration(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore

        base = _utc()
        active = {"status": "in_play", "provider_match": "m_cfg001", "kickoff_at": _iso(base), "detail_viewed_at": base.timestamp()}
        planned = {"status": "scheduled", "provider_match": "m_cfg002", "kickoff_at": _iso(base + timedelta(minutes=1))}
        with patch.dict(os.environ, {}, clear=True):
            for configured, expected in ((None, 10), (12, 12), (15, 15), (30, 30)):
                adapter = PitchApiLiveAdapter(client=object(), store=MemoryStore(), poll_interval=configured)
                try:
                    for supported in (False, True):
                        adapter._stream_supported = supported
                        self.assertEqual(adapter._cadence_seconds(active, base), expected)
                    self.assertFalse(adapter.stream_eligible(planned, base))
                finally:
                    adapter.close()

    def test_pending_frame_stops_confirmation_from_retiring_the_reader(self):
        from vega.live.model import Fixture, Snapshot
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamSlot

        base, key = _utc(), "m_rc0001"
        adapter = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: base, log=lambda _: None)
        slot = StreamSlot(1, key, key, Fixture(key, base, "Home", "Away"), base, generation=1)
        slot.state = "open"
        slot.frames = slot.received_frames = 1
        slot.last_document = Snapshot("in_play", home_score=0, fetched_at=base)
        adapter._streams[key] = slot
        try:
            confirmed = Snapshot("in_play", home_score=1, fetched_at=base + timedelta(seconds=1))
            adapter.record_rest_change(key, (slot.sid, 1), confirmed, base)
            self.assertIsNotNone(slot.pending_confirmation)
            adapter._mailbox.frame(slot, {"data": _doc(key, home=2, fetched_at=base)}, base, time.monotonic())
            adapter._check_stream_health(base + timedelta(seconds=10), None)
            self.assertIs(adapter._streams.get(key), slot)
        finally:
            adapter.close()

    def test_complete_line_has_same_size_limit_as_a_partial_line(self):
        from vega.live.sse import SseError, SseParser
        parser = SseParser(max_line_bytes=16, max_event_bytes=64)
        with self.assertRaises(SseError):
            parser.feed(b":" + b"a" * 17 + b"\n")

    def test_PL34_wire_format_any_split_line_ends_comments_and_bounds(self):
        from vega.live.sse import SseError, SseParser

        doc = json.dumps({"data": {"match_id": "m_wire01", "name": "Évian é€😀"}}, ensure_ascii=False)
        wire = (
            b"\xef\xbb\xbf"
            + b": keepalive\n\n"
            + b"retry: 1500\r\n"
            + b"id: 7\r\nevent: snapshot\r\ndata: " + doc.encode("utf-8") + b"\r\n\r\n"
            + b"data: line1\rdata:line2\r\r"
            + b"event: end\n\n"
            + b"id: bad\x00id\nevent: snapshot\ndata: {}\n\n"
            + b"bogus\nfield: value\n: another comment\n\n"
            + b"event: snapshot\ndata: incomplete"
        )
        expected = [
            ("snapshot", doc, "7"),
            ("message", "line1\nline2", "7"),
            ("end", "", "7"),
            ("snapshot", "{}", "7"),
        ]
        parser, whole = self._events(SseParser, [wire])
        self.assertEqual(whole, expected)
        self.assertEqual(parser.retry, 1500)
        self.assertEqual(parser.comments, 2)
        # Every split position, then every byte alone: the same events (inside UTF-8 characters, between \r and \n).
        for cut in range(1, len(wire)):
            _, split = self._events(SseParser, [wire[:cut], wire[cut:]])
            self.assertEqual(split, expected, f"split at byte {cut}")
        _, bytewise = self._events(SseParser, [wire[i:i + 1] for i in range(len(wire))])
        self.assertEqual(bytewise, expected)
        rng = random.Random(360)
        for _ in range(200):
            cuts = sorted(rng.sample(range(1, len(wire)), rng.randint(1, 12)))
            parts = [wire[a:b] for a, b in zip([0, *cuts], [*cuts, len(wire)])]
            self.assertEqual(self._events(SseParser, parts)[1], expected)
        # A \r ending one read and \n starting the next is ONE line end, not an empty line dispatching early.
        _, crlf = self._events(SseParser, [b"data: a\r", b"\ndata: b\r", b"\n\r", b"\n"])
        self.assertEqual(crlf, [("message", "a\nb", None)])
        # Bounds: an endless line and an endless event close the stream instead of growing memory.
        with self.assertRaises(SseError):
            self._events(SseParser, [b"data: " + b"x" * 4096], max_line_bytes=1024)
        with self.assertRaises(SseError):
            self._events(SseParser, [b"data: " + b"y" * 600 + b"\n" for _ in range(4)], max_line_bytes=1024, max_event_bytes=2000)


@unittest.skipUnless(DSN, "requires VEGA_V2_LIVE_TEST_DSN")
class PitchApiLiveStreamE2ETest(unittest.TestCase):
    """Real PostgreSQL + local SSE/REST server + real PitchClient/adapter/ingestor (PL-31..PL-46)."""

    @classmethod
    def setUpClass(cls):
        target = urlparse(STREAM_DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise RuntimeError("dedicated local live DB required")
        cls.db = fresh(STREAM_DSN)

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("DROP SCHEMA IF EXISTS api,ops,agg,core CASCADE")
        cls.db.close()

    def setUp(self):
        self.assertEqual(_stream_threads(), [], "a previous test left stream threads running")
        self.addCleanup(self._no_stream_thread_left)  # first registered, so it runs after every other cleanup

    def _no_stream_thread_left(self):
        deadline = time.monotonic() + 5.0
        while _stream_threads() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(_stream_threads(), [], "stream threads must end once the adapter is closed")

    # --- fixtures -------------------------------------------------------------------------------------------------

    def _seed(self, matches):
        """matches: (core id, PitchAPI key, kickoff, core status)."""
        from vega.store import Store

        x = self.db.execute
        x("TRUNCATE ops.live_discrepancies, ops.match_watch, ops.fetch_jobs RESTART IDENTITY CASCADE")
        x("TRUNCATE core.match_events, core.match_coverage, core.matches, core.provider_ids, core.players, core.teams, core.competition_seasons, core.competitions RESTART IDENTITY CASCADE")
        with self.db.transaction():
            Store(self.db).season("2026/2027")
        x("INSERT INTO core.competitions(id, name) VALUES (1, 'Ligue 1')")
        x("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (1, 1, 2026, '2026/2027', true)")
        x("INSERT INTO core.teams(id, name) VALUES (1, 'Home Club'), (2, 'Away Club')")
        x("INSERT INTO core.players(id, name) VALUES (7, 'S. Striker')")
        x("""INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
             ('competition','pitchapi','l_ligue1',1,true),
             ('team','pitchapi','t_strh01',1,true),
             ('team','pitchapi','t_stra01',2,true),
             ('player','pitchapi','p_strk01',7,true)""")
        for match_id, key, kickoff, status in matches:
            x("""INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, match_date, kickoff_at, is_neutral)
                 VALUES (%s, 1, 2026, 'pitchapi', %s, 1, 2, %s, %s, false)""", (match_id, status, kickoff.date(), kickoff))
            x("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true)", (key, match_id))
            x("INSERT INTO core.match_coverage(season_id, match_id) VALUES (2026, %s)", (match_id,))

    def _rig(self, *, clock, stream_mode=None, max_streams=None, read_timeout=None, daily_budget=1000, max_rpm=50, store=None):
        from vega.live.ingestor import Ingestor
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore

        srv = FakePitchApi()
        self.addCleanup(srv.close)
        client_kw = {} if read_timeout is None else {"stream_read_timeout": read_timeout}
        client = _client(srv, **client_kw)
        store = store or MemoryStore()
        pub, logs = TimedPublisher(), []
        kw = {}
        if stream_mode is not None:
            kw["stream_mode"] = stream_mode
        if max_streams is not None:
            kw["max_streams"] = max_streams
        adapter = PitchApiLiveAdapter(client=client, conn=self.db, store=store, clock=clock, log=logs.append,
                                      daily_budget=daily_budget, max_rpm=max_rpm, **kw)
        self.addCleanup(adapter.close)
        ing = Ingestor(self.db, adapter, store, pub, clock=clock, log=logs.append, owner="stream-e2e")
        calls = {}
        original = ing._on_stream_snapshot

        def counted(match, key, snap, err, meta):
            calls[key] = calls.get(key, 0) + 1
            return original(match, key, snap, err, meta)

        ing._on_stream_snapshot = counted
        return type("Rig", (), {"srv": srv, "client": client, "store": store, "pub": pub, "logs": logs,
                                "adapter": adapter, "ing": ing, "calls": calls})

    def _pump(self, rig, until, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if until():
                return True
            rig.ing.idle(0.05)
        return until()

    def _state(self, rig, mid):
        return rig.store.get_state(mid) or {}

    # --- PL-31 / PL-32: immediate application of REST results ---------------------------------------------------------

    def test_PL31_PL32_poll_batch_delivers_each_result_at_once_and_keeps_wave_and_callback_contracts(self):
        from vega.live.ingestor import Ingestor
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchClient

        t0 = _utc()
        # 1. A fast result is handed over while its slow sibling is still in flight.
        gate, order = threading.Event(), []

        def transport(req, timeout):
            mid = req.full_url.split("/matches/")[1].split("/")[0]
            if mid == "m_slow01":
                gate.wait(10.0)
                order.append(("slow_returned", time.monotonic()))
            return 200, {}, json.dumps({"data": _doc(mid, home=1 if mid == "m_fast01" else 0, fetched_at=t0)}).encode()

        ad = PitchApiLiveAdapter(client=PitchClient(KEY, interval=0, retries=0, transport=transport), store=MemoryStore(),
                                 clock=lambda: t0, daily_budget=0, log=lambda _: None)
        self.addCleanup(ad.close)
        delivered = []

        def on_result(state, snap, err, meta):
            delivered.append((state["match"], snap.home_score if snap else None, err, time.monotonic()))
            if state["match"] == "m_fast01":
                gate.set()
            return True

        pairs = [({"match": k, "provider_match": k, "status": "in_play"}, Fixture(k, t0, "H", "A")) for k in ("m_slow01", "m_fast01")]
        returned = ad.poll_batch(pairs, t0, on_result=on_result)
        self.assertEqual(returned, [], "with on_result every current-round result is delivered, none returned")
        self.assertEqual([d[0] for d in delivered], ["m_fast01", "m_slow01"])
        self.assertLess(delivered[0][3], order[0][1], "the fast result must be delivered BEFORE the slow sibling returned")

        # 2. Mixed 3x403 + 200 wave keeps the plan breaker closed; the 403s are delivered as empty results.
        def wave(req, timeout):
            mid = req.full_url.split("/matches/")[1].split("/")[0]
            if mid.startswith("m_403"):
                return 403, {}, json.dumps({"error": {"code": "PLAN_UPGRADE_REQUIRED"}}).encode()
            time.sleep(0.05)
            return 200, {}, json.dumps({"data": _doc(mid, fetched_at=t0)}).encode()

        ad2 = PitchApiLiveAdapter(client=PitchClient(KEY, interval=0, retries=0, transport=wave), clock=lambda: t0, daily_budget=0, log=lambda _: None)
        self.addCleanup(ad2.close)
        got = []
        pairs2 = [({"match": k, "provider_match": k}, Fixture(k, t0, "H", "A", match_id=i, is_current_season=True))
                  for i, k in enumerate(("m_403001", "m_403002", "m_403003", "m_ok0004"), start=1)]
        ad2.poll_batch(pairs2, t0, on_result=lambda st, snap, err, meta: got.append((st["match"], snap is not None, err)) or True)
        self.assertIsNone(ad2._plan_breaker_until, "a healthy current-season 200 in the same wave keeps the plan breaker closed")
        self.assertEqual(sorted(got), [("m_403001", False, None), ("m_403002", False, None), ("m_403003", False, None), ("m_ok0004", True, None)])

        # 3. A first-wave 429 still stops wave 2 when results are delivered at once.
        sent = []

        def all_429(req, timeout):
            sent.append(req.full_url)
            return 429, {"Retry-After": "60"}, b'{"error":{"code":"RATE_LIMIT_EXCEEDED"}}'

        ad3 = PitchApiLiveAdapter(client=PitchClient(KEY, interval=0, retries=0, transport=all_429), store=MemoryStore(),
                                  clock=lambda: t0, daily_budget=100, max_workers=4, log=lambda _: None)
        self.addCleanup(ad3.close)
        twelve = [({"match": f"m_{i:06d}", "provider_match": f"m_{i:06d}"}, Fixture(f"m_{i:06d}", t0, "H", "A")) for i in range(1, 13)]
        ad3.poll_batch(twelve, t0, on_result=lambda *a: True)
        self.assertEqual(len(sent), 4, "first-wave 429 must stop wave 2")

        # 4. A callback returning False stops deliveries; the quota refusal of a sibling completed in the same drain
        #    is still processed (account embargo persisted).
        both = threading.Barrier(2)

        def quota_mix(req, timeout):
            mid = req.full_url.split("/matches/")[1].split("/")[0]
            both.wait(5.0)
            if mid == "m_quota1":
                time.sleep(0.05)
                return 429, {"Retry-After": "600"}, json.dumps({"error": {"code": "DAILY_QUOTA_EXCEEDED"}}).encode()
            return 200, {}, json.dumps({"data": _doc(mid, fetched_at=t0)}).encode()

        st4 = MemoryStore()
        ad4 = PitchApiLiveAdapter(client=PitchClient(KEY, interval=0, retries=0, transport=quota_mix), store=st4,
                                  clock=lambda: t0, daily_budget=100, log=lambda _: None)
        self.addCleanup(ad4.close)
        seen4 = []

        def stop_after_first(st, snap, err, meta):
            seen4.append(st["match"])
            time.sleep(0.2)  # the quota sibling completes meanwhile
            return False

        ad4.poll_batch([({"match": k, "provider_match": k}, Fixture(k, t0, "H", "A")) for k in ("m_okay01", "m_quota1")], t0, on_result=stop_after_first)
        self.assertEqual(seen4, ["m_okay01"], "no delivery after the callback asked to stop")
        deadline = time.monotonic() + 3.0
        while ad4._inflight and time.monotonic() < deadline:
            ad4.drain_inflight()
            time.sleep(0.02)
        self.assertGreater((st4.get_quota_account() or {}).get("provider_paused_until", 0), t0.timestamp(),
                           "control outcome of a sibling must still be processed after delivery stopped")

        # 5. Ingestor: a TypeError raised by a dispatch callback is NOT retried by a second poll_batch call.
        st5 = MemoryStore()
        from vega.live.store import INGESTOR
        st5.lease(INGESTOR, "o5", (t0 + timedelta(hours=1)).timestamp(), t0.timestamp())
        st5.put_state({"match": "m_type01", "match_id": 1, "provider": "pitchapi", "provider_match": "m_type01", "home_name": "H",
                       "away_name": "A", "home_team": "t_strh01", "away_team": "t_stra01", "kickoff_at": _iso(t0 - timedelta(minutes=20)),
                       "status": "in_play", "revision": 1, "generation": 1, "core_families": [],
                       "expires_at": int((t0 + timedelta(hours=72)).timestamp())}, owner="o5", now=t0.timestamp())
        http5 = []
        ad5 = PitchApiLiveAdapter(client=PitchClient(KEY, interval=0, retries=0, transport=lambda r, t: http5.append(1) or (200, {}, json.dumps({"data": _doc("m_type01", fetched_at=t0)}).encode())),
                                  store=st5, clock=lambda: t0, daily_budget=0, log=lambda _: None, stream_mode="off")
        self.addCleanup(ad5.close)
        batches = [0]
        original_batch = ad5.poll_batch

        def counting_batch(*a, **kw):
            batches[0] += 1
            return original_batch(*a, **kw)

        ad5.poll_batch = counting_batch
        ing5 = Ingestor(None, ad5, st5, TimedPublisher(), clock=lambda: t0, owner="o5", log=lambda _: None)

        def bad_dispatch(state, now):
            raise TypeError("callback bug")

        ing5._mark_dispatched = bad_dispatch
        with self.assertRaises(TypeError):
            ing5.step()
        self.assertEqual((batches[0], len(http5)), (1, 0), "a callback TypeError must not re-run poll_batch")

        # 6. A TypeError raised while applying a delivered result propagates once: one HTTP call, one poll_batch.
        ing6 = Ingestor(None, ad5, st5, TimedPublisher(), clock=lambda: t0 + timedelta(seconds=30), owner="o5", log=lambda _: None)
        ad5.set_context(clock=lambda: t0 + timedelta(seconds=30))
        batches[0] = 0

        def bad_apply(*a, **kw):
            raise TypeError("apply bug")

        ing6._apply_snapshot = bad_apply
        with self.assertRaises(TypeError):
            ing6.step()
        self.assertEqual((batches[0], len(http5)), (1, 1), "an apply TypeError must not cause a duplicate fetch")

    def test_PL31_measured_fast_score_not_blocked_by_slow_sibling(self):
        """Actual local timing: a fast goal committed while a slow sibling's REST fetch is still running."""
        kickoff = _utc() - timedelta(minutes=20)
        self._seed([(10, "m_fast01", kickoff, "in_play"), (11, "m_slow01", kickoff, "in_play")])
        rig = self._rig(clock=lambda: datetime.now(timezone.utc), stream_mode="off")
        slow_done = {}

        def slow(mid):
            time.sleep(3.0)
            slow_done["t"] = time.monotonic()
            return _doc(mid, fetched_at=datetime.now(timezone.utc))

        rig.srv.rest["m_fast01"] = lambda mid: _doc(mid, home=1, minute=12, events=[_goal(12)], fetched_at=datetime.now(timezone.utc))
        rig.srv.rest["m_slow01"] = slow
        started = time.monotonic()
        rig.ing.step()
        fast = rig.pub.of("m_fast01")
        slow_pub = rig.pub.of("m_slow01")
        self.assertTrue(fast and slow_pub, "both matches must be committed and broadcast")
        fast_s, slow_s = fast[0][0] - started, slow_pub[0][0] - started
        _keep("rest_fast_goal_with_slow_sibling", {
            "description": "local synthetic REST round: fast match answers at once with a goal, sibling answers after 3.0 s",
            "fast_goal_committed_after_round_start_ms": round(fast_s * 1000, 1),
            "slow_sibling_committed_after_round_start_ms": round(slow_s * 1000, 1),
            "slow_sibling_returned_after_round_start_ms": round((slow_done["t"] - started) * 1000, 1),
        })
        self.assertEqual(rig.store.get_state("m_fast01")["home_score"], 1)
        self.assertLess(fast_s, 1.0, f"fast goal committed {fast_s:.3f}s after round start (slow sibling must not block it)")
        self.assertLess(fast[0][0], slow_done["t"], "the fast goal must be committed before the slow sibling returns")
        self.assertGreaterEqual(slow_s, 2.9)

    # --- PL-33 / PL-43 / PL-45: normal entry point, wake-up, timing, neutrality ------------------------------------------

    def test_PL33_PL43_PL45_entry_point_streams_wakes_and_commits_promptly(self):
        import psycopg
        from vega.live import ingestor as ing_mod
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import INGESTOR, MemoryStore

        kickoff = _utc() - timedelta(minutes=20)
        self._seed([(10, "m_strm01", kickoff, "in_play")])
        srv = FakePitchApi()
        self.addCleanup(srv.close)
        client = _client(srv)
        go, frames_done = threading.Event(), threading.Event()
        stamps = {}

        def script(w):
            w.frame({"data": _doc("m_strm01", minute=20, fetched_at=datetime.now(timezone.utc))}, eid=1)
            while not go.wait(0.3):
                if srv.stopping.is_set():
                    return
                w.keepalive()
            for k in range(21):
                doc = _doc("m_strm01", home=1, minute=20 + k, events=[_goal(20)], fetched_at=datetime.now(timezone.utc))
                stamps[20 + k] = w.frame({"data": doc}, eid=2 + k)
                time.sleep(0.1)
            frames_done.set()
            w.hold(seconds=60, keepalive_every=0.3)

        srv.add("m_strm01", script)
        store, pub, out = MemoryStore(), TimedPublisher(), io.StringIO()
        stop_flag, rc = threading.Event(), {}

        class Guard:
            def check(self, now):
                return "schedule_disabled" if stop_flag.is_set() else None

        def run():
            with patch.dict(ing_mod.ADAPTERS, {"pitchapi": lambda **kw: PitchApiLiveAdapter(client=client, **kw)}):
                rc["code"] = ing_mod.main(
                    ["--until-idle"],
                    env={"V2_LIVE_PROVIDER": "pitchapi", "V2_LIVE_EXPOSURE": "public", "V2_DATABASE_URL": "postgresql://local",
                         "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t"},
                    store_factory=lambda names: store,
                    connect_fn=lambda url: psycopg.connect(STREAM_DSN, autocommit=True),
                    publisher_factory=lambda: pub,
                    schedule_guard_factory=lambda name: Guard(),
                )

        with contextlib.redirect_stdout(out):
            runner = threading.Thread(target=run, name="live-main")
            runner.start()
            try:
                deadline = time.monotonic() + 15
                while int((store.get_state("m_strm01") or {}).get("revision", 0)) < 1 and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertGreaterEqual(int(store.get_state("m_strm01").get("revision", 0)), 1, "first stream snapshot must be committed")
                time.sleep(1.5)  # main() is idle between rounds now
                go.set()
                self.assertTrue(frames_done.wait(15))
                deadline = time.monotonic() + 5
                while (store.get_state("m_strm01") or {}).get("minute") != 40 and time.monotonic() < deadline:
                    time.sleep(0.01)
            finally:
                stop_flag.set()
                runner.join(20)
        self.assertFalse(runner.is_alive(), "main() must stop within bounded time once the schedule is disabled")
        self.assertEqual(rc.get("code"), 0)
        logs = out.getvalue()
        st = store.get_state("m_strm01")
        self.assertEqual((st["home_score"], st["minute"]), (1, 40))
        self.assertEqual(srv.count(stream=False), 0, "a healthy stream must replace REST polling entirely")
        self.assertEqual(srv.count(stream=True), 1)
        opens = [r for r in srv.requests if r["stream"]]
        self.assertTrue(all(r["key_ok"] and r["accept"] == "text/event-stream" and "pk_" not in r["path"] for r in opens))
        self.assertEqual(store.get_daily_quota(_utc().strftime("%Y-%m-%d"))["live_calls"], 1, "one open = one durable live call")
        self.assertIsNotNone(st.get("last_stream_open_at"), "the open is a fenced, persisted dispatch")
        self.assertIsNone(st.get("last_polled_at"), "frames are not polls")
        # Change-to-commit: from the local server writing each frame to its revision being committed and broadcast.
        published = {m["state"]["minute"]: t for t, m in pub.of("m_strm01")}
        lat = [published[minute] - stamps[minute] for minute in stamps if minute in published]
        self.assertGreaterEqual(len(lat), 15, f"most frames must be committed one by one, got {len(lat)} of {len(stamps)}")
        summary = _stats_ms(lat)
        _keep("stream_change_to_commit", {"description": "local SSE server write -> DynamoDB-compatible commit + broadcast, via main()", **summary})
        self.assertLess(summary["max_ms"], 1000.0, f"stream frames must be committed promptly while main() idles: {summary}")
        self.assertIn("outcome=stream_opened", logs)
        applied = [line for line in logs.splitlines() if "outcome=applied via=stream" in line]
        self.assertTrue(applied)
        self.assertTrue(all(re.search(r"fetched_at=\S+ received_at=\S+ committed_at=\S+ provider_to_receipt_ms=-?\d+ receipt_to_commit_ms=\d+", line) for line in applied), applied[:2])
        self.assertNotIn("pk_test_", logs)
        ws = json.dumps(pub.sent)
        for forbidden in FORBIDDEN:
            self.assertNotIn(forbidden, ws, f"broadcast leaked {forbidden!r}")
        self.assertEqual(store.get_state(INGESTOR)["lease_until"], 0, "lease released on stop")

    # --- PL-35 / PL-40: end, duplicate, older, stale and late frames ----------------------------------------------------

    def test_PL35_PL40_end_duplicate_older_stale_and_late_frames(self):
        base = _utc()
        now = {"t": base}
        kickoff = base - timedelta(minutes=20)
        self._seed([(10, "m_endm01", kickoff, "in_play"), (11, "m_late01", kickoff, "in_play")])
        rig = self._rig(clock=lambda: now["t"])
        steps = [threading.Event() for _ in range(5)]
        late_go = threading.Event()
        goal = _goal(12)
        a = _doc("m_endm01", home=1, minute=12, events=[goal], fetched_at=base - timedelta(seconds=5))
        older = _doc("m_endm01", minute=11, fetched_at=base - timedelta(seconds=60))
        stale = _doc("m_endm01", minute=12, stale=True, fetched_at=base + timedelta(seconds=1))
        final = _doc("m_endm01", status="finished", period="FT", minute=90, home=2, away=1,
                     events=[goal, _goal(70), _goal(88, team="t_stra01", player="p_other1")], fetched_at=base + timedelta(seconds=10))

        def end_script(w):
            w.frame({"data": a}, eid=1)
            for evt, doc in ((steps[0], a), (steps[1], older), (steps[2], stale)):
                if not w.hold(until=evt, seconds=30, keepalive_every=0.2):
                    return
                w.frame({"data": doc})
            if w.hold(until=steps[3], seconds=30, keepalive_every=0.2):
                w.frame({"data": final})
                w.end()

        def late_script(w):
            w.frame({"data": _doc("m_late01", fetched_at=base - timedelta(seconds=5))})
            if w.hold(until=late_go, seconds=30, keepalive_every=0.2):
                w.frame({"data": _doc("m_late01", home=3, minute=30, fetched_at=base + timedelta(seconds=2))})
                w.hold(seconds=30, keepalive_every=0.2)

        rig.srv.add("m_endm01", end_script)
        rig.srv.add("m_late01", late_script)
        rig.srv.rest["m_endm01"] = lambda mid: _doc(mid, status="finished", live=False, period="FT", minute=90, home=2, away=1,
                                                   events=final["events"], fetched_at=now["t"])
        rig.srv.rest["m_late01"] = lambda mid: _doc(mid, fetched_at=now["t"])

        rig.ing.step()  # probe: one stream while support is unknown
        self.assertTrue(self._pump(rig, lambda: rig.adapter._stream_supported is True))
        now["t"] = base + timedelta(seconds=10)
        rig.ing.step()  # support confirmed: the second match streams too (after its 10 s floor)
        self.assertTrue(self._pump(rig, lambda: all(int(self._state(rig, m).get("revision", 0)) >= 1 for m in ("m_endm01", "m_late01"))))
        st = self._state(rig, "m_endm01")
        self.assertEqual((st["status"], st["home_score"], st["revision"]), ("in_play", 1, 1))
        self.assertEqual([e["provider_event_id"] for e in rig.store.events("m_endm01")], ["ev:1"])
        for i in range(3):
            calls = rig.calls.get("m_endm01", 0)
            steps[i].set()
            self.assertTrue(self._pump(rig, lambda c=calls: rig.calls.get("m_endm01", 0) > c))
            st = self._state(rig, "m_endm01")
            self.assertEqual((st["revision"], st["home_score"]), (1, 1), f"frame {i} (duplicate/older/stale) must not change the state")
            self.assertFalse(any(e.get("is_cancelled") for e in rig.store.events("m_endm01")))
        steps[3].set()
        self.assertTrue(self._pump(rig, lambda: "m_endm01" not in rig.adapter._streams and self._state(rig, "m_endm01").get("status") == "finished"))
        st = self._state(rig, "m_endm01")
        self.assertEqual((st["home_score"], st["away_score"], st["revision"]), (2, 1, 2))
        self.assertFalse(st.get("live_finalized", False))
        self.assertIn("m_endm01", rig.adapter._stream_ended)
        self.assertTrue(any("outcome=stream_closed" in l and "reason=end" in l and "m_endm01" in l for l in rig.logs))
        # No reopen after `end`; REST runs the provisional-finish lifecycle (30 s cadence) until live:false.
        now["t"] = base + timedelta(seconds=25)
        rig.ing.step()
        self.assertEqual(rig.srv.count(stream=True, mid="m_endm01"), 1)
        now["t"] = base + timedelta(seconds=45)
        rig.ing.step()
        self.assertEqual(rig.srv.count(stream=True, mid="m_endm01"), 1, "an ended stream is never reopened")
        self.assertEqual(rig.srv.count(stream=False, mid="m_endm01"), 1)
        self.assertTrue(self._state(rig, "m_endm01").get("live_finalized"))
        # A late frame for a match no longer in scope is dropped and its stream closed.
        late = rig.store.get_state("m_late01")
        late.update(out_of_scope=True, revision=int(late["revision"]) + 1)
        rig.store.tables["state"]["m_late01"] = dict(late)
        rig.ing._states_cache["m_late01"] = dict(late)
        late_go.set()
        self.assertTrue(self._pump(rig, lambda: "m_late01" not in rig.adapter._streams))
        self.assertEqual(rig.store.get_state("m_late01")["home_score"], 0, "a late frame for an out-of-scope match must not be applied")
        ws = json.dumps(rig.pub.sent)
        for forbidden in FORBIDDEN:
            self.assertNotIn(forbidden, ws)

    # --- PL-36 / PL-44 / PL-47: plan refusal (single probe), quota, off mode ------------------------------------------

    def test_PL36_PL44_plan_refusal_single_probe_quota_refusal_and_off_mode(self):
        base = _utc()
        now = {"t": base}
        kickoff = base - timedelta(minutes=20)
        keys = ("m_free01", "m_free02", "m_free03")
        self._seed([(10 + i, k, kickoff, "in_play") for i, k in enumerate(keys)])
        rig = self._rig(clock=lambda: now["t"])
        rig.srv.default_script = lambda mid: ("refuse", 403, "PLAN_UPGRADE_REQUIRED", {})
        for k in keys:
            rig.srv.rest[k] = lambda mid: _doc(mid, fetched_at=now["t"])
            rig.store.touch_detail_view(k, now=now["t"].timestamp())
        rig.ing.step()
        self.assertTrue(self._pump(rig, lambda: rig.adapter._stream_off_until is not None))
        self.assertEqual(rig.srv.count(stream=True), 1, "a plan refusal must cost ONE probe, not one per match")
        self.assertEqual(rig.srv.count(stream=False), 2, "the two other matches poll REST while the probe runs")
        self.assertGreaterEqual(rig.adapter._stream_off_until, base + timedelta(hours=5, minutes=59))
        self.assertIsNone(rig.adapter._plan_breaker_until, "a stream 403 must never open the REST plan breaker")
        for t in (15, 30, 45):
            now["t"] = base + timedelta(seconds=t)
            rig.ing.step()
        self.assertEqual(rig.srv.count(stream=True), 1, "no further stream probe while streams are unsupported")
        self.assertEqual(rig.srv.count(stream=False), 2 + 3 * 3, "REST keeps the configured 15 s cadence")
        self.assertTrue(any("outcome=stream_unsupported" in l for l in rig.logs))
        self.assertFalse(any("outcome=plan_upgrade_required scope=global" in l for l in rig.logs))

        # Durable quota refusal: no open, no REST, nothing stamped.
        from vega.live.store import MemoryStore
        quota_store = MemoryStore()
        day = base.strftime("%Y-%m-%d")
        quota_store.tables["state"][f"quota#utc#{day}"] = {"match": f"quota#utc#{day}", "live_calls": 2, "expires_at": int(base.timestamp()) + 86400}
        rig_q = self._rig(clock=lambda: base, daily_budget=2, store=quota_store)
        rig_q.srv.default_script = lambda mid: (lambda w: w.hold(seconds=5))
        rig_q.ing.step()
        rig_q.ing.idle(0.3)
        self.assertEqual(len(rig_q.srv.requests), 0, "an exhausted durable budget must stop opens and polls")
        self.assertTrue(all(not s.get("last_polled_at") for s in quota_store.states()))

        # REST-only mode uses the 10 s default while respecting the minimum interval.
        rig_off = self._rig(clock=lambda: now["t"], stream_mode="off")
        for k in keys:
            rig_off.srv.rest[k] = lambda mid: _doc(mid, fetched_at=now["t"])
        now["t"] = base + timedelta(hours=1)
        kick2 = now["t"] - timedelta(minutes=20)
        self._seed([(10 + i, k, kick2, "in_play") for i, k in enumerate(keys)])
        for k in keys:
            rig_off.store.touch_detail_view(k, now=now["t"].timestamp())
        rig_off.ing.step()
        now["t"] += timedelta(seconds=9)
        rig_off.ing.step()
        self.assertEqual(rig_off.srv.count(stream=False), 3)
        now["t"] += timedelta(seconds=1)
        rig_off.ing.step()
        self.assertEqual((rig_off.srv.count(stream=True), rig_off.srv.count(stream=False)), (0, 6))

    # --- PL-37 / PL-44: excess concurrency and REST fallback at the provider floor --------------------------------------

    def test_PL37_PL44_ninth_stream_refused_falls_back_to_rest_at_floor_without_global_embargo(self):
        base = _utc()
        now = {"t": base}
        kickoff = base - timedelta(minutes=20)
        keys = [f"m_cc{i:04d}" for i in range(1, 11)]
        self._seed([(100 + i, k, kickoff, "in_play") for i, k in enumerate(keys)])
        rig = self._rig(clock=lambda: now["t"])
        rig.srv.concurrent_limit = 7  # a leftover stream holds the 8th provider slot
        rig.srv.limit_retry_after = "40"
        rig.srv.default_script = lambda mid: (lambda w: (w.frame({"data": _doc(mid, fetched_at=now["t"])}), w.hold(seconds=60, keepalive_every=0.2)))
        rest_at = {}

        def rest(mid):
            rest_at.setdefault(mid, []).append(now["t"])
            return _doc(mid, fetched_at=now["t"])

        for k in keys:
            rig.srv.rest[k] = rest
            rig.store.touch_detail_view(k, now=base.timestamp())
        rig.ing.step()  # t0: one probe stream, 9 REST polls
        self.assertTrue(self._pump(rig, lambda: rig.adapter._stream_supported is True))
        self.assertEqual(rig.srv.count(stream=True), 1)
        now["t"] = base + timedelta(seconds=10)
        rig.ing.step()  # 7 more opens (cap 8); one is refused (provider holds 7 + ours)
        self.assertTrue(self._pump(rig, lambda: rig.adapter._stream_embargo_until is not None and all(s.state == "open" for s in rig.adapter._streams.values())))
        self.assertEqual(len(rig.adapter._streams), 7)
        self.assertEqual(rig.srv.count(stream=True), 8)
        self.assertLessEqual(rig.srv.max_open, 7)
        self.assertEqual(rig.adapter._stream_embargo_until, base + timedelta(seconds=50))
        self.assertIsNone(rig.adapter._embargo_until, "a refused stream must not embargo REST polling")
        self.assertEqual(rig.adapter._adaptive_mult, 1.0)
        fallback = sorted(set(keys) - set(rig.adapter._streams))
        self.assertEqual(len(fallback), 3)
        for t in (20, 30, 40):
            now["t"] = base + timedelta(seconds=t)
            rig.ing.step()
        self.assertEqual(rig.srv.count(stream=True), 8, "no open while the stream embargo runs")
        for k in fallback:
            times = rest_at[k][-3:]
            self.assertEqual([(b - a).total_seconds() for a, b in zip(times, times[1:])], [10.0, 10.0], f"{k} REST fallback must run at the 10 s floor")
        for k in rig.adapter._streams:
            self.assertEqual(len([t for t in rest_at.get(k, []) if t > base + timedelta(seconds=10)]), 0, f"{k} streams: no REST")
        rig.srv.concurrent_limit = 8  # the provider's leftover stream has gone
        now["t"] = base + timedelta(seconds=51)
        rig.ing.step()
        self.assertTrue(self._pump(rig, lambda: len(rig.adapter._streams) == 8 and all(s.state == "open" for s in rig.adapter._streams.values())),
                        [l for l in rig.logs if "stream" in l][-12:])
        self.assertEqual(rig.srv.count(stream=True), 9)
        self.assertLessEqual(len(rig.adapter._streams), 8)
        quota = rig.store.get_daily_quota(base.strftime("%Y-%m-%d"))
        self.assertEqual(quota["live_calls"], len(rig.srv.requests), "every open and every poll is one durable live call")

    # --- PL-38: disconnects, backoff, immediate reopen, heartbeat timeout ------------------------------------------------

    def test_PL38_disconnect_backoff_immediate_reopen_and_heartbeat_timeout(self):
        base = _utc()
        now = {"t": base}
        kickoff = base - timedelta(minutes=20)
        self._seed([(10, "m_eof001", kickoff, "in_play")])
        rig = self._rig(clock=lambda: now["t"], read_timeout=1.0)
        cut1, cut2 = threading.Event(), threading.Event()

        def first(w):
            w.frame({"data": _doc("m_eof001", minute=21, fetched_at=now["t"])})
            w.hold(until=cut1, seconds=30, keepalive_every=0.2)  # then EOF without `end`

        def second(w):
            w.frame({"data": _doc("m_eof001", minute=22, fetched_at=now["t"])})
            w.hold(until=cut2, seconds=60, keepalive_every=0.2)

        def silent(w):
            w.frame({"data": _doc("m_eof001", minute=23, fetched_at=now["t"])})
            time.sleep(3.0)  # no keepalive: the 1 s idle deadline of the client passes

        rig.srv.add("m_eof001", first, second, silent)
        rig.srv.rest["m_eof001"] = lambda mid: _doc(mid, minute=30, fetched_at=now["t"])
        rig.ing.step()
        self.assertTrue(self._pump(rig, lambda: self._state(rig, "m_eof001").get("minute") == 21))
        cut1.set()
        self.assertTrue(self._pump(rig, lambda: "m_eof001" not in rig.adapter._streams))
        self.assertEqual(rig.adapter._stream_retry_at["m_eof001"], base + timedelta(seconds=10), "short-lived stream: 10 s backoff")
        now["t"] = base + timedelta(seconds=5)
        rig.ing.step()
        rig.ing.idle(0.3)
        self.assertEqual((rig.srv.count(stream=True), rig.srv.count(stream=False)), (1, 0), "no reopen and no REST inside backoff/floor")
        now["t"] = base + timedelta(seconds=10)
        rig.ing.step()
        self.assertTrue(self._pump(rig, lambda: self._state(rig, "m_eof001").get("minute") == 22))
        self.assertEqual((rig.srv.count(stream=True), rig.srv.count(stream=False)), (2, 0), "the stream is reopened rather than polled")
        # Healthy for >= 60 s, then dropped: reopened at once (subject only to the 10 s floor).
        now["t"] = base + timedelta(seconds=75)
        rig.ing.idle(0.2)
        cut2.set()
        self.assertTrue(self._pump(rig, lambda: "m_eof001" not in rig.adapter._streams))
        self.assertLessEqual(rig.adapter._stream_retry_at["m_eof001"], now["t"])
        rig.ing.step()
        self.assertTrue(self._pump(rig, lambda: self._state(rig, "m_eof001").get("minute") == 23))
        self.assertEqual(rig.srv.count(stream=True), 3)
        # Silent connection: closed by the idle deadline, no reconnect storm, REST fallback only after the floor.
        self.assertTrue(self._pump(rig, lambda: "m_eof001" not in rig.adapter._streams, timeout=5))
        self.assertTrue(any("reason=idle_timeout" in l for l in rig.logs), [l for l in rig.logs if "stream_closed" in l])
        rig.ing.idle(1.0)
        self.assertEqual(rig.srv.count(stream=True), 3, "no reconnect storm after a dead connection")
        self.assertEqual(rig.adapter._stream_retry_at["m_eof001"], base + timedelta(seconds=85))

    # --- PL-39: incomplete data ------------------------------------------------------------------------------------------

    def test_PL39_incomplete_frames_fall_back_to_rest_with_ban(self):
        base = _utc()
        now = {"t": base}
        kickoff = base - timedelta(minutes=20)
        keys = ("m_inc001", "m_inc002", "m_inc003", "m_inc004")
        self._seed([(10 + i, k, kickoff, "in_play") for i, k in enumerate(keys)])
        rig = self._rig(clock=lambda: now["t"])
        bad = _doc("m_inc001", home=5, away=5, fetched_at=base, drop=("stats",))
        rig.srv.add("m_inc001", lambda w: (w.frame({"data": bad}), w.hold(seconds=30, keepalive_every=0.2)))
        rig.srv.add("m_inc002", lambda w: (w.frame(_doc("m_inc002", home=5, away=5, fetched_at=base)), w.hold(seconds=30, keepalive_every=0.2)))
        rig.srv.add("m_inc003", lambda w: (w.frame(raw='{"data": {"match_id": "m_inc003", '), w.hold(seconds=30, keepalive_every=0.2)))
        rig.srv.add("m_inc004", lambda w: w.hold(seconds=30, keepalive_every=0.2))
        for k in keys:
            rig.srv.rest[k] = lambda mid: _doc(mid, home=1, minute=15, fetched_at=now["t"])
        rig.ing.step()
        self.assertTrue(self._pump(rig, lambda: "m_inc001" in rig.adapter._stream_ban_until))
        now["t"] = base + timedelta(seconds=10)
        with patch("vega.live.pitchapi_adapter.STREAM_FIRST_FRAME_SECONDS", 0.5):  # a real-time deadline (10 s in production)
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: {"m_inc002", "m_inc003", "m_inc004"} <= set(rig.adapter._stream_ban_until)))
        now["t"] = base + timedelta(seconds=21)
        rig.ing.step()
        for k in keys:
            self.assertNotEqual(rig.store.get_state(k).get("home_score"), 5, f"{k}: an incomplete frame must never be applied")
            self.assertGreaterEqual(rig.adapter._stream_ban_until[k], now["t"] + timedelta(minutes=9))
        opened = rig.srv.count(stream=True)
        for t in (31, 41, 51, 61):
            now["t"] = base + timedelta(seconds=t)
            rig.ing.step()
        self.assertEqual(rig.srv.count(stream=True), opened, "banned matches are not probed again")
        for k in keys:
            self.assertEqual(rig.store.get_state(k).get("home_score"), 1, f"{k} is served by REST meanwhile")
        reasons = " ".join(l for l in rig.logs if "outcome=stream_closed" in l)
        self.assertIn("reason=invalid_frame", reasons)
        self.assertIn("reason=no_first_frame", reasons)
        now["t"] = base + timedelta(minutes=11)
        rig.srv.default_script = lambda mid: (lambda w: (w.frame({"data": _doc(mid, home=2, minute=25, fetched_at=now["t"])}), w.hold(seconds=30, keepalive_every=0.2)))
        rig.ing.step()
        self.assertTrue(self._pump(rig, lambda: any(rig.store.get_state(k).get("home_score") == 2 for k in keys)))

    # --- PL-41 / PL-46: quiet stream freshness, stop, bounded shutdown ---------------------------------------------------

    def test_PL41_PL46_quiet_stream_freshness_and_clean_stop(self):
        base = _utc()
        now = {"t": base}
        kickoff = base - timedelta(minutes=20)
        self._seed([(10, "m_qt0001", kickoff, "in_play"), (11, "m_qt0002", kickoff, "in_play")])
        rig = self._rig(clock=lambda: now["t"])
        after_stop = threading.Event()
        rig.srv.add("m_qt0001", lambda w: (w.frame({"data": _doc("m_qt0001", minute=21, fetched_at=base)}), w.hold(until=after_stop, seconds=60, keepalive_every=0.2), w.frame({"data": _doc("m_qt0001", home=4, minute=40, fetched_at=base + timedelta(minutes=5))}), w.hold(seconds=60, keepalive_every=0.2)))
        rig.srv.add("m_qt0002", lambda w: (w.frame({"data": _doc("m_qt0002", minute=21, stale=True, fetched_at=base)}), w.hold(seconds=60, keepalive_every=0.2)))
        for k in ("m_qt0001", "m_qt0002"):
            rig.srv.rest[k] = lambda mid: _doc(mid, minute=20, fetched_at=base - timedelta(seconds=30))
        rig.ing.step()  # probe streams m_qt0001; m_qt0002 is polled once meanwhile
        self.assertTrue(self._pump(rig, lambda: rig.adapter._stream_supported is True))
        now["t"] = base + timedelta(seconds=10)
        rig.ing.step()
        self.assertTrue(self._pump(rig, lambda: self._state(rig, "m_qt0001").get("minute") == 21 and self._state(rig, "m_qt0002").get("minute") == 21))
        fresh_state = self._state(rig, "m_qt0001")
        stale_state = self._state(rig, "m_qt0002")
        now["t"] = base + timedelta(seconds=45)
        rig.ing.idle(0.4)
        st1, st2 = self._state(rig, "m_qt0001"), self._state(rig, "m_qt0002")
        for name in ("last_fresh_at", "last_live_contact_at", "last_contact_at"):
            self.assertEqual(st1.get(name), fresh_state.get(name), name)
            self.assertEqual(st2.get(name), stale_state.get(name), name)
        self.assertEqual(rig.srv.count(stream=False), 1, "only the single poll made while the probe ran")
        # Stop: no frame is applied after stop; close() ends every stream thread promptly.
        rev = self._state(rig, "m_qt0001")["revision"]
        stopped = [True]
        rig.ing._stop = lambda: stopped[0]
        after_stop.set()
        time.sleep(0.3)
        rig.ing._service_streams()
        rig.ing.idle(0.2)
        self.assertEqual(self._state(rig, "m_qt0001")["revision"], rev, "frames after stop must not be applied")
        started = time.monotonic()
        rig.adapter.close()
        self.assertLess(time.monotonic() - started, 3.0, "close() must be bounded")
        deadline = time.monotonic() + 3
        while (_stream_threads() or rig.srv.open_now) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual((_stream_threads(), rig.srv.open_now), ([], 0))

    # --- PL-42: authentication failure on open ---------------------------------------------------------------------------

    def test_goal_retraction_and_retired_socket_order(self):
        base, key = _utc(), "m_var001"
        self._seed([(72, key, base - timedelta(minutes=10), "in_play")])
        rig = self._rig(clock=lambda: base)
        release, send_late = threading.Event(), threading.Event()
        second_decoded, late_queued = threading.Event(), threading.Event()
        post = rig.adapter._mailbox.frame

        def observe(slot, document, *timing):
            minute = document["data"]["clock"]["minute"]
            if minute == 16:
                second_decoded.set()
            result = post(slot, document, *timing)
            if minute == 17:
                late_queued.set()
            return result

        rig.adapter._mailbox.frame = observe

        def send(wire):
            wire.frame({"data": _doc(key, fetched_at=base)})
            if not release.wait(5):
                return
            scored = _doc(key, home=1, events=[_goal(15)], minute=15, fetched_at=base + timedelta(seconds=1))
            retracted = _doc(key, minute=16, fetched_at=base + timedelta(seconds=2))
            wire.chunk(_sse({"data": scored}) + _sse({"data": retracted}))
            if send_late.wait(5):
                wire.frame({"data": _doc(key, home=1, minute=17, fetched_at=base + timedelta(seconds=3))})
                wire.hold(seconds=5)

        try:
            rig.srv.add(key, send)
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("last_fresh_at")))
            release.set()
            self.assertTrue(second_decoded.wait(3))
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("minute") == 16))
            self.assertEqual([msg["state"]["home_score"] for _, msg in rig.pub.of(key)], [0, 1, 0])
            self.assertTrue(any(event.get("is_cancelled") for event in rig.store.events(key)))
            revision = self._state(rig, key)["revision"]
            send_late.set()
            self.assertTrue(late_queued.wait(3))
            rig.adapter._end_stream(key, "not_eligible", base, retry=False)
            rig.ing._service_streams()
            self.assertEqual(self._state(rig, key)["revision"], revision)
        finally:
            release.set()
            send_late.set()
            rig.adapter.close()

    def test_generic_rate_limit_applies_to_both_live_routes(self):
        base, key = _utc(), "m_rpm001"
        clock = {"now": base}
        self._seed([(72, key, base - timedelta(minutes=10), "in_play")])
        rig = self._rig(clock=lambda: clock["now"])
        try:
            rig.srv.add(key, ("refuse", 429, "RATE_LIMIT_EXCEEDED", {"Retry-After": "240"}))
            rig.srv.rest[key] = lambda _: _doc(key, fetched_at=clock["now"])
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: rig.srv.count(stream=True) and not rig.adapter._streams))
            for seconds in (16, 95, 150, 239):
                clock["now"] = base + timedelta(seconds=seconds)
                rig.ing.step()
            self.assertEqual(rig.srv.count(stream=True), 1)
            self.assertEqual(rig.srv.count(stream=False), 0)
            self.assertGreaterEqual(rig.store.get_quota_account()["provider_paused_until"],
                                    (base + timedelta(seconds=240)).timestamp())
            # Even if the next stream probe would also be refused, resume the match over REST first.
            rig.srv.add(key, ("refuse", 429, "RATE_LIMIT_EXCEEDED", {"Retry-After": "240"}))
            for seconds in (240, 260):
                clock["now"] = base + timedelta(seconds=seconds)
                rig.store.touch_detail_view(key, now=clock["now"].timestamp())
                rig.ing.step()
            self.assertEqual(rig.srv.count(stream=True), 1)
            self.assertEqual(rig.srv.count(stream=False), 2)
            clock["now"] = base + timedelta(seconds=300)
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: rig.srv.count(stream=True) == 2 and not rig.adapter._streams))
            self.assertGreaterEqual(rig.adapter._stream_embargo_until, base + timedelta(seconds=660))
            for seconds in (540, 570, 600, 630):
                clock["now"] = base + timedelta(seconds=seconds)
                rig.store.touch_detail_view(key, now=clock["now"].timestamp())
                rig.ing.step()
            self.assertEqual(rig.srv.count(stream=True), 2, "the second recovery must outlast the first 60 s")
            self.assertGreaterEqual(rig.srv.count(stream=False), 5)
        finally:
            rig.adapter.close()

    def test_quiet_stream_uses_real_confirmations_across_a_delayed_match(self):
        base, key = _utc(), "m_gap001"
        clock = {"now": base}
        self._seed([(72, key, base - timedelta(hours=2, minutes=28), "in_play")])
        rig = self._rig(clock=lambda: clock["now"])
        try:
            rig.srv.add(key, lambda wire: (wire.frame({"data": _doc(key, minute=51, fetched_at=base)}),
                                           wire.hold(seconds=15, keepalive_every=0.1)))
            # The same capture stays live even when the clock is stopped for a weather delay.
            rig.srv.rest[key] = lambda _: _doc(key, minute=51, fetched_at=base)
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("minute") == 51))
            for elapsed in range(60, 34 * 60 + 1, 60):
                clock["now"] = base + timedelta(seconds=elapsed)
                rig.ing.step()
            state = self._state(rig, key)
            self.assertEqual(rig.srv.count(stream=True), 1)
            self.assertEqual(rig.srv.count(stream=False), 17)
            self.assertEqual(state["status"], "in_play")
            self.assertEqual(state["last_live_contact_at"], _iso(clock["now"]))
            self.assertEqual(state["last_fresh_at"], _iso(base))
        finally:
            rig.adapter.close()

    def test_rest_goal_missing_from_the_push_restarts_fast_polling(self):
        base, key = _utc(), "m_gap003"
        clock = {"now": base}
        score = {"home": 1}
        self._seed([(72, key, base - timedelta(minutes=45), "in_play")])
        rig = self._rig(clock=lambda: clock["now"])
        try:
            rig.srv.add(key, lambda wire: (wire.frame({"data": _doc(key, fetched_at=base)}),
                                           wire.hold(seconds=10, keepalive_every=0.1)))
            rig.srv.rest[key] = lambda _: _doc(key, home=score["home"], fetched_at=clock["now"])
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("last_fresh_at")))
            clock["now"] += timedelta(seconds=120)
            rig.store.touch_detail_view(key, now=clock["now"].timestamp())
            rig.ing.step()
            self.assertEqual(self._state(rig, key)["home_score"], 1)
            self.assertIn(key, rig.adapter._streams)
            score["home"] = 2
            clock["now"] += timedelta(seconds=10)
            rig.ing.step()
            self.assertEqual(self._state(rig, key)["home_score"], 2)
            self.assertNotIn(key, rig.adapter._streams)
            self.assertEqual((rig.srv.count(stream=True), rig.srv.count(stream=False)), (1, 2))
        finally:
            rig.adapter.close()

    def test_identical_rest_document_confirms_a_card_removal_without_demoting_push(self):
        base, key = _utc(), "m_gap005"
        clock = {"now": base}
        self._seed([(72, key, base - timedelta(minutes=45), "in_play")])
        rig = self._rig(clock=lambda: clock["now"])
        correct = threading.Event()
        goal = _goal(20)
        card = {"type": "yellow_card", "minute": 43, "team_id": "t_stra01", "player": {"name": "Away Defender"}}

        def feed(wire):
            wire.frame({"data": _doc(key, home=1, minute=45, events=[goal, card], fetched_at=base)})
            if correct.wait(4):
                wire.frame({"data": _doc(key, home=1, minute=45, events=[goal], fetched_at=clock["now"])})
                wire.hold(seconds=6)

        try:
            rig.srv.add(key, feed)
            rig.srv.rest[key] = lambda _: _doc(key, home=1, minute=45, events=[goal], fetched_at=clock["now"])
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: len(rig.store.events(key)) == 2))
            clock["now"] += timedelta(seconds=1)
            correct.set()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("last_fetched_at") == _iso(clock["now"])))
            revision = self._state(rig, key)["revision"]
            clock["now"] += timedelta(seconds=120)
            rig.ing.step()
            self.assertEqual(self._state(rig, key)["revision"], revision + 2)
            clock["now"] += timedelta(seconds=10)
            rig.ing.step()
            self.assertIn(key, rig.adapter._streams)
            self.assertEqual((rig.srv.count(stream=True), rig.srv.count(stream=False)), (1, 1))
        finally:
            correct.set()
            rig.adapter.close()

    def test_push_catching_up_before_next_poll_keeps_its_socket(self):
        self._check_catch_up(push_offset=120)

    def test_same_change_with_an_earlier_push_stamp_keeps_the_newer_rest_data(self):
        self._check_catch_up(push_offset=119)

    def _check_catch_up(self, push_offset):
        base, key = _utc(), "m_gap006"
        clock = {"now": base}
        self._seed([(72, key, base - timedelta(minutes=45), "in_play")])
        rig = self._rig(clock=lambda: clock["now"])
        catch_up = threading.Event()

        def feed(wire):
            wire.frame({"data": _doc(key, fetched_at=base)})
            if catch_up.wait(4):
                wire.frame({"data": _doc(key, home=1, fetched_at=base + timedelta(seconds=push_offset))})
                wire.hold(seconds=6)

        try:
            rig.srv.add(key, feed)
            rig.srv.rest[key] = lambda _: _doc(key, home=1, fetched_at=clock["now"])
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("last_fresh_at")))
            clock["now"] += timedelta(seconds=120)
            rig.ing.step()
            self.assertEqual(self._state(rig, key)["home_score"], 1)
            self.assertIn(key, rig.adapter._streams, "REST applies immediately while the push can still arrive")
            clock["now"] += timedelta(seconds=2)
            catch_up.set()
            self.assertTrue(self._pump(rig, lambda: rig.calls.get(key, 0) >= 2))
            clock["now"] += timedelta(seconds=10)
            rig.ing.step()
            self.assertIn(key, rig.adapter._streams)
            self.assertEqual(rig.srv.count(stream=False), 1)
            self.assertEqual(self._state(rig, key)["last_fetched_at"], _iso(base + timedelta(seconds=120)))
        finally:
            catch_up.set()
            rig.adapter.close()

    def test_newer_sse_waiting_at_confirmation_keeps_the_socket_and_score(self):
        base, key = _utc(), "m_gap004"
        clock = {"now": base}
        self._seed([(72, key, base - timedelta(minutes=45), "in_play")])
        rig = self._rig(clock=lambda: clock["now"])
        emit, queued, delivering_rest = threading.Event(), threading.Event(), threading.Event()
        post, service, deliver = rig.adapter._mailbox.frame, rig.ing._poll_input, rig.ing._on_rest_result

        def observe(slot, document, *timing):
            result = post(slot, document, *timing)
            if document["data"]["score_home"] == 2:
                queued.set()
            return result

        def feed(wire):
            wire.frame({"data": _doc(key, fetched_at=base)})
            if emit.wait(5):
                wire.frame({"data": _doc(key, home=2, fetched_at=base + timedelta(seconds=121))})
                wire.hold(seconds=5)

        def confirm(_):
            emit.set()
            if not queued.wait(3):
                raise AssertionError("the SSE response should be waiting before the GET completes")
            return _doc(key, home=1, fetched_at=base + timedelta(seconds=120))

        def release_delivery(*args):
            delivering_rest.set()
            return deliver(*args)

        try:
            rig.adapter._mailbox.frame = observe
            rig.srv.add(key, feed)
            rig.srv.rest[key] = confirm
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("last_fresh_at")))
            rig.ing._poll_input = lambda: service() if delivering_rest.is_set() else True
            rig.ing._on_rest_result = release_delivery
            clock["now"] += timedelta(seconds=120)
            rig.ing.step()
            rig.ing._service_streams()
            self.assertEqual(self._state(rig, key)["home_score"], 2)
            self.assertIn(key, rig.adapter._streams)
        finally:
            emit.set()
            rig.adapter.close()

    def test_late_quiet_confirmation_cannot_reopen_a_finished_match(self):
        base, key = _utc(), "m_gap002"
        clock = {"now": base}
        self._seed([(72, key, base - timedelta(minutes=45), "in_play")])
        rig = self._rig(clock=lambda: clock["now"])
        finish = threading.Event()

        def feed(wire):
            wire.frame({"data": _doc(key, fetched_at=base)})
            if finish.wait(5):
                wire.frame({"data": _doc(key, status="finished", live=False, home=2, minute=90,
                                          fetched_at=base + timedelta(seconds=120))})
                wire.hold(seconds=5)

        def slow_confirmation(_):
            finish.set()
            deadline = time.monotonic() + 3
            while not self._state(rig, key).get("live_finalized") and time.monotonic() < deadline:
                time.sleep(0.01)
            return _doc(key, home=9, minute=46, fetched_at=None)

        try:
            rig.srv.add(key, feed)
            rig.srv.rest[key] = slow_confirmation
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("last_fresh_at")))
            clock["now"] += timedelta(seconds=120)
            rig.ing.step()
            state = self._state(rig, key)
            self.assertTrue(finish.is_set())
            self.assertTrue(state["live_finalized"])
            self.assertEqual((state["home_score"], state["status"]), (2, "finished"))
        finally:
            finish.set()
            rig.adapter.close()

    def test_stream_notice_during_poll_batch_skips_the_next_idle(self):
        rig = self._rig(clock=_utc)
        try:
            with patch.object(rig.ing, "_service_streams", return_value=True):
                self.assertTrue(rig.ing._poll_input())
            with patch.object(rig.ing, "_service_streams", return_value=False):
                self.assertTrue(rig.ing.idle(0.01))
                self.assertFalse(rig.ing.idle(0.01))
        finally:
            rig.adapter.close()

    def test_once_reads_the_match_before_exiting(self):
        import psycopg
        from vega.live import ingestor as ing_mod
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore

        base, key = _utc(), "m_one001"
        self._seed([(72, key, base - timedelta(minutes=20), "in_play")])
        server, store = FakePitchApi(), MemoryStore()
        self.addCleanup(server.close)
        client = _client(server)
        self.addCleanup(client.close)
        server.rest[key] = lambda _: _doc(key, home=1, fetched_at=base)
        server.add(key, lambda wire: wire.hold(seconds=1))
        env = {"V2_LIVE_PROVIDER": "pitchapi", "V2_LIVE_STREAM": "auto", "V2_DATABASE_URL": STREAM_DSN,
               "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t"}
        with patch.dict(ing_mod.ADAPTERS, {"pitchapi": lambda **kw: PitchApiLiveAdapter(client=client, **kw)}):
            result = ing_mod.main(["--once"], env=env, store_factory=lambda _: store,
                                  connect_fn=lambda _: psycopg.connect(STREAM_DSN, autocommit=True))
        self.assertEqual(result, 0)
        self.assertEqual((server.count(stream=True), server.count(stream=False)), (0, 1))
        self.assertEqual(store.get_state(key)["home_score"], 1)

    def test_commit_timestamp_excludes_publication(self):
        base, key = _utc(), "m_tim001"
        self._seed([(72, key, base - timedelta(minutes=10), "in_play")])
        rig = self._rig(clock=lambda: base, stream_mode="off")
        started = []
        publish = rig.pub.publish

        def slow_publish(match, messages):
            started.append(datetime.now(timezone.utc))
            time.sleep(0.25)
            publish(match, messages)

        try:
            rig.pub.publish = slow_publish
            rig.srv.rest[key] = lambda _: _doc(key, home=1, events=[_goal(15)], fetched_at=base)
            rig.ing.step()
            line = next(line for line in rig.logs if "outcome=applied" in line)
            stamp = re.search(r"committed_at=(\S+)", line).group(1)
            self.assertLessEqual(datetime.fromisoformat(stamp.replace("Z", "+00:00")), started[0])
        finally:
            rig.adapter.close()

    def test_http_401_without_a_recognized_envelope_ends_collection(self):
        from vega.live.pitchapi_adapter import AuthFailedError

        base, key = _utc(), "m_den401"
        for retired, body in ((False, None), (True, {"error": {"code": "UNKNOWN_AUTH_RESPONSE"}})):
            with self.subTest(retired=retired):
                self._seed([(72, key, base - timedelta(minutes=10), "in_play")])
                rig = self._rig(clock=lambda: base)
                entered, release = threading.Event(), threading.Event()

                def deny(handler, match):
                    entered.set()
                    release.wait(3)
                    if body is None:
                        handler.send_response(401)
                        handler.send_header("Content-Length", "0")
                        handler.end_headers()
                    else:
                        rig.srv._json(handler, 401, body)

                rig.srv._stream = deny
                try:
                    rig.ing.step()
                    self.assertTrue(entered.wait(2))
                    if retired:
                        rig.adapter._end_stream(key, "not_eligible", base, retry=False)
                    release.set()
                    with self.assertRaises(AuthFailedError):
                        self._pump(rig, lambda: rig.adapter.auth_failed, timeout=1)
                    self.assertTrue(rig.adapter.auth_failed)
                    self.assertEqual(rig.srv.count(stream=False), 0)
                finally:
                    release.set()
                    rig.adapter.close()

    def test_PL42_unauthorized_stream_open_exits_like_rest(self):
        import psycopg
        from vega.live import ingestor as ing_mod
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import INGESTOR, MemoryStore

        kickoff = _utc() - timedelta(minutes=20)
        self._seed([(10, "m_auth01", kickoff, "in_play")])
        srv = FakePitchApi()
        self.addCleanup(srv.close)
        srv.default_script = lambda mid: ("refuse", 401, "UNAUTHORIZED", {})
        client = _client(srv)
        store, out = MemoryStore(), io.StringIO()
        with contextlib.redirect_stdout(out), patch.dict(ing_mod.ADAPTERS, {"pitchapi": lambda **kw: PitchApiLiveAdapter(client=client, **kw)}):
            rc = ing_mod.main(
                ["--until-idle"],
                env={"V2_LIVE_PROVIDER": "pitchapi", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": "postgresql://local",
                     "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t"},
                store_factory=lambda names: store,
                connect_fn=lambda url: psycopg.connect(STREAM_DSN, autocommit=True),
                publisher_factory=TimedPublisher,
                schedule_guard_factory=lambda name: None,
            )
        self.assertEqual(rc, 3)
        self.assertIn("outcome=auth_failed", out.getvalue())
        self.assertEqual(store.get_state(INGESTOR)["lease_until"], 0)
        self.assertEqual(srv.count(stream=True), 1)

    # --- Track D (PL-37..PL-51): P1-1..P1-8, P2-1..P2-7 & 5 Latency/Resilience Upgrades -------------------------------

    def test_PL37_P1_1_queued_rest_dispatch_never_rewinds_states_cache_or_drops_sse_goal(self):
        import boto3
        from botocore.stub import Stubber
        from vega.live.store import DynamoStore

        base, key = _utc(), "m_rew001"
        clock = {"now": base}
        self._seed([(101, key, base - timedelta(minutes=20), "in_play")])
        rig = self._rig(clock=lambda: clock["now"])
        push_rev3 = threading.Event()
        push_goal = threading.Event()

        def feed(wire):
            wire.frame({"data": _doc(key, home=0, minute=20, fetched_at=base)})
            if push_rev3.wait(4):
                wire.frame({"data": _doc(key, home=0, minute=21, fetched_at=base + timedelta(seconds=3))})
            if push_goal.wait(4):
                wire.frame({"data": _doc(key, home=1, minute=22, events=[_goal(22)], fetched_at=base + timedelta(seconds=6))})
                wire.hold(seconds=5)

        rig.srv.add(key, feed)
        try:
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("revision") == 1))
            stale_queued_state = dict(rig.ing._states_cache[key])
            # SSE commits rev=2 (newer fetched_at=T+3s) while a Wave-2 REST dispatch holds stale_queued_state (rev=1).
            clock["now"] = base + timedelta(seconds=3)
            push_rev3.set()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("revision") == 2))
            self.assertEqual(rig.ing._states_cache[key]["revision"], 2)
            # Wave-2 REST calls _mark_dispatched with the stale state snapshot from pending queue.
            clock["now"] = base + timedelta(seconds=4)
            self.assertTrue(rig.ing._mark_dispatched(stale_queued_state, clock["now"]))
            self.assertEqual(rig.ing._states_cache[key]["revision"], 2, "P1-1: _mark_dispatched must never rewind _states_cache")
            # Stale _persist_watermarks attempt with older last_fetched_at must never rewind durable last_fetched_at.
            rig.ing._persist_watermarks(dict(stale_queued_state), {"last_fetched_at": _iso(base)}, clock["now"])
            self.assertEqual(self._state(rig, key)["last_fetched_at"], _iso(base + timedelta(seconds=3)))
            # Next SSE live goal 1-0 MUST commit cleanly at rev=3 (zero MatchFenceError drop!).
            clock["now"] = base + timedelta(seconds=6)
            push_goal.set()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("home_score") == 1))
            self.assertEqual(self._state(rig, key)["revision"], 3)
            self.assertFalse(any("match_fence_deferred" in l for l in rig.logs), rig.logs)
            # DynamoStore.touch_watermarks enforces CAS equality on prev_revision & prev_last_fetched_at (immune to .ffffffZ vs Z).
            ddb = boto3.client("dynamodb", region_name="us-east-2", aws_access_key_id="x", aws_secret_access_key="y")
            ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=ddb)
            prev_lf = _iso(base - timedelta(seconds=5))
            with Stubber(ddb) as stub:
                stub.add_response("transact_write_items", {}, {
                    "TransactItems": [
                        {
                            "ConditionCheck": {
                                "TableName": "s",
                                "Key": {"match": {"S": "lease#ingestor"}},
                                "ConditionExpression": "lease_owner = :o AND lease_until >= :n",
                                "ExpressionAttributeValues": {":o": {"S": "o1"}, ":n": {"N": str(int(base.timestamp()))}},
                            }
                        },
                        {
                            "Update": {
                                "TableName": "s",
                                "Key": {"match": {"S": key}},
                                "UpdateExpression": "SET #w0 = :w0",
                                "ConditionExpression": "attribute_exists(#m) AND (attribute_not_exists(lease_owner) OR lease_owner = :o) AND revision = :prev_rev AND #plf = :plf",
                                "ExpressionAttributeNames": {"#m": "match", "#w0": "last_fetched_at", "#plf": "last_fetched_at"},
                                "ExpressionAttributeValues": {":w0": {"S": _iso(base)}, ":o": {"S": "o1"}, ":prev_rev": {"N": "2"}, ":plf": {"S": prev_lf}},
                            }
                        },
                    ]
                })
                self.assertTrue(
                    ds.touch_watermarks(
                        key,
                        {"last_fetched_at": _iso(base)},
                        owner="o1",
                        now=base.timestamp(),
                        prev_last_fetched_at=prev_lf,
                        prev_revision=2,
                    )
                )
        finally:
            push_rev3.set()
            push_goal.set()
            rig.adapter.close()

    def test_PL38_P1_2_staged_write_generation_sync_preserves_stream_and_next_goal(self):
        base, key = _utc(), "m_stg100"
        clock = {"now": base}
        self._seed([(102, key, base - timedelta(minutes=25), "in_play")])
        rig = self._rig(clock=lambda: clock["now"])
        push_goal = threading.Event()
        # 100 events trigger multi-chunk staged write (generation bumps G -> G+1).
        bulk_events = [
            {"type": "yellow_card", "minute": (i % 45) + 1, "team_id": "t_strh01", "player": {"name": f"Player {i}"}}
            for i in range(100)
        ]

        def feed(wire):
            wire.frame({"data": _doc(key, home=0, minute=45, events=bulk_events, fetched_at=base)})
            if push_goal.wait(4):
                wire.frame({"data": _doc(key, home=1, minute=47, events=[*bulk_events, _goal(47)], fetched_at=base + timedelta(seconds=2))})
                wire.hold(seconds=5)

        rig.srv.add(key, feed)
        try:
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("revision") == 1))
            slot = rig.adapter._streams.get(key)
            self.assertIsNotNone(slot)
            st1 = self._state(rig, key)
            self.assertEqual(slot.generation, st1["generation"], "P1-2: slot.generation must sync after staged write")
            clock["now"] = base + timedelta(seconds=2)
            push_goal.set()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("home_score") == 1))
            self.assertIn(key, rig.adapter._streams, "P1-2: healthy stream must stay open after staged write")
            self.assertFalse(any("reason=not_applicable" in l for l in rig.logs), rig.logs)
            # Dropped frame must NOT increment slot.applied or delay REST by 10 s in _after_stream().
            drop_key = "m_drp001"
            rig.adapter._match_last_poll.pop(drop_key, None)
            from vega.live.model import Fixture
            from vega.live.stream import StreamSlot
            dslot = StreamSlot(999, drop_key, drop_key, Fixture(drop_key, base, "H", "A"), clock["now"], generation=1)
            dslot.state = "open"
            dslot.opened_at = clock["now"]
            dslot.opened_mono = time.monotonic()
            rig.adapter._streams[drop_key] = dslot
            rig.adapter._mailbox.frame(dslot, {"data": _doc(drop_key, fetched_at=clock["now"])}, clock["now"], time.monotonic())
            rig.adapter.service_streams(clock["now"], on_snapshot=lambda *_: "drop")
            self.assertEqual(dslot.applied, 0, "P1-2: dropped frame must not increment slot.applied")
            self.assertNotIn(drop_key, rig.adapter._match_last_poll, "P1-2: dropped frame must not set _match_last_poll")
        finally:
            push_goal.set()
            rig.adapter.close()

    def test_PL39_P1_3_mailbox_watchdog_arbitration_never_discards_queued_goal_or_opened(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter, STREAM_FIRST_FRAME_SECONDS, STREAM_OPEN_SECONDS
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamSlot

        base = _utc()
        clock = {"now": base}
        logs = []
        adapter = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: clock["now"], log=logs.append)
        try:
            # 1. no_first_frame race: while Match A's callback runs, Match B's first goal arrives in mailbox.
            slot_a = StreamSlot(1, "m_aaa001", "m_aaa001", Fixture("m_aaa001", base, "H", "A"), base, generation=1)
            slot_b = StreamSlot(2, "m_bbb001", "m_bbb001", Fixture("m_bbb001", base, "H", "A"), base, generation=1)
            for s in (slot_a, slot_b):
                s.state = "open"
                s.opened_at = base
                s.opened_mono = time.monotonic() - (STREAM_FIRST_FRAME_SECONDS + 1.0)
                adapter._streams[s.key] = s
            adapter._mailbox.frame(slot_a, {"data": _doc("m_aaa001", fetched_at=base)}, base, time.monotonic())
            seen_b = []

            def on_snap(match, key, snap, err, meta):
                if key == "m_aaa001":
                    adapter._mailbox.frame(
                        slot_b,
                        {"data": _doc("m_bbb001", home=1, minute=11, events=[_goal(11)], fetched_at=base)},
                        base,
                        time.monotonic(),
                    )
                elif key == "m_bbb001" and snap is not None:
                    seen_b.append(snap.home_score)
                return True

            adapter.service_streams(base, on_snapshot=on_snap)
            self.assertIn("m_bbb001", adapter._streams, "P1-3: queued first frame must prevent no_first_frame close")
            self.assertNotIn("m_bbb001", adapter._stream_ban_until, "P1-3: must not impose 10m ban")
            adapter.service_streams(base, on_snapshot=on_snap)
            self.assertEqual(seen_b, [1], "P1-3: queued goal for Match B must be delivered")

            # 2. open_timeout race: while batch runs, Match C's `opened` control notice arrives in mailbox.
            slot_c = StreamSlot(3, "m_ccc001", "m_ccc001", Fixture("m_ccc001", base, "H", "A"), base, generation=1)
            slot_c.dispatched_mono = time.monotonic() - (STREAM_OPEN_SECONDS + 1.0)
            adapter._streams["m_ccc001"] = slot_c
            adapter._mailbox.frame(slot_a, {"data": _doc("m_aaa001", minute=12, fetched_at=base + timedelta(seconds=1))}, base, time.monotonic())

            def on_snap_c(match, key, snap, err, meta):
                if key == "m_aaa001":
                    adapter._mailbox.control(slot_c, "opened", quota=None)
                return True

            adapter.service_streams(base, on_snapshot=on_snap_c)
            self.assertIn("m_ccc001", adapter._streams, "P1-3: queued opened notice must prevent open_timeout")
            adapter.service_streams(base, on_snapshot=lambda *_: True)
            self.assertEqual(slot_c.state, "open")
        finally:
            adapter.close()

    def test_PL40_P1_4_stale_and_duplicate_sse_frames_do_not_suppress_quiet_rest_confirm(self):
        base, key = _utc(), "m_stl004"
        clock = {"now": base}
        self._seed([(104, key, base - timedelta(minutes=30), "in_play")])
        rig = self._rig(clock=lambda: clock["now"])
        send_stale = threading.Event()
        send_dup = threading.Event()

        def feed(wire):
            wire.frame({"data": _doc(key, home=0, minute=30, stale=False, fetched_at=base)})
            if send_stale.wait(4):
                wire.frame({"data": _doc(key, home=0, minute=31, stale=True, fetched_at=base + timedelta(seconds=60))})
            if send_dup.wait(4):
                wire.frame({"data": _doc(key, home=0, minute=30, stale=False, fetched_at=base)})
                wire.hold(seconds=6, keepalive_every=0.1)

        rig.srv.add(key, feed)
        rig.srv.rest[key] = lambda _: _doc(key, home=1, minute=32, events=[_goal(32)], stale=False, fetched_at=clock["now"])
        try:
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("last_fresh_at")))
            slot = rig.adapter._streams[key]
            initial_snap_at = slot.last_snapshot_at
            self.assertEqual(initial_snap_at, base)
            self.assertFalse(slot.last_document.is_stale)

            # T+60s: stale frame arrives -> must NOT advance last_snapshot_at or overwrite last_document.
            clock["now"] = base + timedelta(seconds=60)
            c0 = rig.calls.get(key, 0)
            send_stale.set()
            self.assertTrue(self._pump(rig, lambda: rig.calls.get(key, 0) > c0))
            self.assertEqual(slot.last_snapshot_at, initial_snap_at, "P1-4: stale frame must not advance last_snapshot_at")
            self.assertFalse(slot.last_document.is_stale, "P1-4: stale frame must not overwrite last_document")

            # T+100s: duplicate frame (fetched_at == base) arrives -> must NOT advance last_snapshot_at.
            clock["now"] = base + timedelta(seconds=100)
            c1 = rig.calls.get(key, 0)
            send_dup.set()
            self.assertTrue(self._pump(rig, lambda: rig.calls.get(key, 0) > c1))
            self.assertEqual(slot.last_snapshot_at, initial_snap_at, "P1-4: duplicate frame must not advance last_snapshot_at")

            # T+120s: quiet REST confirmation MUST trigger on time and commit fresh 1-0!
            clock["now"] = base + timedelta(seconds=120)
            due = rig.adapter.next_poll_at(self._state(rig, key), clock["now"])
            self.assertIsNotNone(due)
            self.assertLessEqual(due, clock["now"])
            rig.ing.step()
            self.assertEqual(rig.srv.count(stream=False, mid=key), 1)
            self.assertEqual(self._state(rig, key)["home_score"], 1)
        finally:
            send_stale.set()
            send_dup.set()
            rig.adapter.close()

    def test_PL41_P1_5_query_canceled_frame1_keeps_lease_renewed_and_quiet_confirm_anchored(self):
        import psycopg

        base, key = _utc(), "m_qcn005"
        clock = {"now": base}
        self._seed([(105, key, base - timedelta(minutes=20), "in_play")])
        rig = self._rig(clock=lambda: clock["now"])
        rig.srv.add(key, lambda wire: (
            wire.frame({"data": _doc(key, home=0, minute=20, fetched_at=base)}),
            wire.hold(seconds=10, keepalive_every=0.1),
        ))
        rig.srv.rest[key] = lambda _: _doc(key, home=1, minute=22, events=[_goal(22)], fetched_at=clock["now"])
        # Force QueryCanceled on Frame #1 during team resolution.
        orig_resolve = rig.adapter._resolve_team
        fail_once = [True]

        def flaky_resolve(team_key):
            if fail_once[0]:
                fail_once[0] = False
                raise psycopg.errors.QueryCanceled("statement timeout")
            return orig_resolve(team_key)

        rig.adapter._team_cache.clear()
        rig.adapter._resolve_team = flaky_resolve
        try:
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: key in rig.adapter._streams and rig.adapter._streams[key].frames == 1))
            slot = rig.adapter._streams[key]
            self.assertEqual(slot.applied, 0)
            self.assertEqual(slot.last_lease_check_at, slot.opened_at, "P1-5: last_lease_check_at must initialize at opened_at")
            # At T+35s (and T+70s): on_lease_check MUST renew the per-match lease so it NEVER expires at 60s!
            lease_before = rig.store.get_state(key)["lease_until"]
            clock["now"] = base + timedelta(seconds=35)
            rig.ing._service_streams(clock["now"])
            lease_after = rig.store.get_state(key)["lease_until"]
            self.assertGreater(lease_after, lease_before, "P1-5: lease must renew even when Frame #1 hit QueryCanceled")
            # Quiet REST confirmation MUST be anchored to opened_at (not None!) and fire at T+120s.
            due = rig.adapter.next_poll_at(self._state(rig, key), clock["now"])
            self.assertIsNotNone(due, "P1-5: quiet confirmation must be anchored to opened_at")
            self.assertEqual(due, base + timedelta(seconds=120))
            clock["now"] = base + timedelta(seconds=120)
            rig.ing.step()
            self.assertEqual(rig.srv.count(stream=False, mid=key), 1)
            self.assertEqual(self._state(rig, key)["home_score"], 1)
        finally:
            rig.adapter.close()

    def test_PL42_P1_6_workload_profile_reserves_sse_headroom_under_tier2_burst(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamSlot

        base = _utc()
        clock = {"now": base}
        store = MemoryStore()
        adapter = PitchApiLiveAdapter(client=object(), store=store, clock=lambda: clock["now"], max_rpm=50, daily_budget=0, log=lambda _: None)
        try:
            states = []
            # 8 active SSE streams (all in_play, fresh at base so quiet confirm > 60s away).
            for i in range(8):
                k = f"m_str{i:03d}"
                st = {
                    "match": k, "provider_match": k, "status": "in_play",
                    "kickoff_at": _iso(base - timedelta(minutes=20)),
                    "expires_at": int((base + timedelta(hours=72)).timestamp()),
                }
                states.append(st)
                slot = StreamSlot(i + 1, k, k, Fixture(k, base - timedelta(minutes=20), "H", "A"), base, generation=1)
                slot.state = "open"
                slot.opened_at = base
                slot.last_snapshot_at = base
                adapter._streams[k] = slot
            # 55 Tier-2 T-4m scheduled fixtures bursting at once.
            sched_items = []
            for j in range(55):
                k = f"m_sch{j:03d}"
                ko = base + timedelta(minutes=4)
                st = {
                    "match": k, "provider_match": k, "status": "scheduled",
                    "kickoff_at": _iso(ko),
                    "expires_at": int((ko + timedelta(hours=72)).timestamp()),
                }
                states.append(st)
                sched_items.append((st, Fixture(k, ko, "H", "A")))
            prof = adapter.workload_profile(states, base)
            self.assertGreaterEqual(prof["reserved_rpm"], 8, f"P1-6: SSE headroom must be reserved: {prof}")
            # Run a Tier-2 burst through poll_batch with a fast stub client.
            class OkClient:
                def fetch(self, endpoint, timeout=8):
                    from vega.pitchapi import PitchResult
                    mid = endpoint.split("/")[2]
                    return PitchResult(data=_doc(mid, status="not_started", live=False, fetched_at=base))
            adapter._client = OkClient()
            adapter.poll_batch(sched_items, base, reserved_rpm=prof["reserved_rpm"])
            self.assertLessEqual(len(adapter._dispatch_times), 50 - prof["reserved_rpm"], "Tier-2 burst must not exhaust max_rpm")
            self.assertTrue(adapter._can_admit_call(base, check_durable=False), "P1-6: dropped SSE stream must still be able to reopen immediately")
        finally:
            adapter.close()

    def test_PL43_P1_7_bounded_open_handshake_timeout_slowloris_error_and_clean_stop_no_embargo(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchClient, PitchError, open_http_stream
        import urllib3

        # 7A & 7B: Real TCP socket server (header stall + slow-loris 500 error body + healthy SSE read timeout raise).
        mode = {"kind": "stall_headers"}
        accepted = []

        def raw_server(sock):
            sock.settimeout(5.0)
            while True:
                try:
                    conn, _ = sock.accept()
                except OSError:
                    break
                accepted.append(conn)
                def _serve(c, m=mode["kind"]):
                    try:
                        c.settimeout(2.0)
                        c.recv(4096)
                        if m == "stall_headers":
                            time.sleep(2.5)
                        elif m == "slow_error":
                            c.sendall(b"HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n")
                            for _ in range(20):
                                time.sleep(0.15)
                                c.sendall(b"1\r\nx\r\n")
                        elif m == "sse_idle":
                            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")
                            time.sleep(0.45)
                            c.sendall(b"C\r\n: keepalive\n\r\n")
                            time.sleep(0.1)
                            c.sendall(b"0\r\n\r\n")
                    except OSError:
                        pass
                    finally:
                        with contextlib.suppress(OSError):
                            c.close()
                threading.Thread(target=_serve, args=(conn, mode["kind"]), daemon=True).start()

        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(8)
        port = srv_sock.getsockname()[1]
        threading.Thread(target=raw_server, args=(srv_sock,), daemon=True).start()
        pool = urllib3.PoolManager(num_pools=2, maxsize=8, retries=False)
        try:
            def local_stream(url, headers, connect_timeout, read_timeout):
                target = url.replace("https://api.pitchapi.dev", f"http://127.0.0.1:{port}", 1)
                return open_http_stream(pool, target, headers, connect_timeout=connect_timeout, read_timeout=read_timeout)

            client = PitchClient(
                KEY, interval=0, retries=0, stream_transport=local_stream,
                stream_connect_timeout=1.0, stream_handshake_timeout=0.3, stream_read_timeout=1.0,
            )
            # 7A: Header stall fails at ~0.3s (handshake timeout), NOT 1.0s (stream read timeout)!
            t0 = time.monotonic()
            with self.assertRaises(PitchError) as ctx:
                client.open_stream("/matches/m_hs0001/live/stream")
            dt_hs = time.monotonic() - t0
            self.assertEqual(ctx.exception.code, "TRANSPORT_ERROR")
            self.assertLess(dt_hs, 0.75, f"P1-7: handshake stalled for {dt_hs:.2f}s (should abort at ~0.3s)")

            # 7B: Slow-loris 500 error body bounded by handshake deadline (NOT 3s)!
            mode["kind"] = "slow_error"
            t1 = time.monotonic()
            with self.assertRaises(PitchError) as ctx2:
                client.open_stream("/matches/m_hs0002/live/stream")
            dt_err = time.monotonic() - t1
            self.assertEqual(ctx2.exception.code, "HTTP_SERVER_ERROR")
            self.assertLess(dt_err, 1.0, f"P1-7: slow-loris error body stalled for {dt_err:.2f}s")

            # 7A-verify: After 200 text/event-stream headers arrive, read timeout raises to stream_read_timeout (1.0s > 0.45s gap)!
            mode["kind"] = "sse_idle"
            st_stream = client.open_stream("/matches/m_hs0003/live/stream")
            try:
                data = st_stream.read(1024)
                self.assertIn(b": keepalive", data, "P1-7: post-handshake read timeout must be raised to stream_read_timeout")
            finally:
                st_stream.close()
            client.close()

            # 7C: Clean _stop_streams() during a fast connecting open joins cleanly -> ZERO spurious quota#account embargo!
            base = _utc()
            store = MemoryStore()
            started_evt = threading.Event()
            class FastRefuseClient:
                supports_streams = True
                def open_stream(self, ep):
                    started_evt.set()
                    time.sleep(0.05)
                    raise PitchError("RESOURCE_NOT_FOUND", 404)
            ad = PitchApiLiveAdapter(client=FastRefuseClient(), store=store, clock=lambda: base, daily_budget=100, log=lambda _: None)
            st_item = {"match": "m_cln001", "provider_match": "m_cln001", "status": "in_play", "kickoff_at": _iso(base - timedelta(minutes=5))}
            self.assertEqual(ad.sync_streams([(st_item, Fixture("m_cln001", base - timedelta(minutes=5), "H", "A"))], base), 1)
            self.assertTrue(started_evt.wait(2))
            ad.close()
            self.assertIsNone(store.get_quota_account(), "P1-7: clean stop with 0 alive threads must NOT write spurious 10s embargo")
        finally:
            pool.clear()
            srv_sock.close()
            for c in accepted:
                with contextlib.suppress(OSError):
                    c.close()

    def test_PL44_P1_8_fresh_clock_in_sync_streams_enforces_rpm_and_utc_midnight_day(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore

        t_before_midnight = datetime(2026, 12, 2, 23, 59, 55, tzinfo=timezone.utc)
        t_after_midnight = datetime(2026, 12, 3, 0, 1, 5, tzinfo=timezone.utc)  # +70s, next UTC day!
        clock = {"now": t_after_midnight}
        store = MemoryStore()

        class DummyClient:
            supports_streams = True
            def open_stream(self, ep):
                time.sleep(0.2)
                from vega.pitchapi import PitchError
                raise PitchError("STOPPED")

        adapter = PitchApiLiveAdapter(
            client=DummyClient(), store=store, clock=lambda: clock["now"],
            max_rpm=1, daily_budget=100, log=lambda _: None,
        )
        try:
            ko = t_before_midnight - timedelta(minutes=10)
            st1 = {"match": "m_mid001", "provider_match": "m_mid001", "status": "in_play", "kickoff_at": _iso(ko)}
            # Caller passes STALE t_before_midnight while adapter.clock() is already t_after_midnight!
            opened = adapter.sync_streams([(st1, Fixture("m_mid001", ko, "H", "A"))], t_before_midnight)
            self.assertEqual(opened, 1)
            self.assertIsNone(store.get_daily_quota("2026-12-02"), "P1-8: must NOT debit yesterday's UTC day")
            self.assertEqual(store.get_daily_quota("2026-12-03")["live_calls"], 1, "P1-8: must debit current UTC day")
            # RPM=1 must immediately block a second call at t_after_midnight!
            self.assertFalse(adapter._can_admit_call(t_after_midnight, check_durable=False), "P1-8: rolling max_rpm=1 must not be bypassed")
        finally:
            adapter.close()

    def test_PL45_P2_1_capacity_refusal_retired_inband_and_broader_regex(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import _error_of
        from vega.pitchapi import PitchError, _stream_refusal

        # 1. Broader 9th-stream regex classifies varied PitchAPI wordings cleanly without misclassifying generic 429.
        for msg in (
            "Maximum of 8 active streams per account",
            "Too many live streams open",
            "Stream limit of 8 reached",
            "eight streams",
        ):
            err = _stream_refusal(429, {"Retry-After": "90"}, json.dumps({"error": {"code": "RATE_LIMIT_EXCEEDED", "message": msg}}).encode())
            self.assertEqual(err.code, "STREAM_CAPACITY_EXCEEDED", f"missed capacity wording: {msg!r}")
        generic = _stream_refusal(429, {"Retry-After": "15"}, json.dumps({"error": {"code": "RATE_LIMIT_EXCEEDED", "message": "60 requests per minute exceeded"}}).encode())
        self.assertEqual(generic.code, "RATE_LIMIT_EXCEEDED")

        # 2. In-band event: error STREAM_LIMIT_EXCEEDED normalizes to STREAM_CAPACITY_EXCEEDED and triggers global embargo.
        self.assertEqual(_error_of({"error": {"code": "STREAM_LIMIT_EXCEEDED"}}).code, "STREAM_CAPACITY_EXCEEDED")

        # 3. Retired handshake returning STREAM_CAPACITY_EXCEEDED MUST still set global _stream_embargo_until!
        base = _utc()
        clock = {"now": base}
        entered, release = threading.Event(), threading.Event()

        class CapClient:
            supports_streams = True
            def open_stream(self, ep):
                entered.set()
                release.wait(3)
                raise PitchError("STREAM_CAPACITY_EXCEEDED", 429, retry_after=90)

        adapter = PitchApiLiveAdapter(client=CapClient(), store=MemoryStore(), clock=lambda: clock["now"], daily_budget=100, log=lambda _: None)
        try:
            ko = base - timedelta(minutes=10)
            st = {"match": "m_cap001", "provider_match": "m_cap001", "status": "in_play", "kickoff_at": _iso(ko)}
            self.assertEqual(adapter.sync_streams([(st, Fixture("m_cap001", ko, "H", "A"))], base), 1)
            self.assertTrue(entered.wait(2))
            adapter._end_stream("m_cap001", "open_timeout", base, retry=True)
            release.set()
            deadline = time.monotonic() + 3
            while adapter._stream_embargo_until is None and time.monotonic() < deadline:
                adapter.wait_for_input(0.05)
                adapter.service_streams(base, on_snapshot=lambda *_: True)
            self.assertEqual(adapter._stream_embargo_until, base + timedelta(seconds=90), "P2-1: retired capacity refusal must set global embargo")
        finally:
            release.set()
            adapter.close()

    def test_PL46_P2_2_parallel_opens_never_burst_past_quota_reserve(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore

        base = _utc()
        store = MemoryStore()
        utc_day = base.strftime("%Y-%m-%d")
        store.record_provider_quota(utc_day, remaining=3001, reset_at=(base + timedelta(hours=4)).timestamp(), limit=7500, now=base.timestamp())
        opened_paths = []
        hold = threading.Event()

        class SlowOpenClient:
            supports_streams = True
            def open_stream(self, ep):
                opened_paths.append(ep)
                hold.wait(3)
                from vega.pitchapi import PitchError
                raise PitchError("STOPPED")

        adapter = PitchApiLiveAdapter(
            client=SlowOpenClient(), store=store, clock=lambda: base,
            max_streams=8, daily_budget=0, quota_reserve=3000, log=lambda _: None,
        )
        adapter._stream_supported = True
        try:
            ko = base - timedelta(minutes=10)
            pairs = [
                ({"match": f"m_qrs{i:03d}", "provider_match": f"m_qrs{i:03d}", "status": "in_play", "kickoff_at": _iso(ko)},
                 Fixture(f"m_qrs{i:03d}", ko, "H", "A"))
                for i in range(8)
            ]
            n = adapter.sync_streams(pairs, base)
            self.assertEqual(n, 1, f"P2-2: remaining=3001 with reserve=3000 must allow at most 1 parallel open, got {n}")
            self.assertIsNone(adapter._daily_paused_until, "P2-2: inflight reservation must not falsely pause until midnight while remaining > reserve")
        finally:
            hold.set()
            adapter.close()

    def test_PL47_P2_3_upgrade2_prewarm_fast_kickoff_instant_promotion_and_retiring_handoff(self):
        base = _utc()
        clock = {"now": base}
        # 1. Pre-warm at T-45s (False at T-60s), 1 probe only if pre-kickoff 503 LIVE_UNAVAILABLE -> retries at kickoff!
        ko_pre = base + timedelta(seconds=30)
        ko_far = base + timedelta(seconds=120)
        self._seed([(107, "m_prw001", ko_pre, "not_started"), (108, "m_prw002", ko_far, "not_started")])
        rig = self._rig(clock=lambda: clock["now"])
        rig.adapter._stream_supported = True
        rig.srv.add("m_prw001", ("refuse", 503, "LIVE_UNAVAILABLE", {}), lambda w: (
            w.frame({"data": _doc("m_prw001", status="started", minute=1, fetched_at=ko_pre)}),
            w.hold(seconds=5),
        ))
        rig.srv.rest["m_prw002"] = lambda _: _doc("m_prw002", status="not_started", live=False, minute=None, fetched_at=clock["now"])
        try:
            st_pre = {"match": "m_prw001", "provider_match": "m_prw001", "status": "scheduled", "kickoff_at": _iso(ko_pre)}
            st_far60 = {"match": "m_prw002", "provider_match": "m_prw002", "status": "scheduled", "kickoff_at": _iso(base + timedelta(seconds=60))}
            self.assertTrue(rig.adapter.stream_eligible(st_pre, base), "Upgrade #2: T-30s (within T-45s) must be pre-warm eligible")
            self.assertFalse(rig.adapter.stream_eligible(st_far60, base), "T-60s must stay non-eligible")
            # Overflow scheduled match in [kickoff, kickoff + 180s] uses fast 15s cadence for HOT / Tier-1 (PL-47 / PL-67)!
            st_late = {"match": "m_lko001", "provider_match": "m_lko001", "status": "scheduled", "kickoff_at": _iso(base - timedelta(seconds=20)), "competition_tier": 1, "competition_country": "FRA"}
            self.assertEqual(rig.adapter._cadence_seconds(st_late, base), 15.0, "Upgrade #2: fast kickoff window [0..180s] must be 15s")
            # Pre-kickoff 503 LIVE_UNAVAILABLE backs off strictly until kickoff (1 single probe, zero error breaker!).
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: rig.srv.count(stream=True, mid="m_prw001") == 1 and "m_prw001" not in rig.adapter._streams))
            self.assertEqual(rig.adapter._stream_retry_at.get("m_prw001"), ko_pre)
            self.assertEqual(rig.adapter._consecutive_global_errors, 0)
            clock["now"] = base + timedelta(seconds=15)
            rig.ing.step()
            self.assertEqual(rig.srv.count(stream=True, mid="m_prw001"), 1, "Upgrade #2: zero retry spam before kickoff")

            # 2. Instant REST -> SSE promotion sets _stream_round_requested=True so idle() returns immediately!
            clock["now"] = ko_far + timedelta(seconds=15)
            rig.srv.rest["m_prw002"] = lambda _: _doc("m_prw002", status="started", minute=1, fetched_at=clock["now"])
            rig.srv.add("m_prw002", lambda w: (w.frame({"data": _doc("m_prw002", status="started", minute=2, fetched_at=clock["now"] + timedelta(seconds=1))}), w.hold(seconds=5)))
            rig.ing._stream_round_requested = False
            st2 = self._state(rig, "m_prw002")
            rig.ing._on_rest_result(st2, rig.adapter._process_fetch_result(rig.ing._fixture_of(st2), type("R", (), {"data": _doc("m_prw002", status="started", minute=1, fetched_at=clock["now"]), "quota": None})(), clock["now"]), None, {"via": "rest", "received_at": clock["now"]})
            self.assertTrue(rig.ing._stream_round_requested, "P2-3: REST scheduled->in_play must request immediate stream round")
            self.assertTrue(rig.ing.idle(5.0), "P2-3: idle() must wake immediately without 5s sleep")
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: "m_prw002" in rig.adapter._streams and rig.adapter._streams["m_prw002"].state == "open"))
        finally:
            rig.adapter.close()

        # 3. Immediate retiring slot handoff in sync_streams() on max_streams=1!
        self._seed([(109, "m_hnd001", base - timedelta(minutes=10), "in_play"), (110, "m_hnd002", base - timedelta(minutes=10), "in_play")])
        rig2 = self._rig(clock=lambda: clock["now"], max_streams=1)
        rig2.adapter._stream_supported = True
        rig2.srv.add("m_hnd001", lambda w: (w.frame({"data": _doc("m_hnd001", fetched_at=clock["now"])}), w.hold(seconds=10)))
        rig2.srv.add("m_hnd002", lambda w: (w.frame({"data": _doc("m_hnd002", fetched_at=clock["now"])}), w.hold(seconds=10)))
        rig2.srv.rest["m_hnd002"] = lambda _: _doc("m_hnd002", fetched_at=clock["now"])
        try:
            rig2.ing.step()
            self.assertTrue(self._pump(rig2, lambda: "m_hnd001" in rig2.adapter._streams and rig2.adapter._streams["m_hnd001"].state == "open"))
            # Mark m_hnd001 finished so it becomes not_eligible; sync_streams() MUST hand slot to m_hnd002 in the SAME round!
            st1 = dict(rig2.ing._states_cache["m_hnd001"], status="finished", live_finalized=True)
            st2 = dict(rig2.ing._states_cache["m_hnd002"])
            opened = rig2.adapter.sync_streams(
                [(st1, rig2.ing._fixture_of(st1)), (st2, rig2.ing._fixture_of(st2))],
                clock["now"],
            )
            self.assertEqual(opened, 1, "P2-3: freed not_eligible slot must hand off to overflow match in the SAME round")
            self.assertIn("m_hnd002", rig2.adapter._streams)
        finally:
            rig2.adapter.close()

    def test_PL48_P2_4_reconnect_pauses_streams_evict_clears_lease_and_shutdown_401_exits_3(self):
        import psycopg
        from vega.live import ingestor as ing_mod
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore

        base, key = _utc(), "m_rec001"
        self._seed([(111, key, base - timedelta(minutes=20), "in_play")])
        # 1. _evict_match and _clear_caches clear _stream_lease_at!
        rig = self._rig(clock=lambda: base)
        try:
            rig.ing._stream_lease_at[key] = base
            rig.ing._evict_match(key)
            self.assertNotIn(key, rig.ing._stream_lease_at, "P2-4: _evict_match must clear _stream_lease_at")
            rig.ing._stream_lease_at[key] = base
            rig.ing._clear_caches()
            self.assertEqual(rig.ing._stream_lease_at, {}, "P2-4: _clear_caches must clear _stream_lease_at")
        finally:
            rig.adapter.close()

        # 2. DB reconnect loop calls adapter.pause_streams(), and shutdown 401 returns exit_code=3!
        pause_calls = []
        store = MemoryStore()

        class Shutdown401Adapter(PitchApiLiveAdapter):
            def pause_streams(self, reason="store_unavailable"):
                pause_calls.append(reason)
                return super().pause_streams(reason=reason)

            def close(self, drain_timeout=3.0):
                super().close(drain_timeout=drain_timeout)
                self.auth_failed = True

        step_count = [0]

        class FlakyConn:
            closed = False
            autocommit = True
            def execute(self, *a, **kw):
                step_count[0] += 1
                if step_count[0] == 1:
                    raise psycopg.OperationalError("connection dropped")
                return psycopg.connect(STREAM_DSN, autocommit=True).execute(*a, **kw)
            def close(self):
                self.closed = True

        real_conns = []

        def connect_fn(_url):
            if not real_conns:
                c = FlakyConn()
                real_conns.append(c)
                return c
            c = psycopg.connect(STREAM_DSN, autocommit=True)
            real_conns.append(c)
            return c

        env = {"V2_LIVE_PROVIDER": "pitchapi", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": STREAM_DSN,
               "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t"}
        srv = FakePitchApi()
        self.addCleanup(srv.close)
        client = _client(srv)
        self.addCleanup(client.close)
        srv.rest[key] = lambda _: _doc(key, status="finished", live=False, fetched_at=base)
        with patch.object(ing_mod.time, "sleep", lambda _: None), patch.dict(
            ing_mod.ADAPTERS, {"pitchapi": lambda **kw: Shutdown401Adapter(client=client, **kw)}
        ):
            rc = ing_mod.main(
                ["--once"], env=env, store_factory=lambda _: store,
                connect_fn=connect_fn, publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: None,
            )
        self.assertGreaterEqual(len(pause_calls), 1, "P2-4: DB disconnect reconnect loop must call adapter.pause_streams()")
        self.assertEqual(rc, 3, "P2-4: auth_failed discovered during adapter.close() must return exit code 3")

    def test_PL49_P2_5_P2_6_upgrade4_live_stream_knob_and_zero_blackout_rollover(self):
        import subprocess
        from vega.live import ingestor as ing_mod
        from vega.live.store import INGESTOR, MemoryStore

        repo = ROOT.parent
        deploy_yml = (repo / ".github/workflows/deploy.yml").read_text()
        deploy_sh = (repo / "infra/aws/deploy.sh").read_text()
        live_yaml = (repo / "infra/aws/live.yaml").read_text()
        sys.path.insert(0, str(repo / "infra/aws"))
        import deploy_components

        # 1. LIVE_STREAM knob wired end-to-end across deploy.yml, deploy_components.py, deploy.sh, live.yaml!
        self.assertIn("V2_LIVE_STREAM", deploy_yml)
        self.assertIn("LIVE_STREAM:", deploy_yml)
        self.assertIn("LiveStream=\"${LIVE_STREAM:-auto}\"", deploy_sh)
        self.assertIn("LiveRolloverAt:", live_yaml)
        self.assertIn("RolloverSchedule:", live_yaml)
        self.assertIn("IngestorTaskDefinition:", live_yaml)
        self.assertTrue(any(row[0] == "live_stream" for row in deploy_components.LIVE_DEFAULTS))
        # Digest changes when live_stream flips auto -> off!
        d_auto = deploy_components.live_digest(type("A", (), {"live_stream": "auto"})())
        d_off = deploy_components.live_digest(type("A", (), {"live_stream": "off"})())
        self.assertNotEqual(d_auto, d_off, "P2-6: LIVE_STREAM must affect live_digest")
        # deploy.sh rejects invalid LIVE_STREAM before any AWS call!
        bad_stream = subprocess.run(
            ["bash", "-c", 'VEGA_V2_DEPLOY_EXPORT=1 LIVE_STREAM=bogus bash infra/aws/deploy.sh'],
            cwd=repo, capture_output=True, text=True, timeout=15,
        )
        self.assertNotEqual(bad_stream.returncode, 0)
        self.assertIn("LIVE_STREAM", bad_stream.stderr)

        # deploy_live_stack() schedules one-time RolloverSchedule on template-only TaskDefinition rollover (Pass 2 fallback)!
        rollover_harness = r'''
set -euo pipefail
STACK_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {
  AWS_CODE="" AWS_ERROR="" AWS_OUT=""
  if [[ "$1 $2" == "cloudformation describe-stacks" ]]; then
    if [[ "$*" == *"ApiKeyExpires"* ]]; then AWS_OUT="9999999999"; return 0; fi
    if [[ "$*" == *"ImageTag"* ]]; then AWS_OUT="deadbeef"; return 0; fi
    if [[ "$*" == *"LiveProvider"* ]]; then AWS_OUT="pitchapi"; return 0; fi
    if [[ "$*" == *"LiveExposure"* ]]; then AWS_OUT="off"; return 0; fi
    if [[ "$*" == *"LivePollInterval"* ]]; then AWS_OUT="10"; return 0; fi
    if [[ "$*" == *"LiveMaxRpm"* ]]; then AWS_OUT="50"; return 0; fi
    if [[ "$*" == *"LiveDailyBudget"* ]]; then AWS_OUT="4000"; return 0; fi
    if [[ "$*" == *"LiveQuotaReserve"* ]]; then AWS_OUT="3000"; return 0; fi
    if [[ "$*" == *"LiveStream"* ]]; then AWS_OUT="auto"; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then
      if [ "$STACK_CALLS" -eq 0 ]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10"; else AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; fi
      return 0
    fi
    return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/abc"
    return 0
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }
IMAGE=deadbeef LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
'''
        rollover_run = subprocess.run(["bash", "-c", rollover_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertEqual(rollover_run.returncode, 0, rollover_run.stderr)
        self.assertIn("STACK_CALL_1:", rollover_run.stdout)
        self.assertIn("LiveRolloverAt=", rollover_run.stdout)
        self.assertIn("STACK_CALL_2:", rollover_run.stdout)
        self.assertRegex(rollover_run.stdout, r"STACK_CALL_2:.*LiveRolloverAt=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")

        # 2. Zero-blackout rollover: V2_LIVE_WAIT_ROLLOVER=1 retries lease#ingestor (0 RDS while waiting) and takes over <2s!
        store = MemoryStore()
        now_ts = _utc().timestamp()
        store.lease(INGESTOR, "old-task", now_ts + 60.0, now_ts)
        db_connects = []

        def release_soon():
            time.sleep(0.2)
            store.release_lease(INGESTOR, "old-task")

        threading.Thread(target=release_soon, daemon=True).start()
        env = {
            "V2_LIVE_PROVIDER": "replay", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": STREAM_DSN,
            "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t",
            "V2_LIVE_WAIT_ROLLOVER": "1", "V2_LIVE_ROLLOVER_WAIT_SECONDS": "3", "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.05",
            "VEGA_EMF_METRICS": "1",
        }
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"provider": "pitchapi", "fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            out = io.StringIO()
            t0 = time.monotonic()
            with contextlib.redirect_stdout(out):
                rc = ing_mod.main(
                    ["--replay", feed_path, "--once"], env=env, store_factory=lambda _: store,
                    connect_fn=lambda url: db_connects.append(time.monotonic()) or None,
                    publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: None,
                )
            elapsed = time.monotonic() - t0
            self.assertEqual(rc, 0, out.getvalue())
            self.assertEqual(len(db_connects), 1, "Rollover task must connect to DB only AFTER acquiring lease")
            self.assertGreaterEqual(db_connects[0] - t0, 0.15, "Must wait for old lease release BEFORE connecting to RDS")
            self.assertLess(elapsed, 2.0)
            self.assertIn("RolloverGapSeconds", out.getvalue())
        finally:
            os.unlink(feed_path)

    def test_PL50_P2_7_upgrade3_competition_tier_allocator_hysteresis_and_suspended_excluded(self):
        from vega.store import Store

        base = _utc()
        clock = {"now": base}
        x = self.db.execute
        x("TRUNCATE ops.live_discrepancies, ops.match_watch, ops.fetch_jobs RESTART IDENTITY CASCADE")
        x("TRUNCATE core.match_events, core.match_coverage, core.matches, core.provider_ids, core.players, core.teams, core.competition_seasons, core.competitions RESTART IDENTITY CASCADE")
        with self.db.transaction():
            Store(self.db).season("2026/2027")
        x("INSERT INTO core.countries(code) VALUES ('ENG'), ('POL'), ('EUR') ON CONFLICT DO NOTHING")
        x("""INSERT INTO core.competitions(id, name, country_code, kind, tier) VALUES
             (1, 'Champions League', 'EUR', 'international', 1),
             (2, 'Premier League', 'ENG', 'league', 1),
             (3, 'Second Division', 'POL', 'league', 2)""")
        x("""INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES
             (1, 1, 2026, '2026/2027', true),
             (2, 2, 2026, '2026/2027', true),
             (3, 3, 2026, '2026/2027', true)""")
        x("INSERT INTO core.teams(id, name) VALUES (1, 'Home Club'), (2, 'Away Club')")
        x("""INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
             ('competition','pitchapi','l_0bfbkO',1,true),
             ('competition','pitchapi','l_4WFCIZ',2,true),
             ('competition','pitchapi','l_pol200',3,true),
             ('team','pitchapi','t_strh01',1,true),
             ('team','pitchapi','t_stra01',2,true)""")
        ko = base - timedelta(minutes=25)
        for mid, cs_id, key, status in (
            (201, 3, "m_low001", "in_play"),
            (202, 2, "m_epl001", "in_play"),
            (203, 1, "m_ucl001", "in_play"),
            (204, 2, "m_sus001", "suspended"),
        ):
            x("""INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, match_date, kickoff_at, is_neutral)
                 VALUES (%s, %s, 2026, 'pitchapi', %s, 1, 2, %s, %s, false)""", (mid, cs_id, status, ko.date(), ko))
            x("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true)", (key, mid))
            x("INSERT INTO core.match_coverage(season_id, match_id) VALUES (2026, %s)", (mid,))

        rig = self._rig(clock=lambda: clock["now"], max_streams=1)
        rig.adapter._stream_supported = True
        rig.srv.default_script = lambda mid: (lambda w: (w.frame({"data": _doc(mid, fetched_at=clock["now"])}), w.hold(seconds=10)))
        try:
            # 1. DISCOVERY_SQL populates competition tier/kind/country/key with zero SQL migration, propagated through track() into store state!
            fxs = {f.key: f for f in rig.adapter.fixtures(base - timedelta(hours=2), base + timedelta(hours=1))}
            self.assertEqual((fxs["m_ucl001"].competition_kind, fxs["m_ucl001"].competition_key), ("international", "l_0bfbkO"))
            self.assertEqual((fxs["m_epl001"].competition_country, fxs["m_epl001"].competition_tier), ("ENG", 1))
            self.assertEqual(fxs["m_low001"].competition_tier, 2)
            rig.ing._renew_ingestor_lease(initial=True)
            rig.ing.track(base)

            # 2. Suspended match is excluded from SSE!
            st_sus = {**self._state(rig, "m_sus001"), "status": "in_play", "core_status": "suspended"}
            self.assertFalse(rig.adapter.stream_eligible(st_sus, base), "P2-7: suspended match must not squat on SSE slot")

            # 3. Hysteresis: open low-tier stream first; at T+60s (<120s), UCL MUST NOT preempt it!
            st_low = {**self._state(rig, "m_low001"), "status": "in_play", "core_status": "in_play"}
            st_ucl = {**self._state(rig, "m_ucl001"), "status": "in_play", "core_status": "in_play"}
            st_epl = {**self._state(rig, "m_epl001"), "status": "in_play", "core_status": "in_play"}
            self.assertEqual((st_ucl.get("competition_kind"), st_ucl.get("competition_key")), ("international", "l_0bfbkO"))
            self.assertEqual((st_epl.get("competition_country"), st_epl.get("competition_tier")), ("ENG", 1))
            self.assertEqual(st_low.get("competition_tier"), 2)
            self.assertEqual(rig.adapter.sync_streams([(st_low, fxs["m_low001"])], base), 1)
            self.assertTrue(self._pump(rig, lambda: "m_low001" in rig.adapter._streams and rig.adapter._streams["m_low001"].state == "open"))
            clock["now"] = base + timedelta(seconds=60)
            self.assertEqual(rig.adapter.sync_streams([(st_low, fxs["m_low001"]), (st_ucl, fxs["m_ucl001"])], clock["now"]), 0)
            self.assertIn("m_low001", rig.adapter._streams, "Upgrade #3: must not preempt before 120s hysteresis")

            # 4. At T+125s (>=120s), UCL preempts low-tier cleanly!
            clock["now"] = base + timedelta(seconds=125)
            self.assertEqual(rig.adapter.sync_streams([(st_low, fxs["m_low001"]), (st_ucl, fxs["m_ucl001"])], clock["now"]), 1)
            self.assertIn("m_ucl001", rig.adapter._streams, "Upgrade #3: UCL must preempt lower-tier after 120s")
            self.assertNotIn("m_low001", rig.adapter._streams)
            self.assertTrue(self._pump(rig, lambda: "m_ucl001" in rig.adapter._streams and rig.adapter._streams["m_ucl001"].state == "open"))

            # 5. Half-time UCL evicted after 120s in half_time by active in_play EPL (and respects max 1 swap / 60s)!
            st_ucl_ht = {**st_ucl, "status": "half_time"}
            clock["now"] = base + timedelta(seconds=150)  # only 25s since last preemption (<60s cooldown)
            rig.adapter._streams["m_ucl001"].half_time_since = base  # pretend in HT >120s
            self.assertEqual(rig.adapter.sync_streams([(st_ucl_ht, fxs["m_ucl001"]), (st_epl, fxs["m_epl001"])], clock["now"]), 0,
                             "Upgrade #3: max 1 swap per 60s cooldown must hold")
            clock["now"] = base + timedelta(seconds=260)  # >120s held & >60s cooldown
            self.assertEqual(rig.adapter.sync_streams([(st_ucl_ht, fxs["m_ucl001"]), (st_epl, fxs["m_epl001"])], clock["now"]), 1)
            self.assertIn("m_epl001", rig.adapter._streams, "P2-7: idle half_time must yield to active in_play overflow")
        finally:
            rig.adapter.close()

    def test_PL51_upgrades_1_5_pooled_async_appsync_storm_breaker_emf_and_watermark_throttle(self):
        from botocore.credentials import Credentials
        from vega.live.broadcast import AppSyncPublisher
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchError

        # 1. Upgrade #1: Persistent keep-alive AppSync HTTP pool + non-blocking per-match FIFO async worker!
        conn_ids = set()
        received = []
        rec_lock = threading.Lock()
        slow_a_started = threading.Event()
        slow_a_release = threading.Event()

        class KeepAliveHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *args): pass
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length))
                ch = body["channel"]
                revs = [json.loads(e)["revision"] for e in body["events"]]
                with rec_lock:
                    conn_ids.add(id(self.connection))
                if ch == "/live/match/m-slow01" and 1 in revs:
                    slow_a_started.set()
                    slow_a_release.wait(2.0)
                with rec_lock:
                    received.append((ch, revs, time.monotonic()))
                resp = b'{"failed":[]}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        app_srv = ThreadingHTTPServer(("127.0.0.1", 0), KeepAliveHandler)
        app_srv.daemon_threads = True
        threading.Thread(target=app_srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(lambda: (app_srv.shutdown(), app_srv.server_close()))

        class Session:
            def get_credentials(self):
                return Credentials("AKID", "SECRET", "TOKEN")

        broadcast_cb = []
        pub = AppSyncPublisher(
            f"127.0.0.1:{app_srv.server_address[1]}",
            "us-east-2",
            session=Session(),
            scheme="http",
            async_mode=True,
            max_workers=2,
            on_published=lambda m, c_at, b_at: broadcast_cb.append((m, c_at, b_at)),
        )
        try:
            # First verify sequential keep-alive reuse over persistent urllib3 PoolManager.
            for r in (1, 2, 3):
                pub.publish("m_keep01", [{"match": "m_keep01", "revision": r}])
                pub.flush(timeout=2.0)
            self.assertEqual(len(conn_ids), 1, f"Upgrade #1: expected persistent keep-alive reuse (1 TCP conn), got {len(conn_ids)}")
            # Now verify Match A slow publish does NOT block Match B, AND Match A revisions 1, 2, 3 stay strictly FIFO!
            t_start = time.monotonic()
            pub.publish("m_slow01", [{"match": "m_slow01", "revision": 1}], committed_at=_utc())
            pub.publish("m_slow01", [{"match": "m_slow01", "revision": 2}], committed_at=_utc())
            pub.publish("m_slow01", [{"match": "m_slow01", "revision": 3}], committed_at=_utc())
            self.assertTrue(slow_a_started.wait(2.0))
            t_b = time.monotonic()
            pub.publish("m_fast02", [{"match": "m_fast02", "revision": 1}], committed_at=_utc())
            deadline = time.monotonic() + 2.0
            while not any(ch == "/live/match/m-fast02" for ch, _, _ in received) and time.monotonic() < deadline:
                time.sleep(0.01)
            b_done = next(ts for ch, _, ts in received if ch == "/live/match/m-fast02")
            self.assertLess(b_done - t_b, 0.25, "Upgrade #1: Match B must NOT be HoL-blocked behind slow Match A")
            slow_a_release.set()
            pub.close(timeout=2.0)
            a_revs = [r for ch, rs, _ in received if ch == "/live/match/m-slow01" for r in rs]
            self.assertEqual(a_revs, [1, 2, 3], f"Upgrade #1: per-match FIFO ordering violated: {a_revs}")
            self.assertGreaterEqual(len(broadcast_cb), 4)
        finally:
            slow_a_release.set()
            pub.close(timeout=1.0)

        # 2. Upgrade #5a: Global SSE disconnect-storm circuit breaker (5 consecutive 5xx opens 5-minute pause).
        base = _utc()
        clock = {"now": base}
        storm_logs = []
        ad_storm = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: clock["now"], log=storm_logs.append)
        ad_storm._stream_supported = True
        try:
            from vega.live.stream import StreamSlot
            for i in range(5):
                k = f"m_stm{i:03d}"
                s = StreamSlot(i + 1, k, k, Fixture(k, base - timedelta(minutes=10), "H", "A"), clock["now"])
                ad_storm._stream_refused(s, PitchError("HTTP_SERVER_ERROR", 502), clock["now"])
            self.assertIsNotNone(ad_storm._stream_breaker_until, "Upgrade #5: 5 consecutive 5xx must open global SSE breaker")
            self.assertEqual(ad_storm._stream_breaker_until, base + timedelta(minutes=5))
            self.assertTrue(any("outcome=stream_breaker_opened" in l for l in storm_logs), storm_logs)
            # While breaker open, sync_streams opens 0 streams!
            st_try = {"match": "m_stm999", "provider_match": "m_stm999", "status": "in_play", "kickoff_at": _iso(base - timedelta(minutes=5))}
            self.assertEqual(ad_storm.sync_streams([(st_try, Fixture("m_stm999", base - timedelta(minutes=5), "H", "A"))], base + timedelta(seconds=30)), 0)
        finally:
            ad_storm.close()

        # 3. Upgrade #5b + #5c: End-to-End Latency EMF metrics + 15s contact-watermark throttling!
        key = "m_emf001"
        self._seed([(115, key, base - timedelta(minutes=20), "in_play")])
        touch_calls = []
        store = MemoryStore()
        orig_touch = store.touch_watermarks
        def counting_touch(match, fields, **kw):
            touch_calls.append((match, dict(fields)))
            return orig_touch(match, fields, **kw)
        store.touch_watermarks = counting_touch
        rig = self._rig(clock=lambda: clock["now"], store=store)
        dup1, dup2 = threading.Event(), threading.Event()

        def feed(wire):
            wire.frame({"data": _doc(key, home=1, minute=20, events=[_goal(20)], fetched_at=base - timedelta(seconds=1))})
            if dup1.wait(4):
                wire.frame({"data": _doc(key, home=1, minute=20, events=[_goal(20)], fetched_at=base - timedelta(seconds=1))})
            if dup2.wait(4):
                wire.frame({"data": _doc(key, home=1, minute=20, events=[_goal(20)], fetched_at=base - timedelta(seconds=1))})
                wire.hold(seconds=5)

        rig.srv.add(key, feed)
        try:
            with patch.dict(os.environ, {"VEGA_EMF_METRICS": "1"}):
                rig.ing.step()
                self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("revision") == 1))
                rig.ing.step()  # emits round health EMF
                emf_docs = [json.loads(l) for l in rig.logs if l.startswith("{") and "_aws" in l]
                metric_names = {m["Name"] for d in emf_docs for cw in d["_aws"]["CloudWatchMetrics"] for m in cw["Metrics"]}
                for expected_metric in ("ProviderToReceiptMs", "ReceiptToCommitMs", "CommitToBroadcastMs", "ActiveSseStreams", "SseReconnectCount"):
                    self.assertIn(expected_metric, metric_names, f"Upgrade #5: missing EMF metric {expected_metric}; got {metric_names}")

                # Contact-only duplicate SSE push at T+3s (<15s) MUST skip touch_watermarks!
                touches_before = len(touch_calls)
                clock["now"] = base + timedelta(seconds=3)
                c0 = rig.calls.get(key, 0)
                dup1.set()
                self.assertTrue(self._pump(rig, lambda: rig.calls.get(key, 0) > c0))
                self.assertEqual(len(touch_calls), touches_before, "Upgrade #5: duplicate SSE contact within 15s must skip touch_watermarks")

                # Duplicate SSE push at T+20s (>=15s) MUST persist touch_watermarks!
                clock["now"] = base + timedelta(seconds=20)
                c1 = rig.calls.get(key, 0)
                dup2.set()
                self.assertTrue(self._pump(rig, lambda: rig.calls.get(key, 0) > c1))
                self.assertEqual(len(touch_calls), touches_before + 1, "Upgrade #5: contact >=15s later must persist touch_watermarks")
        finally:
            dup1.set()
            dup2.set()
            rig.adapter.close()

    # --- Consolidated post-upgrade behavioral, quota, rollover & deploy contracts ----------------------------------

    def test_R2_P1_3_appsync_close_fence_pool_lifetime_queue_eviction_and_callback_isolation(self):
        from botocore.credentials import Credentials
        from vega.live.broadcast import AppSyncPublisher

        posts = []
        posts_lock = threading.Lock()
        cred_entered = threading.Event()
        cred_release = threading.Event()

        class BlockingCredSession:
            def get_credentials(self):
                cred_entered.set()
                cred_release.wait(3.0)
                return Credentials("AKID", "SECRET", "TOKEN")

        class RecordingHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *args): pass
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                body = json.loads(raw)
                with posts_lock:
                    posts.append((body["channel"], [json.loads(e)["revision"] for e in body["events"]], time.monotonic()))
                resp = b'{"failed":[]}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), RecordingHandler)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))

        # 1. Blocked in get_credentials() -> close(timeout=0.05) returns -> release creds -> ZERO POSTs may start!
        pub = AppSyncPublisher(
            f"127.0.0.1:{srv.server_address[1]}", "us-east-2",
            session=BlockingCredSession(), scheme="http", async_mode=True, max_workers=1,
        )
        try:
            pub.publish("m_clos01", [{"match": "m_clos01", "revision": 1}])
            self.assertTrue(cred_entered.wait(2.0))
            pub.close(timeout=0.05)
            cred_release.set()
            time.sleep(0.15)
            self.assertEqual(posts, [], f"R1-P1-3: ZERO HTTP POSTs may start after close() returned; got {posts}")
        finally:
            cred_release.set()
            pub.close(timeout=0.5)

        # 2. Queue-full backpressure prefers len(q) >= 2 so sole final update of another match is NEVER evicted,
        #    AND _on_published callback exception does NOT log outcome=broadcast_error!
        logs = []
        gate = threading.Event()
        started = threading.Event()

        class GatedSession:
            def __init__(self):
                self.first = True
            def get_credentials(self):
                if self.first:
                    self.first = False
                    started.set()
                    gate.wait(2.0)
                return Credentials("AKID", "SECRET", "TOKEN")

        def bad_cb(*_a):
            raise RuntimeError("metrics sink hiccup")

        pub2 = AppSyncPublisher(
            f"127.0.0.1:{srv.server_address[1]}", "us-east-2",
            session=GatedSession(), scheme="http", async_mode=True, max_workers=1, max_queue=3,
            log=logs.append, on_published=bad_cb,
        )
        try:
            pub2.publish("m_busy01", [{"match": "m_busy01", "revision": 1}])
            self.assertTrue(started.wait(2.0))
            # Now queue is 0 (m_busy01 rev 1 popped). Fill max_queue=3: m_dup001 has 2 items, m_sole01 has 1 sole item.
            pub2.publish("m_dup001", [{"match": "m_dup001", "revision": 1}])
            pub2.publish("m_dup001", [{"match": "m_dup001", "revision": 2}])
            pub2.publish("m_sole01", [{"match": "m_sole01", "revision": 9}])
            # 4th item triggers backpressure: MUST evict m_dup001 rev 1 (len>=2), preserving m_sole01 rev 9!
            pub2.publish("m_new001", [{"match": "m_new001", "revision": 1}])
            gate.set()
            self.assertTrue(pub2.flush(timeout=3.0))
            pub2.close(timeout=1.0)
            sent_by_ch = {}
            for ch, revs, _ in posts:
                sent_by_ch.setdefault(ch, []).extend(revs)
            self.assertEqual(sent_by_ch.get("/live/match/m-sole01"), [9], f"R1-P1-3: sole final update must NOT be evicted; got {sent_by_ch}")
            self.assertEqual(sent_by_ch.get("/live/match/m-dup001"), [2], f"R1-P1-3: oldest of len>=2 queue should be evicted; got {sent_by_ch}")
            self.assertFalse(any("outcome=broadcast_error" in l for l in logs), f"R1-P1-3: _on_published error must not log broadcast_error: {logs}")
        finally:
            gate.set()
            pub2.close(timeout=0.5)

    def test_R3_P1_2_lease_lost_stops_appsync_flush_and_sync_publish_fenced(self):
        from botocore.credentials import Credentials
        from vega.live import ingestor as ing_mod
        from vega.live.broadcast import AppSyncPublisher
        from vega.live.store import INGESTOR, LeaseLostError, MemoryStore

        sent = []
        gate = threading.Event()
        started = threading.Event()

        class Session:
            def get_credentials(self):
                return Credentials("AKID", "SECRET", "TOKEN")

        class FakeResp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"failed":[]}'

        def gated_opener(req, timeout=4.0):
            body = json.loads(req.data.decode("utf-8"))
            ch = body["channel"]
            revs = [json.loads(e)["revision"] for e in body["events"]]
            if ch == "/live/match/m-hold01":
                started.set()
                gate.wait(2.0)
            sent.append((ch, revs))
            return FakeResp()

        # 1. Sync mode MUST honor should_stop fence too!
        stopped = [True]
        pub_sync = AppSyncPublisher("example.test", "us-east-2", session=Session(), opener=gated_opener, async_mode=False, should_stop=lambda: stopped[0])
        pub_sync.publish("m_sync01", [{"match": "m_sync01", "revision": 1}])
        self.assertEqual(sent, [], "R2-P1-2: sync AppSyncPublisher must honor should_stop fence")

        # 2. Async close() MUST skip flush() when should_stop() is True (e.g. LeaseLostError)!
        stopped[0] = False
        pub_async = AppSyncPublisher("example.test", "us-east-2", session=Session(), opener=gated_opener, async_mode=True, max_workers=1, should_stop=lambda: stopped[0])
        try:
            pub_async.publish("m_hold01", [{"match": "m_hold01", "revision": 1}])
            self.assertTrue(started.wait(2.0))
            pub_async.publish("m_drop02", [{"match": "m_drop02", "revision": 9}])
            # Simulate LeaseLostError flipping should_stop -> True right before close()!
            stopped[0] = True
            gate.set()
            pub_async.close(timeout=1.0)
            self.assertFalse(any(ch == "/live/match/m-drop02" for ch, _ in sent), f"R2-P1-2: close() after stop must skip flush and drop queued broadcasts; got {sent}")
        finally:
            gate.set()
            pub_async.close(timeout=0.5)

        # 3. _renew_ingestor_lease() sets stop_reason='lease_lost' before raising LeaseLostError,
        #    and main() sets stop_requested[0]=True on LeaseLostError so publisher.close() sees _stopped()!
        base = _utc()
        st = MemoryStore()
        st.lease(INGESTOR, "other-owner", base.timestamp() + 120.0, base.timestamp())
        ing = ing_mod.Ingestor(None, type("A", (), {"name": "x", "provider": "x"})(), st, ing_mod.NoopPublisher(), clock=lambda: base, owner="old-owner")
        with self.assertRaises(LeaseLostError):
            ing._renew_ingestor_lease(initial=False)
        self.assertEqual(ing.stop_reason, "lease_lost", "R2-P1-2: _renew_ingestor_lease must latch stop_reason='lease_lost'")

    def test_R4_P1_1_incumbent_losing_lease_between_rounds_raises_lease_lost_and_skips_flush(self):
        from botocore.credentials import Credentials
        from vega.live import ingestor as ing_mod
        from vega.live.broadcast import AppSyncPublisher
        from vega.live.store import INGESTOR, LeaseLostError, MemoryStore

        base = _utc()
        clock = {"now": base}
        self._seed([(230, "m_r4l001", base - timedelta(minutes=20), "in_play")])
        rig = self._rig(clock=lambda: clock["now"], stream_mode="off")
        rig.srv.rest["m_r4l001"] = lambda _: _doc("m_r4l001", status="started", minute=20, home=0, away=0, fetched_at=clock["now"])
        try:
            # Round 1 acquires the ingestor lease (_has_ingestor_lease becomes True).
            self.assertTrue(rig.ing.step())
            self.assertTrue(rig.ing._has_ingestor_lease)
            # Between rounds, a successor acquires INGESTOR lease.
            rig.store.tables["state"][INGESTOR] = {
                "match": INGESTOR,
                "lease_owner": "successor-task",
                "lease_until": (clock["now"] + timedelta(seconds=120)).timestamp(),
            }
            clock["now"] = base + timedelta(seconds=15)
            # Round 2 step() calls _renew_ingestor_lease(initial=True): MUST raise LeaseLostError & latch stop_reason!
            with self.assertRaises(LeaseLostError, msg="R3-P1-1: incumbent losing lease between rounds must raise LeaseLostError"):
                rig.ing.step()
            self.assertEqual(rig.ing.stop_reason, "lease_lost")
        finally:
            rig.adapter.close()

        # End-to-end via main(--until-idle): losing lease on round 2 MUST skip publisher.close() flush!
        store = MemoryStore()
        sent = []
        gate = threading.Event()
        started = threading.Event()

        class Session:
            def get_credentials(self):
                return Credentials("AKID", "SECRET", "TOKEN")

        class FakeResp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"failed":[]}'

        def gated_opener(req, timeout=4.0):
            body = json.loads(req.data.decode("utf-8"))
            ch = body["channel"]
            if ch == "/live/match/m-r4h001":
                started.set()
                gate.wait(2.0)
            sent.append(ch)
            return FakeResp()

        pub_ref = []
        orig_pub_cls = ing_mod.AppSyncPublisher
        def make_pub(*a, **kw):
            p = orig_pub_cls("example.test", "us-east-2", session=Session(), opener=gated_opener, async_mode=True, max_workers=1, should_stop=kw.get("should_stop"))
            pub_ref.append(p)
            return p

        orig_step = ing_mod.Ingestor.step
        step_calls = [0]
        def scripted_step(self_ing):
            step_calls[0] += 1
            if step_calls[0] == 1:
                self_ing._renew_ingestor_lease(initial=True)
                self_ing.publisher.publish("m_r4h001", [{"match": "m_r4h001", "revision": 1}])
                started.wait(2.0)
                self_ing.publisher.publish("m_r4d002", [{"match": "m_r4d002", "revision": 2}])
                # Another owner takes INGESTOR before round 2!
                store.tables["state"][INGESTOR] = {
                    "match": INGESTOR,
                    "lease_owner": "successor-task",
                    "lease_until": (_utc() + timedelta(seconds=120)).timestamp(),
                }
                return True
            return orig_step(self_ing)

        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"provider": "pitchapi", "fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            env = {
                "V2_LIVE_PROVIDER": "replay", "V2_LIVE_EXPOSURE": "public", "V2_LIVE_EVENTS_HTTP": "example.test",
                "V2_DATABASE_URL": STREAM_DSN,
                "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t",
            }
            out = io.StringIO()
            with patch.object(ing_mod, "AppSyncPublisher", make_pub), patch.object(ing_mod.Ingestor, "step", scripted_step), contextlib.redirect_stdout(out):
                rc = ing_mod.main(
                    ["--replay", feed_path, "--until-idle", "--interval", "0.01"],
                    env=env,
                    store_factory=lambda _: store,
                    connect_fn=lambda url: None,
                    schedule_guard_factory=lambda _: None,
                )
            gate.set()
            self.assertEqual(rc, 0, out.getvalue())
            self.assertNotIn("/live/match/m-r4d002", sent, f"R3-P1-1: queued broadcast must be dropped after round-2 lease loss; got {sent}")
        finally:
            gate.set()
            for p in pub_ref:
                p.close(timeout=0.5)
            os.unlink(feed_path)

    def test_R5_P2_1_rollover_ready_handshake_eliminates_blackout_and_keeps_disabled_immediate(self):
        from vega.live import ingestor as ing_mod
        from vega.live.store import INGESTOR, MemoryStore, ROLLOVER_READY_KEY

        base = _utc()
        clk = {"now": base}
        st = MemoryStore()
        st.signal_rollover_ready("other-booting", now=base.timestamp(), expires_at=base.timestamp() + 120)
        self.assertEqual(st.states(), [], "R4-P2-1: rollover#ready must be filtered out of store.states()")
        st.clear_rollover_ready("other-booting")
        self.assertIsNone(st.get_rollover_ready())

        # Incumbent sees task_def_changed -> stays alive during grace (<=120s), clamps next_sleep_seconds<=2s,
        # and stops immediately once successor signals rollover#ready!
        guard_state = {"reason": "task_def_changed"}
        class FakeGuard:
            def check(self, now):
                return guard_state["reason"]
        ing = ing_mod.Ingestor(None, type("A", (), {"name": "x", "provider": "x"})(), st, ing_mod.NoopPublisher(), clock=lambda: clk["now"], owner="incumbent-1", schedule_guard=FakeGuard())
        self.assertFalse(ing._should_stop(clk["now"]), "R4-P2-1: task_def_changed must keep incumbent alive during rollover grace until successor is ready")
        self.assertIsNone(ing.stop_reason)
        self.assertLessEqual(ing.next_sleep_seconds(15.0), 2.0, "R4-P2-1: grace polling must clamp next_sleep_seconds <= 2s")
        # Even when schedule_guard returns None (30s cache), successor signaling rollover#ready stops incumbent within <= 2s!
        guard_state["reason"] = None
        clk["now"] = base + timedelta(seconds=5)
        st.signal_rollover_ready("successor-2", now=clk["now"].timestamp(), expires_at=clk["now"].timestamp() + 120)
        self.assertTrue(ing._should_stop(clk["now"]), "R4-P2-1: incumbent must stop immediately once successor signals rollover#ready")
        self.assertEqual(ing.stop_reason, "task_def_changed")

        # schedule_disabled MUST still stop immediately (0s grace)!
        ing2 = ing_mod.Ingestor(None, type("A", (), {"name": "x", "provider": "x"})(), st, ing_mod.NoopPublisher(), clock=lambda: clk["now"], owner="incumbent-2", schedule_guard=FakeGuard())
        guard_state["reason"] = "schedule_disabled"
        self.assertTrue(ing2._should_stop(clk["now"]), "R4-P2-1: schedule_disabled must still stop immediately with 0s grace")
        self.assertEqual(ing2.stop_reason, "schedule_disabled")

        # Grace deadline forces stop if no successor ever boots!
        st3 = MemoryStore()
        clk3 = {"now": base}
        guard_state["reason"] = "task_def_changed"
        ing3 = ing_mod.Ingestor(None, type("A", (), {"name": "x", "provider": "x"})(), st3, ing_mod.NoopPublisher(), clock=lambda: clk3["now"], owner="incumbent-3", schedule_guard=FakeGuard())
        self.assertFalse(ing3._should_stop(clk3["now"]))
        guard_state["reason"] = None
        clk3["now"] = base + timedelta(seconds=int(ing_mod.ROLLOVER_GRACE_DEFAULT) + 1)
        self.assertTrue(ing3._should_stop(clk3["now"]), "R4-P2-1: grace deadline must force stop if successor never boots")
        self.assertEqual(ing3.stop_reason, "task_def_changed")

        # End-to-end via main(V2_LIVE_WAIT_ROLLOVER=1): successor signals rollover#ready BEFORE lease wait,
        # incumbent sees signal and releases lease, successor clears rollover#ready after acquire!
        st_e2e = MemoryStore()
        now_ts = _utc().timestamp()
        st_e2e.lease(INGESTOR, "old-incumbent", now_ts + 60.0, now_ts)
        seen_ready = []
        def incumbent_watcher():
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                r = st_e2e.get_rollover_ready()
                if r is not None:
                    seen_ready.append(r)
                    st_e2e.release_lease(INGESTOR, "old-incumbent")
                    return
                time.sleep(0.02)
        t_inc = threading.Thread(target=incumbent_watcher, daemon=True)
        t_inc.start()
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"provider": "pitchapi", "fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            env = {
                "V2_LIVE_PROVIDER": "replay", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": STREAM_DSN,
                "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_WAIT_ROLLOVER": "1", "V2_LIVE_ROLLOVER_WAIT_SECONDS": "3", "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.05",
            }
            with contextlib.redirect_stdout(io.StringIO()):
                rc = ing_mod.main(
                    ["--replay", feed_path, "--once"], env=env, store_factory=lambda _: st_e2e,
                    connect_fn=lambda url: None, publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: None,
                )
            t_inc.join(2.0)
            self.assertEqual(rc, 0)
            self.assertTrue(seen_ready, "R4-P2-1: rollover successor must signal rollover#ready before lease wait")
            self.assertIsNone(st_e2e.get_rollover_ready(), "R4-P2-1: successor must clear rollover#ready after acquiring lease")
        finally:
            os.unlink(feed_path)

    def test_R7_P1_4_rollover_two_phase_claim_prevents_successor_timeout_race(self):
        from botocore.exceptions import ClientError
        from vega.live import ingestor as ing_mod
        from vega.live.store import DynamoStore, INGESTOR, MemoryStore, ROLLOVER_READY_KEY, _is_meta_key

        # 0. Legacy "rollover#ready" hygiene: excluded by _is_meta_key() alongside backup#rollover#ready!
        self.assertTrue(_is_meta_key("rollover#ready"))
        self.assertTrue(_is_meta_key(ROLLOVER_READY_KEY))

        # 1. DynamoStore & MemoryStore 2-phase claim parity:
        #    - heartbeat preserves claimed_by
        #    - double claim fails
        #    - clear_rollover_ready(force=False) fails when claimed_by is set; force=True succeeds!
        ms = MemoryStore()
        ms.signal_rollover_ready("succ-1", now=100.0, expires_at=120.0)
        self.assertTrue(ms.claim_rollover_handoff("succ-1", "inc-1", now=101.0))
        self.assertFalse(ms.claim_rollover_handoff("succ-1", "inc-2", now=101.5))
        ms.signal_rollover_ready("succ-1", now=102.0, expires_at=122.0)
        self.assertEqual((ms.get_rollover_ready() or {}).get("claimed_by"), "inc-1", "R6-P1-4: heartbeat must preserve claimed_by")
        self.assertFalse(ms.clear_rollover_ready("succ-1"), "R6-P1-4: non-forced clear must fail when claimed_by is set")
        self.assertTrue(ms.clear_rollover_ready("succ-1", force=True), "R6-P1-4: forced clear must delete own claimed sentinel")

        class FakeClaimDdb:
            def __init__(self):
                self.item = None
            def get_item(self, **kw):
                return {"Item": dict(self.item)} if self.item else {}
            def put_item(self, **kw):
                self.item = dict(kw["Item"])
                return {}
            def update_item(self, **kw):
                cond = kw.get("ConditionExpression", "")
                vals = kw.get("ExpressionAttributeValues", {})
                if not self.item:
                    raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                if "ready_owner = :o" in cond:
                    if self.item.get("ready_owner", {}).get("S") != vals[":o"]["S"]:
                        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                    self.item["ready_at"] = vals[":now"]
                    self.item["expires_at"] = vals[":exp"]
                    return {}
                if "ready_owner = :ro" in cond:
                    ok = (
                        self.item.get("ready_owner", {}).get("S") == vals[":ro"]["S"]
                        and "claimed_by" not in self.item
                        and float(self.item.get("expires_at", {}).get("N", "0")) > float(vals[":now"]["N"])
                    )
                    if not ok:
                        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                    self.item["claimed_by"] = vals[":inc"]
                    self.item["claimed_at"] = vals[":now"]
                    return {}
                raise AssertionError(f"Unexpected update_item condition: {cond}")
            def delete_item(self, **kw):
                cond = kw.get("ConditionExpression", "")
                vals = kw.get("ExpressionAttributeValues", {})
                if not self.item or self.item.get("ready_owner", {}).get("S") != vals[":o"]["S"]:
                    raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "DeleteItem")
                if "attribute_not_exists(claimed_by)" in cond and "claimed_by" in self.item:
                    raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "DeleteItem")
                self.item = None
                return {}

        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FakeClaimDdb())
        ds.signal_rollover_ready("succ-d", now=100.0, expires_at=120.0)
        self.assertTrue(ds.claim_rollover_handoff("succ-d", "inc-d", now=101.0))
        self.assertFalse(ds.claim_rollover_handoff("succ-d", "inc-d2", now=101.5))
        ds.signal_rollover_ready("succ-d", now=102.0, expires_at=122.0)
        self.assertEqual((ds.get_rollover_ready() or {}).get("claimed_by"), "inc-d", "R6-P1-4: DynamoStore heartbeat must preserve claimed_by")
        self.assertFalse(ds.clear_rollover_ready("succ-d"), "R6-P1-4: DynamoStore non-forced clear must fail when claimed_by is set")
        self.assertTrue(ds.clear_rollover_ready("succ-d", force=True))

        # 2. End-to-end race via main(): incumbent claims sentinel at t=0.05s, wait deadline is 0.12s,
        #    incumbent releases lease at t=0.22s -> successor extends deadline and acquires lease (zero blackout)!
        store = MemoryStore()
        t_start = _utc().timestamp()
        store.lease(INGESTOR, "inc-race", t_start + 60.0, t_start)

        def _incumbent_driver():
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                ready = store.get_rollover_ready()
                if ready and ready.get("ready_owner"):
                    ok = store.claim_rollover_handoff(ready["ready_owner"], "inc-race", now=time.time())
                    if ok:
                        time.sleep(0.22)
                        store.release_lease(INGESTOR, "inc-race", now=time.time())
                        return
                time.sleep(0.01)

        t_inc = threading.Thread(target=_incumbent_driver, daemon=True)
        t_inc.start()
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            replay_path = Path(td) / "replay.json"
            replay_path.write_text('{"fixtures": [], "snapshots": {}}')
            env = {
                "V2_DATABASE_URL": "postgresql://unused/unused",
                "V2_LIVE_STATE_TABLE": "s",
                "V2_LIVE_EVENTS_TABLE": "e",
                "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_WAIT_ROLLOVER": "1",
                "V2_LIVE_ROLLOVER_WAIT_SECONDS": "0.12",
                "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
                "V2_LIVE_ROLLOVER_CLAIM_EXTENSION_SECONDS": "2.0",
            }
            orig_ing = ing_mod.Ingestor
            ran_steps = []

            class StubConn:
                def close(self):
                    pass

            class StubIngestor:
                def __init__(self, *a, **kw):
                    self.stop_reason = None
                    self._has_ingestor_lease = False
                    self._last_lease_at = None
                def step(self):
                    ran_steps.append(True)
                    return False
                def release_match_leases(self):
                    pass

            ing_mod.Ingestor = StubIngestor
            try:
                rc = ing_mod.main(
                    ["--replay", str(replay_path), "--once"],
                    env=env,
                    store_factory=lambda _names: store,
                    connect_fn=lambda *a, **kw: StubConn(),
                    publisher_factory=lambda *a, **kw: ing_mod.NoopPublisher(),
                )
            finally:
                ing_mod.Ingestor = orig_ing
                t_inc.join(timeout=2.0)
        self.assertEqual(rc, 0)
        self.assertEqual(len(ran_steps), 1, "R6-P1-4: claimed successor must extend wait and acquire lease instead of timing out!")
        self.assertIsNone(store.get_rollover_ready(), "R6-P1-4: successor must clear sentinel with force=True once leased")

        # 3. Reverse race: successor clears unclaimed sentinel BEFORE incumbent claims -> incumbent MUST NOT stop!
        store_rev = MemoryStore()
        base = _utc()
        store_rev.signal_rollover_ready("succ-gone", now=base.timestamp(), expires_at=base.timestamp() + 20.0)
        class NewTdSched:
            def get_schedule(self, Name):
                return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:td:2"}}}
        class RaceDropStore(MemoryStore):
            def __init__(self, inner):
                self._inner = inner
            def get_rollover_ready(self):
                item = self._inner.get_rollover_ready()
                # Simulate successor timing out & clearing unclaimed sentinel right after incumbent's GET!
                self._inner.clear_rollover_ready("succ-gone")
                return item
            def claim_rollover_handoff(self, ready_owner, incumbent, *, now):
                return self._inner.claim_rollover_handoff(ready_owner, incumbent, now=now)
        guard = ing_mod.ScheduleGuard("vega-v2-live-ingestor", client=NewTdSched(), interval=30.0, initial_task_def_arn="arn:td:1", log=lambda _: None)
        ing = ing_mod.Ingestor(None, type("A", (), {"name": "x", "provider": "x"})(), RaceDropStore(store_rev), ing_mod.NoopPublisher(), clock=lambda: base, owner="inc-stay", schedule_guard=guard, rollover_grace_seconds=210.0)
        self.assertFalse(ing._should_stop(base), "R6-P1-4: incumbent must NOT stop when claim_rollover_handoff returns False")
        self.assertIsNone(ing.stop_reason)

    def test_R13_P2_2_deploy_unchanged_retry_preserves_earlier_pending_handoff_while_old_running(self):
        import subprocess
        repo = ROOT.parent

        soon_rollover = (datetime.now(timezone.utc) + timedelta(seconds=75)).strftime("%Y-%m-%dT%H:%M:%S")
        harness = f'''
set -euo pipefail
STACK_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {{
  AWS_CODE="" AWS_ERROR="" AWS_OUT=""
  if [[ "$1 $2" == "cloudformation describe-stacks" ]]; then
    if [[ "$*" == *"ApiKeyExpires"* ]]; then AWS_OUT="9999999999"; return 0; fi
    if [[ "$*" == *"ImageTag"* ]]; then AWS_OUT="sameimg"; return 0; fi
    if [[ "$*" == *"LiveProvider"* ]]; then AWS_OUT="pitchapi"; return 0; fi
    if [[ "$*" == *"LiveExposure"* ]]; then AWS_OUT="off"; return 0; fi
    if [[ "$*" == *"LivePollInterval"* ]]; then AWS_OUT="10"; return 0; fi
    if [[ "$*" == *"LiveMaxRpm"* ]]; then AWS_OUT="50"; return 0; fi
    if [[ "$*" == *"LiveDailyBudget"* ]]; then AWS_OUT="4000"; return 0; fi
    if [[ "$*" == *"LiveQuotaReserve"* ]]; then AWS_OUT="3000"; return 0; fi
    if [[ "$*" == *"LiveStream"* ]]; then AWS_OUT="auto"; return 0; fi
    if [[ "$*" == *"LiveRolloverAt"* ]]; then AWS_OUT="{soon_rollover}"; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; return 0; fi
    return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    if [[ "$*" == *"STOPPED"* ]]; then AWS_OUT="None"; return 0; fi
    AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/old-10-running"; return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    AWS_OUT='{{"tasks":[{{"taskArn":"arn:aws:ecs:us-east-2:123:task/vega-v2/old-10-running","taskDefinitionArn":"arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10","lastStatus":"RUNNING"}}],"failures":[]}}'
    return 0
  fi
  return 0
}}
prebuilt_package() {{ echo "/tmp/live-fake.zip"; return 0; }}
upload_release() {{ :; }}
wait_live_ingestor_stopped() {{ :; }}
stack() {{ STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }}
IMAGE=sameimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\\(\\) \\{{/,/^\\}}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\\(\\) \\{{/,/^\\}}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\\(\\) \\{{/,/^\\}}/' infra/aws/deploy.sh)"
deploy_live_stack
echo "TOTAL_STACK_CALLS=$STACK_CALLS"
'''
        res = subprocess.run(["bash", "-c", harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertEqual(res.returncode, 0, f"R12-P2-2 failed:\n{res.stdout}\n{res.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=1", res.stdout)
        self.assertIn(f"LiveRolloverAt={soon_rollover}", res.stdout, f"R12-P2-2: unchanged retry must preserve earlier pending LiveRolloverAt={soon_rollover} instead of postponing to +90s:\n{res.stdout}")

    @staticmethod
    def _make_r15_quota_ddb():
        import re as _re
        from botocore.exceptions import ClientError

        class StrictR15Ddb:
            def __init__(self):
                self.items = {}
            def get_item(self, **kw):
                it = self.items.get(kw["Key"]["match"]["S"])
                return {"Item": dict(it)} if it else {}
            def update_item(self, **kw):
                k = kw["Key"]["match"]["S"]
                cur = dict(self.items.get(k) or {"match": {"S": k}})
                cond = kw.get("ConditionExpression") or ""
                vals = kw.get("ExpressionAttributeValues") or {}
                if cond:
                    def repl(m):
                        fn, arg = m.group(1), m.group(2)
                        exists = arg in cur
                        return "True" if (exists if fn == "attribute_exists" else not exists) else "False"
                    e = _re.sub(r"(attribute_(?:not_)?exists)\(([a-zA-Z0-9_]+)\)", repl, cond)
                    for tok in sorted(_re.findall(r":[a-zA-Z0-9_]+", e), key=len, reverse=True):
                        e = e.replace(tok, repr(float(vals[tok]["N"])))
                    for attr in ("provider_window_floor", "provider_remaining_until", "provider_observed_at", "provider_paused_until", "provider_reset_at", "provider_remaining", "live_calls"):
                        if attr in e:
                            v = cur.get(attr)
                            nv = float(v["N"]) if isinstance(v, dict) and "N" in v else -1e18
                            e = _re.sub(rf"\b{attr}\b", repr(nv), e)
                    e = _re.sub(r"(?<![<>!=])=(?!=)", "==", e)
                    e = e.replace(" AND ", " and ").replace(" OR ", " or ")
                    if not bool(eval(e, {"__builtins__": {}}, {})):
                        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                expr = kw["UpdateExpression"]
                set_part, _, rem_part = expr.partition(" REMOVE ")
                set_attrs = set()
                if set_part.startswith("SET "):
                    for assign in set_part[4:].split(","):
                        lhs, rhs = [p.strip() for p in assign.split("=", 1)]
                        set_attrs.add(lhs)
                        cur[lhs] = vals[rhs]
                if rem_part:
                    for attr in [p.strip() for p in rem_part.split(",") if p.strip()]:
                        assert attr not in set_attrs, f"DynamoDB forbids overlapping SET/REMOVE path: {attr}"
                        cur.pop(attr, None)
                self.items[k] = cur
                return {"Attributes": dict(cur)}
        return StrictR15Ddb()

    @staticmethod
    def _make_r15_rollover_ddb():
        import re as _re
        from botocore.exceptions import ClientError

        class RolloverDdb:
            def __init__(self):
                self.items = {}

            def get_item(self, **kw):
                it = self.items.get(kw["Key"]["match"]["S"])
                return {"Item": dict(it)} if it else {}

            def scan(self, **kw):
                return {"Items": [dict(v) for v in self.items.values()]}

            def _eval_cond(self, cond, cur, vals, names):
                if not cond:
                    return True
                e = cond
                for nk, nv in (names or {}).items():
                    e = e.replace(nk, nv)
                def repl(m):
                    fn, arg = m.group(1), m.group(2)
                    exists = arg in cur
                    return "True" if (exists if fn == "attribute_exists" else not exists) else "False"
                e = _re.sub(r"(attribute_(?:not_)?exists)\(([a-zA-Z0-9_]+)\)", repl, e)
                for tok in sorted(_re.findall(r":[a-zA-Z0-9_]+", e), key=len, reverse=True):
                    v = vals[tok]
                    rep = repr(float(v["N"])) if "N" in v else repr(v["S"])
                    e = e.replace(tok, rep)
                for attr in ("lease_owner", "lease_until", "ready_owner", "ready_at", "expires_at", "valid_until", "claimed_by", "claimed_at", "ready_task_def", "match"):
                    if attr in e:
                        v = cur.get(attr)
                        if isinstance(v, dict) and "N" in v:
                            rep = repr(float(v["N"]))
                        elif isinstance(v, dict) and "S" in v:
                            rep = repr(v["S"])
                        else:
                            rep = "None"
                        e = _re.sub(rf"\b{attr}\b", rep, e)
                e = _re.sub(r"(?<![<>!=])=(?!=)", "==", e)
                e = e.replace(" AND ", " and ").replace(" OR ", " or ")
                try:
                    return bool(eval(e, {"__builtins__": {}}, {}))
                except TypeError:
                    return False

            def put_item(self, **kw):
                k = kw["Item"]["match"]["S"]
                cur = dict(self.items.get(k) or {})
                if not self._eval_cond(kw.get("ConditionExpression"), cur, kw.get("ExpressionAttributeValues") or {}, kw.get("ExpressionAttributeNames") or {}):
                    raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")
                self.items[k] = dict(kw["Item"])
                return {}

            def delete_item(self, **kw):
                k = kw["Key"]["match"]["S"]
                cur = dict(self.items.get(k) or {})
                if not self._eval_cond(kw.get("ConditionExpression"), cur, kw.get("ExpressionAttributeValues") or {}, kw.get("ExpressionAttributeNames") or {}):
                    raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "DeleteItem")
                self.items.pop(k, None)
                return {}

            def update_item(self, **kw):
                k = kw["Key"]["match"]["S"]
                old = dict(self.items.get(k) or {})
                cur = dict(old) if old else {"match": {"S": k}}
                vals = kw.get("ExpressionAttributeValues") or {}
                if not self._eval_cond(kw.get("ConditionExpression"), old, vals, kw.get("ExpressionAttributeNames") or {}):
                    raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                expr = kw["UpdateExpression"]
                set_part, _, rem_part = expr.partition(" REMOVE ")
                if set_part.startswith("SET "):
                    for assign in _re.split(r",\s*(?![^()]*\))", set_part[4:]):
                        lhs, rhs = [p.strip() for p in assign.split("=", 1)]
                        m_if = _re.fullmatch(r"if_not_exists\(([a-zA-Z0-9_]+),\s*(:[a-zA-Z0-9_]+)\)", rhs)
                        if m_if:
                            if m_if.group(1) not in cur:
                                cur[lhs] = vals[m_if.group(2)]
                        else:
                            cur[lhs] = vals[rhs]
                if rem_part:
                    for attr in [p.strip() for p in rem_part.split(",") if p.strip()]:
                        cur.pop(attr, None)
                self.items[k] = cur
                rv = kw.get("ReturnValues")
                if rv == "ALL_OLD":
                    return {"Attributes": old} if old else {}
                return {"Attributes": dict(cur)}
        return RolloverDdb()

    def test_R15_final_P1_4_pending_embargo_cap_retry_and_atomic_store_embargo_clamping(self):
        from botocore.exceptions import ClientError
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_drain = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        t_half = datetime(2026, 12, 2, 12, 30, 0, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        # (i-a) _account_cap_for includes queued self._pending_embargo cap even when quota#account write failed!
        st_pend = MemoryStore()
        st_pend.record_provider_embargo = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("ddb down"))
        ad_pend = PitchApiLiveAdapter(client=object(), store=st_pend, clock=lambda: t_noon, quota_reserve=3000, log=lambda _: None)
        try:
            ad_pend._queue_pending_embargo(t_open.timestamp(), remaining=0, reset_at=t_open.timestamp(), now=t_noon.timestamp(), observed_at=t_noon.timestamp(), remaining_until=t_open.timestamp())
            self.assertEqual(ad_pend._account_cap_for(t_pre.timestamp()), t_open.timestamp(), "R15-P1-4(i-a): _account_cap_for must include queued _pending_embargo cap!")
        finally:
            ad_pend._pending_embargo = None
            ad_pend.close()

        # (i-b) _account_cap_for retries get_quota_account() once on transient failure (2 attempts)!
        st_retry = MemoryStore()
        st_retry.record_provider_embargo(t_open.timestamp(), remaining=0, now=t_noon.timestamp(), observed_at=t_noon.timestamp(), remaining_until=t_open.timestamp())
        gqa_calls = [0]
        orig_gqa = st_retry.get_quota_account
        def flaky_gqa():
            gqa_calls[0] += 1
            if gqa_calls[0] == 1:
                raise RuntimeError("transient read throttle")
            return orig_gqa()
        st_retry.get_quota_account = flaky_gqa
        ad_retry = PitchApiLiveAdapter(client=object(), store=st_retry, clock=lambda: t_drain, quota_reserve=3000, log=lambda _: None)
        try:
            self.assertEqual(ad_retry._account_cap_for(t_pre.timestamp()), t_open.timestamp(), "R15-P1-4(i-b): _account_cap_for must retry once on transient error!")
            self.assertEqual(gqa_calls[0], 2)
        finally:
            ad_retry.close()

        # (ii) Atomic cap enforcement inside BOTH MemoryStore.record_provider_embargo and DynamoStore.record_provider_embargo!
        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            st = mk()
            # Seed newer obs=12:00:00Z with paused_until=12:30Z and cap remaining_until=13:00Z
            st.record_provider_embargo(t_half.timestamp(), remaining=0, reset_at=t_half.timestamp(), now=t_noon.timestamp(), observed_at=t_noon.timestamp(), remaining_until=t_open.timestamp())
            # Older obs=11:59:59Z tries to widen paused_until & reset_at to midnight -> MUST clamp BOTH to 13:00Z!
            out = st.record_provider_embargo(t_mid.timestamp(), remaining=0, reset_at=t_mid.timestamp(), now=t_drain.timestamp(), observed_at=t_pre.timestamp(), remaining_until=None)
            self.assertEqual(float(out.get("provider_paused_until") or 0), t_open.timestamp(), f"R15-P1-4(ii,{label}): paused_until must be clamped to cur_ru=13:00Z: {out}")
            self.assertEqual(float(out.get("provider_reset_at") or 0), t_open.timestamp(), f"R15-P1-4(ii,{label}): reset_at must be clamped to cur_ru=13:00Z: {out}")
            self.assertEqual(float(out.get("provider_observed_at") or 0), t_noon.timestamp(), f"R15-P1-4(ii,{label}): newer observed_at must be preserved: {out}")
            self.assertEqual(float(out.get("provider_remaining_until") or 0), t_open.timestamp(), f"R15-P1-4(ii,{label}): newer remaining_until must be preserved: {out}")

        # Verify DynamoStore fallback ConditionExpression guards provider_remaining_until = :cur_ru AND attribute_not_exists(provider_remaining_until)!
        ddb_cap = self._make_r15_quota_ddb()
        fb_conds = []
        orig_upd = ddb_cap.update_item
        def spy_upd(**kw):
            fb_conds.append(kw.get("ConditionExpression") or "")
            return orig_upd(**kw)
        ddb_cap.update_item = spy_upd
        ds_cap = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=ddb_cap)
        ds_cap.record_provider_embargo(t_half.timestamp(), remaining=0, now=t_noon.timestamp(), observed_at=t_noon.timestamp(), remaining_until=t_open.timestamp())
        fb_conds.clear()
        ds_cap.record_provider_embargo(t_mid.timestamp(), remaining=0, reset_at=t_mid.timestamp(), now=t_drain.timestamp(), observed_at=t_pre.timestamp(), remaining_until=None)
        self.assertTrue(any("provider_remaining_until = :cur_ru" in c for c in fb_conds), f"R15-P1-4(ii): fallback ConditionExpression must guard provider_remaining_until = :cur_ru: {fb_conds}")

        ddb_nocap = self._make_r15_quota_ddb()
        nocap_conds = []
        orig_upd2 = ddb_nocap.update_item
        def spy_upd2(**kw):
            nocap_conds.append(kw.get("ConditionExpression") or "")
            return orig_upd2(**kw)
        ddb_nocap.update_item = spy_upd2
        ds_nocap = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=ddb_nocap)
        ds_nocap.record_provider_embargo(t_half.timestamp(), remaining=0, now=t_noon.timestamp(), observed_at=t_noon.timestamp(), remaining_until=None)
        nocap_conds.clear()
        ds_nocap.record_provider_embargo(t_mid.timestamp(), remaining=0, now=t_drain.timestamp(), observed_at=t_pre.timestamp(), remaining_until=None)
        self.assertTrue(any("attribute_not_exists(provider_remaining_until)" in c for c in nocap_conds), f"R15-P1-4(ii): fallback ConditionExpression must guard attribute_not_exists(provider_remaining_until): {nocap_conds}")

        # (iii) _flush_pending_embargo() returns stored account doc AND clamps newly widened local _daily_paused_until!
        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            st = mk()
            st.record_provider_embargo(t_open.timestamp(), remaining=0, reset_at=t_open.timestamp(), now=t_noon.timestamp(), observed_at=t_noon.timestamp(), remaining_until=t_open.timestamp())
            # Force _account_cap_for pre-reads to fail (4 calls: 2 retries in DAILY_QUOTA_EXCEEDED + 2 retries in _sync_quota_headers)
            # so older 11:59:59Z 429 misses pre-read cap and attempts midnight, then store clamps & flush clamps _daily_paused_until!
            orig_gqa_s = st.get_quota_account
            gqa_fail_rem = [4]
            def flaky_gqa_4():
                if gqa_fail_rem[0] > 0:
                    gqa_fail_rem[0] -= 1
                    raise RuntimeError("read throttle")
                return orig_gqa_s()
            st.get_quota_account = flaky_gqa_4
            ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_drain, quota_reserve=3000, log=lambda _: None)
            try:
                fx = Fixture("m_r15p14_3", t_noon - timedelta(minutes=10), "H", "A")
                err_old = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=None, quota={"remaining": 0, "reset_seconds": int((t_mid - t_pre).total_seconds()), "limit": 10000})
                ad._handle_fetch_error(fx, err_old, t_drain, received_at=t_pre)
                self.assertEqual(gqa_fail_rem[0], 0, f"R15-P1-4(iii,{label}): expected all 4 pre-read retries to be exercised")
                acct_now = orig_gqa_s() or {}
                self.assertEqual(float(acct_now.get("provider_paused_until") or 0), t_open.timestamp(), f"R15-P1-4(iii,{label}): store embargo must stay capped at 13:00Z: {acct_now}")
                self.assertEqual(ad._daily_paused_until, t_open, f"R15-P1-4(iii,{label}): local _daily_paused_until must be clamped from midnight to 13:00Z: {ad._daily_paused_until}")

                # Direct return-value check on _flush_pending_embargo()
                ad._queue_pending_embargo(t_mid.timestamp(), remaining=0, now=t_drain.timestamp(), observed_at=t_pre.timestamp(), remaining_until=None)
                flushed = ad._flush_pending_embargo(max_attempts=1, retry_sleep=0.0)
                self.assertIsInstance(flushed, dict, f"R15-P1-4(iii,{label}): _flush_pending_embargo must return stored account dict: {flushed}")
                self.assertEqual(float(flushed.get("provider_remaining_until") or 0), t_open.timestamp())
            finally:
                ad.close()

    def test_R15_final_P2_1_wait_rollover_requires_confirmed_own_td_and_post_lease_fresh_recheck(self):
        import tempfile
        from vega.live import ingestor as ing_mod
        from vega.live.store import DynamoStore, INGESTOR, MemoryStore

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"provider": "pitchapi", "fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_rollover_ddb()))):
                # (a) Metadata temporarily None while get_schedule populates last_observed_td_id=":11";
                #     MUST NOT signal readiness or call store.lease() until own_td is confirmed (then aborts on :10 != :11)!
                st_a = mk()
                ready_a, lease_a, conn_a = [0], [0], [0]
                orig_sig_a, orig_lease_a = st_a.signal_rollover_ready, st_a.lease
                st_a.signal_rollover_ready = lambda *a, **kw: (ready_a.__setitem__(0, ready_a[0] + 1), orig_sig_a(*a, **kw))[1]
                st_a.lease = lambda *a, **kw: (lease_a.__setitem__(0, lease_a[0] + 1), orig_lease_a(*a, **kw))[1]
                meta_calls = [0]
                def flaky_meta():
                    meta_calls[0] += 1
                    # __init__ (#1) -> None, tick 1 (#2) -> None (while get_schedule returns :11!), tick 2 (#3) -> stale :10!
                    return None if meta_calls[0] <= 2 else "vega-v2-live:10"
                class Sched11:
                    def get_schedule(self, Name):
                        return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"}}}
                guard_a = ing_mod.ScheduleGuard(
                    "vega-v2-live-ingestor", client=Sched11(), interval=30.0,
                    metadata_fn=flaky_meta, require_metadata=True, max_consecutive_errors=3, log=lambda _: None,
                )
                env_a = {
                    "V2_LIVE_PROVIDER": "replay", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": STREAM_DSN,
                    "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t",
                    "V2_LIVE_SCHEDULE_NAME": "vega-v2-live-ingestor",
                    "V2_LIVE_WAIT_ROLLOVER": "1", "V2_LIVE_ROLLOVER_WAIT_SECONDS": "2", "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
                }
                out_a = io.StringIO()
                with contextlib.redirect_stdout(out_a):
                    rc_a = ing_mod.main(
                        ["--replay", feed_path, "--once"], env=env_a, store_factory=lambda _: st_a,
                        connect_fn=lambda url: (conn_a.__setitem__(0, conn_a[0] + 1), None)[1],
                        publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: guard_a,
                    )
                self.assertEqual(rc_a, 0, out_a.getvalue())
                self.assertEqual(ready_a[0], 0, f"R15-P2-1(a,{label}): must NOT signal readiness while own_td is unconfirmed:\n{out_a.getvalue()}")
                self.assertEqual(lease_a[0], 0, f"R15-P2-1(a,{label}): must NOT call store.lease() while own_td is unconfirmed:\n{out_a.getvalue()}")
                self.assertEqual(conn_a[0], 0, f"R15-P2-1(a,{label}): must NOT connect to DB")

                # (b) Schedule matches :10 on tick 1 while incumbent holds lease; before tick 2 (within 30s interval),
                #     incumbent releases lease AND schedule updates to :11! Post-lease fresh guard recheck MUST detect
                #     mismatch, release lease#ingestor, set leased=False, skip DB init, and exit 0!
                st_b = mk()
                now_ts = _utc().timestamp()
                st_b.lease(INGESTOR, "inc-10", now_ts + 60.0, now_ts)
                sched_b_calls = [0]
                lease_b_calls = [0]
                conn_b = [0]
                orig_lease_b = st_b.lease
                def lease_b_spy(*a, **kw):
                    lease_b_calls[0] += 1
                    if lease_b_calls[0] == 2:
                        # Simulate incumbent releasing lease right before tick 2!
                        st_b.release_lease(INGESTOR, "inc-10", now=_utc().timestamp())
                    return orig_lease_b(*a, **kw)
                st_b.lease = lease_b_spy
                class RolloutMidWaitSched:
                    def get_schedule(self, Name):
                        sched_b_calls[0] += 1
                        rev = 10 if sched_b_calls[0] == 1 else 11
                        return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": f"arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:{rev}"}}}
                guard_b = ing_mod.ScheduleGuard(
                    "vega-v2-live-ingestor", client=RolloutMidWaitSched(), interval=30.0,
                    initial_task_def_arn="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10",
                    log=lambda _: None,
                )
                out_b = io.StringIO()
                with contextlib.redirect_stdout(out_b):
                    rc_b = ing_mod.main(
                        ["--replay", feed_path, "--once"], env=env_a, store_factory=lambda _: st_b,
                        connect_fn=lambda url: (conn_b.__setitem__(0, conn_b[0] + 1), None)[1],
                        publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: guard_b,
                    )
                self.assertEqual(rc_b, 0, out_b.getvalue())
                self.assertGreaterEqual(sched_b_calls[0], 2, f"R15-P2-1(b,{label}): must force fresh guard recheck after store.lease() succeeds!")
                self.assertEqual(conn_b[0], 0, f"R15-P2-1(b,{label}): must NOT start DB init when post-lease recheck sees :11:\n{out_b.getvalue()}")
                self.assertEqual((st_b.get_state(INGESTOR) or {}).get("lease_until"), 0, f"R15-P2-1(b,{label}): must release lease#ingestor on post-lease mismatch: {st_b.get_state(INGESTOR)}")

                # (c) Post-lease fresh guard recheck fails transiently past deadline -> MUST release lease#ingestor, skip DB init, exit 0!
                st_c = mk()
                sched_c_calls = [0]
                conn_c = [0]
                class FailAfterFirstSched:
                    def get_schedule(self, Name):
                        sched_c_calls[0] += 1
                        if sched_c_calls[0] == 1:
                            return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10"}}}
                        raise RuntimeError("post-lease GetSchedule outage")
                guard_c = ing_mod.ScheduleGuard(
                    "vega-v2-live-ingestor", client=FailAfterFirstSched(), interval=30.0,
                    initial_task_def_arn="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10",
                    log=lambda _: None,
                )
                env_c = {**env_a, "V2_LIVE_ROLLOVER_WAIT_SECONDS": "0.15", "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02"}
                out_c = io.StringIO()
                with contextlib.redirect_stdout(out_c):
                    rc_c = ing_mod.main(
                        ["--replay", feed_path, "--once"], env=env_c, store_factory=lambda _: st_c,
                        connect_fn=lambda url: (conn_c.__setitem__(0, conn_c[0] + 1), None)[1],
                        publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: guard_c,
                    )
                self.assertEqual(rc_c, 0, out_c.getvalue())
                self.assertGreaterEqual(sched_c_calls[0], 2, f"R15-P2-1(c,{label}): must attempt fresh post-lease recheck")
                self.assertEqual(conn_c[0], 0, f"R15-P2-1(c,{label}): must NOT init DB when post-lease recheck cannot confirm by deadline:\n{out_c.getvalue()}")
                self.assertEqual((st_c.get_state(INGESTOR) or {}).get("lease_until"), 0, f"R15-P2-1(c,{label}): must release lease#ingestor when post-lease recheck expires: {st_c.get_state(INGESTOR)}")
        finally:
            os.unlink(feed_path)

    def test_R15_r2_P1_1_concurrent_boundary_crossing_retries_and_lowers_to_zero(self):
        from vega.live.store import DynamoStore

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_old_rst = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_now = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)
        t_new_rst = datetime(2026, 12, 2, 12, 0, 32, tzinfo=timezone.utc)

        # (a) Concurrent remaining+reset_at boundary crossing: Writer A commits 8000 right before Writer B's
        #     boundary-crossing UpdateItem -> Writer B must retry Attempt 1 and atomically lower 8000 -> 0!
        ddb = self._make_r15_quota_ddb()
        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=ddb)
        ds.record_provider_quota("2026-12-02", remaining=7000, reset_at=t_old_rst.timestamp(), limit=10000, now=t_pre.timestamp())
        orig_upd = ddb.update_item
        raced = [False]
        def race_on_bc(**kw):
            if not raced[0] and "provider_window_floor = :floor" in kw.get("UpdateExpression", ""):
                raced[0] = True
                # Simulate concurrent Writer A crossing 12:00:00Z -> 12:00:32Z with healthy remaining=8000!
                orig_upd_cur = ddb.update_item
                ddb.update_item = orig_upd
                try:
                    ds.record_provider_quota("2026-12-02", remaining=8000, reset_at=t_new_rst.timestamp(), limit=10000, now=t_now.timestamp())
                finally:
                    ddb.update_item = orig_upd_cur
            return orig_upd(**kw)
        ddb.update_item = race_on_bc
        out = ds.record_provider_quota("2026-12-02", remaining=0, reset_at=t_new_rst.timestamp(), limit=10000, now=t_now.timestamp())
        self.assertTrue(raced[0], "P1-1(a): concurrent race hook must have fired on boundary-crossing UpdateItem")
        self.assertEqual(out.get("provider_remaining"), 0, f"P1-1(a): concurrent boundary-crossing must retry and lower 8000 -> 0: {out}")
        self.assertEqual(float(out.get("provider_reset_at") or 0), t_new_rst.timestamp())
        self.assertEqual(float(out.get("provider_window_floor") or 0), t_old_rst.timestamp())

        # (b) Concurrent reset-only boundary crossing: Writer A advances reset_at to 12:00:32Z (still in old/mid window)
        #     while Writer B does reset-only to 12:05:00Z -> retry must succeed and clear stale remaining!
        ddb2 = self._make_r15_quota_ddb()
        ds2 = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=ddb2)
        ds2.record_provider_quota("2026-12-02", remaining=0, reset_at=t_old_rst.timestamp(), limit=10000, now=t_pre.timestamp())
        orig_upd2 = ddb2.update_item
        raced2 = [False]
        t_later_rst = datetime(2026, 12, 2, 12, 5, 0, tzinfo=timezone.utc)
        def race_on_ro_bc(**kw):
            if not raced2[0] and "provider_window_floor = :floor" in kw.get("UpdateExpression", ""):
                raced2[0] = True
                ddb2.update_item = orig_upd2
                try:
                    ds2.record_provider_quota("2026-12-02", remaining=8000, reset_at=t_new_rst.timestamp(), limit=10000, now=t_now.timestamp())
                finally:
                    ddb2.update_item = race_on_ro_bc
            return orig_upd2(**kw)
        ddb2.update_item = race_on_ro_bc
        out2 = ds2.record_provider_quota("2026-12-02", remaining=None, reset_at=t_later_rst.timestamp(), limit=10000, now=t_now.timestamp())
        self.assertTrue(raced2[0])
        self.assertEqual(float(out2.get("provider_reset_at") or 0), t_later_rst.timestamp(), f"P1-1(b): concurrent reset-only must retry and advance reset_at: {out2}")
        self.assertIsNone(out2.get("provider_remaining"), f"P1-1(b): concurrent reset-only must clear previous-window remaining: {out2}")

    def test_R15_r2_P1_4_failed_account_read_skips_uncapped_day_row_and_flush_reconciles(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore, QUOTA_ACCOUNT_KEY, QUOTA_PREFIX

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_drain = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_open_plus = datetime(2026, 12, 2, 13, 0, 1, tzinfo=timezone.utc)

        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            # (a) Failed account read (both retry attempts fail) + older reset-less remaining=0:
            #     MUST skip uncapped day-row write so cold admission at 13:00:01Z succeeds!
            st_a = mk()
            st_a.record_provider_embargo(t_open.timestamp(), remaining=0, reset_at=t_open.timestamp(), now=t_noon.timestamp(), observed_at=t_noon.timestamp(), remaining_until=t_open.timestamp())
            orig_gqa_a = st_a.get_quota_account
            fails_left = [2]
            def fail_two_reads():
                if fails_left[0] > 0:
                    fails_left[0] -= 1
                    raise RuntimeError("transient account read failure")
                return orig_gqa_a()
            st_a.get_quota_account = fail_two_reads
            ad_a = PitchApiLiveAdapter(client=object(), store=st_a, clock=lambda: t_drain, quota_reserve=3000, log=lambda _: None)
            try:
                ad_a._sync_quota_headers({"remaining": 0, "reset_seconds": None, "limit": 10000}, t_drain, received_at=t_pre, persist_embargo=True)
                self.assertEqual(fails_left[0], 0, f"P1-4(a,{label}): expected 2 read attempts")
                self.assertIsNone(st_a.get_state(f"{QUOTA_PREFIX}2026-12-02"), f"P1-4(a,{label}): failed account read must skip uncapped exhausted day-row write")
                self.assertEqual(ad_a._daily_paused_until, t_open, f"P1-4(a,{label}): local pause must be clamped to 13:00Z via flush")
                cold_a = PitchApiLiveAdapter(client=object(), store=st_a, clock=lambda: t_open_plus, quota_reserve=3000, log=lambda _: None)
                try:
                    self.assertTrue(cold_a._can_admit_call(t_open_plus, check_durable=True), f"P1-4(a,{label}): cold admission at 13:00:01Z must succeed!")
                finally:
                    cold_a.close()
            finally:
                ad_a.close()

            # (b) Concurrent cap race: account read initially returns None (read_ok=True), uncapped day row IS written,
            #     then concurrent writer commits 13:00Z cap on quota#account BEFORE _flush_pending_embargo() runs ->
            #     flush MUST reconcile quota#utc#2026-12-02 with provider_remaining_until=13:00Z so cold admission at 13:00:01Z succeeds!
            st_b = mk()
            orig_rpe_b = st_b.record_provider_embargo
            injected = [False]
            def inject_concurrent_cap(*a, **kw):
                if not injected[0]:
                    injected[0] = True
                    orig_rpe_b(t_open.timestamp(), remaining=0, reset_at=t_open.timestamp(), now=t_noon.timestamp(), observed_at=t_noon.timestamp(), remaining_until=t_open.timestamp())
                return orig_rpe_b(*a, **kw)
            st_b.record_provider_embargo = inject_concurrent_cap
            ad_b = PitchApiLiveAdapter(client=object(), store=st_b, clock=lambda: t_drain, quota_reserve=3000, log=lambda _: None)
            try:
                ad_b._sync_quota_headers({"remaining": 0, "reset_seconds": None, "limit": 10000}, t_drain, received_at=t_pre, persist_embargo=True)
                self.assertTrue(injected[0])
                day_b = st_b.get_state(f"{QUOTA_PREFIX}2026-12-02") or {}
                self.assertEqual(float(day_b.get("provider_remaining_until") or 0), t_open.timestamp(), f"P1-4(b,{label}): flush must reconcile day row with remaining_until=13:00Z: {day_b}")
                self.assertEqual(ad_b._daily_paused_until, t_open)
                cold_b = PitchApiLiveAdapter(client=object(), store=st_b, clock=lambda: t_open_plus, quota_reserve=3000, log=lambda _: None)
                try:
                    self.assertTrue(cold_b._can_admit_call(t_open_plus, check_durable=True), f"P1-4(b,{label}): cold admission at 13:00:01Z must succeed after reconciliation!")
                finally:
                    cold_b.close()
            finally:
                ad_b.close()

    def test_pl52_pr370_codex_flush_pending_embargo_enforces_shared_deadline(self):
        """PR #370 Codex P2 (4793606436): _flush_pending_embargo must enforce max_wall_seconds across queued entries."""
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.pitchapi import PitchClient

        calls = []

        class SlowEmbargoStore:
            def record_provider_embargo(self, paused_until, **kwargs):
                calls.append(paused_until)
                time.sleep(0.02)
                return {"provider_paused_until": paused_until}

        ad = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b'{"data":{}}')),
            store=SlowEmbargoStore(),
            daily_budget=100,
            log=lambda _: None,
        )
        t_now = time.time()
        ad._pending_embargoes = [
            {
                "paused_until": t_now + 60 + i,
                "remaining": 0,
                "limit": 100,
                "reset_at": t_now + 60 + i,
                "now": t_now,
                "observed_at": t_now + i * 0.001,
                "remaining_until": t_now + 60 + i,
            }
            for i in range(10)
        ]

        # 1. Zero budget must stop immediately without performing any writes and retain all 10 entries.
        ad._flush_pending_embargo(max_attempts=2, retry_sleep=0.0, max_wall_seconds=0.0)
        self.assertEqual(len(calls), 0, f"PL-52: max_wall_seconds=0 must not perform writes, got {len(calls)}")
        self.assertEqual(len(ad._pending_embargoes), 10)

        # 2. 10ms shared budget with 20ms writes: after 1st write exceeds 10ms, must stop and retain remaining 9 entries!
        ad._flush_pending_embargo(max_attempts=2, retry_sleep=0.0, max_wall_seconds=0.01)
        self.assertEqual(len(calls), 1, f"PL-52: expected shared wall deadline to stop after 1 write, ran {len(calls)}")
        self.assertEqual(len(ad._pending_embargoes), 9, "PL-52: unprocessed embargoes must be retained in queue")
        self.assertEqual(ad._pending_embargoes[0]["paused_until"], t_now + 61)
        ad.close()

    def test_pl55_comp_tier_resolves_null_tier_domestic_leagues_via_power_tiers(self):
        """PL-55 (Audit P1-2): domestic PitchAPI leagues with core.competitions.tier IS NULL must rank Big-5 top flights=1, other tier-1=2, lower/women=3."""
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.pitchapi import PitchClient

        ad = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b'{"data":{}}')),
            log=lambda _: None,
        )
        try:
            # 1) Premier League / Ligue 1 with competition_tier=None -> MUST be tier 1 (Big-5 top flight)!
            epl = {"competition_key": "l_0epl01", "competition_kind": "league", "competition_country": "ENG", "competition_tier": None}
            l1 = {"competition_key": "l_0fra01", "competition_kind": "league", "competition_country": "FRA", "competition_tier": None}
            self.assertEqual(ad._stream_comp_tier(epl), 1, "PL-55: Premier League with tier=NULL must rank tier 1")
            self.assertEqual(ad._stream_comp_tier(l1), 1, "PL-55: Ligue 1 with tier=NULL must rank tier 1")

            # 2) Championship (l_4DWyTT) & Ligue 2 (l_0275VP) in power.TIERS with tier=None -> MUST stay tier 3 (lower division)!
            champ = {"competition_key": "l_4DWyTT", "competition_kind": "league", "competition_country": "ENG", "competition_tier": None}
            ligue2 = {"competition_key": "l_0275VP", "competition_kind": "league", "competition_country": "FRA", "competition_tier": None}
            self.assertEqual(ad._stream_comp_tier(champ), 3, "PL-55: Championship in power.TIERS must rank tier 3")
            self.assertEqual(ad._stream_comp_tier(ligue2), 3, "PL-55: Ligue 2 in power.TIERS must rank tier 3")

            # 3) Women's league (l_1SGwQT in power.WOMEN) with tier=None -> tier 3 (below Big-5 men's top flights)
            wsl = {"competition_key": "l_1SGwQT", "competition_kind": "league", "competition_country": "ENG", "competition_tier": None}
            self.assertEqual(ad._stream_comp_tier(wsl), 3, "PL-55: Women's league must not displace Big-5 men's top flights")

            # 4) Other tier-1 domestic league (Eredivisie) with tier=None -> tier 2
            eredivisie = {"competition_key": "l_0ned01", "competition_kind": "league", "competition_country": "NED", "competition_tier": None}
            self.assertEqual(ad._stream_comp_tier(eredivisie), 2, "PL-55: Other tier-1 domestic league must rank tier 2")

            # 5) Explicit core.competitions.tier=2 overrides default even if key not in power.TIERS
            explicit_t2 = {"competition_key": "l_0eng99", "competition_kind": "league", "competition_country": "ENG", "competition_tier": 2}
            self.assertEqual(ad._stream_comp_tier(explicit_t2), 3, "PL-55: explicit tier=2 must not be overridden")

            # 6) UCL / International stay tier 0; unknown/no key stays tier 3
            ucl = {"competition_key": "l_0bfbkO", "competition_kind": "cup", "competition_country": None, "competition_tier": None}
            unk = {"competition_key": None, "competition_kind": "league", "competition_country": "ENG", "competition_tier": None}
            self.assertEqual(ad._stream_comp_tier(ucl), 0)
            self.assertEqual(ad._stream_comp_tier(unk), 3)
        finally:
            ad.close()

    def test_pl57_deploy_rollover_requires_60s_future_margin_and_schedules_120s(self):
        """PL-57 (Audit P1-4): deploy.sh must NOT preserve a pending LiveRolloverAt < 60s in the future, and fresh rollovers schedule >= 110s ahead."""
        import re as _re
        import subprocess
        repo = ROOT.parent

        def _run_harness(prev_rollover, *, old_running=True):
            running_str = "arn:aws:ecs:us-east-2:123:task/vega-v2/old-10-running" if old_running else "None"
            harness = f'''
set -euo pipefail
STACK_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {{
  AWS_CODE="" AWS_ERROR="" AWS_OUT=""
  if [[ "$1 $2" == "cloudformation describe-stacks" ]]; then
    if [[ "$*" == *"ApiKeyExpires"* ]]; then AWS_OUT="9999999999"; return 0; fi
    if [[ "$*" == *"ImageTag"* ]]; then AWS_OUT="sameimg"; return 0; fi
    if [[ "$*" == *"LiveProvider"* ]]; then AWS_OUT="pitchapi"; return 0; fi
    if [[ "$*" == *"LiveExposure"* ]]; then AWS_OUT="off"; return 0; fi
    if [[ "$*" == *"LivePollInterval"* ]]; then AWS_OUT="10"; return 0; fi
    if [[ "$*" == *"LiveMaxRpm"* ]]; then AWS_OUT="50"; return 0; fi
    if [[ "$*" == *"LiveDailyBudget"* ]]; then AWS_OUT="4000"; return 0; fi
    if [[ "$*" == *"LiveQuotaReserve"* ]]; then AWS_OUT="3000"; return 0; fi
    if [[ "$*" == *"LiveStream"* ]]; then AWS_OUT="auto"; return 0; fi
    if [[ "$*" == *"LiveRolloverAt"* ]]; then AWS_OUT="{prev_rollover}"; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; return 0; fi
    return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    if [[ "$*" == *"STOPPED"* ]]; then AWS_OUT="None"; return 0; fi
    AWS_OUT="{running_str}"; return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    AWS_OUT='{{"tasks":[{{"taskArn":"arn:aws:ecs:us-east-2:123:task/vega-v2/old-10-running","taskDefinitionArn":"arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10","lastStatus":"RUNNING"}}],"failures":[]}}'
    return 0
  fi
  return 0
}}
prebuilt_package() {{ echo "/tmp/live-fake.zip"; return 0; }}
upload_release() {{ :; }}
wait_live_ingestor_stopped() {{ :; }}
stack() {{ STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }}
IMAGE=sameimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\\(\\) \\{{/,/^\\}}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\\(\\) \\{{/,/^\\}}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\\(\\) \\{{/,/^\\}}/' infra/aws/deploy.sh)"
deploy_live_stack
'''
            return subprocess.run(["bash", "-c", harness], cwd=repo, capture_output=True, text=True, timeout=15)

        # 1) Pending rollover only 15s ahead with old task running -> MUST NOT preserve the risky +15s timestamp;
        #    MUST schedule a fresh rollover >= 110s ahead!
        t0 = datetime.now(timezone.utc)
        near_rollover = (t0 + timedelta(seconds=15)).strftime("%Y-%m-%dT%H:%M:%S")
        r_near = _run_harness(near_rollover, old_running=True)
        self.assertEqual(r_near.returncode, 0, r_near.stdout + r_near.stderr)
        self.assertNotIn(f"LiveRolloverAt={near_rollover}", r_near.stdout, f"PL-57: <60s rollover must not be preserved:\n{r_near.stdout}")
        m = _re.search(r"LiveRolloverAt=(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})", r_near.stdout)
        self.assertIsNotNone(m, r_near.stdout)
        sched_dt = datetime.fromisoformat(m.group(1)).replace(tzinfo=timezone.utc)
        self.assertGreaterEqual((sched_dt - t0).total_seconds(), 110.0, f"PL-57: fresh rollover must be >= 110s ahead, got {(sched_dt - t0).total_seconds():.1f}s")

        # 2) Pending rollover 75s ahead (>= 60s margin) -> MUST still be preserved!
        safe_rollover = (datetime.now(timezone.utc) + timedelta(seconds=75)).strftime("%Y-%m-%dT%H:%M:%S")
        r_safe = _run_harness(safe_rollover, old_running=True)
        self.assertEqual(r_safe.returncode, 0, r_safe.stdout + r_safe.stderr)
        self.assertIn(f"LiveRolloverAt={safe_rollover}", r_safe.stdout, f"PL-57: >=60s rollover must be preserved:\n{r_safe.stdout}")

    def test_pl58_resetless_retryless_daily_quota_429_does_not_bypass_acct_read_guard(self):
        """PL-58 (Audit P2): reset-less & Retry-After-less 429 DAILY_QUOTA_EXCEEDED must not synthesize midnight remaining_until or bypass acct-read fail-closed guard."""
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.pitchapi import PitchClient, PitchError

        day_writes = []
        embargo_writes = []

        class FailingAcctReadStore:
            def get_state(self, key):
                if key == "quota#account":
                    raise RuntimeError("transient ddb read failure")
                return None
            def record_provider_quota(self, day, **kwargs):
                day_writes.append((day, kwargs))
                return {"provider_remaining": kwargs.get("remaining"), "provider_remaining_until": kwargs.get("remaining_until")}
            def record_provider_embargo(self, paused_until, **kwargs):
                embargo_writes.append((paused_until, kwargs))
                return {"provider_paused_until": paused_until}

        now = datetime(2026, 12, 5, 14, 0, 0, tzinfo=timezone.utc)
        ad = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b'{"data":{}}')),
            store=FailingAcctReadStore(),
            clock=lambda: now,
            daily_budget=4000,
            quota_reserve=3000,
            log=lambda _: None,
        )
        try:
            err = PitchError(
                "DAILY_QUOTA_EXCEEDED",
                status=429,
                retry_after=None,
                quota={"remaining": 0, "limit": 4000, "reset_seconds": None},
            )
            from types import SimpleNamespace
            ad._handle_fetch_error(SimpleNamespace(key="m_pl58"), err, now, received_at=now)
            # Because BOTH X-Quota-Reset AND Retry-After are absent AND quota#account read failed,
            # _sync_quota_headers MUST skip writing an uncapped/synthesized midnight remaining_until day row!
            self.assertEqual(day_writes, [], f"PL-58: reset-less & Retry-After-less 429 must not bypass acct_read_ok guard with synthesized midnight remaining_until: {day_writes}")
            self.assertEqual(len(embargo_writes), 1, f"PL-58: account embargo must still be queued/flushed: {embargo_writes}")
            self.assertIsNone(embargo_writes[0][1].get("remaining_until"), f"PL-58: dq_rem_until must remain None without explicit retry: {embargo_writes}")
        finally:
            ad.close()

    def test_pl61_stop_streams_lingering_open_thread_does_not_trigger_global_embargo(self):
        """PL-61 (Audit P2): an already-open stream reader thread that outlives STREAM_JOIN_SECONDS must NOT trigger a 10s global embargo on close()."""
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.stream import StreamSlot
        from vega.pitchapi import PitchClient

        embargoes = []
        now = datetime(2026, 12, 5, 19, 0, 0, tzinfo=timezone.utc)

        class TrackingStore:
            def record_provider_embargo(self, paused_until, **kwargs):
                embargoes.append((paused_until, kwargs))
                return {"provider_paused_until": paused_until}

        ad = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b'{"data":{}}')),
            store=TrackingStore(),
            clock=lambda: now,
            log=lambda _: None,
        )
        release_ev = threading.Event()
        try:
            def _slow_open_reader():
                release_ev.wait(timeout=5.0)

            t = threading.Thread(target=_slow_open_reader, daemon=True)
            t.start()
            slot = StreamSlot(1, "m_open1", "m_open1", {"home_canon": 1, "away_canon": 2}, now)
            slot.state = "open"
            slot.thread = t
            ad._streams["m_open1"] = slot
            ad._stream_threads.append(t)

            ad.close(drain_timeout=0.05)
            self.assertEqual(embargoes, [], f"PL-61: already-open lingering stream thread must NOT trigger a 10s global embargo: {embargoes}")
        finally:
            release_ev.set()

    def test_pl63a_pitchapi_429_stream_capacity_regex_precision(self):
        """PL-63a (Audit P2): 429 stream-capacity regex must not match bare 'open stream' without capacity qualifier and must catch 'concurrent stream rate limit exceeded'."""
        from vega.pitchapi import _stream_refusal

        # 1) Bare 'open stream' / 'active stream' without capacity wording -> RATE_LIMIT_EXCEEDED (not STREAM_CAPACITY_EXCEEDED)
        e_bare = _stream_refusal(429, {}, b'{"error": {"message": "Temporary backoff on active stream, retry soon"}}')
        self.assertEqual(e_bare.code, "RATE_LIMIT_EXCEEDED", f"PL-63a: bare 'active stream' must not be STREAM_CAPACITY_EXCEEDED: {e_bare.code}")

        # 2) Genuine 'Maximum 8 concurrent streams reached' -> STREAM_CAPACITY_EXCEEDED
        e_cap = _stream_refusal(429, {}, b'{"error": {"message": "Maximum 8 concurrent streams reached"}}')
        self.assertEqual(e_cap.code, "STREAM_CAPACITY_EXCEEDED")

        # 3) 'Concurrent stream rate limit exceeded' -> STREAM_CAPACITY_EXCEEDED (not suppressed by generic 'rate limit')
        e_combo = _stream_refusal(429, {}, b'{"error": {"message": "Concurrent stream rate limit exceeded"}}')
        self.assertEqual(e_combo.code, "STREAM_CAPACITY_EXCEEDED", f"PL-63a: 'Concurrent stream rate limit exceeded' must be STREAM_CAPACITY_EXCEEDED: {e_combo.code}")

        # 4) Explicit request rate limit mentioning streams -> RATE_LIMIT_EXCEEDED
        e_req = _stream_refusal(429, {}, b'{"error": {"message": "Too many requests per minute on live streams"}}')
        self.assertEqual(e_req.code, "RATE_LIMIT_EXCEEDED")

        # 5) Auditor R1 P2-4: 'Upstream rate limit on 8 concurrent streams' & bare 'Live stream rate limit exceeded' -> RATE_LIMIT_EXCEEDED!
        e_upstream = _stream_refusal(429, {}, b'{"error": {"message": "Upstream rate limit on 8 concurrent streams"}}')
        self.assertEqual(e_upstream.code, "RATE_LIMIT_EXCEEDED", f"PL-63a: 'Upstream rate limit' must stay RATE_LIMIT_EXCEEDED: {e_upstream.code}")
        e_live_rl = _stream_refusal(429, {}, b'{"error": {"message": "Live stream rate limit exceeded"}}')
        self.assertEqual(e_live_rl.code, "RATE_LIMIT_EXCEEDED", f"PL-63a: bare 'Live stream rate limit exceeded' must stay RATE_LIMIT_EXCEEDED: {e_live_rl.code}")

    def test_auditor_r1_pl60_main_wiring_and_pl62_post_lease_abort_and_pl59_monotonic(self):
        """Auditor R1 P1/P2: ScheduleGuard/adapter coerce print -> safe_log, _release_post_lease_abort logs rollover_lease_unresolved, and ROLLOVER_GRACE_DEFAULT >= 240s."""
        import io
        from contextlib import redirect_stdout
        from vega.live import ingestor as ing_mod
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import safe_log
        from vega.pitchapi import PitchClient

        # 1) P1 (PL-60): ScheduleGuard & PitchApiLiveAdapter.set_context must coerce print -> safe_log
        sg = ing_mod.ScheduleGuard("", log=print)
        self.assertIs(sg.log, safe_log)
        ad = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b"{}")))
        try:
            ad.set_context(log=print)
            self.assertIs(ad.log, safe_log)
        finally:
            ad.close()

        # 2) P2-2 (PL-62): post-lease abort where release_lease fails and get_state cannot confirm non-ownership
        #    MUST log outcome=rollover_lease_unresolved (never silent exit 1)!
        class PostLeaseAbortFailStore:
            def lease(self, key, owner, until, now, **kw):
                return True
            def release_lease(self, key, owner, **kw):
                raise RuntimeError("ddb_release_timeout")
            def get_state(self, key):
                raise RuntimeError("ddb_read_timeout")
            def clear_rollover_ready(self, owner, **kw):
                return True

        class AbortGuard:
            schedule_name = "s"
            last_observed_td_id = "td:2"
            _initial_td_id = "td:2"
            def __init__(self):
                self.calls = 0
            def check(self, now):
                self.calls += 1
                if self.calls == 1:
                    return None
                return "task_def_changed"

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = ing_mod.main(
                ["--once"],
                env={
                    "V2_LIVE_PROVIDER": "replay",
                    "V2_LIVE_STATE_TABLE": "s",
                    "V2_LIVE_EVENTS_TABLE": "e",
                    "V2_LIVE_STATS_TABLE": "t",
                    "V2_LIVE_SCHEDULE_NAME": "s",
                    "V2_LIVE_WAIT_ROLLOVER": "1",
                    "V2_LIVE_ROLLOVER_WAIT_SECONDS": "1",
                    "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
                },
                store_factory=lambda _: PostLeaseAbortFailStore(),
                schedule_guard_factory=lambda _: AbortGuard(),
            )
        self.assertEqual(rc, 1)
        self.assertIn("outcome=rollover_lease_unresolved", buf.getvalue(), f"PL-62: silent exit 1 on post-lease release failure: {buf.getvalue()!r}")

        # 3) P2-5 (PL-57): ROLLOVER_GRACE_DEFAULT >= 240.0
        self.assertGreaterEqual(ing_mod.ROLLOVER_GRACE_DEFAULT, 240.0)


if __name__ == "__main__":
    unittest.main()
