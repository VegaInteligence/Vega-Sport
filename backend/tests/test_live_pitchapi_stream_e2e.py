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
STREAM_DSN = urlparse(DSN)._replace(path="/vega_v2_live_stream_test").geturl() if DSN else None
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
        active = {"status": "in_play", "provider_match": "m_cfg001", "kickoff_at": _iso(base)}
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
                rig.ing.step()
            self.assertEqual(rig.srv.count(stream=True), 1)
            self.assertEqual(rig.srv.count(stream=False), 2)
            clock["now"] = base + timedelta(seconds=300)
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: rig.srv.count(stream=True) == 2 and not rig.adapter._streams))
            self.assertGreaterEqual(rig.adapter._stream_embargo_until, base + timedelta(seconds=660))
            for seconds in (540, 570, 600, 630):
                clock["now"] = base + timedelta(seconds=seconds)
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


if __name__ == "__main__":
    unittest.main()
