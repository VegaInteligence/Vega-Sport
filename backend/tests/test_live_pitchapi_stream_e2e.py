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

    # --- Track D Round 2 failing-first E2E tests (R1-P1-1..R1-P1-7 & R1-P2-1..R1-P2-8) --------------------------------

    def test_R2_P1_1_staged_rest_confirmation_and_self_heal_sync_open_slot_generation(self):
        base, key = _utc(), "m_r2p11a"
        self._seed([(211, key, base - timedelta(minutes=30), "in_play")])
        rig = self._rig(clock=lambda: base)
        goal_evt = threading.Event()
        events_100 = [
            {"id": f"e{i:03d}", "type": "yellow_card", "minute": (i % 45) + 1, "period": "first_half", "team": "t_strh01", "player_name": f"P{i}"}
            for i in range(100)
        ]

        def feed(wire):
            wire.frame({"data": _doc(key, home=0, minute=30, fetched_at=base)})
            if goal_evt.wait(4):
                wire.frame({"data": _doc(key, home=1, minute=35, events=[*events_100, _goal(35)], fetched_at=base + timedelta(seconds=20))})
                wire.hold(seconds=5)

        rig.srv.add(key, feed)
        try:
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("revision") == 1))
            old_gen = self._state(rig, key)["generation"]
            self.assertEqual(rig.adapter._streams[key].generation, old_gen)

            # Quiet REST confirmation commits 100 changed events -> needs_staging() bumps generation G -> G+1!
            st_cur = self._state(rig, key)
            rest_doc = _doc(key, home=0, minute=33, events=events_100, fetched_at=base + timedelta(seconds=10))
            rest_snap = rig.adapter._process_fetch_result(
                rig.ing._fixture_of(st_cur),
                type("R", (), {"data": rest_doc, "quota": None})(),
                base + timedelta(seconds=10),
            )
            rig.ing._on_rest_result(st_cur, rest_snap, None, {"via": "rest", "received_at": base + timedelta(seconds=10)})
            new_gen = self._state(rig, key)["generation"]
            self.assertGreater(new_gen, old_gen, "REST 100-event write must stage and bump generation")
            self.assertEqual(rig.adapter._streams[key].generation, new_gen, "R1-P1-1: open SSE slot.generation must sync after staged REST write")

            # Next SSE 1-0 goal MUST commit cleanly instead of being dropped!
            goal_evt.set()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("home_score") == 1))
            self.assertIn(key, rig.adapter._streams, "R1-P1-1: healthy stream must stay open")

            # Cross-partition guard: sync_slot_generation with wrong match or stale prev_gen must NOT touch slot!
            rig.adapter.sync_slot_generation(key, "m_other9", new_gen, new_gen + 5)
            rig.adapter.sync_slot_generation(key, key, old_gen, new_gen + 9)
            self.assertEqual(rig.adapter._streams[key].generation, new_gen)

            # _self_heal_staging() bumping generation must ALSO sync open SSE slot.generation!
            st_stage = self._state(rig, key)
            st_stage["staging"] = True
            st_stage["staging_generation"] = new_gen + 1
            rig.store.tables["state"][key] = dict(st_stage)
            rig.ing._states_cache[key] = dict(st_stage)
            self.assertTrue(rig.ing._self_heal_staging(st_stage, base + timedelta(seconds=30)))
            healed_gen = self._state(rig, key)["generation"]
            self.assertGreater(healed_gen, new_gen)
            self.assertEqual(rig.adapter._streams[key].generation, healed_gen, "R1-P1-1: _self_heal_staging must sync open SSE slot.generation")
        finally:
            goal_evt.set()
            rig.adapter.close()

    def test_R2_P1_2_heartbeat_lost_arbitrates_queued_mailbox_goal(self):
        base, key = _utc(), "m_r2p12a"
        self._seed([(212, key, base - timedelta(minutes=25), "in_play")])
        rig = self._rig(clock=lambda: base)
        rig.srv.add(key, lambda w: (w.frame({"data": _doc(key, home=0, minute=25, fetched_at=base)}), w.hold(seconds=10)))
        try:
            rig.ing.step()
            self.assertTrue(self._pump(rig, lambda: self._state(rig, key).get("revision") == 1))
            slot = rig.adapter._streams[key]
            # Queue a 2nd goal frame in the mailbox while last_byte appears older than idle_limit!
            rig.adapter._mailbox.frame(
                slot,
                {"data": _doc(key, home=1, minute=26, events=[_goal(26)], fetched_at=base + timedelta(seconds=5))},
                base + timedelta(seconds=5),
                time.monotonic(),
            )
            slot.last_byte = time.monotonic() - 1000.0
            # _check_stream_health MUST arbitrate under mailbox lock and defer heartbeat_lost while unread goal waits!
            rig.adapter._check_stream_health(base + timedelta(seconds=6), None)
            self.assertIn(key, rig.adapter._streams, "R1-P1-2: heartbeat_lost must NOT kill stream while queued goal awaits drain")
            self.assertFalse(slot.stop.is_set())
            # Draining service_streams now commits the queued 1-0 goal!
            rig.ing._service_streams(base + timedelta(seconds=6))
            self.assertEqual(self._state(rig, key).get("home_score"), 1, "R1-P1-2: queued 1-0 goal must commit")
        finally:
            rig.adapter.close()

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

    def test_R2_P1_4_contact_throttle_preserves_weather_delayed_live_contact_at_3h(self):
        base, key = _utc(), "m_r2p14a"
        ko = base - timedelta(hours=3, minutes=5)  # past 3h MATCH_SPAN, inside 4.5h MAX_LIVE_SPAN!
        self._seed([(214, key, ko, "in_play")])
        now_t = base
        rig = self._rig(clock=lambda: now_t)
        try:
            rig.ing._renew_ingestor_lease(initial=True)
            rig.ing.track(now_t)
            st = self._state(rig, key)
            # Simulate: last_contact_at persisted 5s ago, but last_live_contact_at is 40m old (outside 30m weather window)!
            st["status"] = "in_play"
            st["revision"] = 5
            st["last_fetched_at"] = _iso(now_t - timedelta(seconds=10))
            st["last_contact_at"] = _iso(now_t - timedelta(seconds=5))
            st["last_live_contact_at"] = _iso(now_t - timedelta(minutes=40))
            rig.store.tables["state"][key] = dict(st)
            rig.ing._states_cache[key] = dict(st)
            rig.ing._last_contact_persisted_at[key] = now_t - timedelta(seconds=5)
            rig.ing._last_live_contact_persisted_at[key] = now_t - timedelta(minutes=40)

            # Duplicate live=true SSE frame arrives: MUST NOT throttle away last_live_contact_at!
            ok = rig.ing._persist_watermarks(
                st,
                {"last_contact_at": _iso(now_t), "last_live_contact_at": _iso(now_t)},
                now_t,
                throttle_contact=True,
            )
            self.assertTrue(ok)
            persisted = rig.store.get_state(key)
            self.assertEqual(persisted["last_live_contact_at"], _iso(now_t), "R1-P1-4: stale last_live_contact_at must NOT be throttled")
            self.assertTrue(rig.ing._needs_polling(persisted, now_t), "R1-P1-4: weather-delayed live match at 3h05 must stay active (4.5h span)")

            # When both WERE persisted 3s ago, throttling skips DynamoDB write BUT still updates in-memory state/_states_cache!
            t2 = now_t + timedelta(seconds=3)
            touches = []
            orig_touch = rig.store.touch_watermarks
            rig.store.touch_watermarks = lambda *a, **kw: (touches.append(a), orig_touch(*a, **kw))[1]
            self.assertTrue(rig.ing._persist_watermarks(st, {"last_contact_at": _iso(t2), "last_live_contact_at": _iso(t2)}, t2, throttle_contact=True))
            self.assertEqual(touches, [], "within 15s of fresh contact+live_contact, durable touch should be throttled")
            self.assertEqual(rig.ing._states_cache[key]["last_live_contact_at"], _iso(t2), "R1-P1-4: in-memory state must still advance")
        finally:
            rig.adapter.close()

    def test_R2_P1_5_prewarm_survives_kickoff_503_retries_at_ko_uses_non_priority_rpm_and_0s_preempt(self):
        base = _utc()
        ko = base + timedelta(seconds=30)
        clock = {"now": base}
        self._seed([
            (215, "m_pw0001", ko, "not_started"),
            (216, "m_pw0002", ko, "not_started"),
            (217, "m_pw0003", base - timedelta(minutes=10), "in_play"),
        ])
        rig = self._rig(clock=lambda: clock["now"], max_streams=2, max_rpm=5)
        rig.adapter._stream_supported = True
        rig.srv.add("m_pw0001", lambda w: (w.frame({"data": _doc("m_pw0001", status="not_started", live=False, minute=None, fetched_at=clock["now"])}), w.hold(seconds=10)))
        rig.srv.add("m_pw0002", ("refuse", 503, "LIVE_UNAVAILABLE", {}), lambda w: (
            w.frame({"data": _doc("m_pw0002", status="started", minute=1, fetched_at=ko)}),
            w.hold(seconds=10),
        ))
        rig.srv.add("m_pw0003", lambda w: (w.frame({"data": _doc("m_pw0003", status="started", minute=10, fetched_at=clock["now"])}), w.hold(seconds=10)))
        rig.srv.rest["m_pw0002"] = lambda _: _doc("m_pw0002", status="not_started", live=False, minute=None, fetched_at=clock["now"])
        rig.srv.rest["m_pw0003"] = lambda _: _doc("m_pw0003", status="started", minute=10, fetched_at=clock["now"])
        try:
            rig.ing._renew_ingestor_lease(initial=True)
            rig.ing.track(base)
            st1 = self._state(rig, "m_pw0001")
            st2 = self._state(rig, "m_pw0002")
            st3 = self._state(rig, "m_pw0003")
            # 1. Pre-warm m_pw0001 & m_pw0002 at T-30s (m_pw0001 opens; m_pw0002 gets 503 -> retry at ko).
            self.assertEqual(rig.adapter.sync_streams([(st1, rig.ing._fixture_of(st1)), (st2, rig.ing._fixture_of(st2))], base), 2)
            self.assertTrue(self._pump(rig, lambda: "m_pw0001" in rig.adapter._streams and rig.adapter._streams["m_pw0001"].state == "open" and "m_pw0002" not in rig.adapter._streams))
            # 2. At exact kickoff T = ko: m_pw0001 MUST STAY OPEN (NOT killed not_eligible!) AND m_pw0002 MUST RETRY ONCE!
            clock["now"] = ko
            opened_at_ko = rig.adapter.sync_streams([(st1, rig.ing._fixture_of(st1)), (st2, rig.ing._fixture_of(st2))], ko)
            self.assertIn("m_pw0001", rig.adapter._streams, "R1-P1-5: established pre-warm stream must NOT be killed at T=0 kickoff")
            self.assertEqual(opened_at_ko, 1, "R1-P1-5: pre-kickoff 503 must retry once at exact kickoff T=0")
            self.assertTrue(self._pump(rig, lambda: "m_pw0002" in rig.adapter._streams and rig.adapter._streams["m_pw0002"].state == "open"))

            # 3. Active in_play m_pw0003 preempts scheduled pre-warm m_pw0001 with 0 s hold hysteresis!
            clock["now"] = ko + timedelta(seconds=1)
            opened_preempt = rig.adapter.sync_streams(
                [(st1, rig.ing._fixture_of(st1)), (st2, rig.ing._fixture_of(st2)), (st3, rig.ing._fixture_of(st3))],
                clock["now"],
            )
            self.assertEqual(opened_preempt, 1, "R1-P1-5: active in_play must preempt scheduled pre-warm with 0s hold")
            self.assertIn("m_pw0003", rig.adapter._streams)
            self.assertNotIn("m_pw0001", rig.adapter._streams)
            # Closing unstarted scheduled pre-warm m_pw0001 must NOT block immediate REST kickoff probe via _match_last_poll!
            self.assertIsNone(rig.adapter._match_last_poll.get("m_pw0001"), "R1-P1-5: closing unstarted pre-warm must not delay REST kickoff probe")

            # 4. Scheduled pre-warm respects reserved_rpm (non_priority_cap) and debits priority=False!
            rig.adapter._non_priority_dispatch_times.clear()
            rig.adapter._dispatch_times.clear()
            st_extra = {**st1, "match": "m_pw0009", "provider_match": "m_pw0009", "status": "scheduled", "kickoff_at": _iso(clock["now"] + timedelta(seconds=20))}
            fx_extra = rig.ing._fixture_of(st_extra)
            # max_rpm=5, reserved_rpm=5 -> non_priority_cap=0 -> pre-warm MUST be denied while reserving RPM for active matches!
            rig.adapter._end_stream("m_pw0002", "not_eligible", clock["now"], retry=False)
            self.assertEqual(rig.adapter.sync_streams([(st_extra, fx_extra)], clock["now"], reserved_rpm=5), 0, "R1-P1-5: pre-warm must not steal reserved Tier-1 RPM")
        finally:
            rig.adapter.close()

    def test_R2_P1_6_subsecond_iso_monotonicity_dynamo_cas_and_failed_watermark_meta(self):
        from vega.live.store import DynamoStore, MemoryStore

        # 1. MemoryStore.touch_watermarks compares parsed timestamps (sub-second .500000Z > whole-second Z)!
        ms = MemoryStore()
        ms.tables["state"]["m_sub001"] = {"match": "m_sub001", "revision": 2, "last_fetched_at": "2026-12-02T23:59:59Z"}
        ok = ms.touch_watermarks(
            "m_sub001",
            {"last_fetched_at": "2026-12-02T23:59:59.500000Z"},
            prev_last_fetched_at="2026-12-02T23:59:59Z",
            prev_revision=2,
        )
        self.assertTrue(ok)
        self.assertEqual(
            ms.get_state("m_sub001")["last_fetched_at"],
            "2026-12-02T23:59:59.500000Z",
            "R1-P1-6: MemoryStore must compare parsed timestamps, not ASCII '.' < 'Z'",
        )
        # Stale CAS prev_last_fetched_at fails closed!
        self.assertFalse(ms.touch_watermarks("m_sub001", {"last_fetched_at": "2026-12-03T00:00:00Z"}, prev_last_fetched_at="2026-12-02T23:59:59Z", prev_revision=2))

        # 2. DynamoStore.touch_watermarks uses CAS equality (NEVER string <= on last_fetched_at)!
        captured = []
        class FakeDdbClient:
            def update_item(self, **kw):
                captured.append(kw)
                return {}
        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FakeDdbClient())
        self.assertTrue(ds.touch_watermarks(
            "m_sub001",
            {"last_fetched_at": "2026-12-02T23:59:59.500000Z"},
            prev_last_fetched_at="2026-12-02T23:59:59Z",
            prev_revision=2,
        ))
        cond = captured[0]["ConditionExpression"]
        self.assertNotIn("<=", cond, f"R1-P1-6: DynamoStore must NOT use string <= on ISO timestamps: {cond}")
        self.assertIn("= :plf", cond, f"R1-P1-6: DynamoStore must use CAS equality on prev_last_fetched_at: {cond}")
        self.assertIn("revision = :prev_rev", cond, f"R1-P1-6: DynamoStore must check prev_revision: {cond}")

        # 3. _apply_snapshot returning False from _persist_watermarks sets fresh_accepted=False & match_fence_deferred=True!
        base, key = _utc(), "m_r2p16a"
        self._seed([(2160, key, base - timedelta(minutes=20), "in_play")])
        rig = self._rig(clock=lambda: base)
        try:
            rig.ing._renew_ingestor_lease(initial=True)
            rig.ing.track(base)
            st = self._state(rig, key)
            snap1 = rig.adapter._process_fetch_result(rig.ing._fixture_of(st), type("R", (), {"data": _doc(key, home=0, minute=20, fetched_at=base), "quota": None})(), base)
            rig.ing._apply_snapshot(st, snap1, base, via_stream=True)
            # Now force touch_watermarks to fail on a no-op newer-timestamp frame!
            rig.store.touch_watermarks = lambda *a, **kw: False
            meta = {"via": "stream"}
            snap2 = rig.adapter._process_fetch_result(rig.ing._fixture_of(st), type("R", (), {"data": _doc(key, home=0, minute=20, fetched_at=base + timedelta(seconds=5)), "quota": None})(), base + timedelta(seconds=5))
            rig.ing._apply_snapshot(st, snap2, base + timedelta(seconds=5), via_stream=True, meta=meta)
            self.assertFalse(meta.get("fresh_accepted"), "R1-P1-6: failed watermark write must NOT mark fresh_accepted=True")
            self.assertTrue(meta.get("match_fence_deferred"), "R1-P1-6: failed watermark write must set match_fence_deferred=True")
        finally:
            rig.adapter.close()

    def test_R2_P1_7_rollover_pass1_single_deploy_and_list_tasks_warning(self):
        import subprocess
        repo = ROOT.parent
        ing_src = (repo / "backend/vega/live/ingestor.py").read_text()
        self.assertIn('environ.get("V2_LIVE_ROLLOVER_WAIT_SECONDS", "90")', ing_src, "R1-P1-7: rollover wait default must be 90s")

        # 1. When task-def params/ImageTag change while RUNNING -> schedules LiveRolloverAt in PASS 1 (single stack call)!
        pass1_harness = r'''
set -euo pipefail
STACK_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {
  AWS_CODE="" AWS_ERROR="" AWS_OUT=""
  if [[ "$1 $2" == "cloudformation describe-stacks" ]]; then
    if [[ "$*" == *"ApiKeyExpires"* ]]; then AWS_OUT="9999999999"; return 0; fi
    if [[ "$*" == *"LiveProvider"* ]]; then AWS_OUT="pitchapi"; return 0; fi
    if [[ "$*" == *"ImageTag"* ]]; then AWS_OUT="oldimage"; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10"; return 0; fi
    AWS_OUT=""; return 0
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
IMAGE=newimage LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
echo "TOTAL_STACK_CALLS=$STACK_CALLS"
'''
        r1 = subprocess.run(["bash", "-c", pass1_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertIn("TOTAL_STACK_CALLS=1", r1.stdout, f"R1-P1-7: param/image rollover must happen in single Pass 1 deploy:\n{r1.stdout}")
        self.assertRegex(r1.stdout, r"STACK_CALL_1:.*LiveRolloverAt=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")

        # 2. When ecs list-tasks fails while prev_live_provider is non-empty -> fails closed BEFORE calling stack (R4-P1-2)!
        warn_harness = pass1_harness.replace(
            'AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/abc"\n    return 0',
            'AWS_CODE="AccessDeniedException"; AWS_OUT=""; return 1',
        )
        r2 = subprocess.run(["bash", "-c", warn_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(r2.returncode, 0, f"R4-P1-2: ecs list-tasks failure must fail closed; got rc={r2.returncode}")
        self.assertIn("could not be listed", r2.stderr.lower(), f"R4-P1-2: ecs list-tasks failure must explain abort on stderr; got {r2.stderr!r}")
        self.assertNotIn("STACK_CALL_1", r2.stdout)

    def test_R2_P2_1_duplicate_sse_does_not_cancel_rest_demotion(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamSlot

        base = _utc()
        ad1 = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: base, log=lambda _: None)
        try:
            fx1 = Fixture("m_p21a", base - timedelta(minutes=20), "H", "A")
            s1 = StreamSlot(1, "m_p21a", "m_p21a", fx1, base)
            s1.state = "open"
            s1.opened_at = base
            s1.frames = 1
            s1.fresh_frames = 1
            s1.last_document = ad1._process_fetch_result(fx1, type("R", (), {"data": _doc("m_p21a", home=0, minute=20, fetched_at=base), "quota": None})(), base)
            ad1._streams["m_p21a"] = s1
            conf = (s1.sid, s1.fresh_frames)
            s1.frames = 2
            rest_goal = ad1._process_fetch_result(fx1, type("R", (), {"data": _doc("m_p21a", home=1, minute=22, events=[_goal(22)], fetched_at=base + timedelta(seconds=10)), "quota": None})(), base + timedelta(seconds=10))
            ad1.record_rest_change("m_p21a", conf, rest_goal, base + timedelta(seconds=10))
            self.assertIsNotNone(s1.pending_confirmation, "R1-P2-1: duplicate SSE frame must NOT cancel REST demotion")
        finally:
            ad1.close()

    def test_R2_P2_2_crossing_midnight_inside_prepare_and_on_dispatch_debits_new_day(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchError

        t_pre = datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc)
        t_post = datetime(2026, 12, 3, 0, 0, 2, tzinfo=timezone.utc)
        clk2 = {"now": t_pre}
        st_day = MemoryStore()

        class DummyStreamClient:
            supports_streams = True
            def open_stream(self, ep):
                raise PitchError("STOPPED")
            def fetch(self, ep, timeout=8):
                return type("R", (), {"data": _doc("m_midp02", fetched_at=t_post), "quota": None})()

        ad2 = PitchApiLiveAdapter(client=DummyStreamClient(), store=st_day, clock=lambda: clk2["now"], daily_budget=100, log=lambda _: None)
        ad2._stream_supported = True
        try:
            ko2 = t_pre - timedelta(minutes=10)
            s_a = {"match": "m_midp01", "provider_match": "m_midp01", "status": "in_play", "kickoff_at": _iso(ko2)}
            def prepare_crosses_midnight(st):
                clk2["now"] = t_post
                return st
            self.assertEqual(ad2.sync_streams([(s_a, Fixture("m_midp01", ko2, "H", "A"))], t_pre, prepare=prepare_crosses_midnight), 1)
            self.assertIsNone(st_day.get_daily_quota("2026-12-02"), "R1-P2-2: sync_streams must debit post-prepare UTC day")
            self.assertEqual(st_day.get_daily_quota("2026-12-03")["live_calls"], 1)
            clk2["now"] = t_pre
            s_b = {"match": "m_midp02", "provider_match": "m_midp02", "status": "in_play", "kickoff_at": _iso(ko2)}
            def dispatch_crosses_midnight(st, _now):
                clk2["now"] = t_post
                return True
            ad2.poll_batch([(s_b, Fixture("m_midp02", ko2, "H", "A"))], t_pre, on_dispatch=dispatch_crosses_midnight)
            self.assertIsNone(st_day.get_daily_quota("2026-12-02"), "R1-P2-2: poll_batch must debit post-dispatch UTC day")
            self.assertEqual(st_day.get_daily_quota("2026-12-03")["live_calls"], 2)
        finally:
            ad2.close()

    def test_R2_P2_3_retired_open_stays_unacked_and_quota_merges_monotonically(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore
        from vega.pitchapi import PitchError

        base = _utc()
        st3 = MemoryStore()
        day3 = base.strftime("%Y-%m-%d")
        rst3 = int((base + timedelta(hours=2)).timestamp())
        st3.record_provider_quota(day3, remaining=3000, reset_at=rst3, limit=7500, now=base.timestamp())
        st3.record_provider_quota(day3, remaining=3001, reset_at=rst3, limit=7500, now=base.timestamp())
        self.assertEqual(st3.get_daily_quota(day3)["provider_remaining"], 3000, "R1-P2-3: out-of-order higher remaining in same window must not overwrite lower remaining")
        st3.record_provider_quota(day3, remaining=7499, reset_at=rst3 + 86400, limit=7500, now=base.timestamp())
        self.assertEqual(st3.get_daily_quota(day3)["provider_remaining"], 7499, "R1-P2-3: newer reset window must reset remaining upward")
        ddb_calls = []
        class FakeDdbQ:
            def update_item(self, **kw):
                ddb_calls.append(kw)
                return {"Attributes": {"match": {"S": f"quota#{day3}"}, "provider_remaining": {"N": "3000"}}}
        ds3 = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FakeDdbQ())
        ds3.record_provider_quota(day3, remaining=3000, reset_at=rst3, limit=7500, now=base.timestamp())
        self.assertIn("provider_remaining > :rem", ddb_calls[0].get("ConditionExpression", ""), "R1-P2-3: DynamoStore must guard provider_remaining monotonically")
        hold3, entered3 = threading.Event(), threading.Event()
        class SlowC3:
            supports_streams = True
            def open_stream(self, ep):
                entered3.set()
                hold3.wait(3.0)
                raise PitchError("STOPPED")
        ad3 = PitchApiLiveAdapter(client=SlowC3(), store=MemoryStore(), clock=lambda: base, log=lambda _: None)
        ad3._stream_supported = True
        try:
            ko3 = base - timedelta(minutes=5)
            ad3.sync_streams([({"match": "m_ret001", "provider_match": "m_ret001", "status": "in_play", "kickoff_at": _iso(ko3)}, Fixture("m_ret001", ko3, "H", "A"))], base)
            self.assertTrue(entered3.wait(2.0))
            ad3._end_stream("m_ret001", "open_timeout", base)
            self.assertEqual(ad3._inflight_unacked_calls(), 1, "R1-P2-3: retired connecting open must remain counted until resolved")
        finally:
            hold3.set()
            ad3.close()

    def test_R2_P2_4_big5_tier_strict_and_preemption_blocks_on_alive_victim(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamSlot
        from vega.pitchapi import PitchError

        base = _utc()
        hold4 = threading.Event()
        class StuckVictimClient:
            supports_streams = True
            def open_stream(self, ep):
                hold4.wait(3.0)
                raise PitchError("STOPPED")
        ad4 = PitchApiLiveAdapter(client=StuckVictimClient(), store=MemoryStore(), clock=lambda: base, max_streams=1, log=lambda _: None)
        ad4._stream_supported = True
        try:
            self.assertGreater(
                ad4._stream_comp_tier({"competition_country": "ENG", "competition_kind": "league", "competition_tier": None}),
                1,
                "R1-P2-4: Big-5 league with tier=None must not tie Premier League tier 1",
            )
            ko4 = base - timedelta(minutes=20)
            s_low = {"match": "m_vic001", "provider_match": "m_vic001", "status": "in_play", "core_status": "in_play", "kickoff_at": _iso(ko4), "competition_tier": 2, "competition_kind": "league", "competition_country": "POL"}
            s_ucl = {"match": "m_rep001", "provider_match": "m_rep001", "status": "in_play", "core_status": "in_play", "kickoff_at": _iso(ko4), "competition_tier": 1, "competition_kind": "international", "competition_country": "EUR", "competition_key": "l_0bfbkO"}
            fx_low, fx_ucl = Fixture("m_vic001", ko4, "H", "A"), Fixture("m_rep001", ko4, "H", "A")
            t_stuck = threading.Thread(target=lambda: hold4.wait(3.0), daemon=True)
            t_stuck.start()
            vslot = StreamSlot(1, "m_vic001", "m_vic001", fx_low, base - timedelta(seconds=200))
            vslot.state = "open"
            vslot.opened_at = base - timedelta(seconds=200)
            vslot.thread = t_stuck
            ad4._streams["m_vic001"] = vslot
            ad4._stream_threads.append(t_stuck)
            dispatched_rep = []
            opened4 = ad4.sync_streams([(s_low, fx_low), (s_ucl, fx_ucl)], base, on_dispatch=lambda st, _n: dispatched_rep.append(st["match"]) or True)
            self.assertEqual(opened4, 0, "R1-P2-4: must NOT launch replacement when victim thread is still alive at cap")
            self.assertEqual(dispatched_rep, [], "R1-P2-4: must NOT call on_dispatch/_admit_call if victim did not exit")
        finally:
            hold4.set()
            ad4.close()

    def test_R2_P2_5_P2_6_P2_7_handshake_done_regex_retry_clamp_and_windowed_storm(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamMailbox, StreamSlot, _error_of
        from vega.pitchapi import PitchError, _stream_refusal

        base = _utc()
        mb5 = StreamMailbox(threading.Event())
        s5 = StreamSlot(1, "m_fl0001", "m_fl0001", Fixture("m_fl0001", base, "H", "A"), base)
        mb5.control(s5, "failed", error=PitchError("PLAN_UPGRADE_REQUIRED", 403))
        self.assertFalse(mb5.stop_if_not_opened(s5), "R1-P2-5: stop_if_not_opened must NOT discard queued failed control notice")

        for generic_msg in ("Rate limit exceeded for stream requests per minute", "Too many requests to the stream endpoint"):
            e = _stream_refusal(429, {"Retry-After": "10"}, json.dumps({"error": {"code": "RATE_LIMIT_EXCEEDED", "message": generic_msg}}).encode())
            self.assertEqual(e.code, "RATE_LIMIT_EXCEEDED", f"R1-P2-6: misclassified generic 429: {generic_msg!r}")
        for huge in (1e308, float("inf"), float("nan")):
            err_huge = _error_of({"error": {"code": "STREAM_LIMIT_EXCEEDED", "retry_after": huge}})
            self.assertEqual(err_huge.code, "STREAM_CAPACITY_EXCEEDED")
            self.assertTrue(err_huge.retry_after is None or err_huge.retry_after <= 86400.0, f"R1-P2-6: unclamped retry_after={err_huge.retry_after}")

        ad7 = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: base, log=lambda _: None)
        try:
            for i in range(4):
                ad7._record_stream_storm_event(base + timedelta(seconds=i), is_error=True)
            ad7._record_stream_storm_event(base + timedelta(minutes=6), is_error=True)
            self.assertIsNone(ad7._stream_breaker_until, "R1-P2-7: consecutive errors >5m apart must be pruned by window")
            s7 = StreamSlot(1, "m_nff001", "m_nff001", Fixture("m_nff001", base, "H", "A"), base)
            s7.state = "open"
            s7.opened_at = base
            s7.opened_mono = time.monotonic() - 30.0
            ad7._streams["m_nff001"] = s7
            before_drops = len(ad7._stream_fast_drops)
            ad7._check_stream_health(base + timedelta(minutes=6, seconds=10), None)
            self.assertGreater(len(ad7._stream_fast_drops), before_drops, "R1-P2-7: no_first_frame must feed storm breaker")
        finally:
            ad7.close()

    def test_R2_P2_8_emf_overflow_shadow_broadcast_and_released_at(self):
        from vega.live import ingestor as ing_mod
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import INGESTOR, MemoryStore
        from vega.live.stream import StreamSlot

        base = _utc()
        st8 = MemoryStore()
        t_rel = base.timestamp()
        st8.lease(INGESTOR, "old-own", t_rel + 60.0, t_rel)
        self.assertTrue(st8.release_lease(INGESTOR, "old-own", now=t_rel + 10.0))
        self.assertEqual(st8.get_state(INGESTOR).get("released_at"), t_rel + 10.0, "R1-P2-8: release_lease must record released_at")
        logs8 = []
        ing8 = ing_mod.Ingestor(None, PitchApiLiveAdapter(client=object(), store=st8, clock=lambda: base, log=lambda _: None), st8, ing_mod.NoopPublisher(), clock=lambda: base, log=logs8.append)
        with patch.dict(os.environ, {"VEGA_EMF_METRICS": "1"}):
            ing8._publish_safe("m_shd001", [{"match": "m_shd001", "revision": 1}], committed_at=base)
        self.assertFalse(any("CommitToBroadcastMs" in l for l in logs8), f"R1-P2-8: NoopPublisher must not emit CommitToBroadcastMs: {logs8}")
        self._seed([(218, "m_ovf001", base - timedelta(minutes=20), "in_play"), (219, "m_ht0001", base - timedelta(minutes=50), "in_play")])
        rig8 = self._rig(clock=lambda: base, stream_mode="off")
        rig8.srv.rest["m_ovf001"] = lambda _: _doc("m_ovf001", status="started", minute=20, fetched_at=base)
        rig8.srv.rest["m_ht0001"] = lambda _: _doc("m_ht0001", status="halftime", minute=45, fetched_at=base)
        try:
            s_ht = StreamSlot(1, "m_ht0001", "m_ht0001", Fixture("m_ht0001", base - timedelta(minutes=50), "H", "A"), base)
            s_ht.state = "open"
            rig8.adapter._streams["m_ht0001"] = s_ht
            with patch.dict(os.environ, {"VEGA_EMF_METRICS": "1"}):
                rig8.ing.step()
            emf8 = [json.loads(l) for l in rig8.logs if l.startswith("{") and "OverflowRestMatches" in l]
            self.assertTrue(emf8, "expected OverflowRestMatches EMF")
            self.assertEqual(emf8[-1]["OverflowRestMatches"], 1, f"R1-P2-8: half_time open stream must not mask unstreamed in_play match: {emf8[-1]}")
        finally:
            rig8.adapter._streams.clear()
            rig8.adapter.close()

    # --- Track D Round 3 failing-first E2E tests (R2-P1-1..R2-P1-3 & R2-P2-1..R2-P2-7) --------------------------------

    def test_R3_P1_1_preemption_arbitrates_queued_live_goal_before_eviction(self):
        base = _utc()
        ko = base - timedelta(minutes=20)
        self._seed([(221, "m_r3v001", ko, "in_play"), (222, "m_r3u001", ko, "in_play")])
        rig = self._rig(clock=lambda: base, max_streams=1)
        rig.adapter._stream_supported = True
        rig.srv.add("m_r3v001", lambda w: (w.frame({"data": _doc("m_r3v001", home=0, minute=20, fetched_at=base)}), w.hold(seconds=10)))
        rig.srv.add("m_r3u001", lambda w: (w.frame({"data": _doc("m_r3u001", home=0, minute=20, fetched_at=base)}), w.hold(seconds=10)))
        try:
            rig.ing._renew_ingestor_lease(initial=True)
            rig.ing.track(base)
            s_low = {**self._state(rig, "m_r3v001"), "status": "in_play", "core_status": "in_play", "competition_tier": 2, "competition_kind": "league", "competition_country": "POL"}
            s_ucl = {**self._state(rig, "m_r3u001"), "status": "in_play", "core_status": "in_play", "competition_tier": 1, "competition_kind": "international", "competition_country": "EUR", "competition_key": "l_0bfbkO"}
            fx_low, fx_ucl = rig.ing._fixture_of(s_low), rig.ing._fixture_of(s_ucl)
            self.assertEqual(rig.adapter.sync_streams([(s_low, fx_low)], base), 1)
            self.assertTrue(self._pump(rig, lambda: self._state(rig, "m_r3v001").get("revision") == 1))
            vslot = rig.adapter._streams["m_r3v001"]
            vslot.opened_at = base - timedelta(seconds=200)
            # Queue an unread 1-0 live goal on the victim right before UCL attempts preemption!
            rig.adapter._mailbox.frame(
                vslot,
                {"data": _doc("m_r3v001", home=1, minute=25, events=[_goal(25)], fetched_at=base + timedelta(seconds=5))},
                base + timedelta(seconds=5),
                time.monotonic(),
            )
            opened = rig.adapter.sync_streams([(s_low, fx_low), (s_ucl, fx_ucl)], base + timedelta(seconds=6))
            self.assertEqual(opened, 0, "R2-P1-1: preemption must defer while victim has unread queued goal")
            self.assertIn("m_r3v001", rig.adapter._streams)
            rig.ing._service_streams(base + timedelta(seconds=6))
            self.assertEqual(self._state(rig, "m_r3v001").get("home_score"), 1, "R2-P1-1: queued victim goal must commit before eviction")
        finally:
            rig.adapter.close()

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

    def test_R3_P1_3_deploy_live_stack_fails_visibly_on_describe_stacks_error(self):
        import subprocess
        repo = ROOT.parent
        # Real AWS error (Throttling, NOT does not exist) on describe-stacks MUST fail closed with visible error!
        err_harness = r'''
set -euo pipefail
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {
  if [[ "$1 $2" == "cloudformation describe-stacks" ]]; then
    AWS_CODE="Throttling"
    AWS_ERROR="Rate exceeded"
    AWS_OUT=""
    return 1
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { echo "UNEXPECTED_STACK_CALL"; }
IMAGE=newimage LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
'''
        r_err = subprocess.run(["bash", "-c", err_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(r_err.returncode, 0, f"R2-P1-3: transient describe-stacks failure must NOT silently exit 0:\nstdout={r_err.stdout}\nstderr={r_err.stderr}")
        self.assertIn("Throttling", r_err.stderr)
        self.assertNotIn("UNEXPECTED_STACK_CALL", r_err.stdout)

        # First install ("does not exist") MUST proceed cleanly!
        first_harness = err_harness.replace('AWS_CODE="Throttling"', 'AWS_CODE="ValidationError"').replace('AWS_ERROR="Rate exceeded"', 'AWS_ERROR="Stack with id vega-v2-live does not exist"').replace('echo "UNEXPECTED_STACK_CALL"', 'echo "STACK_OK: $*"')
        r_first = subprocess.run(["bash", "-c", first_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertEqual(r_first.returncode, 0, r_first.stderr)
        self.assertIn("STACK_OK:", r_first.stdout)

    def test_R3_P2_1_prewarm_rpm_total_cap_bucket_late_503_and_dup_after_stream(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamSlot
        from vega.pitchapi import PitchError

        base = _utc()
        ko = base + timedelta(seconds=30)
        class DummyC:
            supports_streams = True
            def open_stream(self, ep):
                raise PitchError("STOPPED")
        ad = PitchApiLiveAdapter(client=DummyC(), store=MemoryStore(), clock=lambda: base, max_rpm=5, log=lambda _: None)
        ad._stream_supported = True
        try:
            # (a) 4 prior priority calls with max_rpm=5, reserved_rpm=3 -> non_priority_cap=2 -> pre-warm MUST NOT steal call #5!
            for _ in range(4):
                ad._dispatch_times.append(base.timestamp())
            st_pw = {"match": "m_r3pw01", "provider_match": "m_r3pw01", "status": "scheduled", "kickoff_at": _iso(ko)}
            self.assertEqual(ad.sync_streams([(st_pw, Fixture("m_r3pw01", ko, "H", "A"))], base, reserved_rpm=3), 0, "R2-P2-1a: pre-warm must check total _dispatch_times >= non_priority_cap")

            # (b) status=scheduled, core_status=in_play at T-30s MUST be bucket 2 (pre-warm), not bucket 1!
            st_pre_core = {"match": "m_r3pw02", "provider_match": "m_r3pw02", "status": "scheduled", "core_status": "in_play", "kickoff_at": _iso(ko)}
            self.assertEqual(ad._stream_activity_bucket(st_pre_core, base), 2, "R2-P2-1b: pre-kickoff core_status=in_play must stay bucket 2")

            # (c) Pre-warm 503 dispatched at T-5s and processed at T+1s MUST keep _prewarm_kickoff_retry!
            s_late = StreamSlot(1, "m_r3pw03", "m_r3pw03", Fixture("m_r3pw03", ko, "H", "A"), ko - timedelta(seconds=5))
            ad._stream_refused(s_late, PitchError("LIVE_UNAVAILABLE", 503), ko + timedelta(seconds=1))
            self.assertIn("m_r3pw03", ad._prewarm_kickoff_retry, "R2-P2-1c: late-arriving pre-kickoff 503 must preserve kickoff retry")

            # (d) Duplicate-only pre-warm (applied=1, last_document=None) MUST NOT set _match_last_poll in _after_stream()!
            s_dup = StreamSlot(2, "m_r3pw04", "m_r3pw04", Fixture("m_r3pw04", ko, "H", "A"), base)
            s_dup.applied = 1
            s_dup.last_document = None
            ad._after_stream(s_dup, ko)
            self.assertIsNone(ad._match_last_poll.get("m_r3pw04"), "R2-P2-1d: duplicate-only stream with last_document=None must not delay REST 15s")
        finally:
            ad.close()

    def test_R3_P2_2_contact_throttle_requires_durable_persisted_anchor(self):
        base, key = _utc(), "m_r3c001"
        self._seed([(223, key, base - timedelta(minutes=20), "in_play")])
        rig = self._rig(clock=lambda: base)
        try:
            rig.ing._renew_ingestor_lease(initial=True)
            rig.ing.track(base)
            st = self._state(rig, key)
            st["last_contact_at"] = _iso(base - timedelta(seconds=2))
            rig.ing._states_cache[key] = dict(st)
            # _last_contact_persisted_at is empty (e.g. fresh cache reload): MUST NOT throttle!
            rig.ing._last_contact_persisted_at.clear()
            touches = []
            orig = rig.store.touch_watermarks
            rig.store.touch_watermarks = lambda *a, **kw: (touches.append(a), orig(*a, **kw))[1]
            self.assertTrue(rig.ing._persist_watermarks(st, {"last_contact_at": _iso(base)}, base, throttle_contact=True))
            self.assertEqual(len(touches), 1, "R2-P2-2: missing _last_contact_persisted_at must write durably instead of sliding forever")
        finally:
            rig.adapter.close()

    def test_R3_P2_3_queue_full_eviction_considers_incoming_match_depth(self):
        from botocore.credentials import Credentials
        from vega.live.broadcast import AppSyncPublisher

        sent = []
        started, gate = threading.Event(), threading.Event()
        class S:
            def get_credentials(self): return Credentials("AKID", "SECRET", "TOKEN")
        class R:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"failed":[]}'
        def opener(req, timeout=4.0):
            body = json.loads(req.data.decode())
            ch = body["channel"]
            revs = [json.loads(e)["revision"] for e in body["events"]]
            if ch == "/live/match/m-busy99":
                started.set()
                gate.wait(2.0)
            sent.append((ch, revs))
            return R()

        pub = AppSyncPublisher("example.test", "us-east-2", session=S(), opener=opener, async_mode=True, max_workers=1, max_queue=2)
        try:
            pub.publish("m_busy99", [{"match": "m_busy99", "revision": 1}])
            self.assertTrue(started.wait(2.0))
            # Queue has [A: rev 9, B: rev 1] (len 2 == max_queue). Incoming B: rev 2 MUST evict B: rev 1, NOT A: rev 9!
            pub.publish("m_a00001", [{"match": "m_a00001", "revision": 9}])
            pub.publish("m_b00001", [{"match": "m_b00001", "revision": 1}])
            pub.publish("m_b00001", [{"match": "m_b00001", "revision": 2}])
            gate.set()
            self.assertTrue(pub.flush(timeout=2.0))
            by_ch = {}
            for ch, rs in sent:
                by_ch.setdefault(ch, []).extend(rs)
            self.assertEqual(by_ch.get("/live/match/m-a00001"), [9], f"R2-P2-3: A's sole update must NOT be evicted; got {by_ch}")
            self.assertEqual(by_ch.get("/live/match/m-b00001"), [2], f"R2-P2-3: B's older rev 1 must be evicted in favor of B rev 2; got {by_ch}")
        finally:
            gate.set()
            pub.close(timeout=0.5)

    def test_R3_P2_4_unacked_mailbox_midnight_recheck_quota_windows_and_zero_read_cap(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore
        from vega.live.stream import StreamSlot
        from vega.pitchapi import PitchError

        base = _utc()
        # (a) Dead thread with unread mailbox control notice stays in _inflight_unacked_calls until drained!
        ad = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: base, log=lambda _: None)
        try:
            t_done = threading.Thread(target=lambda: None)
            t_done.start()
            t_done.join()
            sl = StreamSlot(1, "m_unak01", "m_unak01", Fixture("m_unak01", base, "H", "A"), base)
            ad._unacked_stream_opens[1] = t_done
            ad._mailbox.control(sl, "failed", error=PitchError("RATE_LIMIT_EXCEEDED", 429))
            self.assertEqual(ad._inflight_unacked_calls(), 1, "R2-P2-4a: dead thread with queued mailbox notice must stay unacked until drained")
        finally:
            ad.close()

        # (b) Crossing UTC midnight inside on_dispatch in poll_batch enforces NEW day's durable budget!
        t_pre = datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc)
        t_post = datetime(2026, 12, 3, 0, 0, 2, tzinfo=timezone.utc)
        clk = {"now": t_pre}
        st_m = MemoryStore()
        st_m.record_provider_quota("2026-12-03", remaining=3000, reset_at=(t_post + timedelta(hours=12)).timestamp(), limit=7500, now=t_post.timestamp())
        fetched = []
        class C2:
            def fetch(self, ep, timeout=8):
                fetched.append(ep)
                return type("R", (), {"data": _doc("m_mng001", fetched_at=t_post), "quota": None})()
        ad_m = PitchApiLiveAdapter(client=C2(), store=st_m, clock=lambda: clk["now"], daily_budget=0, quota_reserve=3000, log=lambda _: None)
        try:
            ko = t_pre - timedelta(minutes=10)
            ad_m.poll_batch(
                [({"match": "m_mng001", "provider_match": "m_mng001", "status": "in_play", "kickoff_at": _iso(ko)}, Fixture("m_mng001", ko, "H", "A"))],
                t_pre,
                on_dispatch=lambda _s, _n: (clk.__setitem__("now", t_post), True)[1],
            )
            self.assertEqual(fetched, [], "R2-P2-4b: crossing midnight inside on_dispatch must re-check new day's quota reserve")
        finally:
            ad_m.close()

        # (c) MemoryStore ignores older reset window (reset_at < cur_rst - 60); DynamoStore guards newer reset window!
        st_q = MemoryStore()
        day = base.strftime("%Y-%m-%d")
        rst_new = int((base + timedelta(hours=24)).timestamp())
        rst_old = rst_new - 86400
        st_q.record_provider_quota(day, remaining=7400, reset_at=rst_new, limit=7500, now=base.timestamp())
        st_q.record_provider_quota(day, remaining=50, reset_at=rst_old, limit=7500, now=base.timestamp())
        self.assertEqual(st_q.get_daily_quota(day)["provider_remaining"], 7400, "R2-P2-4c: older reset window must be ignored")
        ddb_q = []
        ds_q = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=type("D", (), {"update_item": lambda self, **kw: (ddb_q.append(kw), {"Attributes": {}})[1]})())
        ds_q.record_provider_quota(day, remaining=3000, reset_at=rst_new, limit=7500, now=base.timestamp())
        cond_q = ddb_q[0]["ConditionExpression"]
        self.assertIn("provider_reset_at <= :rst", cond_q, f"R2-P2-4c/R4-P1-1d: DynamoStore must prevent older window overwriting newer reset_at: {cond_q}")

        # (d) sync_streams at cap with no victim does 0 durable quota reads!
        quota_reads = []
        class CountingStore(MemoryStore):
            def can_consume_daily_quota(self, *a, **kw):
                quota_reads.append(a)
                return super().can_consume_daily_quota(*a, **kw)
        ad_cap = PitchApiLiveAdapter(client=type("C", (), {"supports_streams": True})(), store=CountingStore(), clock=lambda: base, max_streams=1, log=lambda _: None)
        ad_cap._stream_supported = True
        try:
            ko = base - timedelta(minutes=20)
            s_a = {"match": "m_eq0001", "provider_match": "m_eq0001", "status": "in_play", "core_status": "in_play", "kickoff_at": _iso(ko), "competition_tier": 1, "competition_kind": "international", "competition_key": "l_0bfbkO"}
            s_b = {"match": "m_eq0002", "provider_match": "m_eq0002", "status": "in_play", "core_status": "in_play", "kickoff_at": _iso(ko), "competition_tier": 1, "competition_kind": "international", "competition_key": "l_0bfbkO"}
            sl_a = StreamSlot(1, "m_eq0001", "m_eq0001", Fixture("m_eq0001", ko, "H", "A"), base - timedelta(seconds=200))
            sl_a.state = "open"
            sl_a.opened_at = base - timedelta(seconds=200)
            ad_cap._streams["m_eq0001"] = sl_a
            self.assertEqual(ad_cap.sync_streams([(s_a, Fixture("m_eq0001", ko, "H", "A")), (s_b, Fixture("m_eq0002", ko, "H", "A"))], base), 0)
            self.assertEqual(quota_reads, [], "R2-P2-4d: at cap with no preemption victim must perform 0 durable quota reads")
        finally:
            ad_cap.close()

    def test_R3_P2_5_rpm_precedence_huge_int_retry_after_and_retry_ms_clamp(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import _error_of
        from vega.pitchapi import _stream_refusal

        # RPM phrasing takes precedence over capacity regex!
        for rpm_msg in ("Too many live streams requests per minute", "Rate limit exceeded for 8 active streams endpoint"):
            e = _stream_refusal(429, {"Retry-After": "10"}, json.dumps({"error": {"code": "RATE_LIMIT_EXCEEDED", "message": rpm_msg}}).encode())
            self.assertEqual(e.code, "RATE_LIMIT_EXCEEDED", f"R2-P2-5: request-rate phrasing must stay RATE_LIMIT_EXCEEDED: {rpm_msg!r}")

        # Huge JSON integer (10**400) does NOT raise OverflowError on float(), and 86400s daily-quota embargo is preserved!
        e_huge = _error_of({"error": {"code": "DAILY_QUOTA_EXCEEDED", "retry_after": 10**400}})
        self.assertEqual(e_huge.retry_after, 86400.0)
        e_day = _error_of({"error": {"code": "DAILY_QUOTA_EXCEEDED", "retry_after": 43200}})
        self.assertEqual(e_day.retry_after, 43200.0, "R2-P2-5: 12h/24h daily-quota retry_after must not be truncated to 3600s")

        # Huge retry_ms in _stream_backoff does NOT raise OverflowError!
        base = _utc()
        ad = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: base, log=lambda _: None)
        try:
            ad._stream_backoff("m_huge01", base, retry_ms=10**400)
            self.assertLessEqual((ad._stream_retry_at["m_huge01"] - base).total_seconds(), 120.0)
        finally:
            ad.close()

    def test_R3_P2_6_dynamo_touch_watermarks_direct_caller_monotonicity(self):
        from vega.live.store import DynamoStore

        # 1. Explicit prev_last_fetched_at with OLDER incoming candidate -> rejected BEFORE DynamoDB update!
        calls = []
        class FakeDdb:
            def get_item(self, **kw):
                return {"Item": {"match": {"S": "m_cas001"}, "last_fetched_at": {"S": "2026-12-02T23:59:59.500000Z"}}}
            def update_item(self, **kw):
                calls.append(kw)
                return {}
        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FakeDdb())
        self.assertFalse(
            ds.touch_watermarks("m_cas001", {"last_fetched_at": "2026-12-02T23:59:59Z"}, prev_last_fetched_at="2026-12-02T23:59:59.500000Z"),
            "R2-P2-6: DynamoStore must reject older last_fetched_at via parsed timestamp check",
        )
        self.assertEqual(calls, [])

        # 2. Direct caller omitting prev_last_fetched_at -> reads via get_state() and rejects older candidate!
        self.assertFalse(
            ds.touch_watermarks("m_cas001", {"last_fetched_at": "2026-12-02T23:59:59Z"}),
            "R2-P2-6: direct caller omitting prev_last_fetched_at must still reject older last_fetched_at",
        )
        self.assertEqual(calls, [])
        # Direct caller with NEWER candidate -> attaches CAS equality on read prev_last_fetched_at!
        self.assertTrue(ds.touch_watermarks("m_cas001", {"last_fetched_at": "2026-12-03T00:00:00Z"}))
        self.assertIn("#plf = :plf", calls[0]["ConditionExpression"])

    def test_R3_P2_7_lease_clears_released_at_and_emf_connecting_not_double_counted(self):
        from vega.live.model import Fixture
        from vega.live.store import DynamoStore, INGESTOR, MemoryStore
        from vega.live.stream import StreamSlot

        base = _utc()
        # 1. lease() clears released_at in BOTH MemoryStore and DynamoStore!
        ms = MemoryStore()
        ms.lease(INGESTOR, "o1", base.timestamp() + 60, base.timestamp())
        ms.release_lease(INGESTOR, "o1", now=base.timestamp() + 5)
        self.assertIsNotNone(ms.get_state(INGESTOR).get("released_at"))
        self.assertTrue(ms.lease(INGESTOR, "o2", base.timestamp() + 120, base.timestamp() + 10))
        self.assertIsNone(ms.get_state(INGESTOR).get("released_at"), "R2-P2-7a: MemoryStore.lease() must clear stale released_at")

        ddb_updates = []
        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=type("D", (), {"update_item": lambda self, **kw: (ddb_updates.append(kw), {})[1]})())
        self.assertTrue(ds.lease(INGESTOR, "o2", base.timestamp() + 120, base.timestamp() + 10))
        self.assertIn("REMOVE released_at", ddb_updates[0]["UpdateExpression"], "R2-P2-7a: DynamoStore.lease() must REMOVE released_at")

        # 2. Connecting SSE slot must NOT count in ActiveSseStreams AND must NOT be double-counted as OverflowRestMatches!
        self._seed([(228, "m_con001", base - timedelta(minutes=20), "in_play"), (229, "m_opn001", base - timedelta(minutes=20), "in_play")])
        rig = self._rig(clock=lambda: base, stream_mode="off")
        rig.srv.rest["m_con001"] = lambda _: _doc("m_con001", status="started", minute=20, fetched_at=base)
        rig.srv.rest["m_opn001"] = lambda _: _doc("m_opn001", status="started", minute=20, fetched_at=base)
        try:
            s_con = StreamSlot(1, "m_con001", "m_con001", Fixture("m_con001", base - timedelta(minutes=20), "H", "A"), base)
            s_con.state = "connecting"
            s_opn = StreamSlot(2, "m_opn001", "m_opn001", Fixture("m_opn001", base - timedelta(minutes=20), "H", "A"), base)
            s_opn.state = "open"
            rig.adapter._streams["m_con001"] = s_con
            rig.adapter._streams["m_opn001"] = s_opn
            with patch.dict(os.environ, {"VEGA_EMF_METRICS": "1"}):
                rig.ing.step()
            emf = [json.loads(l) for l in rig.logs if l.startswith("{") and "ActiveSseStreams" in l][-1]
            self.assertEqual(emf["ActiveSseStreams"], 1, f"R2-P2-7b: ActiveSseStreams must count established open streams only: {emf}")
            self.assertEqual(emf["OverflowRestMatches"], 0, f"R2-P2-7b: connecting stream must not be double-counted as OverflowRestMatches: {emf}")
        finally:
            rig.adapter._streams.clear()
            rig.adapter.close()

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

    def test_R4_P1_2_deploy_live_stack_fails_closed_on_post_stack_output_and_fallback_errors(self):
        import subprocess
        repo = ROOT.parent

        # 1. Post-stack live_output IngestorTaskDefinition returns AccessDenied -> MUST fail closed (non-zero)!
        out_err_harness = r'''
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
      if [ "$STACK_CALLS" -eq 0 ]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10"; return 0; fi
      AWS_CODE="AccessDenied"; AWS_ERROR="denied"; return 1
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
        r_out = subprocess.run(["bash", "-c", out_err_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(r_out.returncode, 0, f"R3-P1-2: post-stack live_output AccessDenied must fail closed:\nstdout={r_out.stdout}\nstderr={r_out.stderr}")

        # 2. Pass 2 fallback stack call fails -> MUST fail closed (non-zero)!
        fallback_err_harness = out_err_harness.replace(
            'AWS_CODE="AccessDenied"; AWS_ERROR="denied"; return 1',
            'AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; return 0',
        ).replace(
            'stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }',
            'stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; [ "$STACK_CALLS" -eq 2 ] && return 1 || return 0; }',
        )
        r_fb = subprocess.run(["bash", "-c", fallback_err_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(r_fb.returncode, 0, f"R3-P1-2: fallback Pass 2 rollover stack failure must fail closed:\nstdout={r_fb.stdout}\nstderr={r_fb.stderr}")

    def test_R4_P2_1_prewarm_expiry_arbitrates_unread_mailbox_goal_before_not_eligible_close(self):
        from vega.live.stream import StreamSlot

        base = _utc()
        ko = base - timedelta(seconds=185)  # Past kickoff + 180s pre-warm window!
        self._seed([(231, "m_r4pw01", ko, "not_started")])
        rig = self._rig(clock=lambda: base, stream_mode="auto", max_streams=2)
        rig.adapter._stream_supported = True
        try:
            rig.ing._renew_ingestor_lease(initial=True)
            rig.ing.track(base)
            st = self._state(rig, "m_r4pw01")
            fx = rig.ing._fixture_of(st)
            slot = StreamSlot(1, "m_r4pw01", st["match"], fx, base - timedelta(seconds=200), generation=st.get("generation"))
            slot.state = "open"
            slot.opened_at = base - timedelta(seconds=200)
            slot.frames = 0
            rig.adapter._streams["m_r4pw01"] = slot
            # Queue an unread in_play 1-0 goal frame right as pre-warm window expires!
            goal_payload = {"data": _doc("m_r4pw01", status="started", minute=3, home=1, away=0, events=[_goal(3)], fetched_at=base)}
            rig.adapter._mailbox.frame(slot, goal_payload, base, time.monotonic())
            rig.adapter.sync_streams([(st, fx)], base)
            self.assertIn("m_r4pw01", rig.adapter._streams, "R3-P2-1: expiring pre-warm must defer not_eligible close while unread goal sits in mailbox")
            rig.ing._service_streams(base)
            updated = self._state(rig, "m_r4pw01")
            self.assertEqual(updated.get("home_score"), 1, "R3-P2-1: queued goal must commit before close")
            self.assertEqual(updated.get("status"), "in_play")
        finally:
            rig.adapter._streams.clear()
            rig.adapter.close()

    def test_R4_P2_2_inflight_unacked_snapshots_dead_threads_before_has_input(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamSlot
        from vega.pitchapi import PitchError

        base = _utc()
        ad = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: base, log=lambda _: None)
        try:
            slot = StreamSlot(99, "m_toct01", "m_toct01", Fixture("m_toct01", base, "H", "A"), base)
            class RacingThread:
                def is_alive(self_th):
                    # Simulates reader posting its notice right as it exits!
                    ad._mailbox.control(slot, "failed", error=PitchError("HTTP_SERVER_ERROR"))
                    return False
            ad._unacked_stream_opens[99] = RacingThread()
            # Snapshot dead BEFORE has_input(): is_alive() posts notice and returns False, then has_input() is True -> sid 99 MUST remain!
            cnt = ad._inflight_unacked_calls()
            self.assertIn(99, ad._unacked_stream_opens, "R3-P2-2: dead threads must be snapshotted BEFORE checking mailbox.has_input()")
            self.assertEqual(cnt, 1)
        finally:
            ad.close()

    def test_R4_P2_3_huge_reset_seconds_dynamo_older_window_guards_and_stale_header_no_pause(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore

        base = _utc()
        day = base.strftime("%Y-%m-%d")
        rst_new = int((base + timedelta(hours=12)).timestamp())
        rst_old = int((base + timedelta(seconds=60)).timestamp())

        # (a) Huge integer reset_seconds must clamp BEFORE float() without OverflowError!
        st = MemoryStore()
        ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: base, quota_reserve=3000, log=lambda _: None)
        try:
            ad._sync_quota_headers({"remaining": 5000, "reset_seconds": 10**400, "limit": 7500}, base)
            q_item = st.get_daily_quota(day)
            self.assertLessEqual(q_item["provider_reset_at"], int(base.timestamp()) + 86400 + 1)

            # (b) DynamoStore.record_provider_quota enforces monotonic provider_reset_at (<= :rst) & REMOVE provider_remaining on reset-only advance!
            ddb_calls = []
            ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=type("D", (), {"update_item": lambda self, **kw: (ddb_calls.append(kw), {"Attributes": {}})[1]})())
            ds.record_provider_quota(day, remaining=50, reset_at=rst_old, limit=7500, now=base.timestamp())
            cond_rem = ddb_calls[0].get("ConditionExpression", "")
            self.assertIn("provider_reset_at <= :rst", cond_rem, f"R3-P2-3/R4-P1-1d: missing monotonic reset guard: {cond_rem}")
            self.assertIn("attribute_not_exists(provider_remaining)", cond_rem)
            ddb_calls.clear()
            ds.record_provider_quota(day, remaining=None, reset_at=rst_old, limit=7500, now=base.timestamp())
            cond_rst = ddb_calls[0].get("ConditionExpression", "")
            self.assertIn("provider_reset_at < :rst_cutoff", cond_rst, f"R3-P2-3/R4-P1-1a: reset-only advance must guard provider_reset_at < :rst_cutoff: {cond_rst}")
            self.assertIn("REMOVE provider_remaining", ddb_calls[0].get("UpdateExpression", ""))

            # (c) Durable store holds newer window (remaining=7400, reset_at=rst_new): older-window remaining=50 MUST NOT pause or write embargo!
            st2 = MemoryStore()
            st2.record_provider_quota(day, remaining=7400, reset_at=rst_new, limit=7500, now=base.timestamp())
            ad2 = PitchApiLiveAdapter(client=object(), store=st2, clock=lambda: base, quota_reserve=3000, log=lambda _: None)
            try:
                ad2._sync_quota_headers({"remaining": 50, "reset_seconds": 60, "limit": 7500}, base)
                self.assertIsNone(ad2._daily_paused_until, "R3-P2-3: stale older-window header must NOT latch _daily_paused_until")
                self.assertIsNone(st2.get_quota_account(), "R3-P2-3: stale older-window header must NOT persist quota#account embargo")
            finally:
                ad2.close()
        finally:
            ad.close()

    def test_R4_P2_4_endpoint_wording_allows_capacity_429_while_requests_stays_rpm(self):
        from vega.pitchapi import _stream_refusal

        cap_err = _stream_refusal(
            429,
            {"Retry-After": "15"},
            json.dumps({"error": {"message": "This endpoint allows a maximum of 8 active streams per account"}}).encode(),
        )
        self.assertEqual(cap_err.code, "STREAM_CAPACITY_EXCEEDED", "R3-P2-4: capacity message mentioning 'endpoint' must stay STREAM_CAPACITY_EXCEEDED")
        rpm_err = _stream_refusal(
            429,
            {"Retry-After": "15"},
            json.dumps({"error": {"message": "Too many requests to the stream endpoint"}}).encode(),
        )
        self.assertEqual(rpm_err.code, "RATE_LIMIT_EXCEEDED", "R3-P2-4: request-rate message mentioning 'requests' must stay RATE_LIMIT_EXCEEDED")

    def test_R4_P2_5_dynamo_remove_cas_atomic_rollover_gap_and_single_poll_midnight(self):
        from vega.live import ingestor as ing_mod
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, INGESTOR, MemoryStore

        # (a) Direct DynamoStore.touch_watermarks(REMOVE last_fetched_at=None) omitting prev_last_fetched_at MUST attach CAS!
        ddb_calls = []
        class FakeDdb:
            def get_item(self, **kw):
                return {"Item": {"match": {"S": "m_cas002"}, "last_fetched_at": {"S": "2026-12-02T23:59:59Z"}}}
            def update_item(self, **kw):
                ddb_calls.append(kw)
                return {"Attributes": {"match": {"S": INGESTOR}, "lease_until": {"N": "0"}, "released_at": {"N": "1700000000"}}}
        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FakeDdb())
        self.assertTrue(ds.touch_watermarks("m_cas002", {"last_fetched_at": None}))
        self.assertIn("#plf = :plf", ddb_calls[0]["ConditionExpression"], "R3-P2-5a: direct REMOVE last_fetched_at must attach CAS equality")

        # (b) Atomic last_prior_lease via ReturnValues='ALL_OLD' & RolloverGapSeconds suppressed on expired (non-released) lease!
        ddb_calls.clear()
        self.assertTrue(ds.lease(INGESTOR, "owner-2", 1700000100, 1700000010))
        self.assertEqual(ddb_calls[0].get("ReturnValues"), "ALL_OLD", "R3-P2-5b: DynamoStore.lease() must request ReturnValues='ALL_OLD'")
        self.assertEqual(ds.last_prior_lease.get("released_at"), 1700000000)

        ms = MemoryStore()
        now_ts = _utc().timestamp()
        # Simulate an EXPIRED lease (lease_until > 0 and < now, NOT cleanly released!)
        ms.tables["state"][INGESTOR] = {"match": INGESTOR, "lease_owner": "crashed-old", "lease_until": now_ts - 5.0}
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"provider": "pitchapi", "fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            env = {
                "V2_LIVE_PROVIDER": "replay", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": STREAM_DSN,
                "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_WAIT_ROLLOVER": "1", "V2_LIVE_ROLLOVER_WAIT_SECONDS": "1", "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.05",
                "VEGA_EMF_METRICS": "1",
            }
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = ing_mod.main(
                    ["--replay", feed_path, "--once"], env=env, store_factory=lambda _: ms,
                    connect_fn=lambda url: None, publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: None,
                )
            self.assertEqual(rc, 0, out.getvalue())
            self.assertNotIn("RolloverGapSeconds", out.getvalue(), f"R3-P2-5b: expired non-released lease must NOT emit RolloverGapSeconds:\n{out.getvalue()}")
        finally:
            os.unlink(feed_path)

        # (c) Single-fixture poll() crossing UTC midnight inside on_dispatch() into exhausted new day MUST refuse HTTP!
        t_pre = datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc)
        t_post = datetime(2026, 12, 3, 0, 0, 2, tzinfo=timezone.utc)
        clk = {"now": t_pre}
        st_m = MemoryStore()
        st_m.record_provider_quota("2026-12-03", remaining=3000, reset_at=(t_post + timedelta(hours=12)).timestamp(), limit=7500, now=t_post.timestamp())
        http_calls = []
        ad_m = PitchApiLiveAdapter(
            client=type("C", (), {"fetch": lambda self, ep, timeout=8: (http_calls.append(ep), type("R", (), {"data": _doc("m_sp0001", fetched_at=t_post), "quota": None})())[1]})(),
            store=st_m, clock=lambda: clk["now"], daily_budget=4000, quota_reserve=3000, log=lambda _: None,
        )
        try:
            res = ad_m.poll(Fixture("m_sp0001", t_pre - timedelta(minutes=10), "H", "A"), on_dispatch=lambda now: (clk.__setitem__("now", t_post) or True))
            self.assertIsNone(res, "R3-P2-5c: single-fixture poll() crossing midnight into exhausted day must abort")
            self.assertEqual(http_calls, [], "R3-P2-5c: zero HTTP calls allowed after midnight quota exhaustion")
        finally:
            ad_m.close()

    # --- Track D Round 5 failing-first E2E tests (R4-P1-1..R4-P1-2 & R4-P2-1..R4-P2-5) --------------------------------

    def test_R5_P1_1_partial_and_reset_only_quota_headers_no_24h_embargo_and_monotonic_reset(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore

        # (a) Pre-midnight remaining=3000, reset=1s recorded at 00:00:01, then reset-only remaining=None, reset=86397s at 00:00:03
        # MUST clear stale provider_remaining and MUST NOT write a 24h embargo!
        t1 = datetime(2026, 12, 3, 0, 0, 1, tzinfo=timezone.utc)
        t2 = datetime(2026, 12, 3, 0, 0, 3, tzinfo=timezone.utc)
        st_a = MemoryStore()
        st_a.record_provider_quota("2026-12-03", remaining=3000, reset_at=(t1 + timedelta(seconds=1)).timestamp(), limit=7500, now=t1.timestamp())
        ad_a = PitchApiLiveAdapter(client=object(), store=st_a, clock=lambda: t2, quota_reserve=3000, log=lambda _: None)
        try:
            ad_a._sync_quota_headers({"remaining": None, "reset_seconds": 86397, "limit": 7500}, t2)
            row_a = st_a.get_daily_quota("2026-12-03")
            self.assertNotIn("provider_remaining", row_a, f"R4-P1-1a: reset-only advance across window must clear stale provider_remaining: {row_a}")
            self.assertIsNone(ad_a._daily_paused_until, "R4-P1-1a: reset-only response must NOT latch _daily_paused_until")
            self.assertIsNone(st_a.get_quota_account(), "R4-P1-1a: reset-only response must NOT write 24h account embargo")
        finally:
            ad_a.close()

        # (b) Durable reset-only row has newer reset_at (no provider_remaining); rejected older-window remaining=2900 MUST NOT pause or embargo!
        base = _utc()
        day = base.strftime("%Y-%m-%d")
        st_b = MemoryStore()
        st_b.record_provider_quota(day, remaining=None, reset_at=(base + timedelta(hours=12)).timestamp(), limit=7500, now=base.timestamp())
        ad_b = PitchApiLiveAdapter(client=object(), store=st_b, clock=lambda: base, quota_reserve=3000, log=lambda _: None)
        try:
            ad_b._sync_quota_headers({"remaining": 2900, "reset_seconds": 60, "limit": 7500}, base)
            self.assertIsNone(ad_b._daily_paused_until, "R4-P1-1b: rejected older-window header against reset-only row must NOT pause")
            self.assertIsNone(st_b.get_quota_account(), "R4-P1-1b: rejected older-window header against reset-only row must NOT write embargo")
        finally:
            ad_b.close()

        # (c) Durable row has provider_remaining=2900, provider_reset_at=now+100s; partial header remaining=3500, reset_seconds=None
        # MUST derive pause deadline from durable now+100s (NOT UTC midnight ~24h)!
        t_morning = datetime(2026, 12, 3, 2, 0, 0, tzinfo=timezone.utc)
        st_c = MemoryStore()
        st_c.record_provider_quota("2026-12-03", remaining=2900, reset_at=(t_morning + timedelta(seconds=100)).timestamp(), limit=7500, now=t_morning.timestamp())
        ad_c = PitchApiLiveAdapter(client=object(), store=st_c, clock=lambda: t_morning, quota_reserve=3000, log=lambda _: None)
        try:
            ad_c._sync_quota_headers({"remaining": 3500, "reset_seconds": None, "limit": 7500}, t_morning)
            self.assertIsNotNone(ad_c._daily_paused_until)
            pause_s = (ad_c._daily_paused_until - t_morning).total_seconds()
            self.assertLessEqual(pause_s, 105.0, f"R4-P1-1c: partial header must reuse durable reset_at (~100s), not UTC midnight; got {pause_s}s")
        finally:
            ad_c.close()

        # (d) DynamoStore.record_provider_quota: reset-only window advance REMOVES provider_remaining & never rewinds provider_reset_at!
        ddb_calls = []
        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=type("D", (), {"update_item": lambda self, **kw: (ddb_calls.append(kw), {"Attributes": {}})[1]})())
        ds.record_provider_quota("2026-12-03", remaining=None, reset_at=int((t2 + timedelta(seconds=86397)).timestamp()), limit=7500, now=t2.timestamp())
        self.assertIn("REMOVE provider_remaining", ddb_calls[0]["UpdateExpression"], f"R4-P1-1d: DynamoStore reset-only window advance must REMOVE provider_remaining: {ddb_calls[0]}")
        ddb_calls.clear()
        ds.record_provider_quota("2026-12-03", remaining=4000, reset_at=int((t2 + timedelta(seconds=100)).timestamp()), limit=7500, now=t2.timestamp())
        self.assertNotIn("provider_reset_at <= :rst_plus_60", ddb_calls[0]["ConditionExpression"], f"R4-P1-1d: DynamoStore must never rewind provider_reset_at by up to 60s: {ddb_calls[0]}")
        self.assertIn("provider_reset_at <= :rst", ddb_calls[0]["ConditionExpression"])

    def test_R5_P1_2_deploy_live_stack_fails_closed_on_list_tasks_and_empty_post_td(self):
        import subprocess
        repo = ROOT.parent

        # 1. ecs list-tasks failure while prev_live_provider is non-empty MUST exit non-zero BEFORE calling stack!
        list_err_harness = r'''
set -euo pipefail
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {
  AWS_CODE="" AWS_ERROR="" AWS_OUT=""
  if [[ "$1 $2" == "cloudformation describe-stacks" ]]; then
    if [[ "$*" == *"ApiKeyExpires"* ]]; then AWS_OUT="9999999999"; return 0; fi
    if [[ "$*" == *"LiveProvider"* ]]; then AWS_OUT="pitchapi"; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10"; return 0; fi
    AWS_OUT=""; return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    AWS_CODE="ThrottlingException"; AWS_ERROR="Rate exceeded"; AWS_OUT=""; return 1
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { echo "UNEXPECTED_STACK_CALL"; }
IMAGE=newimage LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
'''
        r1 = subprocess.run(["bash", "-c", list_err_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(r1.returncode, 0, f"R4-P1-2: ecs list-tasks error must abort before mutating stack:\nstdout={r1.stdout}\nstderr={r1.stderr}")
        self.assertNotIn("UNEXPECTED_STACK_CALL", r1.stdout)

        # 2. Empty post-stack IngestorTaskDefinition while live_running is non-empty and pass1_rollover_at is empty MUST exit non-zero!
        empty_td_harness = r'''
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
      if [ "$STACK_CALLS" -eq 0 ]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10"; else AWS_OUT="None"; fi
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
        r2 = subprocess.run(["bash", "-c", empty_td_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(r2.returncode, 0, f"R4-P1-2: empty post-stack IngestorTaskDefinition while running must fail closed:\nstdout={r2.stdout}\nstderr={r2.stderr}")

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

    def test_R5_P2_2_unread_mailbox_deferral_strictly_for_expiring_prewarms_not_suspended(self):
        from vega.live.stream import StreamSlot

        base = _utc()
        ko = base - timedelta(minutes=25)
        self._seed([(232, "m_r5su01", ko, "suspended")])
        rig = self._rig(clock=lambda: base, stream_mode="auto", max_streams=2)
        rig.adapter._stream_supported = True
        try:
            rig.ing._renew_ingestor_lease(initial=True)
            rig.ing.track(base)
            st = {**self._state(rig, "m_r5su01"), "status": "in_play", "core_status": "suspended"}
            fx = rig.ing._fixture_of(st)
            slot = StreamSlot(1, "m_r5su01", st["match"], fx, base - timedelta(minutes=5), generation=st.get("generation"))
            slot.state = "open"
            slot.opened_at = base - timedelta(minutes=5)
            slot.frames = 0
            rig.adapter._streams["m_r5su01"] = slot
            rig.adapter._mailbox.frame(slot, {"data": _doc("m_r5su01", status="started", minute=25, home=1, away=0, fetched_at=base)}, base, time.monotonic())
            rig.adapter.sync_streams([(st, fx)], base)
            self.assertNotIn("m_r5su01", rig.adapter._streams, "R4-P2-2: suspended match must close immediately, NOT defer for unread frames")
        finally:
            rig.adapter._streams.clear()
            rig.adapter.close()

    def test_R5_P2_3_remaining_only_header_defaults_reset_to_utc_day_end_for_inflight_reserve(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore

        t = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        day = "2026-12-03"
        ms = MemoryStore()
        ms.record_provider_quota(day, remaining=3001, reset_at=None, limit=7500, now=t.timestamp())
        allowed, _ = ms.can_consume_daily_quota(day, 4000, now=t.timestamp(), reserve=3000, inflight=1)
        self.assertFalse(allowed, "R4-P2-3: MemoryStore remaining-only header (reset_at=None) must enforce inflight reserve via UTC day end")

        # DynamoStore same check!
        class FakeDdb:
            def get_item(self, **kw):
                k = kw["Key"]["match"]["S"]
                if k == "quota#account":
                    return {}
                return {"Item": {"match": {"S": k}, "provider_remaining": {"N": "3001"}, "live_calls": {"N": "0"}}}
        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FakeDdb())
        d_allowed, _ = ds.can_consume_daily_quota(day, 4000, now=t.timestamp(), reserve=3000, inflight=1)
        self.assertFalse(d_allowed, "R4-P2-3: DynamoStore remaining-only header must enforce inflight reserve via UTC day end")

        # Adapter _can_admit_call check!
        ad = PitchApiLiveAdapter(client=object(), store=ms, clock=lambda: t, daily_budget=4000, quota_reserve=3000, log=lambda _: None)
        try:
            ad._unacked_stream_opens[1] = None
            self.assertFalse(ad._can_admit_call(t, check_durable=True), "R4-P2-3: _can_admit_call must block burst when reset_at is None and remaining - inflight <= reserve")
            # Explicit expired reset_at <= now MUST NOT block!
            ms.tables["state"][f"quota#utc#{day}"]["provider_reset_at"] = int(t.timestamp()) - 5
            self.assertTrue(ad._can_admit_call(t, check_durable=True), "R4-P2-3: explicit expired reset_at <= now must allow admission")
        finally:
            ad.close()

    def test_R5_P2_4_workload_profile_reserves_headroom_for_newly_kicked_off_tier2_match(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamSlot

        base = _utc()
        ad = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: base, max_rpm=50, poll_interval=10, log=lambda _: None)
        try:
            states = []
            # 8 open SSE streams + 7 overflow in_play REST matches (42 RPM + 8 SSE headroom = 50 == max_rpm)
            for i in range(8):
                k = f"m_st000{i}"
                slot = StreamSlot(i + 1, k, k, Fixture(k, base - timedelta(minutes=20), "H", "A"), base)
                slot.state = "open"
                ad._streams[k] = slot
                states.append({"match": k, "provider_match": k, "status": "in_play", "kickoff_at": _iso(base - timedelta(minutes=20))})
            for i in range(7):
                k = f"m_ov000{i}"
                states.append({"match": k, "provider_match": k, "status": "in_play", "kickoff_at": _iso(base - timedelta(minutes=20))})
            # + 1 newly kicked-off scheduled match (not 503 yet -> n_probes=0!)
            states.append({"match": "m_ko0001", "provider_match": "m_ko0001", "status": "scheduled", "kickoff_at": _iso(base - timedelta(seconds=5))})
            prof = ad.workload_profile(states, base)
            self.assertEqual(prof["n_probes"], 0, "R4-P2-4: n_probes must remain strictly 503-probe count")
            self.assertLess(prof["reserved_rpm"], 50, f"R4-P2-4: newly kicked-off Tier-2 match must not be starved by reserved_rpm==max_rpm: {prof}")
        finally:
            ad._streams.clear()
            ad.close()

    def test_R5_P2_5_rollover_gap_post_acquire_timestamp_strict_lease_zero_and_subsecond_release(self):
        from vega.live import ingestor as ing_mod
        from vega.live.store import DynamoStore, INGESTOR, MemoryStore

        # (a) DynamoStore.release_lease stores subsecond released_at (not truncated integer seconds)!
        ddb_rel = []
        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=type("D", (), {"update_item": lambda self, **kw: (ddb_rel.append(kw), {})[1]})())
        ds.release_lease(INGESTOR, "owner-1", now=1700000000.456)
        self.assertEqual(ddb_rel[0]["ExpressionAttributeValues"][":r"]["N"], "1700000000.456", f"R4-P2-5: subsecond released_at required: {ddb_rel[0]}")

        # (b) Prior item with missing lease_until (not explicit 0) MUST NOT emit RolloverGapSeconds!
        ms_missing = MemoryStore()
        now_ts = _utc().timestamp()
        ms_missing.tables["state"][INGESTOR] = {"match": INGESTOR, "released_at": now_ts - 0.1}  # lease_until omitted!
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"provider": "pitchapi", "fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            env = {
                "V2_LIVE_PROVIDER": "replay", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": STREAM_DSN,
                "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_WAIT_ROLLOVER": "1", "V2_LIVE_ROLLOVER_WAIT_SECONDS": "1", "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.05",
                "VEGA_EMF_METRICS": "1",
            }
            out_m = io.StringIO()
            with contextlib.redirect_stdout(out_m):
                rc_m = ing_mod.main(
                    ["--replay", feed_path, "--once"], env=env, store_factory=lambda _: ms_missing,
                    connect_fn=lambda url: None, publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: None,
                )
            self.assertEqual(rc_m, 0, out_m.getvalue())
            self.assertNotIn("RolloverGapSeconds", out_m.getvalue(), f"R4-P2-5: missing lease_until must NOT default to 0 and emit RolloverGapSeconds:\n{out_m.getvalue()}")

            # (c) Release occurring mid-lease() RPC (released_at = pre_now + 0.05 < post_now = pre_now + 0.10):
            # sampling acquired_now AFTER store.lease() MUST emit RolloverGapSeconds (not gap_s=unknown)!
            t0 = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
            now_calls = [0]
            def stepped_now():
                now_calls[0] += 1
                # Call 1 (init), Call 2 (pre-lease start_now) -> t0; Call 3+ (post-lease acquired_now) -> t0 + 0.10s!
                return t0 if now_calls[0] <= 2 else (t0 + timedelta(milliseconds=100))
            class MidRpcReleaseStore(MemoryStore):
                def lease(self, match, owner, until, now, *, retry_conflict=False):
                    if match == INGESTOR and owner != "old-mid":
                        # Incumbent released at t0 + 50ms while RPC was in flight!
                        self.tables["state"][INGESTOR] = {"match": INGESTOR, "lease_owner": "old-mid", "lease_until": 0, "released_at": t0.timestamp() + 0.05}
                    return super().lease(match, owner, until, now, retry_conflict=retry_conflict)
            ms_mid = MidRpcReleaseStore()
            out_mid = io.StringIO()
            with patch.object(ing_mod, "_now", stepped_now), contextlib.redirect_stdout(out_mid):
                rc_mid = ing_mod.main(
                    ["--replay", feed_path, "--once"], env=env, store_factory=lambda _: ms_mid,
                    connect_fn=lambda url: None, publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: None,
                )
            self.assertEqual(rc_mid, 0, out_mid.getvalue())
            self.assertIn("RolloverGapSeconds", out_mid.getvalue(), f"R4-P2-5: post-acquire timestamp must capture mid-RPC release instead of gap_s=unknown:\n{out_mid.getvalue()}")
        finally:
            os.unlink(feed_path)

    # --- Track D Round 6 failing-first E2E tests (R5-P1-1..R5-P1-6 & R5-P2-1..R5-P2-6) --------------------------------

    def test_R6_P1_1_rollover_ready_key_uses_backup_prefix_for_ff8d886c_compat(self):
        from vega.live.store import BACKUP_PREFIX, ROLLOVER_READY_KEY

        self.assertTrue(
            ROLLOVER_READY_KEY.startswith(BACKUP_PREFIX),
            f"R5-P1-1: ROLLOVER_READY_KEY must start with {BACKUP_PREFIX!r} so ff8d886c _is_meta_key() excludes it; got {ROLLOVER_READY_KEY!r}",
        )

    def test_R6_P1_2_dynamo_quota_attempt3_fills_and_advances_reset_at_on_higher_remaining(self):
        from botocore.exceptions import ClientError
        from vega.live.store import DynamoStore

        day = "2026-12-03"
        now_ts = 1796300000.0
        # Stateful fake DynamoDB simulating conditional failure on Attempts 1 & 2, succeeding on Attempt 3!
        calls = []
        class Attempt3Ddb:
            def __init__(self, item):
                self.item = dict(item)
            def get_item(self, **kw):
                return {"Item": dict(self.item)}
            def update_item(self, **kw):
                calls.append(kw)
                cond = kw.get("ConditionExpression", "")
                vals = kw.get("ExpressionAttributeValues", {})
                # Simulate Case 1: remaining-only row (3001, no reset_at) + incoming (3002, rst=now+100)
                if "provider_remaining = :rem" in kw["UpdateExpression"]:
                    raise ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": "cond"}}, "UpdateItem")
                # Attempt 3 sets ONLY provider_reset_at!
                self.item["provider_reset_at"] = vals[":rst"]
                return {"Attributes": dict(self.item)}

        # (a) Remaining-only row 3001 + out-of-order (3002, reset_at=now+100) -> fills provider_reset_at keeping 3001!
        ddb1 = Attempt3Ddb({"match": {"S": f"quota#utc#{day}"}, "provider_remaining": {"N": "3001"}})
        ds1 = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=ddb1)
        out1 = ds1.record_provider_quota(day, remaining=3002, reset_at=int(now_ts + 100), limit=7500, now=now_ts)
        self.assertEqual(out1.get("provider_remaining"), 3001)
        self.assertEqual(out1.get("provider_reset_at"), int(now_ts + 100), f"R5-P1-2: Attempt 3 must initialize provider_reset_at on higher remaining: {calls}")
        self.assertEqual(len(calls), 3)
        self.assertNotIn("provider_remaining", calls[2]["UpdateExpression"])

        # (b) Same-window (3001, 110) + (3002, 125) -> Attempt 3 condition allows provider_reset_at < :rst & >= :rst_cutoff!
        self.assertIn("provider_reset_at >= :rst_cutoff AND provider_reset_at < :rst", calls[2]["ConditionExpression"])

    def test_R6_P1_3_delayed_response_anchors_reset_at_to_receipt_time_not_drain_time(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamMailbox, StreamSlot, run_stream

        t0 = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        clk = {"now": t0}
        st = MemoryStore()
        day = "2026-12-03"

        # 1. poll_batch(): response completes at t0 (reset_seconds=43200 -> reset_at = 24:00:00),
        #    then clock jumps +75s before drain -> recorded reset_at MUST still be 24:00:00 (NOT 24:01:15)!
        got_resp = threading.Event()
        release_drain = threading.Event()
        class DelayedBatchClient:
            def fetch(self, ep, timeout=8):
                return type("R", (), {"data": _doc("m_del001", fetched_at=t0), "quota": {"remaining": 4000, "reset_seconds": 43200, "limit": 7500}})()

        ad = PitchApiLiveAdapter(client=DelayedBatchClient(), store=st, clock=lambda: clk["now"], daily_budget=4000, quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_del001", t0 - timedelta(minutes=10), "H", "A")
            # Submit directly via poll_batch, advancing clock +75s right before _drain_completed!
            orig_drain = ad._drain_completed
            def slow_drain(*a, **kw):
                if ad._inflight:
                    for f in list(ad._inflight.keys()):
                        f.result(timeout=2.0)
                    clk["now"] = t0 + timedelta(seconds=75)
                return orig_drain(*a, **kw)
            ad._drain_completed = slow_drain
            ad.poll_batch([({"match": "m_del001", "provider_match": "m_del001", "status": "in_play"}, fx)], t0)
            rec = st.get_daily_quota(day)
            expected_rst = int((t0 + timedelta(seconds=43200)).timestamp())
            self.assertEqual(rec["provider_reset_at"], expected_rst, f"R5-P1-3: reset_at must anchor to receipt time t0, not drain time t0+75s: {rec}")
            # Subsequent prompt reserve warning at t0+75s (reset_seconds=43125 -> reset_at=24:00:00) MUST NOT be rejected!
            ad._sync_quota_headers({"remaining": 3000, "reset_seconds": 43125, "limit": 7500}, t0 + timedelta(seconds=75))
            self.assertEqual(st.get_daily_quota(day)["provider_remaining"], 3000, "R5-P1-3: prompt reserve warning must not be rejected as older window")
        finally:
            ad.close()

        # 2. stream.py run_stream() attaches received_at to opened/failed notices!
        mb = StreamMailbox(threading.Event())
        slot = StreamSlot(1, "m_stq001", "m_stq001", Fixture("m_stq001", t0, "H", "A"), t0)
        slot.stop.set()
        fake_stream = type("S", (), {"quota": {"remaining": 4000, "reset_seconds": 100}, "read": lambda self, n: b"", "close": lambda self: None})()
        run_stream(slot, lambda: fake_stream, mb, clock=lambda: t0)
        items = mb.take_batch()
        opened_info = [info for _, _, kind, info in items if kind == "opened"][0]
        self.assertEqual(opened_info.get("received_at"), t0, f"R5-P1-3: stream opened notice must carry received_at: {opened_info}")

    def test_R6_P1_4_explicit_zero_reset_seconds_is_expired_deadline_not_midnight(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore

        t = datetime(2026, 12, 3, 0, 0, 1, tzinfo=timezone.utc)
        st = MemoryStore()
        ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t, quota_reserve=3000, log=lambda _: None)
        try:
            ad._sync_quota_headers({"remaining": 3000, "reset_seconds": 0, "limit": 7500}, t)
            row = st.get_daily_quota("2026-12-03")
            self.assertEqual(row.get("provider_reset_at"), int(t.timestamp()), f"R5-P1-4: reset_seconds=0 must persist explicit expired deadline, not None: {row}")
            self.assertIsNone(ad._daily_paused_until, "R5-P1-4: reset_seconds=0 must NOT embargo fresh day until midnight")
            self.assertIsNone(st.get_quota_account(), "R5-P1-4: reset_seconds=0 must NOT write 24h account embargo")
        finally:
            ad.close()

    def test_R6_P1_5_daily_quota_exceeded_honors_short_quota_reset_seconds(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchError

        t = datetime(2026, 12, 3, 2, 0, 0, tzinfo=timezone.utc)
        st = MemoryStore()
        ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t, quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_dq0001", t - timedelta(minutes=10), "H", "A")
            err = PitchError("DAILY_QUOTA_EXCEEDED", 429, retry_after=None, quota={"remaining": 0, "reset_seconds": 100, "limit": 7500})
            ad._handle_fetch_error(fx, err, t)
            self.assertIsNotNone(ad._daily_paused_until)
            pause_s = (ad._daily_paused_until - t).total_seconds()
            self.assertLessEqual(pause_s, 105.0, f"R5-P1-5: DAILY_QUOTA_EXCEEDED with X-Quota-Reset: 100 must NOT inflate pause to midnight; got {pause_s}s")
            acct = st.get_quota_account()
            self.assertLessEqual(acct["provider_paused_until"] - t.timestamp(), 105.0, f"R5-P1-5: quota#account embargo must honor 100s reset: {acct}")

            # Huge integer retry_after must clamp safely without OverflowError!
            err_huge = PitchError("DAILY_QUOTA_EXCEEDED", 429, retry_after=10**400, quota=None)
            ad._handle_fetch_error(fx, err_huge, t)
            self.assertLessEqual((ad._daily_paused_until - t).total_seconds(), 86401.0)
        finally:
            ad.close()

    def test_R6_P1_6_deploy_live_stack_rechecks_running_tasks_mid_deploy_when_td_changes(self):
        import subprocess
        repo = ROOT.parent

        # 1. Pre-stack list-tasks is empty, Pass 1 rolls TD :10 -> :11, post-stack list-tasks finds a task launched mid-deploy -> MUST schedule Pass 2 RolloverSchedule!
        mid_deploy_harness = r'''
set -euo pipefail
STACK_CALLS=0
LIST_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {
  AWS_CODE="" AWS_ERROR="" AWS_OUT=""
  if [[ "$1 $2" == "cloudformation describe-stacks" ]]; then
    if [[ "$*" == *"ApiKeyExpires"* ]]; then AWS_OUT="9999999999"; return 0; fi
    if [[ "$*" == *"ImageTag"* ]]; then AWS_OUT="deadbeef"; return 0; fi
    if [[ "$*" == *"LiveProvider"* ]]; then AWS_OUT="pitchapi"; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then
      if [ "$STACK_CALLS" -eq 0 ]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10"; else AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; fi
      return 0
    fi
    return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    LIST_CALLS=$((LIST_CALLS + 1))
    if [ "$LIST_CALLS" -eq 1 ]; then
      AWS_OUT=""
    else
      AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/mid-deploy-task"
    fi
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
echo "TOTAL_STACK_CALLS=$STACK_CALLS"
'''
        r1 = subprocess.run(["bash", "-c", mid_deploy_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertIn("TOTAL_STACK_CALLS=2", r1.stdout, f"R5-P1-6: mid-deploy task launch must trigger Pass 2 rollover schedule:\n{r1.stdout}")
        self.assertRegex(r1.stdout, r"STACK_CALL_2:.*LiveRolloverAt=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")

        # 2. Post-stack list-tasks fails after TD change -> MUST fail closed (non-zero)!
        err_mid_harness = mid_deploy_harness.replace(
            'AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/mid-deploy-task"',
            'AWS_CODE="ThrottlingException"; AWS_OUT=""; return 1',
        )
        r2 = subprocess.run(["bash", "-c", err_mid_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(r2.returncode, 0, f"R5-P1-6: post-stack ecs list-tasks error must fail closed:\nstdout={r2.stdout}\nstderr={r2.stderr}")

    def test_R6_P2_1_reconnect_handlers_route_through_ingestor_should_stop_grace(self):
        import psycopg
        from vega.live import ingestor as ing_mod
        from vega.live.store import MemoryStore

        st = MemoryStore()
        calls = [0]
        class GuardTaskDef:
            def check(self, now):
                return "task_def_changed"
        orig_step = ing_mod.Ingestor.step
        def flaky_db_step(self_ing):
            calls[0] += 1
            if calls[0] == 1:
                raise psycopg.OperationalError("transient db blip")
            # On call 2 (after reconnect), verify we stayed alive through grace instead of immediate exit!
            self_ing.stop_reason = "test_done"
            return False

        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"provider": "pitchapi", "fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            env = {
                "V2_LIVE_PROVIDER": "replay", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": STREAM_DSN,
                "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_ROLLOVER_GRACE_SECONDS": "120",
            }
            out = io.StringIO()
            with patch.object(ing_mod.Ingestor, "step", flaky_db_step), patch.object(ing_mod.time, "sleep", lambda _: None), contextlib.redirect_stdout(out):
                rc = ing_mod.main(
                    ["--replay", feed_path, "--until-idle", "--interval", "0.01"],
                    env=env, store_factory=lambda _: st, connect_fn=lambda url: None,
                    publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: GuardTaskDef(),
                )
            self.assertEqual(rc, 0, out.getvalue())
            self.assertEqual(calls[0], 2, f"R5-P2-1: DB reconnect handler must respect rollover grace on task_def_changed:\n{out.getvalue()}")
        finally:
            os.unlink(feed_path)

    def test_R6_P2_2_rollover_ready_short_ttl_heartbeat_refreshes_and_rejects_stale_marker(self):
        from vega.live import ingestor as ing_mod
        from vega.live.store import INGESTOR, MemoryStore

        base = _utc()
        st = MemoryStore()
        # 1. Stale marker (ready_at 30s old, even if expires_at is far in future) MUST be rejected!
        ing = ing_mod.Ingestor(None, type("A", (), {"name": "x", "provider": "x"})(), st, ing_mod.NoopPublisher(), clock=lambda: base, owner="inc-1")
        ing._rollover_detected_at = base
        stale_marker = {"ready_owner": "dead-oom-task", "ready_at": (base - timedelta(seconds=30)).timestamp(), "expires_at": (base + timedelta(seconds=120)).timestamp()}
        self.assertFalse(ing._successor_ready(stale_marker, base), "R5-P2-2: stale rollover marker (>20s old) must be rejected")

        # 2. main(V2_LIVE_WAIT_ROLLOVER=1) refreshes short-TTL (<=25s) marker on every tick and recovers from tick-1 write failure!
        now_ts = _utc().timestamp()
        st.lease(INGESTOR, "old-inc", now_ts + 60.0, now_ts)
        sig_calls = []
        orig_sig = st.signal_rollover_ready
        def flaky_sig(owner, *, now, expires_at):
            sig_calls.append(expires_at - now)
            if len(sig_calls) == 1:
                raise RuntimeError("transient ddb write error")
            if len(sig_calls) >= 2:
                st.release_lease(INGESTOR, "old-inc")
            return orig_sig(owner, now=now, expires_at=expires_at)
        st.signal_rollover_ready = flaky_sig

        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"provider": "pitchapi", "fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            env = {
                "V2_LIVE_PROVIDER": "replay", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": STREAM_DSN,
                "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_WAIT_ROLLOVER": "1", "V2_LIVE_ROLLOVER_WAIT_SECONDS": "2", "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
            }
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = ing_mod.main(
                    ["--replay", feed_path, "--once"], env=env, store_factory=lambda _: st,
                    connect_fn=lambda url: None, publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: None,
                )
            self.assertEqual(rc, 0, out.getvalue())
            self.assertGreaterEqual(len(sig_calls), 2, f"R5-P2-2: must refresh rollover#ready on every wait tick: {sig_calls}")
            self.assertLessEqual(max(sig_calls), 25.0, f"R5-P2-2: rollover#ready TTL must be short (<=25s), got {sig_calls}")
        finally:
            os.unlink(feed_path)

    def test_R6_P2_3_cfn_rollback_cancels_armed_rollover_grace(self):
        from vega.live import ingestor as ing_mod
        from vega.live.store import MemoryStore

        base = _utc()
        clk = {"now": base}
        tds = iter(["arn:td:2", "arn:td:1"])
        class RollbackSched:
            def get_schedule(self, Name):
                return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": next(tds)}}}
        guard = ing_mod.ScheduleGuard("vega-v2-live-ingestor", client=RollbackSched(), interval=30.0, initial_task_def_arn="arn:td:1", log=lambda _: None)
        ing = ing_mod.Ingestor(None, type("A", (), {"name": "x", "provider": "x"})(), MemoryStore(), ing_mod.NoopPublisher(), clock=lambda: clk["now"], owner="inc-rb", schedule_guard=guard, rollover_grace_seconds=120.0)
        # Check 1 sees TD :2 -> arms grace!
        self.assertFalse(ing._should_stop(clk["now"]))
        self.assertIsNotNone(ing._rollover_detected_at)
        # Check 2 (+31s) sees CFN rolled back to TD :1 -> MUST cancel grace!
        clk["now"] = base + timedelta(seconds=31)
        self.assertFalse(ing._should_stop(clk["now"]))
        self.assertIsNone(ing._rollover_detected_at, "R5-P2-3: CFN rollback to _initial_td_id must cancel armed rollover grace")
        # Even after +130s, incumbent stays running because rollback cancelled grace!
        clk["now"] = base + timedelta(seconds=130)
        guard._last_check = clk["now"]  # throttled check
        self.assertFalse(ing._should_stop(clk["now"]))

    def test_R6_P2_4_remaining_only_refusal_never_spills_past_utc_midnight(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore

        t = datetime(2026, 12, 3, 23, 59, 30, tzinfo=timezone.utc)
        midnight = datetime(2026, 12, 4, 0, 0, 0, tzinfo=timezone.utc)
        ad = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: t, quota_reserve=3000, log=lambda _: None)
        try:
            ad._apply_quota_refusal("2026-12-03", {"live_calls": 4000, "provider_remaining": 2900}, t)
            self.assertEqual(ad._daily_paused_until, midnight, f"R5-P2-4: _apply_quota_refusal must stop at exact 00:00:00Z, not spill past midnight; got {ad._daily_paused_until}")
            ad._daily_paused_until = None
            ad._sync_quota_headers({"remaining": 2900, "reset_seconds": None, "limit": 7500}, t)
            self.assertEqual(ad._daily_paused_until, midnight, f"R5-P2-4: _sync_quota_headers remaining-only pause must stop at exact 00:00:00Z; got {ad._daily_paused_until}")
        finally:
            ad.close()

    def test_R6_P2_5_quiet_confirmation_priority_and_max_rpm_1_idle_tier2_slot(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamSlot

        base = _utc()
        ad = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: base, max_rpm=1, log=lambda _: None)
        try:
            # 1. Open pre-warm stream with quiet confirmation due (>=120s silent) MUST classify as priority=True!
            st_q = {"match": "m_qc0001", "provider_match": "m_qc0001", "status": "scheduled", "kickoff_at": _iso(base - timedelta(seconds=100))}
            slot = StreamSlot(1, "m_qc0001", "m_qc0001", Fixture("m_qc0001", base - timedelta(seconds=100), "H", "A"), base - timedelta(seconds=140))
            slot.state = "open"
            slot.opened_at = base - timedelta(seconds=135)
            ad._streams["m_qc0001"] = slot
            self.assertTrue(ad._is_priority_state(st_q, "m_qc0001", base), "R5-P2-5: due quiet REST confirmation on open stream must be priority=True")

            # 2. At max_rpm=1 with 1 open stream (0 REST in_play) + 1 newly kicked-off scheduled match -> reserved_rpm must be 0!
            st_new = {"match": "m_ko1rpm", "provider_match": "m_ko1rpm", "status": "scheduled", "kickoff_at": _iso(base - timedelta(seconds=5))}
            slot.opened_at = base - timedelta(seconds=10)  # quiet confirmation not due yet
            prof = ad.workload_profile([st_q, st_new], base)
            self.assertEqual(prof["reserved_rpm"], 0, f"R5-P2-5: max_rpm=1 with 0 REST in_play must not starve newly kicked-off match: {prof}")
        finally:
            ad._streams.clear()
            ad.close()

    def test_R6_P2_6_exposure_public_to_off_stops_immediately_zero_grace(self):
        from vega.live import ingestor as ing_mod
        from vega.live.store import MemoryStore

        live_yaml = (ROOT.parent / "infra/aws/live.yaml").read_text()
        self.assertIn("exposure=${LiveExposure}", live_yaml, "R5-P2-6: live.yaml IngestorSchedule Description must carry exposure=${LiveExposure}")

        base = _utc()
        class OffExposureSched:
            def get_schedule(self, Name):
                return {
                    "State": "ENABLED",
                    "Description": "Starts the live ingestor (python -m vega.live --until-idle; exposure=off)",
                    "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:td:2"}},
                }
        guard = ing_mod.ScheduleGuard("vega-v2-live-ingestor", client=OffExposureSched(), interval=30.0, initial_task_def_arn="arn:td:1", exposed=True, log=lambda _: None)
        ing = ing_mod.Ingestor(None, type("A", (), {"name": "x", "provider": "x"})(), MemoryStore(), ing_mod.NoopPublisher(), clock=lambda: base, owner="inc-exp", schedule_guard=guard, rollover_grace_seconds=120.0)
        self.assertTrue(ing._should_stop(base), "R5-P2-6: public -> off exposure switch must stop immediately with 0s grace")
        self.assertEqual(ing.stop_reason, "exposure_disabled")

    def test_R7_P1_1_sse_error_receipt_poll_clock_and_rate_limit_receipt_anchoring(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.live.stream import StreamMailbox, StreamSlot, run_stream
        from vega.pitchapi import PitchError

        # 1. In-band SSE event: error DAILY_QUOTA_EXCEEDED arriving at 23:59:59Z, drained at 00:00:01Z next day
        #    MUST anchor to error receipt (23:59:59Z -> midnight 00:00:00Z <= now) and NOT embargo Dec 3–Dec 4!
        t_before = datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc)
        t_after = datetime(2026, 12, 3, 0, 0, 1, tzinfo=timezone.utc)
        clock = [t_before]

        class FakeSseStream:
            quota = None
            def __init__(self):
                self._chunks = [b'event: error\ndata: {"error":{"code":"DAILY_QUOTA_EXCEEDED","message":"quota"}}\n\n', b""]
            def read(self, n):
                return self._chunks.pop(0) if self._chunks else b""
            def close(self):
                pass

        class FakeSseClient:
            def open_stream(self, path, **kwargs):
                return FakeSseStream()

        store1 = MemoryStore()
        ad1 = PitchApiLiveAdapter(client=FakeSseClient(), store=store1, clock=lambda: clock[0], log=lambda _: None)
        try:
            fx1 = Fixture("m_r7p11a", t_before - timedelta(minutes=10), "H", "A")
            slot1 = StreamSlot(1, "m_r7p11a", "m_r7p11a", fx1, t_before)
            ad1._streams["m_r7p11a"] = slot1
            mb1 = StreamMailbox(wake=threading.Event())
            run_stream(slot1, lambda: FakeSseStream(), mb1, clock=lambda: clock[0])
            clock[0] = t_after
            closed_notices = [item for item in mb1.take_batch() if item[0] == "control" and item[2] == "closed"]
            self.assertEqual(len(closed_notices), 1)
            self.assertEqual(closed_notices[0][3].get("received_at"), t_before, "R6-P1-1: closed notice must carry error_received_at")
            ad1._stream_control(slot1, "closed", closed_notices[0][3], t_after)
            self.assertIsNone(ad1._daily_paused_until, f"R6-P1-1: pre-midnight SSE error drained after 00:00Z must not embargo next day: {ad1._daily_paused_until}")
            self.assertIsNone(store1.get_state(QUOTA_ACCOUNT_KEY))
        finally:
            ad1._streams.clear()
            ad1.close()

        # 2. Synchronous poll(): 7 s fetch returning RATE_LIMIT_EXCEEDED(retry_after=5) must use post-fetch done_now
        #    for BOTH now and received_at -> embargo until done_now + 5 s (not expired admit_now + 5 s)!
        t0 = _utc()
        p_clock = [t0]

        class Slow429Client:
            def fetch(self, path, **kwargs):
                p_clock[0] = t0 + timedelta(seconds=7)
                raise PitchError("RATE_LIMIT_EXCEEDED", status=429, retry_after=5)

        store2 = MemoryStore()
        ad2 = PitchApiLiveAdapter(client=Slow429Client(), store=store2, clock=lambda: p_clock[0], log=lambda _: None)
        try:
            fx2 = Fixture("m_r7p11b", t0 - timedelta(minutes=10), "H", "A")
            ad2.poll(fx2)
            self.assertEqual(ad2._embargo_until, t0 + timedelta(seconds=12), f"R6-P1-1: poll() must anchor 429 to post-fetch done_now: {ad2._embargo_until}")
        finally:
            ad2.close()

        # 3. Delayed RATE_LIMIT_EXCEEDED received at t0 (retry_after=5 -> expires t0+5) drained at t0+8s -> NO embargo!
        store3 = MemoryStore()
        ad3 = PitchApiLiveAdapter(client=object(), store=store3, clock=lambda: t0 + timedelta(seconds=8), log=lambda _: None)
        try:
            fx3 = Fixture("m_r7p11c", t0 - timedelta(minutes=10), "H", "A")
            ad3._handle_fetch_error(
                fx3,
                PitchError("RATE_LIMIT_EXCEEDED", status=429, retry_after=5),
                t0 + timedelta(seconds=8),
                received_at=t0,
            )
            self.assertIsNone(ad3._embargo_until, f"R6-P1-1: expired RATE_LIMIT_EXCEEDED must not set _embargo_until: {ad3._embargo_until}")
            self.assertIsNone(store3.get_state(QUOTA_ACCOUNT_KEY), "R6-P1-1: expired RATE_LIMIT_EXCEEDED must not persist account embargo")
        finally:
            ad3.close()

    def test_R7_P1_2_daily_quota_429_superseded_window_retry_after_precedence_and_zero_reset_no_spill(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        day = "2026-12-02"
        fx = Fixture("m_r7p12", now - timedelta(minutes=10), "H", "A")

        # 1. Superseded older DAILY_QUOTA_EXCEEDED (reset_seconds=0) against durable healthy newer window (7000 rem, reset +43200s)
        #    MUST return cleanly with ZERO embargo!
        store1 = MemoryStore()
        store1.record_provider_quota(day, remaining=7000, reset_at=now.timestamp() + 43200.0, limit=10000, now=now.timestamp())
        ad1 = PitchApiLiveAdapter(client=object(), store=store1, clock=lambda: now, quota_reserve=3000, log=lambda _: None)
        try:
            err_sup = PitchError("DAILY_QUOTA_EXCEEDED", status=429, quota={"remaining": 0, "reset_seconds": 0, "limit": 10000})
            ad1._handle_fetch_error(fx, err_sup, now, received_at=now)
            self.assertIsNone(ad1._daily_paused_until, f"R6-P1-2: superseded 429 must not embargo healthy account: {ad1._daily_paused_until}")
            self.assertIsNone(store1.get_state(QUOTA_ACCOUNT_KEY), "R6-P1-2: superseded 429 must not persist quota#account embargo")
        finally:
            ad1.close()

        # 2. DAILY_QUOTA_EXCEEDED with quota={remaining:0, reset_seconds:None} and Retry-After: 100
        #    MUST embargo for 100 s (NOT midnight 43200 s via _sync_quota_headers)!
        store2 = MemoryStore()
        ad2 = PitchApiLiveAdapter(client=object(), store=store2, clock=lambda: now, quota_reserve=3000, log=lambda _: None)
        try:
            err_ra = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=100, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
            ad2._handle_fetch_error(fx, err_ra, now, received_at=now)
            expected = now + timedelta(seconds=100)
            self.assertEqual(ad2._daily_paused_until, expected, f"R6-P1-2: Retry-After 100 must not be overridden by midnight: {ad2._daily_paused_until}")
            acct = store2.get_state(QUOTA_ACCOUNT_KEY) or {}
            self.assertAlmostEqual(float(acct.get("provider_paused_until", 0)), expected.timestamp(), delta=1.0)
        finally:
            ad2.close()

        # 3. Expired DAILY_QUOTA_EXCEEDED (reset_seconds=0 on empty store) MUST NOT inflate to now + 60 s!
        store3 = MemoryStore()
        ad3 = PitchApiLiveAdapter(client=object(), store=store3, clock=lambda: now, quota_reserve=3000, log=lambda _: None)
        try:
            err_zero = PitchError("DAILY_QUOTA_EXCEEDED", status=429, quota={"remaining": 0, "reset_seconds": 0, "limit": 10000})
            ad3._handle_fetch_error(fx, err_zero, now, received_at=now)
            self.assertIsNone(ad3._daily_paused_until, f"R6-P1-2: expired reset=0 429 must not inflate +60s: {ad3._daily_paused_until}")
            self.assertIsNone(store3.get_state(QUOTA_ACCOUNT_KEY))
        finally:
            ad3.close()

    def test_R7_P1_3_deploy_live_stack_first_upgrade_stopped_task_and_always_validates_post_td(self):
        import subprocess
        repo = ROOT.parent

        # 1. First upgrade from ff8d886c: prev_live_td="" (unexported), pre-stack RUNNING="",
        #    Pass 1 produces new_live_td=":11", post-stack RUNNING="", post-stack STOPPED shows old :10 task
        #    that stopped during deploy -> MUST schedule Pass 2 RolloverSchedule!
        stopped_harness = r'''
set -euo pipefail
STACK_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
STOPPED_TS=$(python3 -c 'import time; print(time.time() + 10)')
call() {
  AWS_CODE="" AWS_ERROR="" AWS_OUT=""
  if [[ "$1 $2" == "cloudformation describe-stacks" ]]; then
    if [[ "$*" == *"ApiKeyExpires"* ]]; then AWS_OUT="9999999999"; return 0; fi
    if [[ "$*" == *"LiveProvider"* ]]; then AWS_OUT="pitchapi"; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then
      if [ "$STACK_CALLS" -eq 0 ]; then AWS_OUT=""; else AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; fi
      return 0
    fi
    AWS_OUT=""; return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    if [[ "$*" == *"STOPPED"* ]]; then
      AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/old-exited"
      return 0
    fi
    AWS_OUT="None"
    return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    AWS_OUT="{\"tasks\":[{\"taskArn\":\"arn:aws:ecs:us-east-2:123:task/vega-v2/old-exited\",\"taskDefinitionArn\":\"arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10\",\"stoppedAt\":${STOPPED_TS}}]}"
    return 0
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }
IMAGE=newimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
echo "TOTAL_STACK_CALLS=$STACK_CALLS"
'''
        r1 = subprocess.run(["bash", "-c", stopped_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertEqual(r1.returncode, 0, f"R6-P1-3 stopped-task rollover harness failed:\nstdout={r1.stdout}\nstderr={r1.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=2", r1.stdout, f"R6-P1-3: old-revision task stopped mid-Pass-1 must trigger Pass 2 rollover:\n{r1.stdout}")
        self.assertRegex(r1.stdout, r"STACK_CALL_2:.*LiveRolloverAt=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")

        # 2. Post-stack IngestorTaskDefinition empty even when prev_live_td="" and live_running="" -> MUST fail closed!
        empty_td_harness = stopped_harness.replace(
            'AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"',
            'AWS_OUT=""',
        )
        r2 = subprocess.run(["bash", "-c", empty_td_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(r2.returncode, 0, f"R6-P1-3: empty post-stack IngestorTaskDefinition must ALWAYS fail closed:\nstdout={r2.stdout}\nstderr={r2.stderr}")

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

    def test_R7_P2_1_poll_priority_ranks_due_quiet_confirmation_tier_1(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamSlot

        base = _utc()
        ad = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: base, log=lambda _: None)
        try:
            st_quiet = {"match": "m_qct1", "provider_match": "m_qct1", "status": "scheduled", "kickoff_at": _iso(base - timedelta(seconds=100)), "last_polled_at": _iso(base - timedelta(seconds=130))}
            slot = StreamSlot(1, "m_qct1", "m_qct1", Fixture("m_qct1", base - timedelta(seconds=100), "H", "A"), base - timedelta(seconds=140))
            slot.state = "open"
            slot.opened_at = base - timedelta(seconds=135)
            ad._streams["m_qct1"] = slot
            st_ip = {"match": "m_ipt1", "provider_match": "m_ipt1", "status": "in_play", "kickoff_at": _iso(base - timedelta(minutes=20)), "last_polled_at": _iso(base - timedelta(seconds=30))}
            st_t2 = {"match": "m_sct2", "provider_match": "m_sct2", "status": "scheduled", "kickoff_at": _iso(base + timedelta(minutes=2)), "last_polled_at": _iso(base - timedelta(seconds=200))}

            p_quiet = ad.poll_priority(st_quiet, base)
            p_ip = ad.poll_priority(st_ip, base)
            p_t2 = ad.poll_priority(st_t2, base)
            self.assertEqual(p_quiet[0], 1, f"R6-P2-1: due quiet confirmation on open stream must be Tier 1, got {p_quiet}")
            self.assertEqual(p_ip[0], 1)
            self.assertEqual(p_t2[0], 2)
            self.assertLess(p_quiet, p_ip, "R6-P2-1: older due quiet confirmation must rotate fairly ahead of more-recently-polled REST in_play")
            self.assertLess(p_quiet, p_t2)
        finally:
            ad._streams.clear()
            ad.close()

    def test_R7_P2_2_rollover_grace_default_covers_pass2_schedule(self):
        from vega.live import ingestor as ing_mod

        self.assertGreaterEqual(
            ing_mod.ROLLOVER_GRACE_DEFAULT,
            210.0,
            f"R6-P2-2: ROLLOVER_GRACE_DEFAULT must be >= 210.0 s to cover Pass 2 RolloverSchedule + jitter, got {ing_mod.ROLLOVER_GRACE_DEFAULT}",
        )

    def test_R7_P2_3_pg_reconnect_handles_simultaneous_dynamodb_lease_error_boundedly(self):
        from botocore.exceptions import ClientError
        from vega.live import ingestor as ing_mod
        from vega.live.store import MemoryStore

        store = MemoryStore()
        lease_calls = {"n": 0, "failed_once": False}
        orig_lease = store.lease

        def flaky_lease(match, owner, until, now, **kw):
            lease_calls["n"] += 1
            if lease_calls["n"] == 2 and not lease_calls["failed_once"]:
                lease_calls["failed_once"] = True
                raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "blip"}}, "UpdateItem")
            return orig_lease(match, owner, until, now)

        store.lease = flaky_lease

        class FakeConn:
            def close(self):
                pass

        step_calls = {"n": 0}
        class FlakyPgIngestor:
            def __init__(self, conn, adapter, st, pub, **kw):
                self.conn = conn
                self.store = st
                self.stop_reason = None
                self._has_ingestor_lease = False
                self._last_lease_at = None
                self.cleared = 0
            def set_conn(self, conn):
                self.conn = conn
            def _clear_caches(self):
                self.cleared += 1
            def _should_stop(self, now=None):
                return False
            def step(self):
                step_calls["n"] += 1
                if step_calls["n"] == 1:
                    raise ing_mod.psycopg.OperationalError("pg dropped")
                # On recovery after simultaneous DynamoDB lease error, _last_lease_at MUST have been reset to None so lease re-confirms!
                assert self._last_lease_at is None, f"R6-P2-3: _last_lease_at must be reset for lease re-confirmation, got {self._last_lease_at}"
                return False
            def release_match_leases(self):
                pass

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            replay_path = Path(td) / "replay.json"
            replay_path.write_text('{"fixtures": [], "snapshots": {}}')
            env = {
                "V2_DATABASE_URL": "postgresql://unused/unused",
                "V2_LIVE_STATE_TABLE": "s",
                "V2_LIVE_EVENTS_TABLE": "e",
                "V2_LIVE_STATS_TABLE": "t",
            }
            orig_ing = ing_mod.Ingestor
            orig_sleep = ing_mod.time.sleep
            ing_mod.Ingestor = FlakyPgIngestor
            ing_mod.time.sleep = lambda s: None
            try:
                rc = ing_mod.main(
                    ["--replay", str(replay_path), "--once"],
                    env=env,
                    store_factory=lambda _names: store,
                    connect_fn=lambda *a, **kw: FakeConn(),
                    publisher_factory=lambda *a, **kw: ing_mod.NoopPublisher(),
                )
            finally:
                ing_mod.Ingestor = orig_ing
                ing_mod.time.sleep = orig_sleep

        self.assertEqual(rc, 0, "R6-P2-3: simultaneous PG + transient DynamoDB lease error must recover boundedly instead of crashing!")
        self.assertTrue(lease_calls["failed_once"])
        self.assertEqual(step_calls["n"], 2)

    def test_R8_P1_1_stream_chunk_receipt_stamped_before_mailbox_backpressure(self):
        from vega.live.model import Fixture
        from vega.live.stream import StreamMailbox, StreamSlot, run_stream

        t_before = datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc)
        t_after = datetime(2026, 12, 3, 0, 0, 1, tzinfo=timezone.utc)
        clock = [t_before]

        # Single TCP chunk contains snapshot #1, snapshot #2, AND event: error (DAILY_QUOTA_EXCEEDED).
        # Mailbox blocks on snapshot #2 until the clock crosses UTC midnight; error_received_at MUST still be t_before!
        chunk_bytes = (
            b'event: snapshot\ndata: {"data":{"match_id":"m1","status":"in_play"}}\n\n'
            b'event: snapshot\ndata: {"data":{"match_id":"m1","status":"in_play","minute":2}}\n\n'
            b'event: error\ndata: {"error":{"code":"DAILY_QUOTA_EXCEEDED"}}\n\n'
        )

        class OneChunkStream:
            quota = None
            def __init__(self):
                self._chunks = [chunk_bytes, b""]
            def read(self, n):
                return self._chunks.pop(0) if self._chunks else b""
            def close(self):
                pass

        fx = Fixture("m_r8p11", t_before - timedelta(minutes=10), "H", "A")
        slot = StreamSlot(1, "m_r8p11", "m_r8p11", fx, t_before)
        wake = threading.Event()
        mb = StreamMailbox(wake=wake)
        reader = threading.Thread(target=run_stream, args=(slot, lambda: OneChunkStream(), mb), kwargs={"clock": lambda: clock[0]}, daemon=True)
        reader.start()
        # Wait until snapshot #1 is queued (blocking snapshot #2 under real StreamMailbox backpressure!),
        # advance clock past UTC midnight, then drain snapshot #1 so reader finishes the chunk!
        deadline = time.monotonic() + 2.0
        while not mb.has_input() and time.monotonic() < deadline:
            time.sleep(0.005)
        time.sleep(0.02)
        clock[0] = t_after
        all_entries = []
        while reader.is_alive() or mb.has_input():
            all_entries.extend(list(mb.take_batch()))
            if reader.is_alive():
                time.sleep(0.005)
        reader.join(timeout=2.0)
        closed = [e for e in all_entries if e[0] == "control" and e[2] == "closed"]
        self.assertEqual(len(closed), 1)
        self.assertEqual(
            closed[0][3].get("received_at"),
            t_before,
            f"R7-P1-1: error_received_at must be stamped when chunk arrives ({t_before}), not after mailbox backpressure ({closed[0][3].get('received_at')})",
        )

    def test_R8_P1_2_daily_quota_429_window_comparison_cross_midnight_and_reset_only_row(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        fx = Fixture("m_r8p12", now - timedelta(minutes=10), "H", "A")

        # (a) Delayed 429 with X-Quota-Reset: 10 + Retry-After: 7200 against durable healthy window (+1800s, rem=7000)
        #     MUST compare durable rec_rst against incoming cand_rst_ts (+10s), NOT Retry-After (+7200s) -> ZERO embargo!
        st_a = MemoryStore()
        st_a.record_provider_quota("2026-12-02", remaining=7000, reset_at=now.timestamp() + 1800.0, limit=10000, now=now.timestamp())
        ad_a = PitchApiLiveAdapter(client=object(), store=st_a, clock=lambda: now, quota_reserve=3000, log=lambda _: None)
        try:
            err_a = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=7200, quota={"remaining": 0, "reset_seconds": 10, "limit": 10000})
            ad_a._handle_fetch_error(fx, err_a, now, received_at=now)
            self.assertIsNone(ad_a._daily_paused_until, f"R7-P1-2(a): must compare against cand_rst_ts (+10s), not Retry-After (7200s): {ad_a._daily_paused_until}")
            self.assertIsNone(st_a.get_state(QUOTA_ACCOUNT_KEY))
        finally:
            ad_a.close()

        # (b) Cross-midnight 429 received Dec 2 23:59:59Z with Retry-After: 7200 drained Dec 3 00:00:01Z when Dec 3
        #     durable row already holds healthy window (rem=7000, reset=Dec 4 00:00Z) -> ZERO embargo!
        t_rec = datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc)
        t_now = datetime(2026, 12, 3, 0, 0, 1, tzinfo=timezone.utc)
        st_b = MemoryStore()
        st_b.record_provider_quota("2026-12-03", remaining=7000, reset_at=datetime(2026, 12, 4, 0, 0, 0, tzinfo=timezone.utc).timestamp(), limit=10000, now=t_now.timestamp())
        ad_b = PitchApiLiveAdapter(client=object(), store=st_b, clock=lambda: t_now, quota_reserve=3000, log=lambda _: None)
        try:
            err_b = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=7200, quota={"remaining": 0, "reset_seconds": 1, "limit": 10000})
            ad_b._handle_fetch_error(fx, err_b, t_now, received_at=t_rec)
            self.assertIsNone(ad_b._daily_paused_until, f"R7-P1-2(b): cross-midnight 429 must check now_day healthy row: {ad_b._daily_paused_until}")
            self.assertIsNone(st_b.get_state(QUOTA_ACCOUNT_KEY))
        finally:
            ad_b.close()

        # (c) Reset-only durable row (provider_remaining is None, provider_reset_at=+43200s) MUST NOT suppress live Retry-After: 100!
        st_c = MemoryStore()
        st_c.record_provider_quota("2026-12-02", remaining=None, reset_at=now.timestamp() + 43200.0, limit=10000, now=now.timestamp())
        ad_c = PitchApiLiveAdapter(client=object(), store=st_c, clock=lambda: now, quota_reserve=3000, log=lambda _: None)
        try:
            err_c = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=100, quota={"remaining": 0, "reset_seconds": 10, "limit": 10000})
            ad_c._handle_fetch_error(fx, err_c, now, received_at=now)
            self.assertEqual(ad_c._daily_paused_until, now + timedelta(seconds=100), f"R7-P1-2(c): reset-only durable row must not suppress live Retry-After 100: {ad_c._daily_paused_until}")
        finally:
            ad_c.close()

    def test_R8_P1_3_deploy_live_stack_stopping_failures_batching_and_retry_pass2_validation(self):
        import subprocess
        repo = ROOT.parent

        # (a) Old-revision task in lastStatus=STOPPING (no stoppedAt yet) -> MUST trigger Pass 2 RolloverSchedule!
        stopping_harness = r'''
set -euo pipefail
STACK_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {
  AWS_CODE="" AWS_ERROR="" AWS_OUT=""
  if [[ "$1 $2" == "cloudformation describe-stacks" ]]; then
    if [[ "$*" == *"ApiKeyExpires"* ]]; then AWS_OUT="9999999999"; return 0; fi
    if [[ "$*" == *"LiveProvider"* ]]; then AWS_OUT="pitchapi"; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then
      if [ "$STACK_CALLS" -eq 0 ]; then AWS_OUT=""; else AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; fi
      return 0
    fi
    AWS_OUT=""; return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    if [[ "$*" == *"STOPPED"* ]]; then
      AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/old-stopping"
      return 0
    fi
    AWS_OUT="None"; return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    AWS_OUT='{"tasks":[{"taskArn":"arn:aws:ecs:us-east-2:123:task/vega-v2/old-stopping","taskDefinitionArn":"arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10","lastStatus":"STOPPING"}],"failures":[]}'
    return 0
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }
IMAGE=newimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
echo "TOTAL_STACK_CALLS=$STACK_CALLS"
'''
        ra = subprocess.run(["bash", "-c", stopping_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertEqual(ra.returncode, 0, f"R7-P1-3(a) failed:\n{ra.stdout}\n{ra.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=2", ra.stdout, f"R7-P1-3(a): STOPPING old-revision task without stoppedAt must schedule Pass 2:\n{ra.stdout}")

        # (b) ecs describe-tasks returns non-empty failures -> MUST fail closed (non-zero)!
        failures_harness = stopping_harness.replace(
            'AWS_OUT=\'{"tasks":[{"taskArn":"arn:aws:ecs:us-east-2:123:task/vega-v2/old-stopping","taskDefinitionArn":"arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10","lastStatus":"STOPPING"}],"failures":[]}\'',
            'AWS_OUT=\'{"tasks":[],"failures":[{"arn":"arn:aws:ecs:us-east-2:123:task/vega-v2/old-stopping","reason":"MISSING"}]}\'',
        )
        rb = subprocess.run(["bash", "-c", failures_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(rb.returncode, 0, f"R7-P1-3(b): non-empty describe-tasks failures must fail closed:\n{rb.stdout}\n{rb.stderr}")

        # (c) >100 STOPPED ARNs: matching old task is ARN #105 (in 2nd batch of 100) -> MUST inspect batch #2 and schedule Pass 2!
        batch_harness = r'''
set -euo pipefail
STACK_CALLS=0
DESC_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
STOPPED_TS=$(python3 -c 'import time; print(time.time() + 10)')
ALL_ARNS=$(python3 -c 'print(" ".join(f"arn:aws:ecs:us-east-2:123:task/vega-v2/t{i:03d}" for i in range(105)))')
call() {
  AWS_CODE="" AWS_ERROR="" AWS_OUT=""
  if [[ "$1 $2" == "cloudformation describe-stacks" ]]; then
    if [[ "$*" == *"ApiKeyExpires"* ]]; then AWS_OUT="9999999999"; return 0; fi
    if [[ "$*" == *"LiveProvider"* ]]; then AWS_OUT="pitchapi"; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then
      if [ "$STACK_CALLS" -eq 0 ]; then AWS_OUT=""; else AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; fi
      return 0
    fi
    AWS_OUT=""; return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    if [[ "$*" == *"STOPPED"* ]]; then AWS_OUT="$ALL_ARNS"; return 0; fi
    AWS_OUT="None"; return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    DESC_CALLS=$((DESC_CALLS + 1))
    if [[ "$*" == *"t104"* ]]; then
      AWS_OUT="{\"tasks\":[{\"taskArn\":\"arn:aws:ecs:us-east-2:123:task/vega-v2/t104\",\"taskDefinitionArn\":\"arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10\",\"lastStatus\":\"STOPPED\",\"stoppedAt\":${STOPPED_TS}}],\"failures\":[]}"
    else
      AWS_OUT='{"tasks":[],"failures":[]}'
    fi
    return 0
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }
IMAGE=newimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
echo "TOTAL_STACK_CALLS=$STACK_CALLS DESC_CALLS=$DESC_CALLS"
'''
        rc = subprocess.run(["bash", "-c", batch_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertEqual(rc.returncode, 0, f"R7-P1-3(c) failed:\n{rc.stdout}\n{rc.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=2 DESC_CALLS=2", rc.stdout, f"R7-P1-3(c): must describe >100 STOPPED ARNs across batches:\n{rc.stdout}")

        # (d) Retry after failed Pass 2: all params already match prev_live_td=:11, but pre-stack RUNNING task is still on :10
        #     -> MUST detect td != prev_live_td and schedule Pass 1 RolloverSchedule!
        retry_harness = r'''
set -euo pipefail
STACK_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {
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
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; return 0; fi
    return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/old-survivor"; return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    AWS_OUT='{"tasks":[{"taskArn":"arn:aws:ecs:us-east-2:123:task/vega-v2/old-survivor","taskDefinitionArn":"arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10","lastStatus":"RUNNING"}],"failures":[]}'
    return 0
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }
IMAGE=sameimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
echo "TOTAL_STACK_CALLS=$STACK_CALLS"
'''
        rd = subprocess.run(["bash", "-c", retry_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertEqual(rd.returncode, 0, f"R7-P1-3(d) failed:\n{rd.stdout}\n{rd.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=1", rd.stdout)
        self.assertRegex(rd.stdout, r"STACK_CALL_1:.*LiveRolloverAt=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", f"R7-P1-3(d): retry with older-revision running task must schedule Pass 1 RolloverSchedule:\n{rd.stdout}")

    def test_R8_P1_4_rollover_conditional_put_75s_extension_and_transient_store_errors(self):
        import tempfile
        from botocore.exceptions import ClientError
        from vega.live import ingestor as ing_mod
        from vega.live.store import DynamoStore, INGESTOR, MemoryStore

        # (b) ROLLOVER_CLAIM_EXTENSION_SECONDS must be >= 75.0 (covers StopTimeout 30s + 60s embargo hold)!
        self.assertGreaterEqual(ing_mod.ROLLOVER_CLAIM_EXTENSION_SECONDS, 75.0)

        # (a) Concurrent 2nd successor MUST NOT overwrite active or claimed sentinel (both MemoryStore & DynamoStore),
        #     while an expired unclaimed sentinel or stale claim (>90s old) CAN be replaced!
        ms = MemoryStore()
        self.assertTrue(ms.signal_rollover_ready("succ-1", now=100.0, expires_at=120.0))
        self.assertFalse(ms.signal_rollover_ready("succ-2", now=105.0, expires_at=125.0), "R7-P1-4(a): 2nd successor must not overwrite active sentinel")
        self.assertTrue(ms.claim_rollover_handoff("succ-1", "inc-1", now=106.0))
        self.assertFalse(ms.signal_rollover_ready("succ-2", now=130.0, expires_at=150.0), "R7-P1-4(a): 2nd successor must not overwrite claimed sentinel even after expires_at")
        self.assertTrue(ms.signal_rollover_ready("succ-2", now=200.0, expires_at=220.0), "R7-P1-4(a): stale claim (>90s) must be replaceable")
        self.assertEqual((ms.get_rollover_ready() or {}).get("ready_owner"), "succ-2")

        class FakeCondPutDdb:
            def __init__(self):
                self.item = None
            def get_item(self, **kw):
                return {"Item": dict(self.item)} if self.item else {}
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
                    if self.item.get("ready_owner", {}).get("S") != vals[":ro"]["S"] or "claimed_by" in self.item:
                        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                    self.item["claimed_by"] = vals[":inc"]
                    self.item["claimed_at"] = vals[":now"]
                    return {}
                raise AssertionError(f"Unexpected update_item: {cond}")
            def put_item(self, **kw):
                cond = kw.get("ConditionExpression", "")
                vals = kw.get("ExpressionAttributeValues", {})
                assert "attribute_not_exists(#m)" in cond and "claimed_at <= :claim_exp" in cond, f"R7-P1-4(a): PutItem must be conditioned: {cond}"
                if self.item is not None:
                    now_v = float(vals[":now"]["N"])
                    cexp_v = float(vals[":claim_exp"]["N"])
                    exp_v = float(self.item.get("expires_at", {}).get("N", "0"))
                    has_claim = "claimed_by" in self.item
                    c_at = float(self.item.get("claimed_at", {}).get("N", "999999999999"))
                    ok = (exp_v <= now_v and not has_claim) or (has_claim and c_at <= cexp_v)
                    if not ok:
                        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")
                self.item = dict(kw["Item"])
                return {}

        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FakeCondPutDdb())
        self.assertTrue(ds.signal_rollover_ready("succ-1", now=100.0, expires_at=120.0))
        self.assertFalse(ds.signal_rollover_ready("succ-2", now=105.0, expires_at=125.0))
        self.assertTrue(ds.claim_rollover_handoff("succ-1", "inc-1", now=106.0))
        self.assertFalse(ds.signal_rollover_ready("succ-2", now=130.0, expires_at=150.0))
        self.assertTrue(ds.signal_rollover_ready("succ-2", now=200.0, expires_at=220.0))

        # (c) Transient store.lease() error + ambiguous clear_rollover_ready() error on wait timeout ->
        #     retries lease(), enters claim extension instead of force-deleting & exiting 0, and acquires lease!
        st_c = MemoryStore()
        now_ts = _utc().timestamp()
        st_c.lease(INGESTOR, "inc-err", now_ts + 60.0, now_ts)
        orig_lease = st_c.lease
        orig_clear = st_c.clear_rollover_ready
        state_flags = {"lease_calls": 0, "clear_failed": False}

        def flaky_rollover_lease(match, owner, until, now, **kw):
            state_flags["lease_calls"] += 1
            if state_flags["lease_calls"] == 1:
                raise RuntimeError("transient ddb blip")
            return orig_lease(match, owner, until, now)

        def flaky_clear(owner, *, force=False):
            if not force and not state_flags["clear_failed"]:
                state_flags["clear_failed"] = True
                # Simulate incumbent releasing lease right after our ambiguous clear error!
                st_c.release_lease(INGESTOR, "inc-err", now=time.time())
                raise RuntimeError("ambiguous clear timeout")
            return orig_clear(owner, force=force)

        st_c.lease = flaky_rollover_lease
        st_c.clear_rollover_ready = flaky_clear

        ran = []
        class StubConn:
            def close(self):
                pass
        class StubIng:
            def __init__(self, *a, **kw):
                self.stop_reason = None
                self._has_ingestor_lease = False
                self._last_lease_at = None
            def step(self):
                ran.append(True)
                return False
            def release_match_leases(self):
                pass

        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "replay.json"
            rp.write_text('{"fixtures": [], "snapshots": {}}')
            env = {
                "V2_DATABASE_URL": "postgresql://unused/unused",
                "V2_LIVE_STATE_TABLE": "s",
                "V2_LIVE_EVENTS_TABLE": "e",
                "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_WAIT_ROLLOVER": "1",
                "V2_LIVE_ROLLOVER_WAIT_SECONDS": "0.06",
                "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
                "V2_LIVE_ROLLOVER_CLAIM_EXTENSION_SECONDS": "1.0",
            }
            orig_ing = ing_mod.Ingestor
            ing_mod.Ingestor = StubIng
            try:
                rc = ing_mod.main(
                    ["--replay", str(rp), "--once"],
                    env=env,
                    store_factory=lambda _n: st_c,
                    connect_fn=lambda *a, **kw: StubConn(),
                    publisher_factory=lambda *a, **kw: ing_mod.NoopPublisher(),
                )
            finally:
                ing_mod.Ingestor = orig_ing
        self.assertEqual(rc, 0)
        self.assertTrue(state_flags["clear_failed"])
        self.assertEqual(len(ran), 1, "R7-P1-4(c): transient lease() + ambiguous clear() errors must extend wait and acquire lease!")

    def test_R8_P2_1_stream_capacity_refusal_anchors_to_receipt_and_preserves_24h_retry(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.live.stream import StreamSlot
        from vega.pitchapi import PitchError

        t0 = _utc()
        ad = PitchApiLiveAdapter(client=object(), store=MemoryStore(), clock=lambda: t0, log=lambda _: None)
        try:
            fx = Fixture("m_r8p21", t0 - timedelta(minutes=10), "H", "A")
            slot = StreamSlot(1, "m_r8p21", "m_r8p21", fx, t0)
            ad._streams["m_r8p21"] = slot
            # 1. Expired STREAM_CAPACITY_EXCEEDED (received at t0 with retry_after=10, drained at t0+20s) -> NO embargo!
            ad._stream_control(
                slot,
                "failed",
                {"error": PitchError("STREAM_CAPACITY_EXCEEDED", status=429, retry_after=10), "received_at": t0},
                t0 + timedelta(seconds=20),
            )
            self.assertIsNone(ad._stream_embargo_until, f"R7-P2-1: expired stream capacity refusal must not set embargo: {ad._stream_embargo_until}")

            # 2. Valid 7200 s provider Retry-After must NOT be truncated to 3600 s!
            slot2 = StreamSlot(2, "m_r8p21", "m_r8p21", fx, t0 + timedelta(seconds=25))
            ad._streams["m_r8p21"] = slot2
            t_rcpt = t0 + timedelta(seconds=25)
            ad._stream_control(
                slot2,
                "failed",
                {"error": PitchError("STREAM_CAPACITY_EXCEEDED", status=429, retry_after=7200), "received_at": t_rcpt},
                t_rcpt + timedelta(seconds=5),
            )
            self.assertEqual(
                ad._stream_embargo_until,
                t_rcpt + timedelta(seconds=7200),
                f"R7-P2-1: 7200s Retry-After must be preserved (<=86400s) and anchored to receipt: {ad._stream_embargo_until}",
            )
        finally:
            ad._streams.clear()
            ad.close()

    def test_R9_P1_1_daily_429_without_remaining_never_self_suppresses(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        # Durable row at 23:59:00Z has remaining=7000, reset_at=None.
        # 429 carries X-Quota-Limit + Retry-After: 7200 (no remaining, no reset_seconds).
        # MUST NOT synthesize reset_seconds=7200 into durable row (keeping 7000) and suppress itself!
        now = datetime(2026, 12, 2, 23, 59, 0, tzinfo=timezone.utc)
        st = MemoryStore()
        st.record_provider_quota("2026-12-02", remaining=7000, reset_at=None, limit=10000, now=now.timestamp())
        ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: now, quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r9p11", now - timedelta(minutes=10), "H", "A")
            err = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=7200, quota={"limit": 10000, "remaining": None, "reset_seconds": None})
            ad._handle_fetch_error(fx, err, now, received_at=now)
            expected = now + timedelta(seconds=7200)
            self.assertEqual(ad._daily_paused_until, expected, f"R8-P1-1: limit-only 429 must not self-suppress: {ad._daily_paused_until}")
            acct = st.get_state(QUOTA_ACCOUNT_KEY) or {}
            self.assertAlmostEqual(float(acct.get("provider_paused_until", 0)), expected.timestamp(), delta=1.0)
        finally:
            ad.close()

    def test_R9_P1_2_exhausted_durable_row_never_shortens_explicit_retry_after(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchError

        now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        st = MemoryStore()
        # Newer exhausted durable row expires at 12:30Z (+1800s), while explicit Retry-After is 7200s (14:00Z).
        st.record_provider_quota("2026-12-02", remaining=0, reset_at=now.timestamp() + 1800.0, limit=10000, now=now.timestamp())
        ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: now, quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r9p12", now - timedelta(minutes=10), "H", "A")
            err = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=7200, quota={"remaining": 0, "reset_seconds": 10, "limit": 10000})
            ad._handle_fetch_error(fx, err, now, received_at=now)
            self.assertEqual(
                ad._daily_paused_until,
                now + timedelta(seconds=7200),
                f"R8-P1-2: exhausted durable row (+1800s) must never shorten explicit Retry-After (7200s): {ad._daily_paused_until}",
            )
        finally:
            ad.close()

    def test_R9_P1_3_service_streams_samples_fresh_clock_for_control_across_midnight(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.live.stream import StreamSlot
        from vega.pitchapi import PitchError

        t_before = datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc)
        t_after = datetime(2026, 12, 3, 0, 0, 1, tzinfo=timezone.utc)
        clk = [t_after]
        st = MemoryStore()
        # Healthy Dec 3 row was already recorded after midnight!
        st.record_provider_quota("2026-12-03", remaining=7000, reset_at=datetime(2026, 12, 4, 0, 0, 0, tzinfo=timezone.utc).timestamp(), limit=10000, now=t_after.timestamp())
        ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r9p13", t_before - timedelta(minutes=10), "H", "A")
            slot = StreamSlot(1, "m_r9p13", "m_r9p13", fx, t_before)
            ad._streams["m_r9p13"] = slot
            err = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=7200, quota={"remaining": 0, "reset_seconds": 1, "limit": 10000})
            ad._mailbox.control(slot, "closed", reason="error", error=err, retry=None, received_at=t_before)
            # Call service_streams with STALE pre-midnight step() timestamp while clock() is already Dec 3 00:00:01Z!
            ad.service_streams(t_before, on_snapshot=lambda *a: True)
            self.assertIsNone(ad._daily_paused_until, f"R8-P1-3: stale step() now must not miss Dec 3 healthy row: {ad._daily_paused_until}")
            self.assertIsNone(st.get_state(QUOTA_ACCOUNT_KEY))
        finally:
            ad._streams.clear()
            ad.close()

    def test_R9_P1_4_and_P2_1_deploy_retry_stopped_same_td_and_no_early_break_batch_failures(self):
        import subprocess
        repo = ROOT.parent

        # (a) R8-P1-4: Retry after failed Pass 2 where stack already has prev_live_td == new_live_td == :11,
        #     RUNNING is empty, LiveRolloverAt is empty, and old :10 stopped 30s ago -> MUST schedule Pass 2 RolloverSchedule!
        retry_stopped_harness = r'''
set -euo pipefail
STACK_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
STOPPED_TS=$(python3 -c 'import time; print(time.time() - 30)')
call() {
  AWS_CODE="" AWS_ERROR="" AWS_OUT=""
  if [[ "$1 $2" == "cloudformation describe-stacks" ]]; then
    if [[ "$*" == *"ApiKeyExpires"* ]]; then AWS_OUT="9999999999"; return 0; fi
    if [[ "$*" == *"LiveProvider"* ]]; then AWS_OUT="pitchapi"; return 0; fi
    if [[ "$*" == *"LiveRolloverAt"* ]]; then AWS_OUT=""; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; return 0; fi
    AWS_OUT=""; return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    if [[ "$*" == *"STOPPED"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/old-10"; return 0; fi
    AWS_OUT="None"; return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    AWS_OUT="{\"tasks\":[{\"taskArn\":\"arn:aws:ecs:us-east-2:123:task/vega-v2/old-10\",\"taskDefinitionArn\":\"arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10\",\"lastStatus\":\"STOPPED\",\"stoppedAt\":${STOPPED_TS}}],\"failures\":[]}"
    return 0
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }
IMAGE=sameimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
echo "TOTAL_STACK_CALLS=$STACK_CALLS"
'''
        ra = subprocess.run(["bash", "-c", retry_stopped_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertEqual(ra.returncode, 0, f"R8-P1-4 failed:\n{ra.stdout}\n{ra.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=2", ra.stdout, f"R8-P1-4: retry with same TD and recently stopped old task must schedule Pass 2:\n{ra.stdout}")
        self.assertRegex(ra.stdout, r"STACK_CALL_2:.*LiveRolloverAt=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")

        # (b) R8-P2-1: Batch 1 matches an old task AND Batch 2 has describe-tasks failures[] -> MUST NOT break early; MUST fail closed!
        no_early_break_harness = r'''
set -euo pipefail
STACK_CALLS=0
DESC_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
STOPPED_TS=$(python3 -c 'import time; print(time.time() + 10)')
ALL_ARNS=$(python3 -c 'print(" ".join(f"arn:aws:ecs:us-east-2:123:task/vega-v2/t{i:03d}" for i in range(105)))')
call() {
  AWS_CODE="" AWS_ERROR="" AWS_OUT=""
  if [[ "$1 $2" == "cloudformation describe-stacks" ]]; then
    if [[ "$*" == *"ApiKeyExpires"* ]]; then AWS_OUT="9999999999"; return 0; fi
    if [[ "$*" == *"LiveProvider"* ]]; then AWS_OUT="pitchapi"; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then
      if [ "$STACK_CALLS" -eq 0 ]; then AWS_OUT=""; else AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; fi
      return 0
    fi
    AWS_OUT=""; return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    if [[ "$*" == *"STOPPED"* ]]; then AWS_OUT="$ALL_ARNS"; return 0; fi
    AWS_OUT="None"; return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    DESC_CALLS=$((DESC_CALLS + 1))
    if [ "$DESC_CALLS" -eq 1 ]; then
      AWS_OUT="{\"tasks\":[{\"taskArn\":\"arn:aws:ecs:us-east-2:123:task/vega-v2/t000\",\"taskDefinitionArn\":\"arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10\",\"lastStatus\":\"STOPPED\",\"stoppedAt\":${STOPPED_TS}}],\"failures\":[]}"
    else
      AWS_OUT='{"tasks":[],"failures":[{"arn":"arn:aws:ecs:us-east-2:123:task/vega-v2/t104","reason":"MISSING"}]}'
    fi
    return 0
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }
IMAGE=newimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
'''
        rb = subprocess.run(["bash", "-c", no_early_break_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(rb.returncode, 0, f"R8-P2-1: must validate ALL batches for failures[] without breaking early:\n{rb.stdout}\n{rb.stderr}")

    def test_R9_P1_5_claim_rollover_handoff_is_idempotent_after_lost_ack(self):
        from botocore.exceptions import ClientError
        from vega.live import ingestor as ing_mod
        from vega.live.store import DynamoStore, MemoryStore

        # 1. MemoryStore & DynamoStore: same (ready_owner, incumbent) claim succeeds idempotently (preserving claimed_at),
        #    while a different incumbent is still rejected!
        ms = MemoryStore()
        ms.signal_rollover_ready("succ-1", now=100.0, expires_at=120.0)
        self.assertTrue(ms.claim_rollover_handoff("succ-1", "inc-1", now=101.0))
        self.assertTrue(ms.claim_rollover_handoff("succ-1", "inc-1", now=103.0), "R8-P1-5: same incumbent retry must be idempotent")
        self.assertEqual((ms.get_rollover_ready() or {}).get("claimed_at"), 101.0, "R8-P1-5: idempotent retry must preserve original claimed_at")
        self.assertFalse(ms.claim_rollover_handoff("succ-1", "inc-2", now=104.0))

        class FakeIdemClaimDdb:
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
                if "ready_owner = :ro" in cond:
                    assert "claimed_by = :inc" in cond, f"R8-P1-5: DynamoStore condition must allow claimed_by = :inc: {cond}"
                    cur_cb = self.item.get("claimed_by", {}).get("S")
                    ok = (
                        self.item.get("ready_owner", {}).get("S") == vals[":ro"]["S"]
                        and cur_cb in (None, vals[":inc"]["S"])
                        and float(self.item.get("expires_at", {}).get("N", "0")) > float(vals[":now"]["N"])
                    )
                    if not ok:
                        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                    self.item["claimed_by"] = vals[":inc"]
                    if "claimed_at" not in self.item:
                        self.item["claimed_at"] = vals[":now"]
                    return {}
                raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")

        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FakeIdemClaimDdb())
        ds.signal_rollover_ready("succ-d", now=100.0, expires_at=120.0)
        self.assertTrue(ds.claim_rollover_handoff("succ-d", "inc-d", now=101.0))
        self.assertTrue(ds.claim_rollover_handoff("succ-d", "inc-d", now=103.0), "R8-P1-5: DynamoStore claim must be idempotent for same incumbent")
        self.assertEqual(float((ds.get_rollover_ready() or {}).get("claimed_at", 0)), 101.0)
        self.assertFalse(ds.claim_rollover_handoff("succ-d", "inc-other", now=104.0))

        # 2. Incumbent _should_stop(): first claim commits in store then ACK raises timeout;
        #    next poll sees claimed_by == self.owner -> _successor_ready() accepts & idempotent claim succeeds!
        base = _utc()
        st_ack = MemoryStore()
        st_ack.signal_rollover_ready("succ-ack", now=base.timestamp(), expires_at=base.timestamp() + 20.0, task_def="arn:td:2")
        orig_claim = st_ack.claim_rollover_handoff
        lost_once = {"done": False}
        def claim_lost_ack(ro, inc, *, now, **kw):
            res = orig_claim(ro, inc, now=now, **kw)
            if not lost_once["done"]:
                lost_once["done"] = True
                raise RuntimeError("lost claim ACK")
            return res
        st_ack.claim_rollover_handoff = claim_lost_ack
        class NewTdSched:
            def get_schedule(self, Name):
                return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:td:2"}}}
        guard = ing_mod.ScheduleGuard("vega-v2-live-ingestor", client=NewTdSched(), interval=30.0, initial_task_def_arn="arn:td:1", log=lambda _: None)
        ing = ing_mod.Ingestor(None, type("A", (), {"name": "x", "provider": "x"})(), st_ack, ing_mod.NoopPublisher(), clock=lambda: base, owner="inc-ack", schedule_guard=guard, rollover_grace_seconds=210.0)
        self.assertFalse(ing._should_stop(base))  # 1st attempt committed in store but ACK raised
        self.assertTrue(ing._should_stop(base + timedelta(seconds=3)), "R8-P1-5: incumbent must recover from lost claim ACK on next poll!")
        self.assertEqual(ing.stop_reason, "task_def_changed")

    def test_R9_P1_6_rollover_wait_resolves_lost_lease_ack_and_never_exits_0_unresolved(self):
        import tempfile
        from vega.live import ingestor as ing_mod
        from vega.live.store import INGESTOR, MemoryStore

        class StubConn:
            def close(self):
                pass
        ran = []
        class StubIng:
            def __init__(self, *a, **kw):
                self.stop_reason = None
                self._has_ingestor_lease = False
                self._last_lease_at = None
            def step(self):
                ran.append(True)
                return False
            def release_match_leases(self):
                pass

        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "replay.json"
            rp.write_text('{"fixtures": [], "snapshots": {}}')
            base_env = {
                "V2_DATABASE_URL": "postgresql://unused/unused",
                "V2_LIVE_STATE_TABLE": "s",
                "V2_LIVE_EVENTS_TABLE": "e",
                "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_WAIT_ROLLOVER": "1",
                "V2_LIVE_ROLLOVER_WAIT_SECONDS": "0.0",
                "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
                "V2_LIVE_ROLLOVER_CLAIM_EXTENSION_SECONDS": "0.0",
            }

            # 1. Final store.lease() inside loop commits in store THEN ACK raises; final ownership check confirms
            #    lease_owner == owner -> proceeds cleanly (leased=True, runs step) instead of exiting 0 with orphan lease!
            st1 = MemoryStore()
            orig_lease1 = st1.lease
            calls1 = {"n": 0}
            def lease_lost_ack_then_confirm(match, owner, until, now, **kw):
                calls1["n"] += 1
                res = orig_lease1(match, owner, until, now)
                if calls1["n"] == 1:
                    raise RuntimeError("lost lease ACK on final tick")
                return res
            st1.lease = lease_lost_ack_then_confirm
            orig_ing = ing_mod.Ingestor
            ing_mod.Ingestor = StubIng
            try:
                rc1 = ing_mod.main(
                    ["--replay", str(rp), "--once"],
                    env=base_env,
                    store_factory=lambda _n: st1,
                    connect_fn=lambda *a, **kw: StubConn(),
                    publisher_factory=lambda *a, **kw: ing_mod.NoopPublisher(),
                )
            finally:
                ing_mod.Ingestor = orig_ing
            self.assertEqual(rc1, 0)
            self.assertEqual(len(ran), 1, "R8-P1-6: lost lease ACK must be confirmed and proceed to run instead of abandoning lease!")

            # 2. Both store.lease() and store.get_state() keep failing -> best-effort release_lease called & exit code 1 (NEVER 0)!
            st2 = MemoryStore()
            released = []
            st2.lease = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("ddb down"))
            st2.get_state = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("ddb down"))
            st2.release_lease = lambda m, o, **kw: released.append((m, o)) or True
            ing_mod.Ingestor = StubIng
            try:
                rc2 = ing_mod.main(
                    ["--replay", str(rp), "--once"],
                    env=base_env,
                    store_factory=lambda _n: st2,
                    connect_fn=lambda *a, **kw: StubConn(),
                    publisher_factory=lambda *a, **kw: ing_mod.NoopPublisher(),
                )
            finally:
                ing_mod.Ingestor = orig_ing
            self.assertEqual(rc2, 1, f"R8-P1-6: unresolved lease ownership must exit 1 (never silent exit 0), got {rc2}")
            self.assertEqual(len(released), 1, "R8-P1-6: unresolved lease must attempt best-effort release_lease")

    def test_R10_P1_1_daily_429_rolling_window_and_midday_short_retry_never_misclassified(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        # 1. 23:59Z rolling window (durable remaining=7000, reset_at=01:59Z) + current 429 (remaining=0, reset_seconds=None, retry_after=7200)
        #    MUST NOT be suppressed as older than 01:59Z -> MUST pause until 01:59Z and record remaining=0!
        t1 = datetime(2026, 12, 2, 23, 59, 0, tzinfo=timezone.utc)
        st1 = MemoryStore()
        st1.record_provider_quota("2026-12-02", remaining=7000, reset_at=(t1 + timedelta(seconds=7200)).timestamp(), limit=10000, now=t1.timestamp())
        ad1 = PitchApiLiveAdapter(client=object(), store=st1, clock=lambda: t1, quota_reserve=3000, log=lambda _: None)
        try:
            fx1 = Fixture("m_r10p11a", t1 - timedelta(minutes=10), "H", "A")
            err1 = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=7200, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
            ad1._handle_fetch_error(fx1, err1, t1, received_at=t1)
            self.assertEqual(ad1._daily_paused_until, t1 + timedelta(seconds=7200), f"R9-P1-1: 23:59Z rolling-window 429 must NOT be suppressed: {ad1._daily_paused_until}")
            q1 = st1.get_state("quota#utc#2026-12-02") or {}
            self.assertEqual(q1.get("provider_remaining"), 0)
            self.assertIsNotNone(st1.get_state(QUOTA_ACCOUNT_KEY))
        finally:
            ad1.close()

        # 2. 12:00Z mid-day (durable remaining=7000, reset_at=00:00Z) + 429 (remaining=0, reset_seconds=None, retry_after=3600 -> 13:00Z)
        #    MUST NOT pass synthetic reset_seconds=3600 (which store would reject as older than 00:00Z) -> remaining=0 persisted & paused until 13:00Z!
        t2 = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        st2 = MemoryStore()
        st2.record_provider_quota("2026-12-02", remaining=7000, reset_at=datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc).timestamp(), limit=10000, now=t2.timestamp())
        ad2 = PitchApiLiveAdapter(client=object(), store=st2, clock=lambda: t2, quota_reserve=3000, log=lambda _: None)
        try:
            fx2 = Fixture("m_r10p11b", t2 - timedelta(minutes=10), "H", "A")
            err2 = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=3600, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
            ad2._handle_fetch_error(fx2, err2, t2, received_at=t2)
            self.assertEqual(ad2._daily_paused_until, t2 + timedelta(seconds=3600))
            q2 = st2.get_state("quota#utc#2026-12-02") or {}
            self.assertEqual(q2.get("provider_remaining"), 0, f"R9-P1-1: mid-day short Retry-After must still write provider_remaining=0: {q2}")
        finally:
            ad2.close()

    def test_R10_P1_2_deploy_preserves_future_rollover_and_scans_stopped_with_running_duplicate(self):
        import subprocess
        repo = ROOT.parent

        # (a) Same-revision retry (:11) where a transient :11 duplicate is in RUNNING while old :10 is STOPPING ->
        #     MUST STILL scan STOPPED tasks and schedule Pass 2 RolloverSchedule!
        dup_running_harness = r'''
set -euo pipefail
STACK_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {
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
    if [[ "$*" == *"LiveRolloverAt"* ]]; then AWS_OUT=""; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; return 0; fi
    return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    if [[ "$*" == *"STOPPED"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/old-stopping"; return 0; fi
    AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/dup-11"; return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    if [[ "$*" == *"dup-11"* ]]; then
      AWS_OUT='{"tasks":[{"taskArn":"arn:aws:ecs:us-east-2:123:task/vega-v2/dup-11","taskDefinitionArn":"arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11","lastStatus":"RUNNING"}],"failures":[]}'
    else
      AWS_OUT='{"tasks":[{"taskArn":"arn:aws:ecs:us-east-2:123:task/vega-v2/old-stopping","taskDefinitionArn":"arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10","lastStatus":"STOPPING"}],"failures":[]}'
    fi
    return 0
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }
IMAGE=sameimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
echo "TOTAL_STACK_CALLS=$STACK_CALLS"
'''
        ra = subprocess.run(["bash", "-c", dup_running_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertEqual(ra.returncode, 0, f"R9-P1-2(a) failed:\n{ra.stdout}\n{ra.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=2", ra.stdout, f"R9-P1-2(a): must still scan STOPPED when current-rev duplicate is RUNNING:\n{ra.stdout}")

        # (b) Existing pending future LiveRolloverAt=2099-01-01T00:00:00 on unchanged Pass 1 MUST be preserved (never wiped)!
        preserve_harness = dup_running_harness.replace(
            'if [[ "$*" == *"LiveRolloverAt"* ]]; then AWS_OUT=""; return 0; fi',
            'if [[ "$*" == *"LiveRolloverAt"* ]]; then AWS_OUT="2099-01-01T00:00:00"; return 0; fi',
        )
        rb = subprocess.run(["bash", "-c", preserve_harness], cwd=repo, capture_output=True, text=True, timeout=15)
        self.assertEqual(rb.returncode, 0, f"R9-P1-2(b) failed:\n{rb.stdout}\n{rb.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=1", rb.stdout)
        self.assertIn("LiveRolloverAt=2099-01-01T00:00:00", rb.stdout, f"R9-P1-2(b): Pass 1 must preserve pending future LiveRolloverAt:\n{rb.stdout}")

    def test_R10_P1_3_extended_claim_refreshes_claimed_sentinel_for_incumbent_retry(self):
        import tempfile
        from botocore.exceptions import ClientError
        from vega.live import ingestor as ing_mod
        from vega.live.store import DynamoStore, INGESTOR, MemoryStore

        # 1. MemoryStore & DynamoStore refresh_rollover_claim() ONLY refreshes matching (owner, claimed_by)
        #    without overwriting claimed_by/claimed_at and NEVER creates an unclaimed sentinel!
        ms = MemoryStore()
        self.assertFalse(ms.refresh_rollover_claim("succ-1", "inc-1", now=105.0, expires_at=125.0))
        ms.signal_rollover_ready("succ-1", now=100.0, expires_at=120.0)
        self.assertFalse(ms.refresh_rollover_claim("succ-1", "inc-1", now=105.0, expires_at=125.0))
        self.assertTrue(ms.claim_rollover_handoff("succ-1", "inc-1", now=102.0))
        self.assertTrue(ms.refresh_rollover_claim("succ-1", "inc-1", now=115.0, expires_at=135.0))
        cur = ms.get_rollover_ready() or {}
        self.assertEqual(cur.get("claimed_by"), "inc-1")
        self.assertEqual(cur.get("claimed_at"), 102.0)
        self.assertEqual(cur.get("expires_at"), 135)
        self.assertFalse(ms.refresh_rollover_claim("succ-1", "other-inc", now=116.0, expires_at=136.0))

        class FakeRefreshClaimDdb:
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
                if "ready_owner = :o AND claimed_by = :inc" in cond:
                    if self.item.get("ready_owner", {}).get("S") != vals[":o"]["S"] or self.item.get("claimed_by", {}).get("S") != vals[":inc"]["S"]:
                        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                    self.item["ready_at"] = vals[":now"]
                    self.item["expires_at"] = vals[":exp"]
                    return {}
                if "ready_owner = :ro" in cond:
                    self.item["claimed_by"] = vals[":inc"]
                    self.item.setdefault("claimed_at", vals[":now"])
                    return {}
                raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")

        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FakeRefreshClaimDdb())
        self.assertFalse(ds.refresh_rollover_claim("succ-d", "inc-d", now=105.0, expires_at=125.0))
        ds.signal_rollover_ready("succ-d", now=100.0, expires_at=120.0)
        ds.claim_rollover_handoff("succ-d", "inc-d", now=102.0)
        self.assertTrue(ds.refresh_rollover_claim("succ-d", "inc-d", now=115.0, expires_at=135.0))
        self.assertEqual((ds.get_rollover_ready() or {}).get("expires_at"), 135)
        self.assertEqual(float((ds.get_rollover_ready() or {}).get("claimed_at", 0)), 102.0)

        # 2. End-to-end via main(): successor enters confirmed claim extension -> keeps calling refresh_rollover_claim()
        #    on wait ticks while remaining > 0 so incumbent's delayed idempotent retry succeeds!
        st = MemoryStore()
        now_ts = _utc().timestamp()
        st.lease(INGESTOR, "inc-ext", now_ts + 60.0, now_ts)
        refreshes = []
        orig_refresh = st.refresh_rollover_claim
        def track_refresh(owner, inc, *, now, expires_at):
            refreshes.append((owner, inc, expires_at))
            if len(refreshes) >= 2:
                st.release_lease(INGESTOR, "inc-ext", now=time.time())
            return orig_refresh(owner, inc, now=now, expires_at=expires_at)
        st.refresh_rollover_claim = track_refresh

        def _claim_immediately():
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                r = st.get_rollover_ready()
                if r and r.get("ready_owner"):
                    if st.claim_rollover_handoff(r["ready_owner"], "inc-ext", now=time.time()):
                        return
                time.sleep(0.005)

        t_inc = threading.Thread(target=_claim_immediately, daemon=True)
        t_inc.start()
        ran = []
        class StubConn:
            def close(self):
                pass
        class StubIng:
            def __init__(self, *a, **kw):
                self.stop_reason = None
                self._has_ingestor_lease = False
                self._last_lease_at = None
            def step(self):
                ran.append(True)
                return False
            def release_match_leases(self):
                pass

        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "replay.json"
            rp.write_text('{"fixtures": [], "snapshots": {}}')
            env = {
                "V2_DATABASE_URL": "postgresql://unused/unused",
                "V2_LIVE_STATE_TABLE": "s",
                "V2_LIVE_EVENTS_TABLE": "e",
                "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_WAIT_ROLLOVER": "1",
                "V2_LIVE_ROLLOVER_WAIT_SECONDS": "0.05",
                "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
                "V2_LIVE_ROLLOVER_CLAIM_EXTENSION_SECONDS": "2.0",
            }
            orig_ing = ing_mod.Ingestor
            ing_mod.Ingestor = StubIng
            try:
                rc = ing_mod.main(
                    ["--replay", str(rp), "--once"],
                    env=env,
                    store_factory=lambda _n: st,
                    connect_fn=lambda *a, **kw: StubConn(),
                    publisher_factory=lambda *a, **kw: ing_mod.NoopPublisher(),
                )
            finally:
                ing_mod.Ingestor = orig_ing
                t_inc.join(timeout=2.0)
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(len(refreshes), 2, f"R9-P1-3: extended claim must keep refreshing claimed sentinel: {refreshes}")
        self.assertEqual(len(ran), 1)

    def test_R10_P1_4_lease_conflict_false_and_sigterm_unresolved_release_never_exit_0(self):
        import tempfile
        from vega.live import ingestor as ing_mod
        from vega.live.store import INGESTOR, MemoryStore

        class StubConn:
            def close(self):
                pass
        ran = []
        class StubIng:
            def __init__(self, *a, **kw):
                self.stop_reason = None
                self._has_ingestor_lease = False
                self._last_lease_at = None
            def step(self):
                ran.append(True)
                return False
            def release_match_leases(self):
                pass

        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "replay.json"
            rp.write_text('{"fixtures": [], "snapshots": {}}')
            base_env = {
                "V2_DATABASE_URL": "postgresql://unused/unused",
                "V2_LIVE_STATE_TABLE": "s",
                "V2_LIVE_EVENTS_TABLE": "e",
                "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_WAIT_ROLLOVER": "1",
                "V2_LIVE_ROLLOVER_WAIT_SECONDS": "0.0",
                "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
                "V2_LIVE_ROLLOVER_CLAIM_EXTENSION_SECONDS": "0.0",
            }

            # 1. Tick 1 lease() commits in store then ACK raises; confirmation lease(retry_conflict=True) returns False
            #    (simulating DynamoDB TransactionConflictException!) -> MUST check get_state(INGESTOR), confirm ownership, and run!
            st1 = MemoryStore()
            orig_lease1 = st1.lease
            calls1 = {"n": 0, "saw_retry_kw": False}
            def lease_lost_then_conflict_false(match, owner, until, now, **kw):
                calls1["n"] += 1
                if calls1["n"] == 1:
                    orig_lease1(match, owner, until, now)
                    raise RuntimeError("lost lease ACK")
                if kw.get("retry_conflict"):
                    calls1["saw_retry_kw"] = True
                return False
            st1.lease = lease_lost_then_conflict_false
            orig_ing = ing_mod.Ingestor
            ing_mod.Ingestor = StubIng
            try:
                rc1 = ing_mod.main(
                    ["--replay", str(rp), "--once"],
                    env=base_env,
                    store_factory=lambda _n: st1,
                    connect_fn=lambda *a, **kw: StubConn(),
                    publisher_factory=lambda *a, **kw: ing_mod.NoopPublisher(),
                )
            finally:
                ing_mod.Ingestor = orig_ing
            self.assertEqual(rc1, 0)
            self.assertTrue(calls1["saw_retry_kw"], "R9-P1-4: confirmation store.lease() must pass retry_conflict=True")
            self.assertEqual(len(ran), 1, "R9-P1-4: conflict False on confirmation lease must check get_state(INGESTOR) and proceed!")

            # 2. SIGTERM arrives right after a lost-ACK lease commit AND release_lease() + get_state() both fail ->
            #    MUST return exit code 1 (NEVER silent exit 0 while owning lease#ingestor)!
            st2 = MemoryStore()
            orig_lease2 = st2.lease
            orig_signal = ing_mod.signal.signal
            sig_handlers = {}
            def capture_signal(sig, handler):
                sig_handlers[sig] = handler
                return orig_signal(sig, handler)
            def lease_lost_and_sigterm(match, owner, until, now, **kw):
                orig_lease2(match, owner, until, now)
                if ing_mod.signal.SIGTERM in sig_handlers:
                    sig_handlers[ing_mod.signal.SIGTERM](ing_mod.signal.SIGTERM, None)
                raise RuntimeError("lost lease ACK right before SIGTERM")
            st2.lease = lease_lost_and_sigterm
            st2.release_lease = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("release failed"))
            st2.get_state = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("get_state failed"))
            ing_mod.signal.signal = capture_signal
            ing_mod.Ingestor = StubIng
            try:
                rc2 = ing_mod.main(
                    ["--replay", str(rp), "--once"],
                    env=base_env,
                    store_factory=lambda _n: st2,
                    connect_fn=lambda *a, **kw: StubConn(),
                    publisher_factory=lambda *a, **kw: ing_mod.NoopPublisher(),
                )
            finally:
                ing_mod.signal.signal = orig_signal
                ing_mod.Ingestor = orig_ing
            self.assertEqual(rc2, 1, f"R9-P1-4: SIGTERM after lost-ACK lease with failed release+get_state must return 1, got {rc2}")

    def test_R10_P1_5_open_stream_stamps_headers_received_at_before_slow_error_body_across_midnight(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.live.stream import StreamMailbox, StreamSlot, run_stream
        from vega.pitchapi import PitchClient, PitchError

        t_before = datetime(2026, 12, 2, 23, 59, 59, 800000, tzinfo=timezone.utc)
        t_after = datetime(2026, 12, 3, 0, 0, 0, 300000, tzinfo=timezone.utc)
        clk = [t_before]

        class MidnightBodyResp:
            status = 429
            headers = {"Content-Type": "application/json", "X-Quota-Remaining": "0", "X-Quota-Limit": "10000"}
            def read1(self, n):
                # Reading the error body crosses UTC midnight!
                if clk[0] == t_before:
                    clk[0] = t_after
                    return b'{"error":{"code":"DAILY_QUOTA_EXCEEDED","message":"quota"}}'
                return b""
            def release_conn(self):
                pass
            def close(self):
                pass

        client = PitchClient("pk_live_" + "a" * 32, stream_transport=lambda *a, **kw: MidnightBodyResp())
        with self.assertRaises(PitchError) as ctx:
            client.open_stream("/matches/m_r10p15/live/stream", wall_clock=lambda: clk[0])
        self.assertEqual(ctx.exception.code, "DAILY_QUOTA_EXCEEDED")
        self.assertEqual(
            getattr(ctx.exception, "received_at", None),
            t_before,
            f"R9-P1-5: PitchError.received_at must be stamped at header arrival ({t_before}), not after body read ({getattr(ctx.exception, 'received_at', None)})",
        )

        # Full flow through run_stream() + PitchApiLiveAdapter._stream_control(): Dec 2 23:59:59.8Z 429
        # drained at Dec 3 00:00:00.3Z MUST NOT write remaining=0 into Dec 3 or embargo until Dec 4!
        clk[0] = t_before
        st = MemoryStore()
        ad = PitchApiLiveAdapter(client=client, store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r10p15", t_before - timedelta(minutes=10), "H", "A")
            slot = StreamSlot(1, "m_r10p15", "m_r10p15", fx, t_before)
            ad._streams["m_r10p15"] = slot
            mb = StreamMailbox(wake=threading.Event())
            run_stream(slot, lambda: client.open_stream("/matches/m_r10p15/live/stream", wall_clock=lambda: clk[0]), mb, clock=lambda: clk[0])
            failed = [e for e in mb.take_batch() if e[0] == "control" and e[2] == "failed"]
            self.assertEqual(len(failed), 1)
            self.assertEqual(failed[0][3].get("received_at"), t_before)
            ad._stream_control(slot, "failed", failed[0][3], t_after)
            self.assertIsNone(st.get_state("quota#utc#2026-12-03"), "R9-P1-5: pre-midnight 429 must never pollute next day's quota row!")
            self.assertIsNone(ad._daily_paused_until, f"R9-P1-5: expired pre-midnight 429 must not pause Dec 3: {ad._daily_paused_until}")
            self.assertIsNone(st.get_state(QUOTA_ACCOUNT_KEY))
        finally:
            ad._streams.clear()
            ad.close()

    def test_R10_P2_1_same_chunk_snapshots_share_single_chunk_wall_timestamp(self):
        from vega.live.model import Fixture
        from vega.live.stream import StreamMailbox, StreamSlot, run_stream

        chunk_bytes = (
            b'event: snapshot\ndata: {"data":{"match_id":"m1","status":"in_play","minute":1}}\n\n'
            b'event: snapshot\ndata: {"data":{"match_id":"m1","status":"in_play","minute":2}}\n\n'
        )

        class TwoSnapChunkStream:
            quota = None
            def __init__(self):
                self._chunks = [chunk_bytes, b""]
            def read(self, n):
                return self._chunks.pop(0) if self._chunks else b""
            def close(self):
                pass

        fx = Fixture("m_r10p21", _utc() - timedelta(minutes=10), "H", "A")
        slot = StreamSlot(1, "m_r10p21", "m_r10p21", fx, _utc())
        mb = StreamMailbox(wake=threading.Event())
        reader = threading.Thread(target=run_stream, args=(slot, lambda: TwoSnapChunkStream(), mb), daemon=True)
        reader.start()
        # Hold snapshot #1 in mailbox for 80ms so snapshot #2 blocks on real StreamMailbox backpressure!
        deadline = time.monotonic() + 2.0
        while not mb.has_input() and time.monotonic() < deadline:
            time.sleep(0.005)
        time.sleep(0.08)
        entries = []
        while reader.is_alive() or mb.has_input():
            entries.extend(list(mb.take_batch()))
            if reader.is_alive():
                time.sleep(0.005)
        reader.join(timeout=2.0)
        frames = [e for e in entries if e[0] == "frame"]
        self.assertEqual(len(frames), 2)
        self.assertEqual(
            frames[0][3],
            frames[1][3],
            f"R9-P2-1: both snapshots from the same stream.read() chunk must share exact chunk_wall timestamp ({frames[0][3]} vs {frames[1][3]})",
        )

    def test_R11_P1_1_noon_429_unblocks_at_retry_after_cold_restart_and_expired_429_never_clobbers_healthy(self):
        from botocore.exceptions import ClientError
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore
        from vega.pitchapi import PitchError

        # (a) Noon 429 (12:00Z, remaining=0, reset_seconds=None, retry_after=3600 -> 13:00Z) on a row carrying
        #     provider_reset_at=00:00Z MUST block at 12:30Z (until 13:00Z, NOT midnight), MUST admit the first
        #     call at 13:00Z including after cold restart, and MUST let a 13:01Z remaining=7000 replace 0!
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 2, 12, 30, 0, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_ok = datetime(2026, 12, 2, 13, 1, 0, tzinfo=timezone.utc)
        t_midnight = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        class FakeQuotaDdb:
            def __init__(self):
                self.items = {}
            def get_item(self, **kw):
                k = kw["Key"]["match"]["S"]
                it = self.items.get(k)
                return {"Item": dict(it)} if it else {}
            def update_item(self, **kw):
                k = kw["Key"]["match"]["S"]
                cur = dict(self.items.get(k) or {"match": {"S": k}})
                cond = kw.get("ConditionExpression") or ""
                vals = kw.get("ExpressionAttributeValues") or {}
                def num(attr):
                    v = cur.get(attr)
                    return float(v["N"]) if isinstance(v, dict) and "N" in v else None
                def vnum(tok):
                    return float(vals[tok]["N"])
                if cond:
                    if not self._eval_cond(cond, cur, num, vnum):
                        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                expr = kw["UpdateExpression"]
                set_part, _, rem_part = expr.partition(" REMOVE ")
                if set_part.startswith("SET "):
                    for assign in set_part[4:].split(","):
                        lhs, rhs = [p.strip() for p in assign.split("=", 1)]
                        cur[lhs] = vals[rhs]
                if rem_part:
                    for attr in [p.strip() for p in rem_part.split(",") if p.strip()]:
                        cur.pop(attr, None)
                self.items[k] = cur
                return {"Attributes": dict(cur)}
            def _eval_cond(self, cond, cur, num, vnum):
                # Lightweight evaluator for store.py DynamoStore quota conditions.
                import re as _re
                def repl(m):
                    fn, arg = m.group(1), m.group(2)
                    exists = arg in cur
                    return "True" if (exists if fn == "attribute_exists" else not exists) else "False"
                e = _re.sub(r"(attribute_(?:not_)?exists)\(([a-zA-Z0-9_]+)\)", repl, cond)
                for tok in sorted(vals_keys := _re.findall(r":[a-zA-Z0-9_]+", e), key=len, reverse=True):
                    e = e.replace(tok, repr(vnum(tok)))
                for attr in ("provider_window_floor", "provider_remaining_until", "provider_observed_at", "provider_paused_until", "provider_reset_at", "provider_remaining", "live_calls"):
                    if attr in e:
                        v = num(attr)
                        e = _re.sub(rf"\b{attr}\b", repr(v if v is not None else -1e18), e)
                e = _re.sub(r"(?<![<>!=])=(?!=)", "==", e)
                e = e.replace(" AND ", " and ").replace(" OR ", " or ")
                return bool(eval(e, {"__builtins__": {}}, {}))

        for label, st in (("memory", MemoryStore()), ("dynamo", DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FakeQuotaDdb()))):
            clk = [t_noon]
            st.record_provider_quota("2026-12-02", remaining=7000, reset_at=t_midnight.timestamp(), limit=10000, now=t_noon.timestamp())
            ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
            try:
                fx = Fixture("m_r11p11", t_noon - timedelta(minutes=10), "H", "A")
                err = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=3600, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
                ad._handle_fetch_error(fx, err, t_noon, received_at=t_noon)
                self.assertEqual(ad._daily_paused_until, t_open, f"R10-P1-1({label}): expected pause until 13:00Z")
                # At 12:30Z, a cold-restarted adapter MUST stay blocked ONLY until 13:00Z (not midnight!).
                clk[0] = t_mid
                cold_mid = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
                try:
                    self.assertFalse(cold_mid._can_admit_call(t_mid, check_durable=True))
                    self.assertEqual(cold_mid._daily_paused_until, t_open, f"R10-P1-1({label}): cold restart at 12:30Z must cap pause at 13:00Z, got {cold_mid._daily_paused_until}")
                finally:
                    cold_mid.close()
                # At 13:00Z, BOTH original adapter and cold-restarted adapter MUST admit the first call!
                clk[0] = t_open
                self.assertTrue(ad._can_admit_call(t_open, check_durable=True), f"R10-P1-1({label}): must unblock at 13:00Z (not wait until midnight!)")
                cold_open = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
                try:
                    self.assertTrue(cold_open._can_admit_call(t_open, check_durable=True), f"R10-P1-1({label}): cold restart must unblock at 13:00Z!")
                    # Fresh 13:01Z response (with X-Quota-Reset still pointing to midnight!) replaces expired 0 -> 7000 and clears provider_remaining_until!
                    clk[0] = t_ok
                    cold_open._sync_quota_headers({"remaining": 7000, "reset_seconds": int((t_midnight - t_ok).total_seconds()), "limit": 10000}, t_ok, received_at=t_ok)
                    q_row = st.get_state("quota#utc#2026-12-02") or {}
                    self.assertEqual(q_row.get("provider_remaining"), 7000, f"R10-P1-1({label}): 13:01Z remaining=7000 must replace expired 0: {q_row}")
                    self.assertIsNone(q_row.get("provider_remaining_until"), f"R10-P1-1({label}): provider_remaining_until must be cleared on fresh remaining: {q_row}")
                finally:
                    cold_open.close()
            finally:
                ad.close()

        # (b) Delayed expired 429 (receipt=12:00Z, retry_after=3600 -> 13:00Z) drained at 13:05Z while durable row
        #     holds healthy 19:00Z rolling window MUST NOT write stale remaining=0!
        t_drain = datetime(2026, 12, 2, 13, 5, 0, tzinfo=timezone.utc)
        t_win19 = datetime(2026, 12, 2, 19, 0, 0, tzinfo=timezone.utc)
        st_exp = MemoryStore()
        st_exp.record_provider_quota("2026-12-02", remaining=7000, reset_at=t_win19.timestamp(), limit=10000, now=t_drain.timestamp())
        ad_exp = PitchApiLiveAdapter(client=object(), store=st_exp, clock=lambda: t_drain, quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r11p11b", t_noon - timedelta(minutes=10), "H", "A")
            err = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=3600, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
            ad_exp._handle_fetch_error(fx, err, t_drain, received_at=t_noon)
            q_exp = st_exp.get_state("quota#utc#2026-12-02") or {}
            self.assertEqual(q_exp.get("provider_remaining"), 7000, f"R10-P1-1(b): expired 429 must never clobber healthy remaining=7000: {q_exp}")
            self.assertIsNone(ad_exp._daily_paused_until)
        finally:
            ad_exp.close()

    def test_R11_P1_2_resetless_429_uses_day_and_observed_at_never_guessed_reset(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        # (a) 23:59:58Z healthy rolling window (remaining=7000, reset=01:59:58Z), followed at 23:59:59Z by fresh
        #     reset-less 429 with retry_after in (None, 0, 3600): NONE may be suppressed!
        t_ok = datetime(2026, 12, 2, 23, 59, 58, tzinfo=timezone.utc)
        t_429 = datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc)
        t_rst = t_ok + timedelta(hours=2)
        for ra in (None, 0, 3600):
            st = MemoryStore()
            st.record_provider_quota("2026-12-02", remaining=7000, reset_at=t_rst.timestamp(), limit=10000, now=t_ok.timestamp())
            ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_429, quota_reserve=3000, log=lambda _: None)
            try:
                fx = Fixture("m_r11p12a", t_429 - timedelta(minutes=10), "H", "A")
                err = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=ra, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
                ad._handle_fetch_error(fx, err, t_429, received_at=t_429)
                self.assertIsNotNone(ad._daily_paused_until, f"R10-P1-2(a): fresh 23:59:59Z 429 (retry_after={ra}) must NOT be suppressed!")
                self.assertEqual((st.get_state("quota#utc#2026-12-02") or {}).get("provider_remaining"), 0)
            finally:
                ad.close()

        # (b) Pre-midnight Dec 2 23:59:59Z reset-less 429 (retry_after=86400 -> Dec 3 23:59:59Z) drained on Dec 3
        #     00:00:05Z when healthy Dec 3 row exists MUST be superseded (never 24h pause on Dec 3)!
        t_dec3 = datetime(2026, 12, 3, 0, 0, 5, tzinfo=timezone.utc)
        st_b = MemoryStore()
        st_b.record_provider_quota("2026-12-03", remaining=7000, reset_at=datetime(2026, 12, 4, 0, 0, 0, tzinfo=timezone.utc).timestamp(), limit=10000, now=t_dec3.timestamp())
        ad_b = PitchApiLiveAdapter(client=object(), store=st_b, clock=lambda: t_dec3, quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r11p12b", t_429 - timedelta(minutes=10), "H", "A")
            err = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=86400, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
            ad_b._handle_fetch_error(fx, err, t_dec3, received_at=t_429)
            self.assertIsNone(ad_b._daily_paused_until, f"R10-P1-2(b): Dec 2 429 must be superseded by healthy Dec 3 row, got {ad_b._daily_paused_until}")
            self.assertIsNone(st_b.get_state(QUOTA_ACCOUNT_KEY))
        finally:
            ad_b.close()

        # (c) Same-day stale reset-less 429 (receipt=12:00:00Z, retry_after=3600) drained at 12:00:05Z after a
        #     newer healthy 200 OK at 12:00:02Z MUST be superseded via provider_observed_at!
        t_s0 = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_s2 = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)
        t_s5 = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        st_c = MemoryStore()
        st_c.record_provider_quota("2026-12-02", remaining=7000, reset_at=datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc).timestamp(), limit=10000, now=t_s2.timestamp())
        ad_c = PitchApiLiveAdapter(client=object(), store=st_c, clock=lambda: t_s5, quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r11p12c", t_s0 - timedelta(minutes=10), "H", "A")
            err = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=3600, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
            ad_c._handle_fetch_error(fx, err, t_s5, received_at=t_s0)
            self.assertIsNone(ad_c._daily_paused_until, f"R10-P1-2(c): stale same-day 429 must be superseded by newer provider_observed_at: {ad_c._daily_paused_until}")
            self.assertEqual((st_c.get_state("quota#utc#2026-12-02") or {}).get("provider_remaining"), 7000)
        finally:
            ad_c.close()

    def test_R11_P1_3_rest_fetch_poll_and_poll_batch_stamp_headers_received_at_before_midnight_body(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchClient

        t_before = datetime(2026, 12, 2, 23, 59, 59, 800000, tzinfo=timezone.utc)
        t_after = datetime(2026, 12, 3, 0, 0, 0, 300000, tzinfo=timezone.utc)

        def make_client(clk, status, body_bytes):
            class FakePool:
                def request(self, *a, **kw):
                    class Resp:
                        def __init__(self):
                            self.status = status
                            self.headers = {"Content-Type": "application/json", "X-Quota-Remaining": "0", "X-Quota-Limit": "10000"}
                        def read(self, n):
                            clk[0] = t_after
                            return body_bytes
                        def close(self):
                            pass
                        def release_conn(self):
                            pass
                    return Resp()
                def clear(self):
                    pass
            c = PitchClient("pk_live_" + "a" * 32, retries=0, interval=0.0)
            c._pool = FakePool()
            return c

        body_429 = b'{"error":{"code":"DAILY_QUOTA_EXCEEDED","message":"quota"}}'
        body_200 = b'{"data":{"match_id":"m_r11p13","live":true,"stale":false,"status":"in_play","minute":10,"score":{"home":0,"away":0},"fetched_at":"2026-12-02T23:59:59Z","events":[],"statistics":[]}}'

        # 1. poll() with 429 body crossing midnight + 200 OK body crossing midnight
        for mode, status, body in (("poll_429", 429, body_429), ("poll_200", 200, body_200)):
            clk = [t_before]
            st = MemoryStore()
            client = make_client(clk, status, body)
            ad = PitchApiLiveAdapter(client=client, store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
            try:
                fx = Fixture("m_r11p13", t_before - timedelta(minutes=10), "H", "A")
                ad.poll(fx)
                self.assertIsNone(st.get_state("quota#utc#2026-12-03"), f"R10-P1-3({mode}): pre-midnight headers must NEVER pollute Dec 3 row!")
                self.assertIsNone(ad._daily_paused_until, f"R10-P1-3({mode}): pre-midnight exhausted headers must NOT pause Dec 3: {ad._daily_paused_until}")
                self.assertIsNone(st.get_state(QUOTA_ACCOUNT_KEY), f"R10-P1-3({mode}): must not persist expired Dec 2 embargo onto quota#account")
            finally:
                ad.close()

        # 2. poll_batch() with 429 body crossing midnight
        clk = [t_before]
        st_b = MemoryStore()
        client_b = make_client(clk, 429, body_429)
        ad_b = PitchApiLiveAdapter(client=client_b, store=st_b, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r11p13", t_before - timedelta(minutes=10), "H", "A")
            ad_b.poll_batch([({"match": "m_r11p13"}, fx)], now=t_before)
            self.assertIsNone(st_b.get_state("quota#utc#2026-12-03"), "R10-P1-3(poll_batch): pre-midnight 429 must NEVER pollute Dec 3 row!")
            self.assertIsNone(ad_b._daily_paused_until, f"R10-P1-3(poll_batch): must NOT pause Dec 3: {ad_b._daily_paused_until}")
        finally:
            ad_b.close()

    def test_R11_P1_4_http_date_retry_after_uses_exact_absolute_target_not_midnight_or_early_wake(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchClient, PitchError

        t_hdr = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_body = datetime(2026, 12, 2, 12, 0, 1, 500000, tzinfo=timezone.utc)

        def open_refusal(retry_after_val, code="DAILY_QUOTA_EXCEEDED"):
            clk = [t_hdr]
            class SlowErrResp:
                status = 429
                headers = {"Content-Type": "application/json", "Retry-After": retry_after_val}
                def read1(self, n):
                    if clk[0] == t_hdr:
                        clk[0] = t_body
                        return f'{{"error":{{"code":"{code}","message":"limit"}}}}'.encode()
                    return b""
                def release_conn(self):
                    pass
                def close(self):
                    pass
            c = PitchClient("pk_live_" + "a" * 32, stream_transport=lambda *a, **kw: SlowErrResp())
            with self.assertRaises(PitchError) as ctx:
                c.open_stream("/matches/m_r11p14/live/stream", wall_clock=lambda: clk[0])
            return ctx.exception

        # (a) Elapsed HTTP-date (12:00:01 GMT, body completes at 12:00:01.5Z) MUST expire cleanly (NOT 12h midnight pause)!
        err_elapsed = open_refusal("Wed, 02 Dec 2026 12:00:01 GMT")
        self.assertEqual(getattr(err_elapsed, "retry_after_at", None), datetime(2026, 12, 2, 12, 0, 1, tzinfo=timezone.utc))
        st_a = MemoryStore()
        ad_a = PitchApiLiveAdapter(client=object(), store=st_a, clock=lambda: t_body, quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r11p14", t_hdr - timedelta(minutes=10), "H", "A")
            ad_a._handle_fetch_error(fx, err_elapsed, t_body, received_at=err_elapsed.received_at)
            self.assertIsNone(ad_a._daily_paused_until, f"R10-P1-4(a): elapsed HTTP-date must NOT fall through to midnight: {ad_a._daily_paused_until}")
        finally:
            ad_a.close()

        # (b) Future HTTP-date (12:01:00 GMT, body completes at 12:00:01.5Z) MUST wake at exact 12:01:00Z (not 12:00:58.5Z)!
        err_future = open_refusal("Wed, 02 Dec 2026 12:01:00 GMT")
        expected_at = datetime(2026, 12, 2, 12, 1, 0, tzinfo=timezone.utc)
        self.assertEqual(getattr(err_future, "retry_after_at", None), expected_at)
        st_b = MemoryStore()
        ad_b = PitchApiLiveAdapter(client=object(), store=st_b, clock=lambda: t_body, quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r11p14", t_hdr - timedelta(minutes=10), "H", "A")
            ad_b._handle_fetch_error(fx, err_future, t_body, received_at=err_future.received_at)
            self.assertEqual(ad_b._daily_paused_until, expected_at, f"R10-P1-4(b): future HTTP-date must pause until exact 12:01:00Z, got {ad_b._daily_paused_until}")
        finally:
            ad_b.close()

        # (c) Numeric Retry-After: 0 keeps retry_after_at=None and falls back to midnight!
        err_num0 = open_refusal("0")
        self.assertIsNone(getattr(err_num0, "retry_after_at", None))
        st_c = MemoryStore()
        ad_c = PitchApiLiveAdapter(client=object(), store=st_c, clock=lambda: t_body, quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r11p14", t_hdr - timedelta(minutes=10), "H", "A")
            ad_c._handle_fetch_error(fx, err_num0, t_body, received_at=err_num0.received_at)
            self.assertEqual(ad_c._daily_paused_until, datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc))
        finally:
            ad_c.close()

    def test_R11_P1_5_wait_loop_false_retry_preserves_last_lease_err_after_lost_ack(self):
        import tempfile
        from vega.live import ingestor as ing_mod
        from vega.live.store import INGESTOR, MemoryStore

        class StubConn:
            def close(self):
                pass
        ran = []
        class StubIng:
            def __init__(self, *a, **kw):
                self.stop_reason = None
            def step(self):
                ran.append(True)
                return False
            def release_match_leases(self):
                pass

        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "replay.json"
            rp.write_text('{"fixtures":[],"snapshots":{}}', encoding="utf-8")
            base_env = {
                "V2_LIVE_STATE_TABLE": "s",
                "V2_LIVE_EVENTS_TABLE": "e",
                "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_WAIT_ROLLOVER": "1",
                "V2_LIVE_ROLLOVER_WAIT_SECONDS": "0.18",
                "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.04",
                "V2_LIVE_ROLLOVER_CLAIM_EXTENSION_SECONDS": "0",
                "V2_DATABASE_URL": os.environ["VEGA_V2_LIVE_TEST_DSN"],
            }
            st = MemoryStore()
            orig_lease = st.lease
            calls = {"n": 0}
            def lost_ack_then_conflict_false(match, owner, until, now, **kw):
                calls["n"] += 1
                if calls["n"] == 1:
                    orig_lease(match, owner, until, now)  # committed in store!
                    raise TimeoutError("lost lease ACK")
                # Subsequent ticks (including confirmation) hit TransactionConflictException -> return False!
                return False
            st.lease = lost_ack_then_conflict_false
            orig_ing = ing_mod.Ingestor
            ing_mod.Ingestor = StubIng
            try:
                rc = ing_mod.main(
                    ["--replay", str(rp), "--once"],
                    env=base_env,
                    store_factory=lambda _n: st,
                    connect_fn=lambda *a, **kw: StubConn(),
                    publisher_factory=lambda *a, **kw: ing_mod.NoopPublisher(),
                )
            finally:
                ing_mod.Ingestor = orig_ing
            self.assertEqual(rc, 0)
            self.assertEqual(len(ran), 1, f"R10-P1-5: ordinary wait-loop False must NOT clear last_lease_err; confirmation must recover ownership (calls={calls['n']})")

    def test_R11_P1_6_sigterm_during_confirmation_and_failed_final_release_exits_1(self):
        import signal as _sig
        import tempfile
        from vega.live import ingestor as ing_mod
        from vega.live.store import INGESTOR, MemoryStore

        class StubConn:
            def close(self):
                pass

        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "replay.json"
            rp.write_text('{"fixtures":[],"snapshots":{}}', encoding="utf-8")
            base_env = {
                "V2_LIVE_STATE_TABLE": "s",
                "V2_LIVE_EVENTS_TABLE": "e",
                "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_WAIT_ROLLOVER": "1",
                "V2_LIVE_ROLLOVER_WAIT_SECONDS": "0.05",
                "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
                "V2_LIVE_ROLLOVER_CLAIM_EXTENSION_SECONDS": "0",
                "V2_DATABASE_URL": os.environ["VEGA_V2_LIVE_TEST_DSN"],
            }
            st = MemoryStore()
            orig_lease = st.lease
            orig_get = st.get_state
            sig_handlers = {}
            orig_signal = ing_mod.signal.signal
            def capture_signal(signum, handler):
                sig_handlers[signum] = handler
                return orig_signal(signum, handler)

            calls = {"lease": 0}
            def lost_ack_lease(match, owner, until, now, **kw):
                calls["lease"] += 1
                if calls["lease"] == 1:
                    orig_lease(match, owner, until, now)
                    raise TimeoutError("lost lease ACK")
                return False

            def get_state_triggers_sigterm(key):
                if key == INGESTOR and _sig.SIGTERM in sig_handlers:
                    sig_handlers[_sig.SIGTERM](_sig.SIGTERM, None)
                return orig_get(key)

            st.lease = lost_ack_lease
            st.get_state = get_state_triggers_sigterm
            st.release_lease = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("release failed"))
            ing_mod.signal.signal = capture_signal
            try:
                rc = ing_mod.main(
                    ["--replay", str(rp), "--once"],
                    env=base_env,
                    store_factory=lambda _n: st,
                    connect_fn=lambda *a, **kw: StubConn(),
                    publisher_factory=lambda *a, **kw: ing_mod.NoopPublisher(),
                )
            finally:
                ing_mod.signal.signal = orig_signal
            self.assertEqual(rc, 1, f"R10-P1-6: SIGTERM during confirmation + failed final release_lease while still owning lease must exit 1, got {rc}")

    def test_R11_P2_1_rollover_marker_valid_until_capped_in_initial_and_extended_phases(self):
        import tempfile
        from botocore.exceptions import ClientError
        from vega.live import ingestor as ing_mod
        from vega.live.store import DynamoStore, INGESTOR, MemoryStore

        # 1. Precise sub-second valid_until=165.0 with integer expires_at=166 is rejected at now=165.1!
        ms = MemoryStore()
        ms.signal_rollover_ready("succ-1", now=160.0, expires_at=166, valid_until=165.0)
        self.assertFalse(ms.claim_rollover_handoff("succ-1", "inc-1", now=165.1), "R10-P2-1: MemoryStore must reject claim after sub-second valid_until")
        self.assertTrue(ms.claim_rollover_handoff("succ-1", "inc-1", now=164.9))
        self.assertTrue(ms.refresh_rollover_claim("succ-1", "inc-1", now=164.95, expires_at=166, valid_until=165.0))

        ing = ing_mod.Ingestor(None, object(), ms, ing_mod.NoopPublisher(), owner="inc-1", clock=lambda: datetime.fromtimestamp(165.1, tz=timezone.utc))
        self.assertFalse(ing._successor_ready(ms.get_rollover_ready(), datetime.fromtimestamp(165.1, tz=timezone.utc)), "R10-P2-1: _successor_ready must enforce sub-second valid_until")

        # 2. DynamoStore persists valid_until and conditions claim_rollover_handoff on valid_until > :now!
        captured = {"conds": []}
        class CaptureDdb:
            def __init__(self):
                self.item = None
            def get_item(self, **kw):
                return {"Item": dict(self.item)} if self.item else {}
            def put_item(self, **kw):
                self.item = dict(kw["Item"])
                return {}
            def update_item(self, **kw):
                cond = kw.get("ConditionExpression", "")
                captured["conds"].append(cond)
                vals = kw.get("ExpressionAttributeValues", {})
                if not self.item:
                    raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                if "ready_owner = :ro" in cond:
                    vu = float(self.item.get("valid_until", self.item.get("expires_at", {"N": "0"}))["N"])
                    if vu <= float(vals[":now"]["N"]):
                        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                    self.item["claimed_by"] = vals[":inc"]
                    self.item.setdefault("claimed_at", vals[":now"])
                    return {}
                raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=CaptureDdb())
        ds.signal_rollover_ready("succ-d", now=160.0, expires_at=166, valid_until=165.0)
        self.assertFalse(ds.claim_rollover_handoff("succ-d", "inc-d", now=165.1))
        self.assertTrue(any("valid_until" in c for c in captured["conds"]), f"R10-P2-1: DynamoStore claim must check valid_until: {captured['conds']}")

        # 3. Initial signal_rollover_ready() in main() caps valid_until to remaining wait (NOT +20s)!
        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "replay.json"
            rp.write_text('{"fixtures":[],"snapshots":{}}', encoding="utf-8")
            st = MemoryStore()
            now_ts = _utc().timestamp()
            st.lease(INGESTOR, "inc-cap", now_ts + 60.0, now_ts)
            seen_ttls = []
            orig_sig = st.signal_rollover_ready
            def spy_sig(owner, *, now, expires_at, valid_until=None):
                seen_ttls.append((valid_until if valid_until is not None else expires_at) - now)
                return orig_sig(owner, now=now, expires_at=expires_at, valid_until=valid_until)
            st.signal_rollover_ready = spy_sig
            rc = ing_mod.main(
                ["--replay", str(rp), "--once"],
                env={
                    "V2_LIVE_STATE_TABLE": "s",
                    "V2_LIVE_EVENTS_TABLE": "e",
                    "V2_LIVE_STATS_TABLE": "t",
                    "V2_LIVE_WAIT_ROLLOVER": "1",
                    "V2_LIVE_ROLLOVER_WAIT_SECONDS": "0.15",
                    "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.05",
                    "V2_LIVE_ROLLOVER_CLAIM_EXTENSION_SECONDS": "0",
                    "V2_DATABASE_URL": os.environ["VEGA_V2_LIVE_TEST_DSN"],
                },
                store_factory=lambda _n: st,
                connect_fn=lambda *a, **kw: None,
                publisher_factory=lambda *a, **kw: ing_mod.NoopPublisher(),
            )
            self.assertEqual(rc, 0)
            self.assertTrue(seen_ttls, "expected at least one signal_rollover_ready call")
            self.assertLessEqual(max(seen_ttls), 0.25, f"R10-P2-1: initial signal_rollover_ready must cap valid_until to remaining wait (~0.15s), got {seen_ttls}")

    def test_R11_P2_2_incumbent_resamples_clock_after_slow_rollover_ready_read(self):
        from vega.live import ingestor as ing_mod
        from vega.live.store import MemoryStore

        t_before = datetime(2026, 12, 2, 12, 1, 59, 500000, tzinfo=timezone.utc)
        t_exp = datetime(2026, 12, 2, 12, 2, 0, 0, tzinfo=timezone.utc)
        t_after = datetime(2026, 12, 2, 12, 2, 1, 500000, tzinfo=timezone.utc)
        clk = [t_before]

        class FakeGuard:
            def check(self, cur):
                return "task_def_changed"

        st = MemoryStore()
        st.signal_rollover_ready("succ-slow", now=t_before.timestamp() - 5.0, expires_at=int(t_exp.timestamp()))
        orig_get = st.get_rollover_ready
        def slow_get_ready():
            res = orig_get()
            clk[0] = t_after  # read returns AFTER marker expired!
            return res
        st.get_rollover_ready = slow_get_ready

        ing = ing_mod.Ingestor(
            None,
            object(),
            st,
            ing_mod.NoopPublisher(),
            owner="inc-slow",
            clock=lambda: clk[0],
            schedule_guard=FakeGuard(),
            rollover_grace_seconds=120.0,
        )
        self.assertFalse(ing._should_stop(t_before), "R10-P2-2: slow get_rollover_ready() returning past expiry must NOT stop incumbent!")
        self.assertIsNone(ing.stop_reason)
        self.assertIsNone((st.get_rollover_ready() or {}).get("claimed_by"), "R10-P2-2: must NOT claim an expired successor marker!")

    def test_R11_P2_3_deploy_same_rev_retry_900s_window_and_healthy_running_suppression(self):
        import json as _json
        import subprocess
        repo = ROOT.parent

        def run_case(old_stopped_ago_s, running_started_ago_s):
            now_val = time.time()
            stopped_val = now_val - old_stopped_ago_s
            running_payload = ""
            if running_started_ago_s is not None:
                running_payload = _json.dumps({
                    "tasks": [{
                        "taskArn": "arn:aws:ecs:us-east-2:123:task/vega-v2/cur-11",
                        "taskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11",
                        "lastStatus": "RUNNING",
                        "startedAt": now_val - running_started_ago_s,
                    }],
                    "failures": [],
                })
            stopped_payload = _json.dumps({
                "tasks": [{
                    "taskArn": "arn:aws:ecs:us-east-2:123:task/vega-v2/old-10",
                    "taskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10",
                    "lastStatus": "STOPPED",
                    "stoppedAt": stopped_val,
                }],
                "failures": [],
            })
            harness = r'''
set -euo pipefail
STACK_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {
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
    if [[ "$*" == *"LiveRolloverAt"* ]]; then AWS_OUT=""; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; return 0; fi
    return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    if [[ "$*" == *"STOPPED"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/old-10"; return 0; fi
    if [ -n "${RUNNING_JSON:-}" ]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/cur-11"; else AWS_OUT="None"; fi
    return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    if [[ "$*" == *"cur-11"* ]]; then
      AWS_OUT="$RUNNING_JSON"
    else
      AWS_OUT="$STOPPED_JSON"
    fi
    return 0
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }
IMAGE=sameimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
echo "TOTAL_STACK_CALLS=$STACK_CALLS"
'''
            env = dict(os.environ, RUNNING_JSON=running_payload, STOPPED_JSON=stopped_payload)
            return subprocess.run(["bash", "-c", harness], cwd=repo, env=env, capture_output=True, text=True, timeout=15)

        # (a) Same-revision retry 300s (>120s, <=900s) after :10 stopped with NO running task -> MUST schedule Pass 2!
        ra = run_case(300, None)
        self.assertEqual(ra.returncode, 0, f"R10-P2-3(a) failed:\n{ra.stdout}\n{ra.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=2", ra.stdout, f"R10-P2-3(a): 300s-old stopped :10 must trigger Pass 2 recovery:\n{ra.stdout}")

        # (b) Same-revision retry 300s after :10 stopped with healthy :11 RUNNING (started 280s ago, strictly AFTER :10 stopped!) -> suppress Pass 2!
        rb = run_case(300, 280)
        self.assertEqual(rb.returncode, 0, f"R10-P2-3(b) failed:\n{rb.stdout}\n{rb.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=1", rb.stdout, f"R10-P2-3(b): healthy :11 started after :10 stopped must suppress redundant Pass 2:\n{rb.stdout}")

        # (c) Same-revision retry 30s after :10 stopped with transient duplicate :11 started 40s ago (BEFORE :10 stopped, uptime 40s < 120s) -> MUST schedule Pass 2!
        rc = run_case(30, 40)
        self.assertEqual(rc.returncode, 0, f"R10-P2-3(c) failed:\n{rc.stdout}\n{rc.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=2", rc.stdout, f"R10-P2-3(c): transient duplicate started before :10 stop (<120s uptime) must NOT suppress Pass 2:\n{rc.stdout}")

    def test_R12_P1_1_late_200_and_delayed_explicit_429_respect_provider_remaining_until(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_drain = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        # (a) Late 200 (headers 11:59:59Z) drained after noon 429 (provider_remaining_until=13:00Z on midnight row)
        #     MUST NOT extend quota#account embargo to midnight -> cold restart at 13:00Z MUST admit!
        st1 = MemoryStore()
        st1.record_provider_quota("2026-12-02", remaining=7000, reset_at=t_mid.timestamp(), limit=10000, now=t_pre.timestamp())
        clk1 = [t_noon]
        ad1 = PitchApiLiveAdapter(client=object(), store=st1, clock=lambda: clk1[0], quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r12p11a", t_noon - timedelta(minutes=10), "H", "A")
            err = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=3600, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
            ad1._handle_fetch_error(fx, err, t_noon, received_at=t_noon)
            # Now drain late 200 OK whose headers arrived at 11:59:59Z!
            clk1[0] = t_drain
            ad1._sync_quota_headers({"remaining": 7000, "reset_seconds": int((t_mid - t_pre).total_seconds()), "limit": 10000}, t_drain, received_at=t_pre)
            acct = st1.get_state(QUOTA_ACCOUNT_KEY) or {}
            self.assertLessEqual(float(acct.get("provider_paused_until") or 0), t_open.timestamp(), f"R11-P1-1(a): late 200 must NOT extend account embargo to midnight: {acct}")
            clk1[0] = t_open
            cold1 = PitchApiLiveAdapter(client=object(), store=st1, clock=lambda: clk1[0], quota_reserve=3000, log=lambda _: None)
            try:
                self.assertTrue(cold1._can_admit_call(t_open, check_durable=True), "R11-P1-1(a): cold restart at 13:00Z must admit after late 200!")
            finally:
                cold1.close()
        finally:
            ad1.close()

        # (b) Delayed explicit-reset 429 (receipt=11:59:59Z, reset_seconds=600 -> 12:09:59Z) drained at 12:00:05Z
        #     after noon 429 (provider_remaining_until=13:00Z on midnight row) MUST cap newer_exhausted_rst at 13:00Z (NOT midnight)!
        st2 = MemoryStore()
        st2.record_provider_quota("2026-12-02", remaining=7000, reset_at=t_mid.timestamp(), limit=10000, now=t_pre.timestamp())
        clk2 = [t_noon]
        ad2 = PitchApiLiveAdapter(client=object(), store=st2, clock=lambda: clk2[0], quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r12p11b", t_noon - timedelta(minutes=10), "H", "A")
            err_noon = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=3600, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
            ad2._handle_fetch_error(fx, err_noon, t_noon, received_at=t_noon)
            clk2[0] = t_drain
            err_old = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=None, quota={"remaining": 0, "reset_seconds": 600, "limit": 10000})
            ad2._handle_fetch_error(fx, err_old, t_drain, received_at=t_pre)
            acct2 = st2.get_state(QUOTA_ACCOUNT_KEY) or {}
            self.assertLessEqual(float(acct2.get("provider_paused_until") or 0), t_open.timestamp(), f"R11-P1-1(b): delayed explicit-reset 429 must NOT extend embargo to midnight: {acct2}")
            self.assertEqual(ad2._daily_paused_until, t_open)
        finally:
            ad2.close()

    def test_R12_P1_2_dynamo_quota_out_of_order_windows_lower_remaining_and_equal_remaining_observed_at(self):
        import re as _re
        from botocore.exceptions import ClientError
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore
        from vega.pitchapi import PitchError

        class StatefulQuotaDdb:
            def __init__(self):
                self.items = {}
            def get_item(self, **kw):
                k = kw["Key"]["match"]["S"]
                it = self.items.get(k)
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
                if set_part.startswith("SET "):
                    for assign in set_part[4:].split(","):
                        lhs, rhs = [p.strip() for p in assign.split("=", 1)]
                        cur[lhs] = vals[rhs]
                if rem_part:
                    for attr in [p.strip() for p in rem_part.split(",") if p.strip()]:
                        cur.pop(attr, None)
                self.items[k] = cur
                return {"Attributes": dict(cur)}

        t0 = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        # (a) Out-of-order strictly newer explicit reset window (12:00:02Z rem=7000 rst=12:30Z -> 12:00:01Z rem=2999 rst=18:00Z)
        ds_a = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=StatefulQuotaDdb())
        ds_a.record_provider_quota("2026-12-02", remaining=7000, reset_at=(t0 + timedelta(minutes=30)).timestamp(), limit=10000, now=(t0 + timedelta(seconds=2)).timestamp())
        out_a = ds_a.record_provider_quota("2026-12-02", remaining=2999, reset_at=(t0 + timedelta(hours=6)).timestamp(), limit=10000, now=(t0 + timedelta(seconds=1)).timestamp())
        self.assertEqual(out_a.get("provider_remaining"), 2999, f"R11-P1-2(a): DynamoStore must NOT veto strictly newer explicit reset window: {out_a}")
        self.assertEqual(out_a.get("provider_reset_at"), int((t0 + timedelta(hours=6)).timestamp()))
        self.assertGreaterEqual(float(out_a.get("provider_observed_at") or 0), (t0 + timedelta(seconds=2)).timestamp())

        # (b) Out-of-order concurrent same-window lower remaining (t+0.120s rem=3001 -> t+0.100s rem=3000)
        ds_b = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=StatefulQuotaDdb())
        rst_b = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc).timestamp()
        ds_b.record_provider_quota("2026-12-02", remaining=3001, reset_at=rst_b, limit=10000, now=t0.timestamp() + 0.120)
        out_b = ds_b.record_provider_quota("2026-12-02", remaining=3000, reset_at=rst_b, limit=10000, now=t0.timestamp() + 0.100)
        self.assertEqual(out_b.get("provider_remaining"), 3000, f"R11-P1-2(b): DynamoStore must NOT veto out-of-order same-window lower remaining: {out_b}")
        self.assertAlmostEqual(float(out_b.get("provider_observed_at") or 0), t0.timestamp() + 0.120, places=3)

        # (c) Two 200s reporting identical remaining=7000 at 11:59:58Z & 12:00:02Z advance provider_observed_at -> suppresses delayed 12:00:00Z reset-less 429!
        ds_c = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=StatefulQuotaDdb())
        ds_c.record_provider_quota("2026-12-02", remaining=7000, reset_at=rst_b, limit=10000, now=(t0 - timedelta(seconds=2)).timestamp())
        out_c = ds_c.record_provider_quota("2026-12-02", remaining=7000, reset_at=rst_b, limit=10000, now=(t0 + timedelta(seconds=2)).timestamp())
        self.assertAlmostEqual(float(out_c.get("provider_observed_at") or 0), (t0 + timedelta(seconds=2)).timestamp(), places=3, msg=f"R11-P1-2(c): equal remaining must advance provider_observed_at: {out_c}")
        ad_c = PitchApiLiveAdapter(client=object(), store=ds_c, clock=lambda: t0 + timedelta(seconds=5), quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r12p12c", t0 - timedelta(minutes=10), "H", "A")
            err = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=86400, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
            ad_c._handle_fetch_error(fx, err, t0 + timedelta(seconds=5), received_at=t0)
            self.assertIsNone(ad_c._daily_paused_until, f"R11-P1-2(c): DynamoStore equal-remaining advance must supersede delayed noon 429: {ad_c._daily_paused_until}")
        finally:
            ad_c.close()

    def test_R12_P1_3_rest_fetch_preserves_401_and_429_headers_on_body_timeout_and_empty_body(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import AuthFailedError, PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchClient, PitchError

        t_hdr = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_after = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)

        def make_timeout_body_client(clk, status, headers):
            closed = []
            class FakePool:
                def request(self, *a, **kw):
                    class Resp:
                        def __init__(self):
                            self.status = status
                            self.headers = dict(headers)
                        def read(self, n):
                            clk[0] = t_after
                            raise TimeoutError("body read timeout")
                        def close(self):
                            closed.append("close")
                        def release_conn(self):
                            closed.append("release")
                    return Resp()
                def clear(self):
                    pass
            c = PitchClient("pk_live_" + "a" * 32, retries=0, interval=0.0)
            c._pool = FakePool()
            return c, closed

        # (a) 401 headers arrive, then resp.read() times out -> UNAUTHORIZED + auth_failed=True + socket closed!
        clk1 = [t_hdr]
        c1, closed1 = make_timeout_body_client(clk1, 401, {"Content-Type": "application/json"})
        ad1 = PitchApiLiveAdapter(client=c1, store=MemoryStore(), clock=lambda: clk1[0], quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r12p13", t_hdr - timedelta(minutes=10), "H", "A")
            with self.assertRaises(AuthFailedError):
                ad1.poll(fx)
            self.assertTrue(ad1.auth_failed, "R11-P1-3(a): 401 with body timeout must set auth_failed=True")
            self.assertIn("close", closed1, "R11-P1-3(a): unread socket must be closed on body timeout")
        finally:
            ad1.close()

        # (b) 429 headers arrive (Retry-After: 3600, X-Quota-Remaining: 0), then resp.read() times out -> RATE_LIMIT_EXCEEDED + embargo!
        clk2 = [t_hdr]
        c2, closed2 = make_timeout_body_client(clk2, 429, {"Retry-After": "3600", "X-Quota-Remaining": "0", "X-Quota-Limit": "10000"})
        st2 = MemoryStore()
        ad2 = PitchApiLiveAdapter(client=c2, store=st2, clock=lambda: clk2[0], quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r12p13", t_hdr - timedelta(minutes=10), "H", "A")
            ad2.poll(fx)
            self.assertEqual(ad2._embargo_until, t_hdr + timedelta(seconds=3600), f"R11-P1-3(b): 429 body timeout must preserve Retry-After embargo: {ad2._embargo_until}")
            self.assertIn("close", closed2)
        finally:
            ad2.close()

        # (c) Bodyless / HTML 401 and 429 classify as UNAUTHORIZED / RATE_LIMIT_EXCEEDED (NOT INVALID_JSON)!
        c401 = PitchClient("pk_live_" + "a" * 32, retries=0, interval=0.0, transport=lambda r, t: (401, {"Content-Type": "text/html"}, b"<html>denied</html>"))
        with self.assertRaises(PitchError) as ctx401:
            c401.fetch("/matches/m_r12p13/live", wall_clock=lambda: t_hdr)
        self.assertEqual(ctx401.exception.code, "UNAUTHORIZED")

        c429 = PitchClient("pk_live_" + "a" * 32, retries=0, interval=0.0, transport=lambda r, t: (429, {"Retry-After": "120"}, b""))
        with self.assertRaises(PitchError) as ctx429:
            c429.fetch("/matches/m_r12p13/live", wall_clock=lambda: t_hdr)
        self.assertEqual(ctx429.exception.code, "RATE_LIMIT_EXCEEDED")
        self.assertEqual(ctx429.exception.retry_after, 120.0)

    def test_R12_P2_1_record_provider_embargo_preserves_fractional_paused_until_across_cold_restart(self):
        from botocore.exceptions import ClientError
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        t_429 = datetime(2026, 12, 2, 23, 59, 58, 800000, tzinfo=timezone.utc)
        t_early = datetime(2026, 12, 3, 0, 0, 0, 100000, tzinfo=timezone.utc)
        t_after = datetime(2026, 12, 3, 0, 0, 0, 900000, tzinfo=timezone.utc)

        class EmbargoDdb:
            def __init__(self):
                self.items = {}
            def get_item(self, **kw):
                it = self.items.get(kw["Key"]["match"]["S"])
                return {"Item": dict(it)} if it else {}
            def update_item(self, **kw):
                k = kw["Key"]["match"]["S"]
                cur = dict(self.items.get(k) or {"match": {"S": k}})
                vals = kw.get("ExpressionAttributeValues") or {}
                cond = kw.get("ConditionExpression") or ""
                if "provider_paused_until < :until" in cond and "provider_paused_until" in cur:
                    if float(cur["provider_paused_until"]["N"]) >= float(vals[":until"]["N"]):
                        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                expr = kw["UpdateExpression"]
                set_part, _, _ = expr.partition(" REMOVE ")
                if set_part.startswith("SET "):
                    for assign in set_part[4:].split(","):
                        lhs, rhs = [p.strip() for p in assign.split("=", 1)]
                        cur[lhs] = vals[rhs]
                self.items[k] = cur
                return {"Attributes": dict(cur)}

        for label, st in (("memory", MemoryStore()), ("dynamo", DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=EmbargoDdb()))):
            ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_429, quota_reserve=3000, log=lambda _: None)
            try:
                fx = Fixture("m_r12p21", t_429 - timedelta(minutes=10), "H", "A")
                err = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=2, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
                ad._handle_fetch_error(fx, err, t_429, received_at=t_429)
                acct = st.get_state(QUOTA_ACCOUNT_KEY) or {}
                self.assertAlmostEqual(float(acct.get("provider_paused_until") or 0), t_429.timestamp() + 2.0, places=3, msg=f"R11-P2-1({label}): fractional paused_until must not be truncated: {acct}")
                # Cold restart at 00:00:00.100Z MUST still be blocked (700ms before 00:00:00.800Z expiry)!
                cold = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_early, quota_reserve=3000, log=lambda _: None)
                try:
                    self.assertFalse(cold._can_admit_call(t_early, check_durable=True), f"R11-P2-1({label}): cold restart must NOT admit 700ms early!")
                    self.assertTrue(cold._can_admit_call(t_after, check_durable=True), f"R11-P2-1({label}): cold restart must admit after 00:00:00.800Z!")
                finally:
                    cold.close()
            finally:
                ad.close()

    def test_R12_P2_2_deploy_refreshes_running_post_pass1_and_requires_65s_lease_margin(self):
        import json as _json
        import subprocess
        repo = ROOT.parent

        def run_case(old_stopped_ago_s, pre_running_ago_s, post_running_ago_s):
            now_val = time.time()
            stopped_payload = _json.dumps({
                "tasks": [{
                    "taskArn": "arn:aws:ecs:us-east-2:123:task/vega-v2/old-10",
                    "taskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10",
                    "lastStatus": "STOPPED",
                    "stoppedAt": now_val - old_stopped_ago_s,
                }],
                "failures": [],
            })
            def make_run_json(ago):
                if ago is None:
                    return ""
                return _json.dumps({
                    "tasks": [{
                        "taskArn": "arn:aws:ecs:us-east-2:123:task/vega-v2/cur-11",
                        "taskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11",
                        "lastStatus": "RUNNING",
                        "startedAt": now_val - ago,
                    }],
                    "failures": [],
                })
            harness = r'''
set -euo pipefail
STACK_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {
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
    if [[ "$*" == *"LiveRolloverAt"* ]]; then AWS_OUT=""; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; return 0; fi
    return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    if [[ "$*" == *"STOPPED"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/old-10"; return 0; fi
    if [ "$STACK_CALLS" -eq 0 ]; then
      if [ -n "${PRE_RUNNING_JSON:-}" ]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/cur-11"; else AWS_OUT="None"; fi
    else
      if [ -n "${POST_RUNNING_JSON:-}" ]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/cur-11"; else AWS_OUT="None"; fi
    fi
    return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    if [[ "$*" == *"cur-11"* ]]; then
      if [ "$STACK_CALLS" -eq 0 ]; then AWS_OUT="$PRE_RUNNING_JSON"; else AWS_OUT="$POST_RUNNING_JSON"; fi
    else
      AWS_OUT="$STOPPED_JSON"
    fi
    return 0
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }
IMAGE=sameimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
echo "TOTAL_STACK_CALLS=$STACK_CALLS"
'''
            env = dict(
                os.environ,
                PRE_RUNNING_JSON=make_run_json(pre_running_ago_s),
                POST_RUNNING_JSON=make_run_json(post_running_ago_s),
                STOPPED_JSON=stopped_payload,
            )
            return subprocess.run(["bash", "-c", harness], cwd=repo, env=env, capture_output=True, text=True, timeout=15)

        # (a) :11 was RUNNING before Pass 1 (started 200s ago) and EXITED during Pass 1 (post_running=None) -> MUST trigger Pass 2!
        ra = run_case(300, 200, None)
        self.assertEqual(ra.returncode, 0, f"R11-P2-2(a) failed:\n{ra.stdout}\n{ra.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=2", ra.stdout, f"R11-P2-2(a): task exiting during Pass 1 must NOT suppress Pass 2:\n{ra.stdout}")

        # (b) :10 crashed 10s ago (60s lease still live); :11 started 5s ago (<=65s past :10 stop, uptime <120s) -> MUST trigger Pass 2!
        rb = run_case(10, 5, 5)
        self.assertEqual(rb.returncode, 0, f"R11-P2-2(b) failed:\n{rb.stdout}\n{rb.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=2", rb.stdout, f"R11-P2-2(b): task started within 65s lease TTL of :10 stop must NOT suppress Pass 2:\n{rb.stdout}")

        # (c) :10 stopped 100s ago; :11 started 20s ago (80s > 65s past :10 stop, zero STOPPING) -> cleanly suppresses Pass 2!
        rc = run_case(100, 20, 20)
        self.assertEqual(rc.returncode, 0, f"R11-P2-2(c) failed:\n{rc.stdout}\n{rc.stderr}")
        self.assertIn("TOTAL_STACK_CALLS=1", rc.stdout, f"R11-P2-2(c): healthy :11 started >65s after :10 stop should suppress Pass 2:\n{rc.stdout}")

    def test_R12_P2_3_deploy_old_stopped_missing_stopped_at_redescribes_and_triggers_recovery(self):
        import json as _json
        import subprocess
        repo = ROOT.parent

        def run_case(second_describe_stopped_at):
            first_payload = _json.dumps({
                "tasks": [{
                    "taskArn": "arn:aws:ecs:us-east-2:123:task/vega-v2/old-10-missing",
                    "taskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10",
                    "lastStatus": "STOPPED",
                }],
                "failures": [],
            })
            second_task = {
                "taskArn": "arn:aws:ecs:us-east-2:123:task/vega-v2/old-10-missing",
                "taskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10",
                "lastStatus": "STOPPED",
            }
            if second_describe_stopped_at is not None:
                second_task["stoppedAt"] = second_describe_stopped_at
            second_payload = _json.dumps({"tasks": [second_task], "failures": []})
            harness = r'''
set -euo pipefail
STACK_CALLS=0
DESC_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {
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
    if [[ "$*" == *"LiveRolloverAt"* ]]; then AWS_OUT=""; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; return 0; fi
    return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    if [[ "$*" == *"STOPPED"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/old-10-missing"; return 0; fi
    AWS_OUT="None"; return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    DESC_CALLS=$((DESC_CALLS + 1))
    if [ "$DESC_CALLS" -eq 1 ]; then AWS_OUT="$FIRST_JSON"; else AWS_OUT="$SECOND_JSON"; fi
    return 0
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }
IMAGE=sameimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
echo "DESC_CALLS=$DESC_CALLS TOTAL_STACK_CALLS=$STACK_CALLS"
'''
            env = dict(os.environ, FIRST_JSON=first_payload, SECOND_JSON=second_payload)
            return subprocess.run(["bash", "-c", harness], cwd=repo, env=env, capture_output=True, text=True, timeout=15)

        # (a) Missing stoppedAt persists across single re-describe -> treats as stopping -> schedules Pass 2!
        ra = run_case(None)
        self.assertEqual(ra.returncode, 0, f"R11-P2-3(a) failed:\n{ra.stdout}\n{ra.stderr}")
        self.assertIn("DESC_CALLS=2", ra.stdout, f"R11-P2-3(a): expected single re-describe:\n{ra.stdout}")
        self.assertIn("TOTAL_STACK_CALLS=2", ra.stdout, f"R11-P2-3(a): unresolved stoppedAt must trigger Pass 2 recovery:\n{ra.stdout}")

        # (b) Re-describe resolves old stoppedAt = now - 1500 (>900s old) -> no spurious Pass 2!
        rb = run_case(time.time() - 1500)
        self.assertEqual(rb.returncode, 0, f"R11-P2-3(b) failed:\n{rb.stdout}\n{rb.stderr}")
        self.assertIn("DESC_CALLS=2", rb.stdout)
        self.assertIn("TOTAL_STACK_CALLS=1", rb.stdout, f"R11-P2-3(b): resolved >900s stoppedAt should not trigger spurious Pass 2:\n{rb.stdout}")

    def test_R13_P1_1_older_explicit_reset_429_respects_newer_noon_remaining_until(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_drain = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_late = datetime(2026, 12, 2, 13, 5, 0, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        # (a) Noon reset-less 429 (provider_remaining_until=13:00Z, obs=12:00:00Z), then drain older explicit-reset 429
        #     received at 11:59:59Z (explicit X-Quota-Reset = midnight!) -> MUST NOT widen embargo to midnight!
        st = MemoryStore()
        st.record_provider_quota("2026-12-02", remaining=7000, reset_at=t_mid.timestamp(), limit=10000, now=t_pre.timestamp())
        clk = [t_noon]
        ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r13p11", t_noon - timedelta(minutes=10), "H", "A")
            err_noon = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=3600, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
            ad._handle_fetch_error(fx, err_noon, t_noon, received_at=t_noon)

            clk[0] = t_drain
            err_old_exp = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=None, quota={"remaining": 0, "reset_seconds": int((t_mid - t_pre).total_seconds()), "limit": 10000})
            ad._handle_fetch_error(fx, err_old_exp, t_drain, received_at=t_pre)
            acct = st.get_state(QUOTA_ACCOUNT_KEY) or {}
            self.assertLessEqual(float(acct.get("provider_paused_until") or 0), t_open.timestamp(), f"R12-P1-1(a): older explicit-reset 429 must NOT widen noon embargo to midnight: {acct}")
            self.assertEqual(ad._daily_paused_until, t_open)

            clk[0] = t_open
            cold = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
            try:
                self.assertTrue(cold._can_admit_call(t_open, check_durable=True), "R12-P1-1(a): cold admission at 13:00Z must succeed!")
            finally:
                cold.close()

            # (b) Same older explicit-reset 429 drained at 13:05Z (after 13:00Z expired!) drops cleanly as expired!
            clk[0] = t_late
            ad._handle_fetch_error(fx, err_old_exp, t_late, received_at=t_pre)
            cold_late = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
            try:
                self.assertTrue(cold_late._can_admit_call(t_late, check_durable=True), "R12-P1-1(b): older explicit-reset 429 drained at 13:05Z must NOT re-embargo until midnight!")
            finally:
                cold_late.close()
        finally:
            ad.close()

    def test_R13_P1_2_rate_limit_429_timeout_caps_remaining_until_and_legacy_request_patch_compat(self):
        from unittest import mock
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchClient

        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_after = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)

        # (a) Noon HTTP 429 (Retry-After: 3600, X-Quota-Remaining: 0, no X-Quota-Reset) + TimeoutError on resp.read()
        #     -> classifies RATE_LIMIT_EXCEEDED -> MUST persist 13:00Z (NOT midnight!) to quota#account & day row!
        clk = [t_noon]
        class Timeout429Pool:
            def request(self, *a, **kw):
                class Resp:
                    status = 429
                    headers = {"Retry-After": "3600", "X-Quota-Remaining": "0", "X-Quota-Limit": "10000"}
                    def read(self, n):
                        clk[0] = t_after
                        raise TimeoutError("body read timeout")
                    def close(self):
                        pass
                    def release_conn(self):
                        pass
                return Resp()
            def clear(self):
                pass
        c = PitchClient("pk_live_" + "a" * 32, retries=0, interval=0.0)
        c._pool = Timeout429Pool()
        st = MemoryStore()
        ad = PitchApiLiveAdapter(client=c, store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r13p12", t_noon - timedelta(minutes=10), "H", "A")
            ad.poll(fx)
            acct = st.get_state(QUOTA_ACCOUNT_KEY) or {}
            self.assertLessEqual(float(acct.get("provider_paused_until") or 0), t_open.timestamp(), f"R12-P1-2: 429 timeout with Retry-After: 3600 must NOT persist midnight embargo: {acct}")
            clk[0] = t_open
            cold = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
            try:
                self.assertTrue(cold._can_admit_call(t_open, check_durable=True), "R12-P1-2: cold admission at 13:00Z must succeed!")
            finally:
                cold.close()
        finally:
            ad.close()

        # (b) Bonus test-hook compat: legacy 2-arg/3-tuple patch.object(PitchClient, "_request") works with wall_clock!
        with mock.patch.object(PitchClient, "_request", side_effect=lambda req, timeout: (200, {}, b'{"data":[]}')):
            c_leg = PitchClient("pk_live_" + "a" * 32, retries=0, interval=0.0)
            res = c_leg.fetch("/leagues", wall_clock=lambda: t_noon)
            self.assertEqual(res.data, [])
            self.assertEqual(res.received_at, t_noon)

    def test_R13_P1_3_pre_reset_remaining_only_rejected_via_provider_window_floor(self):
        import re as _re
        from botocore.exceptions import ClientError
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_rst = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_post1 = datetime(2026, 12, 2, 12, 0, 1, tzinfo=timezone.utc)
        t_post2 = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)

        class FloorQuotaDdb:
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

        for label, st in (("memory", MemoryStore()), ("dynamo", DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FloorQuotaDdb()))):
            # 1. Seed known noon reset (12:00:00Z, remaining=0)
            st.record_provider_quota("2026-12-02", remaining=0, reset_at=t_rst.timestamp(), limit=10000, now=t_pre.timestamp())
            # 2. Post-reset remaining-only 7000 at 12:00:02Z crosses 12:00:00Z -> clears reset_at & records provider_window_floor=12:00:00Z
            r_ok = st.record_provider_quota("2026-12-02", remaining=7000, reset_at=None, limit=10000, now=t_post2.timestamp())
            self.assertEqual(r_ok.get("provider_remaining"), 7000)
            self.assertEqual(float(r_ok.get("provider_window_floor") or 0), t_rst.timestamp(), f"R12-P1-3({label}): must persist provider_window_floor=12:00:00Z: {r_ok}")
            # 3. Pre-reset remaining-only 0 at 11:59:59Z MUST be rejected!
            r_stale = st.record_provider_quota("2026-12-02", remaining=0, reset_at=None, limit=10000, now=t_pre.timestamp())
            self.assertEqual(r_stale.get("provider_remaining"), 7000, f"R12-P1-3({label}): pre-reset remaining-only 0 must be rejected: {r_stale}")
            cold = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_post2, quota_reserve=3000, log=lambda _: None)
            try:
                self.assertTrue(cold._can_admit_call(t_post2, check_durable=True), f"R12-P1-3({label}): cold admission must remain open!")
            finally:
                cold.close()
            # 4. Out-of-order post-reset lower count 6999 at 12:00:01Z (>= 12:00:00Z floor!) MUST still be accepted!
            r_post = st.record_provider_quota("2026-12-02", remaining=6999, reset_at=None, limit=10000, now=t_post1.timestamp())
            self.assertEqual(r_post.get("provider_remaining"), 6999, f"R12-P1-3({label}): post-reset lower count >= floor must still apply: {r_post}")

    def test_R13_P1_4_fractional_provider_reset_at_rejects_60_point_8s_older_window(self):
        import re as _re
        from botocore.exceptions import ClientError
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore

        t_now = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        rst_new = datetime(2026, 12, 2, 18, 0, 0, 900000, tzinfo=timezone.utc)
        rst_old = datetime(2026, 12, 2, 17, 59, 0, 100000, tzinfo=timezone.utc)  # 60.8s behind!

        class FloatResetDdb:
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
                if set_part.startswith("SET "):
                    for assign in set_part[4:].split(","):
                        lhs, rhs = [p.strip() for p in assign.split("=", 1)]
                        cur[lhs] = vals[rhs]
                if rem_part:
                    for attr in [p.strip() for p in rem_part.split(",") if p.strip()]:
                        cur.pop(attr, None)
                self.items[k] = cur
                return {"Attributes": dict(cur)}

        for label, st in (("memory", MemoryStore()), ("dynamo", DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FloatResetDdb()))):
            st.record_provider_quota("2026-12-02", remaining=7000, reset_at=rst_new.timestamp(), limit=10000, now=t_now.timestamp())
            out = st.record_provider_quota("2026-12-02", remaining=0, reset_at=rst_old.timestamp(), limit=10000, now=t_now.timestamp())
            self.assertEqual(out.get("provider_remaining"), 7000, f"R12-P1-4({label}): 60.8s older window must be rejected without int() truncation: {out}")
            cold = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_now, quota_reserve=3000, log=lambda _: None)
            try:
                self.assertTrue(cold._can_admit_call(t_now, check_durable=True), f"R12-P1-4({label}): cold admission must remain open!")
            finally:
                cold.close()

    def test_R13_P2_1_dynamo_quota_single_atomic_write_no_half_observation_under_throttling(self):
        import re as _re
        from botocore.exceptions import ClientError
        from vega.live.store import DynamoStore

        t0 = datetime(2026, 12, 2, 11, 59, 58, tzinfo=timezone.utc)
        t1 = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)
        rst = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        class ThrottleSecondWriteDdb:
            def __init__(self):
                self.items = {}
                self.throttle_after = None
                self.call_count = 0
            def get_item(self, **kw):
                it = self.items.get(kw["Key"]["match"]["S"])
                return {"Item": dict(it)} if it else {}
            def update_item(self, **kw):
                self.call_count += 1
                if self.throttle_after is not None and self.call_count > self.throttle_after:
                    raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException"}}, "UpdateItem")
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
                if set_part.startswith("SET "):
                    for assign in set_part[4:].split(","):
                        lhs, rhs = [p.strip() for p in assign.split("=", 1)]
                        cur[lhs] = vals[rhs]
                if rem_part:
                    for attr in [p.strip() for p in rem_part.split(",") if p.strip()]:
                        cur.pop(attr, None)
                self.items[k] = cur
                return {"Attributes": dict(cur)}

        ddb = ThrottleSecondWriteDdb()
        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=ddb)
        ds.record_provider_quota("2026-12-02", remaining=7001, reset_at=rst.timestamp(), limit=10000, now=t0.timestamp())
        # Allow ONLY ONE UpdateItem for the 7000 @ 12:00:02Z call -> MUST commit remaining=7000 AND observed_at=12:00:02Z atomically!
        ddb.call_count = 0
        ddb.throttle_after = 1
        out = ds.record_provider_quota("2026-12-02", remaining=7000, reset_at=rst.timestamp(), limit=10000, now=t1.timestamp())
        self.assertEqual(ddb.call_count, 1, f"R12-P2-1: happy-path write must use 1 atomic UpdateItem, got {ddb.call_count}")
        self.assertEqual(out.get("provider_remaining"), 7000)
        self.assertAlmostEqual(float(out.get("provider_observed_at") or 0), t1.timestamp(), places=3)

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

    def test_R13_P2_3_deploy_mixed_stopping_and_unresolved_stopped_batch_still_redescribes(self):
        import json as _json
        import subprocess
        repo = ROOT.parent

        first_payload = _json.dumps({
            "tasks": [
                {
                    "taskArn": "arn:aws:ecs:us-east-2:123:task/vega-v2/old-10-stopping",
                    "taskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10",
                    "lastStatus": "STOPPING",
                },
                {
                    "taskArn": "arn:aws:ecs:us-east-2:123:task/vega-v2/old-10-missing",
                    "taskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10",
                    "lastStatus": "STOPPED",
                },
            ],
            "failures": [],
        })
        second_payload = _json.dumps({
            "tasks": [],
            "failures": [{"arn": "arn:aws:ecs:us-east-2:123:task/vega-v2/old-10-missing", "reason": "MISSING"}],
        })
        harness = r'''
set -euo pipefail
STACK_CALLS=0
DESC_CALLS=0
AWS_CODE="" AWS_OUT="" AWS_ERROR=""
call() {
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
    if [[ "$*" == *"LiveRolloverAt"* ]]; then AWS_OUT=""; return 0; fi
    if [[ "$*" == *"IngestorTaskDefinition"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"; return 0; fi
    return 0
  fi
  if [[ "$1 $2" == "ecs list-tasks" ]]; then
    if [[ "$*" == *"STOPPED"* ]]; then AWS_OUT="arn:aws:ecs:us-east-2:123:task/vega-v2/old-10-stopping arn:aws:ecs:us-east-2:123:task/vega-v2/old-10-missing"; return 0; fi
    AWS_OUT="None"; return 0
  fi
  if [[ "$1 $2" == "ecs describe-tasks" ]]; then
    DESC_CALLS=$((DESC_CALLS + 1))
    if [ "$DESC_CALLS" -eq 1 ]; then AWS_OUT="$FIRST_JSON"; else AWS_OUT="$SECOND_JSON"; fi
    return 0
  fi
  return 0
}
prebuilt_package() { echo "/tmp/live-fake.zip"; return 0; }
upload_release() { :; }
wait_live_ingestor_stopped() { :; }
stack() { STACK_CALLS=$((STACK_CALLS + 1)); echo "STACK_CALL_$STACK_CALLS: $*"; }
IMAGE=sameimg LIVE_PROVIDER=pitchapi LIVE_STREAM=auto
eval "$(awk '/^live_param\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^live_output\(\) \{/,/^\}/' infra/aws/deploy.sh)"
eval "$(awk '/^deploy_live_stack\(\) \{/,/^\}/' infra/aws/deploy.sh)"
deploy_live_stack
echo "DESC_CALLS=$DESC_CALLS"
'''
        env = dict(os.environ, FIRST_JSON=first_payload, SECOND_JSON=second_payload)
        res = subprocess.run(["bash", "-c", harness], cwd=repo, env=env, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(res.returncode, 0, f"R12-P2-3: mixed STOPPING + unresolved batch MUST still re-describe and fail closed on failures[]:\n{res.stdout}\n{res.stderr}")

    # --- Track D Round 14 failing-first E2E tests (Audit #315: R13-P1-1..R13-P1-6 & R13-P2-1..R13-P2-2) ---------------

    def test_R14_P1_1_empty_store_noon_429_no_synthetic_reset_and_older_midnight_capped(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_drain = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        # Empty store + noon reset-less 429 (Retry-After: 3600) MUST NOT synthesize fake provider_reset_at=13:00Z;
        # draining an older 11:59:59Z explicit midnight-reset 429 MUST stay capped at 13:00Z (NOT widen to midnight!).
        st = MemoryStore()
        clk = [t_noon]
        ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r14p11", t_noon - timedelta(minutes=10), "H", "A")
            err_noon = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=3600, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
            ad._handle_fetch_error(fx, err_noon, t_noon, received_at=t_noon)
            row = st.get_state("quota#utc#2026-12-02") or {}
            self.assertIsNone(row.get("provider_reset_at"), f"R13-P1-1: must NOT synthesize provider_reset_at from Retry-After: {row}")
            self.assertEqual(float(row.get("provider_remaining_until") or 0), t_open.timestamp())

            clk[0] = t_drain
            err_old_mid = PitchError(
                "DAILY_QUOTA_EXCEEDED",
                status=429,
                retry_after=None,
                quota={"remaining": 0, "reset_seconds": int((t_mid - t_pre).total_seconds()), "limit": 10000},
            )
            ad._handle_fetch_error(fx, err_old_mid, t_drain, received_at=t_pre)
            acct = st.get_state(QUOTA_ACCOUNT_KEY) or {}
            self.assertLessEqual(float(acct.get("provider_paused_until") or 0), t_open.timestamp(), f"R13-P1-1: older explicit midnight 429 must NOT widen noon pause to midnight: {acct}")
            self.assertEqual(ad._daily_paused_until, t_open)
            clk[0] = t_open
            cold = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
            try:
                self.assertTrue(cold._can_admit_call(t_open, check_durable=True), "R13-P1-1: cold admission at 13:00Z must succeed!")
            finally:
                cold.close()
        finally:
            ad.close()

    def test_R14_P1_2_throttled_day_row_write_on_rate_limit_honors_remaining_until(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)

        class FailDayRowStore(MemoryStore):
            def record_provider_quota(self, *a, **kw):
                raise RuntimeError("DynamoDB throttled day-row write")

        st = FailDayRowStore()
        clk = [t_noon]
        ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
        try:
            fx = Fixture("m_r14p12", t_noon - timedelta(minutes=10), "H", "A")
            err = PitchError("RATE_LIMIT_EXCEEDED", status=429, retry_after=3600, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
            ad._handle_fetch_error(fx, err, t_noon, received_at=t_noon)
            acct = st.get_state(QUOTA_ACCOUNT_KEY) or {}
            self.assertLessEqual(float(acct.get("provider_paused_until") or 0), t_open.timestamp(), f"R13-P1-2: throttled day-row write must NOT fall back to midnight embargo: {acct}")
            self.assertEqual(ad._daily_paused_until, t_open)

            # Direct _sync_quota_headers with already-expired remaining_until when recorded is None -> 0 embargo!
            st2 = FailDayRowStore()
            ad2 = PitchApiLiveAdapter(client=object(), store=st2, clock=lambda: t_open, quota_reserve=3000, log=lambda _: None)
            try:
                ad2._sync_quota_headers({"remaining": 0, "reset_seconds": None, "limit": 10000}, t_open, received_at=t_noon, persist_embargo=True, remaining_until=t_open.timestamp())
                self.assertIsNone(ad2._daily_paused_until)
                self.assertIsNone(st2.get_state(QUOTA_ACCOUNT_KEY))
            finally:
                ad2.close()
        finally:
            ad.close()

    def test_R14_P1_3_dynamo_equal_count_reset_fill_preserves_provider_remaining_until(self):
        import re as _re
        from botocore.exceptions import ClientError
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        class StrictQuotaDdb:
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

        for label, st in (("memory", MemoryStore()), ("dynamo", DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=StrictQuotaDdb()))):
            # Seed noon reset-less 0 with remaining_until=13:00Z, obs=12:00:00Z
            st.record_provider_quota("2026-12-02", remaining=0, reset_at=None, limit=10000, now=t_noon.timestamp(), remaining_until=t_open.timestamp())
            # Older equal-count (0 == 0) 200 OK supplying midnight provider_reset_at MUST preserve provider_remaining_until=13:00Z!
            out = st.record_provider_quota("2026-12-02", remaining=0, reset_at=t_mid.timestamp(), limit=10000, now=t_pre.timestamp())
            self.assertEqual(float(out.get("provider_remaining_until") or 0), t_open.timestamp(), f"R13-P1-3({label}): equal-count reset fill must preserve provider_remaining_until: {out}")
            self.assertEqual(float(out.get("provider_reset_at") or 0), t_mid.timestamp())
            self.assertEqual(float(out.get("provider_observed_at") or 0), t_noon.timestamp())
            cold = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_open, quota_reserve=3000, log=lambda _: None)
            try:
                self.assertTrue(cold._can_admit_call(t_open, check_durable=True), f"R13-P1-3({label}): cold admission at 13:00Z must succeed!")
            finally:
                cold.close()

    def test_R14_P1_4_and_P1_5_window_floor_new_window_expired_rem_until_and_pre_floor_explicit_reset(self):
        import re as _re
        from botocore.exceptions import ClientError
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        def _make_ddb():
            class FullFloorDdb:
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
            return DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=FullFloorDdb())

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_post = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)
        t_drain = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_after_open = datetime(2026, 12, 2, 13, 0, 2, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        for label, mk in (("memory", MemoryStore), ("dynamo", _make_ddb)):
            # (a) R13-P1-4: explicit new_window crossing expired cur_rst=12:00:00Z persists provider_window_floor=12:00:00Z
            #     so delayed 11:59:59Z remaining-only 0 is rejected!
            st_a = mk()
            st_a.record_provider_quota("2026-12-02", remaining=0, reset_at=t_noon.timestamp(), limit=10000, now=t_pre.timestamp())
            r_new = st_a.record_provider_quota("2026-12-02", remaining=7000, reset_at=t_mid.timestamp(), limit=10000, now=t_post.timestamp())
            self.assertEqual(r_new.get("provider_remaining"), 7000)
            self.assertEqual(float(r_new.get("provider_window_floor") or 0), t_noon.timestamp(), f"R13-P1-4a({label}): explicit new_window crossing expired reset must set provider_window_floor: {r_new}")
            r_stale = st_a.record_provider_quota("2026-12-02", remaining=0, reset_at=None, limit=10000, now=t_pre.timestamp())
            self.assertEqual(r_stale.get("provider_remaining"), 7000, f"R13-P1-4a({label}): pre-floor remaining-only 0 must be rejected: {r_stale}")

            # (b) R13-P1-4: expired provider_remaining_until=13:00:00Z recovery (both reset_at=None and reset_at=midnight)
            #     persists provider_window_floor=13:00:00Z so delayed pre-13:00 remaining-only 0 is rejected!
            for sub, rst_arg in (("reset_none", None), ("reset_mid", t_mid.timestamp())):
                st_b = mk()
                st_b.record_provider_quota("2026-12-02", remaining=0, reset_at=rst_arg, limit=10000, now=t_noon.timestamp(), remaining_until=t_open.timestamp())
                r_rec = st_b.record_provider_quota("2026-12-02", remaining=7000, reset_at=rst_arg, limit=10000, now=t_after_open.timestamp())
                self.assertEqual(r_rec.get("provider_remaining"), 7000)
                self.assertEqual(float(r_rec.get("provider_window_floor") or 0), t_open.timestamp(), f"R13-P1-4b({label}/{sub}): expired remaining_until recovery must persist provider_window_floor: {r_rec}")
                r_pre_open = st_b.record_provider_quota("2026-12-02", remaining=0, reset_at=None, limit=10000, now=(t_open - timedelta(seconds=1)).timestamp())
                self.assertEqual(r_pre_open.get("provider_remaining"), 7000, f"R13-P1-4b({label}/{sub}): pre-13:00 remaining-only 0 must be rejected: {r_pre_open}")

            # (c) R13-P1-5: once provider_window_floor=12:00:00Z is persisted (with reset_at cleared by expired_window),
            #     a delayed 11:59:59Z daily 429 carrying explicit reset_seconds=1 (12:00:00Z <= floor) and Retry-After: 3600
            #     MUST be rejected as superseded (0 embargo, 0 remaining overwrite), AND a delayed 200 OK with reset_seconds=1 is rejected too!
            st_c = mk()
            st_c.record_provider_quota("2026-12-02", remaining=0, reset_at=t_noon.timestamp(), limit=10000, now=t_pre.timestamp())
            st_c.record_provider_quota("2026-12-02", remaining=7000, reset_at=None, limit=10000, now=t_post.timestamp())
            ad_c = PitchApiLiveAdapter(client=object(), store=st_c, clock=lambda: t_drain, quota_reserve=3000, log=lambda _: None)
            try:
                fx = Fixture("m_r14p15", t_noon - timedelta(minutes=10), "H", "A")
                err_pre = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=3600, quota={"remaining": 0, "reset_seconds": 1, "limit": 10000})
                ad_c._handle_fetch_error(fx, err_pre, t_drain, received_at=t_pre)
                self.assertIsNone(ad_c._daily_paused_until, f"R13-P1-5({label}): pre-floor explicit-reset 429 must be superseded: {ad_c._daily_paused_until}")
                self.assertIsNone(st_c.get_state(QUOTA_ACCOUNT_KEY), f"R13-P1-5({label}): must NOT write account embargo")
                row_c = st_c.get_state("quota#utc#2026-12-02") or {}
                self.assertEqual(row_c.get("provider_remaining"), 7000, f"R13-P1-5({label}): healthy remaining=7000 must remain intact: {row_c}")
                # Also verify direct _sync_quota_headers with pre-floor explicit reset_seconds=1 (200 OK) does not overwrite or embargo!
                ad_c._sync_quota_headers({"remaining": 0, "reset_seconds": 1, "limit": 10000}, t_drain, received_at=t_pre, persist_embargo=True)
                self.assertIsNone(ad_c._daily_paused_until)
                self.assertIsNone(st_c.get_state(QUOTA_ACCOUNT_KEY))
                self.assertEqual((st_c.get_state("quota#utc#2026-12-02") or {}).get("provider_remaining"), 7000)
            finally:
                ad_c.close()

    def test_R14_P1_6_previous_day_exhausted_200_drained_after_midnight_superseded_by_today(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY

        t_prev = datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc)
        t_today_ok = datetime(2026, 12, 3, 0, 0, 1, tzinfo=timezone.utc)
        t_drain = datetime(2026, 12, 3, 0, 0, 2, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)

        # (a) Today already recorded healthy 7000 with reset=12:00Z -> draining yesterday's 23:59:59Z remaining=0, reset=01:00Z
        #     at 00:00:02Z MUST NOT pause quota#account or _daily_paused_until!
        st_a = MemoryStore()
        st_a.record_provider_quota("2026-12-03", remaining=7000, reset_at=t_noon.timestamp(), limit=10000, now=t_today_ok.timestamp())
        ad_a = PitchApiLiveAdapter(client=object(), store=st_a, clock=lambda: t_drain, quota_reserve=3000, log=lambda _: None)
        try:
            ad_a._sync_quota_headers({"remaining": 0, "reset_seconds": 3601, "limit": 10000}, t_drain, received_at=t_prev, persist_embargo=True)
            self.assertIsNone(ad_a._daily_paused_until, f"R13-P1-6(a): yesterday 200 must NOT pause when today has healthy newer window: {ad_a._daily_paused_until}")
            self.assertIsNone(st_a.get_state(QUOTA_ACCOUNT_KEY), "R13-P1-6(a): must NOT write quota#account embargo")
        finally:
            ad_a.close()

        # (b) Today already crossed midnight window floor (provider_window_floor=00:00:00Z) -> yesterday's 23:59:59Z 200 MUST NOT pause!
        st_b = MemoryStore()
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)
        st_b.record_provider_quota("2026-12-03", remaining=0, reset_at=t_mid.timestamp(), limit=10000, now=t_prev.timestamp())
        st_b.record_provider_quota("2026-12-03", remaining=7000, reset_at=None, limit=10000, now=t_today_ok.timestamp())
        ad_b = PitchApiLiveAdapter(client=object(), store=st_b, clock=lambda: t_drain, quota_reserve=3000, log=lambda _: None)
        try:
            ad_b._sync_quota_headers({"remaining": 0, "reset_seconds": 3601, "limit": 10000}, t_drain, received_at=t_prev, persist_embargo=True)
            self.assertIsNone(ad_b._daily_paused_until, "R13-P1-6(b): yesterday 200 must NOT pause when today has superseding provider_window_floor")
            self.assertIsNone(st_b.get_state(QUOTA_ACCOUNT_KEY))
        finally:
            ad_b.close()

    def test_R14_P2_1_dynamo_equal_remaining_reset_advance_atomic_in_one_committing_write(self):
        import re as _re
        from botocore.exceptions import ClientError
        from vega.live.store import DynamoStore

        t0 = datetime(2026, 12, 2, 11, 59, 58, tzinfo=timezone.utc)
        t1 = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)
        rst0 = datetime(2026, 12, 2, 18, 0, 0, tzinfo=timezone.utc)
        rst1 = datetime(2026, 12, 2, 18, 0, 1, tzinfo=timezone.utc)

        class ThrottleAfterCommitDdb:
            def __init__(self):
                self.items = {}
                self.commits = 0
                self.throttle_after_first_commit = False
            def get_item(self, **kw):
                it = self.items.get(kw["Key"]["match"]["S"])
                return {"Item": dict(it)} if it else {}
            def update_item(self, **kw):
                if self.throttle_after_first_commit and self.commits >= 1:
                    raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException"}}, "UpdateItem")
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
                if set_part.startswith("SET "):
                    for assign in set_part[4:].split(","):
                        lhs, rhs = [p.strip() for p in assign.split("=", 1)]
                        cur[lhs] = vals[rhs]
                if rem_part:
                    for attr in [p.strip() for p in rem_part.split(",") if p.strip()]:
                        cur.pop(attr, None)
                self.items[k] = cur
                self.commits += 1
                return {"Attributes": dict(cur)}

        ddb = ThrottleAfterCommitDdb()
        ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=ddb)
        ds.record_provider_quota("2026-12-02", remaining=7000, reset_at=rst0.timestamp(), limit=10000, now=t0.timestamp())
        # Equal remaining (7000 == 7000) advancing reset_at 18:00:00 -> 18:00:01 MUST commit BOTH reset_at AND observed_at in ONE write!
        ddb.commits = 0
        ddb.throttle_after_first_commit = True
        out = ds.record_provider_quota("2026-12-02", remaining=7000, reset_at=rst1.timestamp(), limit=10000, now=t1.timestamp())
        self.assertEqual(ddb.commits, 1, f"R13-P2-1: equal-remaining reset advance must commit in 1 write, got {ddb.commits}")
        self.assertAlmostEqual(float(out.get("provider_reset_at") or 0), rst1.timestamp(), places=3)
        self.assertAlmostEqual(float(out.get("provider_observed_at") or 0), t1.timestamp(), places=3)

    def test_R14_P2_2_stale_task_def_aborts_wait_rollover_and_incumbent_rejects_mismatched_ready_task_def(self):
        import tempfile
        from botocore.exceptions import ClientError
        from vega.live import ingestor as ing_mod
        from vega.live.store import DynamoStore, INGESTOR, MemoryStore, ROLLOVER_READY_KEY

        # (a) Delayed rollover task on stale :10 while schedule targets :11: main(V2_LIVE_WAIT_ROLLOVER=1) MUST call
        #     guard_factory ONCE, abort before signaling readiness or acquiring lease, and exit 0!
        st_a = MemoryStore()
        st_a.lease(INGESTOR, "inc-10", (_utc() + timedelta(seconds=60)).timestamp(), _utc().timestamp())
        guard_builds = [0]
        ready_calls = [0]
        lease_calls = [0]
        orig_sig = st_a.signal_rollover_ready
        orig_lease = st_a.lease
        def spy_sig(*a, **kw):
            ready_calls[0] += 1
            return orig_sig(*a, **kw)
        def spy_lease(*a, **kw):
            lease_calls[0] += 1
            return orig_lease(*a, **kw)
        st_a.signal_rollover_ready = spy_sig
        st_a.lease = spy_lease

        class StaleGuard:
            def __init__(self):
                self._initial_td_id = "vega-v2-live:10"
                self.last_observed_td_id = "vega-v2-live:11"
            def check(self, now):
                return "task_def_changed"

        def make_guard(_name):
            guard_builds[0] += 1
            return StaleGuard()

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"provider": "pitchapi", "fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            env = {
                "V2_LIVE_PROVIDER": "replay", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": STREAM_DSN,
                "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_SCHEDULE_NAME": "vega-v2-live-schedule",
                "V2_LIVE_WAIT_ROLLOVER": "1", "V2_LIVE_ROLLOVER_WAIT_SECONDS": "1", "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.05",
            }
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = ing_mod.main(
                    ["--replay", feed_path, "--once"], env=env, store_factory=lambda _: st_a,
                    connect_fn=lambda url: None, publisher_factory=TimedPublisher, schedule_guard_factory=make_guard,
                )
            self.assertEqual(rc, 0, out.getvalue())
            self.assertEqual(guard_builds[0], 1, "R13-P2-2: guard factory must be called exactly once")
            self.assertEqual(ready_calls[0], 0, f"R13-P2-2: stale :10 task must NOT publish rollover#ready:\n{out.getvalue()}")
            self.assertEqual(lease_calls[0], 0, f"R13-P2-2: stale :10 task must NOT attempt lease acquisition:\n{out.getvalue()}")
        finally:
            os.unlink(feed_path)

        # (b) Both MemoryStore and DynamoStore persist ready_task_def and enforce expected_task_def in claim_rollover_handoff!
        class ReadyTdDdb:
            def __init__(self):
                self.items = {}
            def get_item(self, **kw):
                it = self.items.get(kw["Key"]["match"]["S"])
                return {"Item": dict(it)} if it else {}
            def put_item(self, **kw):
                self.items[kw["Item"]["match"]["S"]] = dict(kw["Item"])
                return {}
            def update_item(self, **kw):
                k = kw["Key"]["match"]["S"]
                cur = self.items.get(k)
                if cur is None:
                    raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                cond = kw.get("ConditionExpression", "")
                vals = kw.get("ExpressionAttributeValues", {})
                if ":etd" in vals:
                    if (cur.get("ready_task_def") or {}).get("S") != vals[":etd"]["S"]:
                        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                if ":inc" in vals:
                    cur["claimed_by"] = vals[":inc"]
                    cur.setdefault("claimed_at", vals[":now"])
                self.items[k] = cur
                return {}

        for label, st in (("memory", MemoryStore()), ("dynamo", DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=ReadyTdDdb()))):
            self.assertTrue(st.signal_rollover_ready("succ-10", now=100.0, expires_at=120, valid_until=120.0, task_def="vega-v2-live:10"))
            row = st.get_rollover_ready() or {}
            self.assertEqual(row.get("ready_task_def"), "vega-v2-live:10", f"R13-P2-2({label}): must persist ready_task_def: {row}")
            self.assertFalse(st.claim_rollover_handoff("succ-10", "inc-10", now=101.0, expected_task_def="vega-v2-live:11"), f"R13-P2-2({label}): mismatched expected_task_def must fail claim")
            self.assertTrue(st.claim_rollover_handoff("succ-10", "inc-10", now=101.0, expected_task_def="vega-v2-live:10"), f"R13-P2-2({label}): matching expected_task_def must succeed")

        # (c) Incumbent Ingestor._should_stop() expecting :11 rejects :10 ready marker and accepts :11 ready marker!
        base = _utc()
        st_c = MemoryStore()
        st_c.signal_rollover_ready("stale-10", now=base.timestamp(), expires_at=int(base.timestamp() + 20), valid_until=base.timestamp() + 20.0, task_def="vega-v2-live:10")
        class IncGuard:
            def __init__(self):
                self._initial_td_id = "vega-v2-live:10"
                self.last_observed_td_id = "vega-v2-live:11"
            def check(self, now):
                return "task_def_changed"
        ing = ing_mod.Ingestor(None, type("A", (), {"name": "x", "provider": "x"})(), st_c, ing_mod.NoopPublisher(), clock=lambda: base, owner="inc-10", schedule_guard=IncGuard())
        self.assertFalse(ing._should_stop(base), "R13-P2-2(c): incumbent expecting :11 must reject :10 rollover#ready marker")
        st_c.clear_rollover_ready("stale-10", force=True)
        st_c.signal_rollover_ready("fresh-11", now=(base + timedelta(seconds=3)).timestamp(), expires_at=int(base.timestamp() + 23), valid_until=base.timestamp() + 23.0, task_def="vega-v2-live:11")
        self.assertTrue(ing._should_stop(base + timedelta(seconds=3)), "R13-P2-2(c): incumbent expecting :11 must accept :11 rollover#ready marker")

    # --- Track D Round 15 failing-first E2E tests (Audit #319: R14-P1-1..R14-P1-6 & R14-P2-1..R14-P2-2) ---------------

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

    def test_R15_P1_1_dynamo_expired_reset_with_higher_prev_remaining_persists_window_floor(self):
        from vega.live.store import DynamoStore, MemoryStore

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_post = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        # Seed noon reset (12:00:00Z) with HIGHER previous remaining=9000 (or absent remaining).
        # At 12:00:02Z, record 7000 with midnight reset -> MUST persist provider_window_floor=12:00:00Z!
        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            for seed_rem in (9000, None):
                st = mk()
                st.record_provider_quota("2026-12-02", remaining=seed_rem, reset_at=t_noon.timestamp(), limit=10000, now=t_pre.timestamp())
                out = st.record_provider_quota("2026-12-02", remaining=7000, reset_at=t_mid.timestamp(), limit=10000, now=t_post.timestamp())
                self.assertEqual(out.get("provider_remaining"), 7000)
                self.assertEqual(float(out.get("provider_window_floor") or 0), t_noon.timestamp(), f"R14-P1-1({label}, seed_rem={seed_rem}): must persist provider_window_floor=12:00:00Z: {out}")
                stale = st.record_provider_quota("2026-12-02", remaining=0, reset_at=None, limit=10000, now=t_pre.timestamp())
                self.assertEqual(stale.get("provider_remaining"), 7000, f"R14-P1-1({label}, seed_rem={seed_rem}): pre-floor remaining-only 0 must be rejected: {stale}")

    def test_R15_P1_2_reset_only_new_window_includes_expired_remaining_until_in_window_floor(self):
        from vega.live.store import DynamoStore, MemoryStore

        t0 = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_rst = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)
        t_late_pre = datetime(2026, 12, 2, 12, 0, 4, tzinfo=timezone.utc)
        t_cap = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        t_ro = datetime(2026, 12, 2, 12, 0, 6, tzinfo=timezone.utc)
        t_ok = datetime(2026, 12, 2, 12, 0, 7, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            st = mk()
            # Known 12:00:02 reset + cap at 12:00:05
            st.record_provider_quota("2026-12-02", remaining=0, reset_at=t_rst.timestamp(), limit=10000, now=t0.timestamp(), remaining_until=t_cap.timestamp())
            # At 12:00:06, reset-only midnight advance MUST record floor = max(12:00:02, 12:00:05) = 12:00:05!
            ro = st.record_provider_quota("2026-12-02", remaining=None, reset_at=t_mid.timestamp(), limit=10000, now=t_ro.timestamp())
            self.assertEqual(float(ro.get("provider_window_floor") or 0), t_cap.timestamp(), f"R14-P1-2({label}): reset-only advance must include expired remaining_until in floor: {ro}")
            st.record_provider_quota("2026-12-02", remaining=7000, reset_at=t_mid.timestamp(), limit=10000, now=t_ok.timestamp())
            # Delayed 12:00:04 remaining-only 0 (< 12:00:05 floor!) MUST be rejected!
            stale = st.record_provider_quota("2026-12-02", remaining=0, reset_at=None, limit=10000, now=t_late_pre.timestamp())
            self.assertEqual(stale.get("provider_remaining"), 7000, f"R14-P1-2({label}): 12:00:04 remaining-only 0 must be rejected behind 12:00:05 floor: {stale}")

    def test_R15_P1_3_older_lower_count_preserves_newer_active_provider_remaining_until(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            st = mk()
            # Newer noon rate 429: remaining=1, remaining_until=13:00Z, obs=12:00:00Z
            st.record_provider_quota("2026-12-02", remaining=1, reset_at=None, limit=10000, now=t_noon.timestamp(), remaining_until=t_open.timestamp())
            # Older 11:59:59Z 200 OK lowers remaining 1 -> 0 with midnight reset_at and remaining_until=None -> MUST preserve 13:00Z cap!
            out = st.record_provider_quota("2026-12-02", remaining=0, reset_at=t_mid.timestamp(), limit=10000, now=t_pre.timestamp(), remaining_until=None)
            self.assertEqual(out.get("provider_remaining"), 0)
            self.assertEqual(float(out.get("provider_remaining_until") or 0), t_open.timestamp(), f"R14-P1-3({label}): older lower count must NOT erase newer active provider_remaining_until: {out}")
            cold = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_open, quota_reserve=3000, log=lambda _: None)
            try:
                self.assertTrue(cold._can_admit_call(t_open, check_durable=True), f"R14-P1-3({label}): cold admission at 13:00Z must succeed!")
            finally:
                cold.close()

    def test_R15_P1_4_throttled_noon_day_row_write_caps_older_midnight_429_via_account_row(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore, QUOTA_ACCOUNT_KEY
        from vega.pitchapi import PitchError

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_drain = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        for label, base_st in (
            ("memory", MemoryStore()),
            ("dynamo", DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb())),
        ):
            orig_rpq = base_st.record_provider_quota
            fail_once = [True]
            def throttle_first_day_row(*a, **kw):
                if fail_once[0]:
                    fail_once[0] = False
                    raise RuntimeError("throttled day-row write")
                return orig_rpq(*a, **kw)
            base_st.record_provider_quota = throttle_first_day_row

            clk = [t_noon]
            ad = PitchApiLiveAdapter(client=object(), store=base_st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
            try:
                fx = Fixture("m_r15p14", t_noon - timedelta(minutes=10), "H", "A")
                # 1. Noon 429: day-row write throttles, quota#account writes 13:00Z with observed_at=12:00:00Z & remaining_until=13:00Z!
                err_noon = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=3600, quota={"remaining": 0, "reset_seconds": None, "limit": 10000})
                ad._handle_fetch_error(fx, err_noon, t_noon, received_at=t_noon)
                acct1 = base_st.get_quota_account() or {}
                self.assertEqual(float(acct1.get("provider_observed_at") or 0), t_noon.timestamp(), f"R14-P1-4({label}): quota#account must persist provider_observed_at: {acct1}")
                self.assertEqual(float(acct1.get("provider_remaining_until") or 0), t_open.timestamp(), f"R14-P1-4({label}): quota#account must persist provider_remaining_until: {acct1}")

                # 2. Drain older 11:59:59Z explicit midnight-reset 429 -> MUST stay capped at 13:00Z (NOT widen to midnight!)
                clk[0] = t_drain
                err_old = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=None, quota={"remaining": 0, "reset_seconds": int((t_mid - t_pre).total_seconds()), "limit": 10000})
                ad._handle_fetch_error(fx, err_old, t_drain, received_at=t_pre)
                acct2 = base_st.get_quota_account() or {}
                self.assertLessEqual(float(acct2.get("provider_paused_until") or 0), t_open.timestamp(), f"R14-P1-4({label}): older midnight 429 must NOT widen quota#account past 13:00Z: {acct2}")
                self.assertEqual(ad._daily_paused_until, t_open)
            finally:
                ad.close()

    def test_R15_P1_5_throttled_stale_200_write_still_checks_receipt_day_window_floor(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_post = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)
        t_drain = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)

        st = MemoryStore()
        st.record_provider_quota("2026-12-02", remaining=0, reset_at=t_noon.timestamp(), limit=10000, now=t_pre.timestamp())
        st.record_provider_quota("2026-12-02", remaining=7000, reset_at=None, limit=10000, now=t_post.timestamp())
        # Throttle ONLY record_provider_quota while get_state remains healthy -> stale 11:59:59Z 0 MUST NOT write midnight embargo!
        st.record_provider_quota = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("throttled"))

        ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_drain, quota_reserve=3000, log=lambda _: None)
        try:
            ad._sync_quota_headers({"remaining": 0, "reset_seconds": None, "limit": 10000}, t_drain, received_at=t_pre, persist_embargo=True)
            self.assertIsNone(ad._daily_paused_until, f"R14-P1-5: throttled stale 200 must consult durable receipt-day floor before pausing: {ad._daily_paused_until}")
            self.assertIsNone(st.get_state(QUOTA_ACCOUNT_KEY), "R14-P1-5: must NOT write midnight account embargo")
        finally:
            ad.close()

    def test_R15_P1_6_yesterday_exhausted_200_respects_today_reset_less_remaining_until_cap(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore, QUOTA_ACCOUNT_KEY

        t_prev = datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc)
        t_today_rl = datetime(2026, 12, 3, 0, 0, 1, tzinfo=timezone.utc)
        t_drain = datetime(2026, 12, 3, 0, 0, 2, tzinfo=timezone.utc)
        t_cap = datetime(2026, 12, 3, 0, 5, 1, tzinfo=timezone.utc)

        st = MemoryStore()
        # Today (00:00:01Z) recorded a reset-less rate-limit 429 capped at 00:05:01Z (obs=00:00:01Z)
        st.record_provider_quota("2026-12-03", remaining=0, reset_at=None, limit=10000, now=t_today_rl.timestamp(), remaining_until=t_cap.timestamp())
        ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_drain, quota_reserve=3000, log=lambda _: None)
        try:
            # Drain yesterday's 23:59:59Z 200 OK (remaining=0, reset=01:00:00Z) -> MUST stay capped at 00:05:01Z (NOT 01:00Z!)
            ad._sync_quota_headers({"remaining": 0, "reset_seconds": 3601, "limit": 10000}, t_drain, received_at=t_prev, persist_embargo=True)
            acct = st.get_state(QUOTA_ACCOUNT_KEY) or {}
            self.assertLessEqual(float(acct.get("provider_paused_until") or 0), t_cap.timestamp(), f"R14-P1-6: yesterday 200 must NOT widen today's 00:05:01Z cap to 01:00Z: {acct}")
            self.assertEqual(ad._daily_paused_until, t_cap)
        finally:
            ad.close()

    def test_R15_P2_1_wait_rollover_never_signals_or_leases_after_throttled_get_schedule(self):
        import tempfile
        from vega.live import ingestor as ing_mod
        from vega.live.store import MemoryStore

        # Lease is FREE, schedule targets :11, delayed waiter is :10; 1st GetSchedule throttles, 2nd returns :11.
        # Waiter MUST NOT signal readiness or acquire the free lease on tick 1; on tick 2 it must abort cleanly!
        st = MemoryStore()
        ready_calls = [0]
        lease_calls = [0]
        orig_sig = st.signal_rollover_ready
        orig_lease = st.lease
        st.signal_rollover_ready = lambda *a, **kw: (ready_calls.__setitem__(0, ready_calls[0] + 1), orig_sig(*a, **kw))[1]
        st.lease = lambda *a, **kw: (lease_calls.__setitem__(0, lease_calls[0] + 1), orig_lease(*a, **kw))[1]

        sched_calls = [0]
        class FlakyThenNewSched:
            def get_schedule(self, Name):
                sched_calls[0] += 1
                if sched_calls[0] == 1:
                    raise RuntimeError("GetSchedule throttled")
                return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"}}}

        guard = ing_mod.ScheduleGuard(
            "vega-v2-live-ingestor",
            client=FlakyThenNewSched(),
            interval=30.0,
            initial_task_def_arn="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:10",
            log=lambda _: None,
        )
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"provider": "pitchapi", "fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            env = {
                "V2_LIVE_PROVIDER": "replay", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": STREAM_DSN,
                "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_SCHEDULE_NAME": "vega-v2-live-ingestor",
                "V2_LIVE_WAIT_ROLLOVER": "1", "V2_LIVE_ROLLOVER_WAIT_SECONDS": "2", "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
            }
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = ing_mod.main(
                    ["--replay", feed_path, "--once"], env=env, store_factory=lambda _: st,
                    connect_fn=lambda url: None, publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: guard,
                )
            self.assertEqual(rc, 0, out.getvalue())
            self.assertEqual(sched_calls[0], 2, f"R14-P2-1: must retry GetSchedule immediately after transient failure: {sched_calls}")
            self.assertEqual(ready_calls[0], 0, f"R14-P2-1: must NOT signal readiness while schedule revision is unconfirmed:\n{out.getvalue()}")
            self.assertEqual(lease_calls[0], 0, f"R14-P2-1: must NOT acquire free lease while schedule revision is unconfirmed:\n{out.getvalue()}")
        finally:
            os.unlink(feed_path)

    def test_R15_P2_2_live_yaml_rollover_schedule_depends_on_ingestor_schedule(self):
        import re as _re
        live_yaml_path = ROOT.parent / "infra" / "aws" / "live.yaml"
        text = live_yaml_path.read_text(encoding="utf-8")
        # Extract the full RolloverSchedule resource block and verify DependsOn: IngestorSchedule!
        m = _re.search(r"(?m)^  RolloverSchedule:\n((?:    .*\n)*)", text)
        self.assertIsNotNone(m, "RolloverSchedule resource missing from infra/aws/live.yaml")
        block = m.group(0)
        self.assertIn("    DependsOn: IngestorSchedule\n", block, f"R14-P2-2: RolloverSchedule must declare DependsOn: IngestorSchedule:\n{block}")

    # --- Track D Round 15 Final Hardening failing-first E2E tests (R15-P1-1..R15-P1-4 & R15-P2-1..R15-P2-2) -----------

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

    def test_R15_final_P1_1_expired_reset_within_60s_tolerance_crosses_boundary(self):
        from vega.live.store import DynamoStore, MemoryStore

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_old_rst = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_now = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)
        t_stale_ru = datetime(2026, 12, 2, 12, 0, 15, tzinfo=timezone.utc)
        t_new_rst = datetime(2026, 12, 2, 12, 0, 32, tzinfo=timezone.utc)  # within 60s of 12:00:00Z!

        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            # (a) remaining+reset_at with lower incoming remaining=0 (seeded rem=7000, reset_at=12:00:00Z, stale rem_until=12:00:15Z)
            st1 = mk()
            st1.record_provider_quota("2026-12-02", remaining=7000, reset_at=t_old_rst.timestamp(), limit=10000, now=t_pre.timestamp(), remaining_until=t_stale_ru.timestamp())
            out1 = st1.record_provider_quota("2026-12-02", remaining=0, reset_at=t_new_rst.timestamp(), limit=10000, now=t_now.timestamp())
            self.assertEqual(out1.get("provider_remaining"), 0, f"R15-P1-1({label} rem+rst lower): fresh remaining=0 must NOT be dropped: {out1}")
            self.assertEqual(float(out1.get("provider_reset_at") or 0), t_new_rst.timestamp(), f"R15-P1-1({label} rem+rst lower): reset_at must advance to 12:00:32Z: {out1}")
            self.assertEqual(float(out1.get("provider_window_floor") or 0), t_old_rst.timestamp(), f"R15-P1-1({label} rem+rst lower): must persist provider_window_floor=12:00:00Z: {out1}")
            self.assertEqual(float(out1.get("provider_observed_at") or 0), t_now.timestamp(), f"R15-P1-1({label} rem+rst lower): must record provider_observed_at=12:00:02Z: {out1}")
            self.assertIsNone(out1.get("provider_remaining_until"), f"R15-P1-1({label} rem+rst lower): must clear stale provider_remaining_until: {out1}")

            # (b) remaining+reset_at with HIGHER incoming remaining=8000 (seeded rem=0, reset_at=12:00:00Z, stale rem_until=12:00:15Z)
            st2 = mk()
            st2.record_provider_quota("2026-12-02", remaining=0, reset_at=t_old_rst.timestamp(), limit=10000, now=t_pre.timestamp(), remaining_until=t_stale_ru.timestamp())
            out2 = st2.record_provider_quota("2026-12-02", remaining=8000, reset_at=t_new_rst.timestamp(), limit=10000, now=t_now.timestamp())
            self.assertEqual(out2.get("provider_remaining"), 8000, f"R15-P1-1({label} rem+rst higher): fresh remaining=8000 must replace stale 0: {out2}")
            self.assertEqual(float(out2.get("provider_reset_at") or 0), t_new_rst.timestamp(), f"R15-P1-1({label} rem+rst higher): reset_at must advance: {out2}")
            self.assertEqual(float(out2.get("provider_window_floor") or 0), t_old_rst.timestamp(), f"R15-P1-1({label} rem+rst higher): must persist provider_window_floor=12:00:00Z: {out2}")
            self.assertEqual(float(out2.get("provider_observed_at") or 0), t_now.timestamp(), f"R15-P1-1({label} rem+rst higher): must record provider_observed_at=12:00:02Z: {out2}")
            self.assertIsNone(out2.get("provider_remaining_until"), f"R15-P1-1({label} rem+rst higher): must clear stale provider_remaining_until: {out2}")
            # Pre-floor delayed observation from 11:59:59Z MUST now be rejected!
            stale2 = st2.record_provider_quota("2026-12-02", remaining=0, reset_at=None, limit=10000, now=t_pre.timestamp())
            self.assertEqual(stale2.get("provider_remaining"), 8000, f"R15-P1-1({label} rem+rst): pre-floor 11:59:59Z zero must be rejected: {stale2}")

            # (c) reset-only branch crossing expired reset within 60s tolerance (seeded rem=0, reset_at=12:00:00Z, stale rem_until=12:00:15Z)
            st3 = mk()
            st3.record_provider_quota("2026-12-02", remaining=0, reset_at=t_old_rst.timestamp(), limit=10000, now=t_pre.timestamp(), remaining_until=t_stale_ru.timestamp())
            out3 = st3.record_provider_quota("2026-12-02", remaining=None, reset_at=t_new_rst.timestamp(), limit=10000, now=t_now.timestamp())
            self.assertIsNone(out3.get("provider_remaining"), f"R15-P1-1({label} reset-only): stale provider_remaining=0 must be cleared: {out3}")
            self.assertIsNone(out3.get("provider_remaining_until"), f"R15-P1-1({label} reset-only): stale provider_remaining_until must be cleared: {out3}")
            self.assertEqual(float(out3.get("provider_reset_at") or 0), t_new_rst.timestamp(), f"R15-P1-1({label} reset-only): reset_at must advance to 12:00:32Z: {out3}")
            self.assertEqual(float(out3.get("provider_window_floor") or 0), t_old_rst.timestamp(), f"R15-P1-1({label} reset-only): must persist provider_window_floor=12:00:00Z: {out3}")
            # Pre-floor delayed observation from 11:59:59Z MUST be rejected!
            stale3 = st3.record_provider_quota("2026-12-02", remaining=0, reset_at=None, limit=10000, now=t_pre.timestamp())
            self.assertIsNone(stale3.get("provider_remaining"), f"R15-P1-1({label} reset-only): pre-floor 11:59:59Z zero must be rejected: {stale3}")

    def test_R15_final_P1_2_sync_quota_headers_resolves_account_cap_before_day_row_write(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore, QUOTA_ACCOUNT_KEY, QUOTA_PREFIX
        from vega.pitchapi import PitchError

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_drain = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_after_open = datetime(2026, 12, 2, 13, 0, 5, tzinfo=timezone.utc)
        t_shorter = datetime(2026, 12, 2, 12, 30, 0, tzinfo=timezone.utc)
        t_longer = datetime(2026, 12, 2, 14, 0, 0, tzinfo=timezone.utc)

        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            # (a) Headerless noon daily 429 (13:00Z cap on quota#account, NO day row) followed by delayed 11:59:59Z HTTP 200 rem=0!
            st = mk()
            clk = [t_noon]
            ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: clk[0], quota_reserve=3000, log=lambda _: None)
            try:
                fx = Fixture("m_r15p12", t_noon - timedelta(minutes=10), "H", "A")
                err_noon = PitchError("DAILY_QUOTA_EXCEEDED", status=429, retry_after=3600, quota=None)
                ad._handle_fetch_error(fx, err_noon, t_noon, received_at=t_noon)
                self.assertIsNone(st.get_state(f"{QUOTA_PREFIX}2026-12-02"), f"R15-P1-2({label}): headerless 429 must leave day row absent")

                # Drain delayed 11:59:59Z HTTP 200 with remaining=0 -> day row MUST carry remaining_until=13:00Z (NOT uncapped until midnight)!
                clk[0] = t_drain
                ad._sync_quota_headers({"remaining": 0, "reset_seconds": None, "limit": 10000}, t_drain, received_at=t_pre, persist_embargo=True)
                day_row = st.get_state(f"{QUOTA_PREFIX}2026-12-02") or {}
                self.assertEqual(float(day_row.get("provider_remaining_until") or 0), t_open.timestamp(), f"R15-P1-2({label}): day row must be capped at 13:00Z: {day_row}")
                acct = st.get_state(QUOTA_ACCOUNT_KEY) or {}
                self.assertLessEqual(float(acct.get("provider_paused_until") or 0), t_open.timestamp(), f"R15-P1-2({label}): quota#account must stay capped at 13:00Z: {acct}")
                self.assertEqual(ad._daily_paused_until, t_open)

                # Cold restart at 13:00:00Z MUST admit calls (NOT blocked until midnight by uncapped day row)!
                cold = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_open, quota_reserve=3000, log=lambda _: None)
                try:
                    self.assertTrue(cold._can_admit_call(t_open, check_durable=True), f"R15-P1-2({label}): cold admission at 13:00Z must succeed (not blocked until midnight)!")
                finally:
                    cold.close()

                # Also verify caller remaining_until clamping: min(14:00Z, 13:00Z)=13:00Z and min(12:30Z, 13:00Z)=12:30Z
                st_min = mk()
                st_min.record_provider_embargo(t_open.timestamp(), remaining=0, now=t_noon.timestamp(), observed_at=t_noon.timestamp(), remaining_until=t_open.timestamp())
                ad_min = PitchApiLiveAdapter(client=object(), store=st_min, clock=lambda: t_drain, quota_reserve=3000, log=lambda _: None)
                try:
                    ad_min._sync_quota_headers({"remaining": 1, "reset_seconds": None}, t_drain, received_at=t_pre, remaining_until=t_longer.timestamp())
                    self.assertEqual(float((st_min.get_state(f"{QUOTA_PREFIX}2026-12-02") or {}).get("provider_remaining_until") or 0), t_open.timestamp())
                    ad_min._sync_quota_headers({"remaining": 0, "reset_seconds": None}, t_drain, received_at=t_pre, remaining_until=t_shorter.timestamp())
                    self.assertEqual(float((st_min.get_state(f"{QUOTA_PREFIX}2026-12-02") or {}).get("provider_remaining_until") or 0), t_shorter.timestamp())
                finally:
                    ad_min.close()
            finally:
                ad.close()

            # (b) Expired account cap (now=13:00:05Z >= acct_cap=13:00:00Z): delayed 11:59:59Z HTTP 200 rem=0 MUST return early WITHOUT writing day row!
            st_exp = mk()
            st_exp.record_provider_embargo(t_open.timestamp(), remaining=0, now=t_noon.timestamp(), observed_at=t_noon.timestamp(), remaining_until=t_open.timestamp())
            rpq_calls = [0]
            orig_rpq = st_exp.record_provider_quota
            def spy_rpq(*a, **kw):
                rpq_calls[0] += 1
                return orig_rpq(*a, **kw)
            st_exp.record_provider_quota = spy_rpq
            ad_exp = PitchApiLiveAdapter(client=object(), store=st_exp, clock=lambda: t_after_open, quota_reserve=3000, log=lambda _: None)
            try:
                res = ad_exp._sync_quota_headers({"remaining": 0, "reset_seconds": None, "limit": 10000}, t_after_open, received_at=t_pre, persist_embargo=True)
                self.assertIsNone(res)
                self.assertEqual(rpq_calls[0], 0, f"R15-P1-2({label} expired cap): must return early without calling record_provider_quota!")
                self.assertIsNone(st_exp.get_state(f"{QUOTA_PREFIX}2026-12-02"), f"R15-P1-2({label} expired cap): must NOT write expired older zero onto day row!")
                self.assertIsNone(ad_exp._daily_paused_until)
            finally:
                ad_exp.close()

    def test_R15_final_P1_3_throttled_day_row_write_honors_existing_provider_reset_at(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore, QUOTA_ACCOUNT_KEY

        t_seed = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_rcpt = datetime(2026, 12, 2, 12, 4, 0, tzinfo=timezone.utc)
        t_now = datetime(2026, 12, 2, 12, 4, 30, tzinfo=timezone.utc)
        t_rst_noon = datetime(2026, 12, 2, 12, 5, 0, tzinfo=timezone.utc)
        t_after_rst = datetime(2026, 12, 2, 12, 6, 0, tzinfo=timezone.utc)

        t_late_rcpt = datetime(2026, 12, 2, 23, 55, 0, tzinfo=timezone.utc)
        t_late_now = datetime(2026, 12, 2, 23, 56, 0, tzinfo=timezone.utc)
        t_rst_nextday = datetime(2026, 12, 3, 1, 0, 0, tzinfo=timezone.utc)

        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            # (a) Existing same-window reset < midnight (12:05:00Z): throttled record_provider_quota MUST pause until 12:05:00Z (NOT midnight)!
            st1 = mk()
            st1.record_provider_quota("2026-12-02", remaining=5000, reset_at=t_rst_noon.timestamp(), limit=10000, now=t_seed.timestamp())
            st1.record_provider_quota = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("throttled"))
            ad1 = PitchApiLiveAdapter(client=object(), store=st1, clock=lambda: t_now, quota_reserve=3000, log=lambda _: None)
            try:
                ad1._sync_quota_headers({"remaining": 0, "reset_seconds": None, "limit": 10000}, t_now, received_at=t_rcpt, persist_embargo=True)
                self.assertEqual(ad1._daily_paused_until, t_rst_noon, f"R15-P1-3({label} <midnight): must honor existing 12:05Z reset: {ad1._daily_paused_until}")
                acct1 = st1.get_state(QUOTA_ACCOUNT_KEY) or {}
                self.assertEqual(float(acct1.get("provider_paused_until") or 0), t_rst_noon.timestamp(), f"R15-P1-3({label} <midnight): embargo must be 12:05Z, not midnight: {acct1}")
            finally:
                ad1.close()

            # (b) Existing same-window reset > midnight (next-day 01:00:00Z): throttled record_provider_quota MUST honor 01:00:00Z (NOT truncate at midnight)!
            st2 = mk()
            st2.record_provider_quota("2026-12-02", remaining=5000, reset_at=t_rst_nextday.timestamp(), limit=10000, now=t_seed.timestamp())
            st2.record_provider_quota = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("throttled"))
            ad2 = PitchApiLiveAdapter(client=object(), store=st2, clock=lambda: t_late_now, quota_reserve=3000, log=lambda _: None)
            try:
                ad2._sync_quota_headers({"remaining": 0, "reset_seconds": None, "limit": 10000}, t_late_now, received_at=t_late_rcpt, persist_embargo=True)
                self.assertEqual(ad2._daily_paused_until, t_rst_nextday, f"R15-P1-3({label} >midnight): must honor next-day 01:00Z reset: {ad2._daily_paused_until}")
                acct2 = st2.get_state(QUOTA_ACCOUNT_KEY) or {}
                self.assertEqual(float(acct2.get("provider_paused_until") or 0), t_rst_nextday.timestamp(), f"R15-P1-3({label} >midnight): embargo must be 01:00Z: {acct2}")
            finally:
                ad2.close()

            # (c) Existing same-window reset already <= now (ex_rst=12:05Z > rcpt=12:04Z, now=12:06Z): MUST skip without pausing until midnight!
            st3 = mk()
            st3.record_provider_quota("2026-12-02", remaining=5000, reset_at=t_rst_noon.timestamp(), limit=10000, now=t_seed.timestamp())
            st3.record_provider_quota = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("throttled"))
            ad3 = PitchApiLiveAdapter(client=object(), store=st3, clock=lambda: t_after_rst, quota_reserve=3000, log=lambda _: None)
            try:
                ad3._sync_quota_headers({"remaining": 0, "reset_seconds": None, "limit": 10000}, t_after_rst, received_at=t_rcpt, persist_embargo=True)
                self.assertIsNone(ad3._daily_paused_until, f"R15-P1-3({label} expired): must skip already-expired 12:05Z reset at 12:06Z: {ad3._daily_paused_until}")
                self.assertIsNone(st3.get_state(QUOTA_ACCOUNT_KEY), f"R15-P1-3({label} expired): must NOT write midnight account embargo")
            finally:
                ad3.close()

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

    def test_R15_final_P2_2_wait_rollover_retries_transient_check_and_metadata_errors_until_deadline(self):
        import tempfile
        from vega.live import ingestor as ing_mod
        from vega.live.store import DynamoStore, MemoryStore

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"provider": "pitchapi", "fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_rollover_ddb()))):
                # (a) 4 consecutive GetSchedule errors (exceeding max_consecutive_errors=3 -> schedule_check_failed on tick 3),
                #     then 5th call succeeds with :11 -> MUST retry (0 ready/lease calls during failures) and acquire lease!
                st_a = mk()
                sched_calls_a = [0]
                ready_during_fail_a = [0]
                lease_during_fail_a = [0]
                conn_a = [0]
                orig_sig_a, orig_lease_a = st_a.signal_rollover_ready, st_a.lease
                def spy_sig_a(*a, **kw):
                    if sched_calls_a[0] < 5:
                        ready_during_fail_a[0] += 1
                    return orig_sig_a(*a, **kw)
                def spy_lease_a(*a, **kw):
                    if sched_calls_a[0] < 5:
                        lease_during_fail_a[0] += 1
                    return orig_lease_a(*a, **kw)
                st_a.signal_rollover_ready = spy_sig_a
                st_a.lease = spy_lease_a
                class FourFailsThenOkSched:
                    def get_schedule(self, Name):
                        sched_calls_a[0] += 1
                        if sched_calls_a[0] <= 4:
                            raise RuntimeError("transient GetSchedule throttle")
                        return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"}}}
                guard_a = ing_mod.ScheduleGuard(
                    "vega-v2-live-ingestor", client=FourFailsThenOkSched(), interval=30.0,
                    initial_task_def_arn="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11",
                    max_consecutive_errors=3, log=lambda _: None,
                )
                env_base = {
                    "V2_LIVE_PROVIDER": "replay", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": STREAM_DSN,
                    "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t",
                    "V2_LIVE_SCHEDULE_NAME": "vega-v2-live-ingestor",
                    "V2_LIVE_WAIT_ROLLOVER": "1", "V2_LIVE_ROLLOVER_WAIT_SECONDS": "2", "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
                }
                out_a = io.StringIO()
                with contextlib.redirect_stdout(out_a):
                    rc_a = ing_mod.main(
                        ["--replay", feed_path, "--once"], env=env_base, store_factory=lambda _: st_a,
                        connect_fn=lambda url: (conn_a.__setitem__(0, conn_a[0] + 1), None)[1],
                        publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: guard_a,
                    )
                self.assertEqual(rc_a, 0, out_a.getvalue())
                self.assertGreaterEqual(sched_calls_a[0], 5, f"R15-P2-2(a,{label}): must retry past schedule_check_failed: {sched_calls_a}")
                self.assertEqual(ready_during_fail_a[0], 0, f"R15-P2-2(a,{label}): must NOT signal readiness before schedule confirmed")
                self.assertEqual(lease_during_fail_a[0], 0, f"R15-P2-2(a,{label}): must NOT lease before schedule confirmed")
                self.assertEqual(conn_a[0], 1, f"R15-P2-2(a,{label}): must acquire lease and run once GetSchedule recovers:\n{out_a.getvalue()}")

                # (b) 4 consecutive ECS metadata failures (exceeding max_consecutive_errors=3 -> schedule_metadata_failed),
                #     then 5th returns :11 matching schedule :11 -> MUST retry and acquire lease cleanly!
                st_b = mk()
                meta_calls_b = [0]
                ready_during_fail_b = [0]
                lease_during_fail_b = [0]
                conn_b = [0]
                orig_sig_b, orig_lease_b = st_b.signal_rollover_ready, st_b.lease
                def spy_sig_b(*a, **kw):
                    if meta_calls_b[0] < 5:
                        ready_during_fail_b[0] += 1
                    return orig_sig_b(*a, **kw)
                def spy_lease_b(*a, **kw):
                    if meta_calls_b[0] < 5:
                        lease_during_fail_b[0] += 1
                    return orig_lease_b(*a, **kw)
                st_b.signal_rollover_ready = spy_sig_b
                st_b.lease = spy_lease_b
                def meta_four_fails():
                    meta_calls_b[0] += 1
                    return None if meta_calls_b[0] <= 4 else "vega-v2-live:11"
                class OkSched11:
                    def get_schedule(self, Name):
                        return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"}}}
                guard_b = ing_mod.ScheduleGuard(
                    "vega-v2-live-ingestor", client=OkSched11(), interval=30.0,
                    metadata_fn=meta_four_fails, require_metadata=True, max_consecutive_errors=3, log=lambda _: None,
                )
                out_b = io.StringIO()
                with contextlib.redirect_stdout(out_b):
                    rc_b = ing_mod.main(
                        ["--replay", feed_path, "--once"], env=env_base, store_factory=lambda _: st_b,
                        connect_fn=lambda url: (conn_b.__setitem__(0, conn_b[0] + 1), None)[1],
                        publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: guard_b,
                    )
                self.assertEqual(rc_b, 0, out_b.getvalue())
                self.assertGreaterEqual(meta_calls_b[0], 5, f"R15-P2-2(b,{label}): must retry past schedule_metadata_failed: {meta_calls_b}")
                self.assertEqual(ready_during_fail_b[0], 0, f"R15-P2-2(b,{label}): must NOT signal readiness before metadata confirmed")
                self.assertEqual(lease_during_fail_b[0], 0, f"R15-P2-2(b,{label}): must NOT lease before metadata confirmed")
                self.assertEqual(conn_b[0], 1, f"R15-P2-2(b,{label}): must acquire lease and run once metadata recovers:\n{out_b.getvalue()}")

                # (c) Confirmed stop reasons (task_def_changed, schedule_disabled, exposure_disabled) STILL abort on tick 1!
                for stop_case, sched_resp, exp_env in (
                    ("task_def_changed", {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:12"}}}, "off"),
                    ("schedule_disabled", {"State": "DISABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"}}}, "off"),
                    ("exposure_disabled", {"State": "ENABLED", "Description": "exposure=off", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"}}}, "public"),
                ):
                    st_c = mk()
                    sc_c, rd_c, ls_c, cn_c = [0], [0], [0], [0]
                    orig_s, orig_l = st_c.signal_rollover_ready, st_c.lease
                    st_c.signal_rollover_ready = lambda *a, **kw: (rd_c.__setitem__(0, rd_c[0] + 1), orig_s(*a, **kw))[1]
                    st_c.lease = lambda *a, **kw: (ls_c.__setitem__(0, ls_c[0] + 1), orig_l(*a, **kw))[1]
                    class StopSched:
                        def __init__(self, r):
                            self._r = r
                        def get_schedule(self, Name):
                            sc_c[0] += 1
                            return self._r
                    guard_c = ing_mod.ScheduleGuard(
                        "vega-v2-live-ingestor", client=StopSched(sched_resp), interval=30.0,
                        initial_task_def_arn="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11",
                        exposed=(exp_env == "public"), log=lambda _: None,
                    )
                    out_c = io.StringIO()
                    with contextlib.redirect_stdout(out_c):
                        rc_c = ing_mod.main(
                            ["--replay", feed_path, "--once"], env={**env_base, "V2_LIVE_EXPOSURE": exp_env},
                            store_factory=lambda _: st_c,
                            connect_fn=lambda url: (cn_c.__setitem__(0, cn_c[0] + 1), None)[1],
                            publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: guard_c,
                        )
                    self.assertEqual(rc_c, 0, out_c.getvalue())
                    self.assertEqual(sc_c[0], 1, f"R15-P2-2(c,{label},{stop_case}): confirmed stop must abort immediately on tick 1: {sc_c}")
                    self.assertEqual(rd_c[0], 0, f"R15-P2-2(c,{label},{stop_case}): must NOT signal readiness")
                    self.assertEqual(ls_c[0], 0, f"R15-P2-2(c,{label},{stop_case}): must NOT acquire lease")
                    self.assertEqual(cn_c[0], 0, f"R15-P2-2(c,{label},{stop_case}): must NOT init DB")
                    self.assertIn(f"reason={stop_case}", out_c.getvalue())
        finally:
            os.unlink(feed_path)

    # --- Track D Round 15 Audit Round 2 failing-first E2E tests (#409: P1-1..P1-8 & P2-A..P2-C) -----------------------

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

    def test_R15_r2_P1_2_reset_seconds_zero_boundary_crossing_parity(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_old_rst = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_stale_ru = datetime(2026, 12, 2, 12, 0, 15, tzinfo=timezone.utc)
        t_now = datetime(2026, 12, 2, 12, 0, 2, tzinfo=timezone.utc)  # reset_seconds=0 -> rst_f == now_f == 12:00:02Z!

        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            # (a) remaining+reset_at with reset_seconds=0 (rst_f == now_f > old_rst)
            st = mk()
            st.record_provider_quota("2026-12-02", remaining=7000, reset_at=t_old_rst.timestamp(), limit=10000, now=t_pre.timestamp(), remaining_until=t_stale_ru.timestamp())
            out = st.record_provider_quota("2026-12-02", remaining=0, reset_at=t_now.timestamp(), limit=10000, now=t_now.timestamp())
            self.assertEqual(out.get("provider_remaining"), 0, f"P1-2({label}): reset_seconds=0 must record remaining=0: {out}")
            self.assertEqual(float(out.get("provider_reset_at") or 0), t_now.timestamp(), f"P1-2({label}): reset_seconds=0 must advance provider_reset_at to 12:00:02Z: {out}")
            self.assertEqual(float(out.get("provider_window_floor") or 0), t_old_rst.timestamp(), f"P1-2({label}): reset_seconds=0 must persist floor=12:00:00Z < 12:00:02Z: {out}")
            self.assertEqual(float(out.get("provider_observed_at") or 0), t_now.timestamp())
            self.assertIsNone(out.get("provider_remaining_until"), f"P1-2({label}): stale remaining_until must be cleared: {out}")
            # Admission at 12:00:02Z stays open (provider_reset_at == now)!
            ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_now, quota_reserve=3000, log=lambda _: None)
            try:
                self.assertTrue(ad._can_admit_call(t_now, check_durable=True), f"P1-2({label}): admission must stay open when reset_at == now")
            finally:
                ad.close()
            # Delayed 11:59:59Z reset-less observation rejected behind floor=12:00:00Z!
            st_pre = mk()
            st_pre.record_provider_quota("2026-12-02", remaining=0, reset_at=t_old_rst.timestamp(), limit=10000, now=t_pre.timestamp())
            out_hi = st_pre.record_provider_quota("2026-12-02", remaining=8000, reset_at=t_now.timestamp(), limit=10000, now=t_now.timestamp())
            self.assertEqual(out_hi.get("provider_remaining"), 8000, f"P1-2({label} higher): reset_seconds=0 must replace stale 0 with 8000: {out_hi}")
            stale = st_pre.record_provider_quota("2026-12-02", remaining=0, reset_at=None, limit=10000, now=t_pre.timestamp())
            self.assertEqual(stale.get("provider_remaining"), 8000, f"P1-2({label}): pre-floor zero must be rejected: {stale}")

            # (b) reset-only with reset_seconds=0 (rst_f == now_f > old_rst)
            st_ro = mk()
            st_ro.record_provider_quota("2026-12-02", remaining=0, reset_at=t_old_rst.timestamp(), limit=10000, now=t_pre.timestamp(), remaining_until=t_stale_ru.timestamp())
            out_ro = st_ro.record_provider_quota("2026-12-02", remaining=None, reset_at=t_now.timestamp(), limit=10000, now=t_now.timestamp())
            self.assertIsNone(out_ro.get("provider_remaining"), f"P1-2({label} reset-only): stale remaining must be cleared: {out_ro}")
            self.assertIsNone(out_ro.get("provider_remaining_until"), f"P1-2({label} reset-only): stale remaining_until must be cleared: {out_ro}")
            self.assertEqual(float(out_ro.get("provider_reset_at") or 0), t_now.timestamp())
            self.assertEqual(float(out_ro.get("provider_window_floor") or 0), t_old_rst.timestamp())

    def test_R15_r2_P1_3_account_cap_never_widens_observation_midnight_deadline(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore, QUOTA_PREFIX

        t_old = datetime(2026, 12, 2, 23, 29, 59, tzinfo=timezone.utc)
        t_acct = datetime(2026, 12, 2, 23, 30, 0, tzinfo=timezone.utc)
        t_now = datetime(2026, 12, 2, 23, 30, 5, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)
        t_0200 = datetime(2026, 12, 3, 2, 0, 0, tzinfo=timezone.utc)

        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            st = mk()
            # Seed a newer 23:30Z account pause carrying provider_remaining_until = 02:00Z tomorrow (> midnight!)
            st.record_provider_embargo(t_0200.timestamp(), remaining=0, reset_at=t_0200.timestamp(), now=t_acct.timestamp(), observed_at=t_acct.timestamp(), remaining_until=t_0200.timestamp())
            ad = PitchApiLiveAdapter(client=object(), store=st, clock=lambda: t_now, quota_reserve=3000, log=lambda _: None)
            try:
                # Older 23:29:59Z reset-less remaining=0 (own deadline = 00:00Z midnight) MUST NOT be widened to 02:00Z!
                ad._sync_quota_headers({"remaining": 0, "reset_seconds": None, "limit": 10000}, t_now, received_at=t_old, persist_embargo=True)
                day_row = st.get_state(f"{QUOTA_PREFIX}2026-12-02") or {}
                self.assertIsNone(day_row.get("provider_remaining_until"), f"P1-3({label}): later 02:00Z account cap must NOT be written onto 23:29:59Z midnight row: {day_row}")
                self.assertEqual(ad._daily_paused_until, t_mid, f"P1-3({label}): local pause must stay at 00:00Z midnight, NOT widen to 02:00Z: {ad._daily_paused_until}")
            finally:
                ad.close()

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

    def test_R15_r2_P1_5_same_window_remaining_until_install_and_older_tighter_cap_preservation(self):
        from vega.live.store import DynamoStore, MemoryStore

        t_pre = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_noon = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        t_1215 = datetime(2026, 12, 2, 12, 15, 0, tzinfo=timezone.utc)
        t_1230 = datetime(2026, 12, 2, 12, 30, 0, tzinfo=timezone.utc)
        t_1300 = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            for rst_arg in (None, t_mid.timestamp()):
                # (a) Uncapped provider_remaining=0 + equal-count (0 == 0) observation with remaining_until=13:00Z -> MUST install 13:00Z!
                st1 = mk()
                st1.record_provider_quota("2026-12-02", remaining=0, reset_at=rst_arg, limit=10000, now=t_pre.timestamp(), remaining_until=None)
                out1 = st1.record_provider_quota("2026-12-02", remaining=0, reset_at=rst_arg, limit=10000, now=t_noon.timestamp(), remaining_until=t_1300.timestamp())
                self.assertEqual(float(out1.get("provider_remaining_until") or 0), t_1300.timestamp(), f"P1-5(a,{label},rst={rst_arg}): equal-count must install missing provider_remaining_until: {out1}")

                # (b) Day row has remaining=1, obs=12:00:05Z, remaining_until=12:30Z; older 11:59:59Z lowers remaining -> 0
                #     carrying wider remaining_until=13:00Z -> MUST preserve tighter newer 12:30Z (min(12:30, 13:00))!
                st2 = mk()
                st2.record_provider_quota("2026-12-02", remaining=1, reset_at=rst_arg, limit=10000, now=t_noon.timestamp(), remaining_until=t_1230.timestamp())
                out2 = st2.record_provider_quota("2026-12-02", remaining=0, reset_at=rst_arg, limit=10000, now=t_pre.timestamp(), remaining_until=t_1300.timestamp())
                self.assertEqual(out2.get("provider_remaining"), 0, f"P1-5(b,{label},rst={rst_arg}): must lower remaining 1 -> 0: {out2}")
                self.assertEqual(float(out2.get("provider_remaining_until") or 0), t_1230.timestamp(), f"P1-5(b,{label},rst={rst_arg}): older wider cap must NOT overwrite tighter newer 12:30Z: {out2}")

                # (c) Equal-count (0 == 0) older wider 13:00Z does NOT widen 12:30Z, while tighter 12:15Z tightens 12:30Z -> 12:15Z!
                out3 = st2.record_provider_quota("2026-12-02", remaining=0, reset_at=rst_arg, limit=10000, now=t_pre.timestamp(), remaining_until=t_1300.timestamp())
                self.assertEqual(float(out3.get("provider_remaining_until") or 0), t_1230.timestamp(), f"P1-5(c,{label},rst={rst_arg}): older equal-count wider cap must NOT widen 12:30Z: {out3}")
                out4 = st2.record_provider_quota("2026-12-02", remaining=0, reset_at=rst_arg, limit=10000, now=t_pre.timestamp(), remaining_until=t_1215.timestamp())
                self.assertEqual(float(out4.get("provider_remaining_until") or 0), t_1215.timestamp(), f"P1-5(c,{label},rst={rst_arg}): equal-count tighter cap must tighten 12:30Z -> 12:15Z: {out4}")

    def test_R15_r2_P1_6_and_P1_7_throttled_fallback_preserves_remaining_until_and_later_day_healthy_supersession(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore, QUOTA_ACCOUNT_KEY

        t_noon = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        t_later = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        t_yest = datetime(2026, 12, 2, 23, 59, 55, tzinfo=timezone.utc)
        t_today_now = datetime(2026, 12, 3, 0, 0, 10, tzinfo=timezone.utc)
        t_0100 = datetime(2026, 12, 3, 1, 0, 0, tzinfo=timezone.utc)

        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            # P1-6: Seed day row with remaining=0, reset_at=24:00, remaining_until=13:00, obs=12:00:00;
            #       throttle write and deliver equal/later-receipt reset-less remaining=0 -> MUST stay at 13:00Z (NOT midnight)!
            for rcpt_dt in (t_noon, t_later):
                st6 = mk()
                st6.record_provider_quota("2026-12-02", remaining=0, reset_at=t_mid.timestamp(), limit=10000, now=t_noon.timestamp(), remaining_until=t_open.timestamp())
                st6.record_provider_quota = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("throttled"))
                ad6 = PitchApiLiveAdapter(client=object(), store=st6, clock=lambda: t_later, quota_reserve=3000, log=lambda _: None)
                try:
                    ad6._sync_quota_headers({"remaining": 0, "reset_seconds": None, "limit": 10000}, t_later, received_at=rcpt_dt, persist_embargo=True)
                    self.assertEqual(ad6._daily_paused_until, t_open, f"P1-6({label}, rcpt={rcpt_dt}): throttled zero must preserve 13:00Z cap: {ad6._daily_paused_until}")
                    acct6 = st6.get_state(QUOTA_ACCOUNT_KEY) or {}
                    self.assertEqual(float(acct6.get("provider_paused_until") or 0), t_open.timestamp(), f"P1-6({label}, rcpt={rcpt_dt}): account embargo must stay at 13:00Z: {acct6}")
                finally:
                    ad6.close()

            # P1-7: Yesterday has provider_reset_at=01:00 tomorrow; today has healthy remaining=7000 (no reset);
            #       yesterday's reset-less 23:59:55Z zero drains at 00:00:10Z with throttled write -> MUST be superseded (NO 01:00Z embargo)!
            st7 = mk()
            st7.record_provider_quota("2026-12-02", remaining=5000, reset_at=t_0100.timestamp(), limit=10000, now=t_noon.timestamp())
            st7.record_provider_quota("2026-12-03", remaining=7000, reset_at=None, limit=10000, now=t_today_now.timestamp())
            st7.record_provider_quota = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("throttled"))
            ad7 = PitchApiLiveAdapter(client=object(), store=st7, clock=lambda: t_today_now, quota_reserve=3000, log=lambda _: None)
            try:
                ad7._sync_quota_headers({"remaining": 0, "reset_seconds": None, "limit": 10000}, t_today_now, received_at=t_yest, persist_embargo=True)
                self.assertIsNone(ad7._daily_paused_until, f"P1-7({label}): today's healthy row must supersede yesterday's reset-less zero: {ad7._daily_paused_until}")
                self.assertIsNone(st7.get_state(QUOTA_ACCOUNT_KEY), f"P1-7({label}): must NOT create bogus 01:00Z embargo")
            finally:
                ad7.close()

    def test_R15_r2_P1_8_and_P2_A_ordered_pending_embargo_queue_and_equal_obs_parity(self):
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import DynamoStore, MemoryStore

        t_old = datetime(2026, 12, 2, 11, 59, 59, tzinfo=timezone.utc)
        t_dur = datetime(2026, 12, 2, 12, 0, 5, tzinfo=timezone.utc)
        t_new = datetime(2026, 12, 2, 12, 0, 10, tzinfo=timezone.utc)
        t_1230 = datetime(2026, 12, 2, 12, 30, 0, tzinfo=timezone.utc)
        t_1245 = datetime(2026, 12, 2, 12, 45, 0, tzinfo=timezone.utc)
        t_1250 = datetime(2026, 12, 2, 12, 50, 0, tzinfo=timezone.utc)
        t_1300 = datetime(2026, 12, 2, 13, 0, 0, tzinfo=timezone.utc)
        t_1315 = datetime(2026, 12, 2, 13, 15, 0, tzinfo=timezone.utc)
        t_1400 = datetime(2026, 12, 2, 14, 0, 0, tzinfo=timezone.utc)
        t_mid = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

        for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_quota_ddb()))):
            # P1-8: Durable 13:00Z cap (obs=12:00:05Z); during outage queue older midnight (obs=11:59:59Z)
            #       then newer 13:15Z (obs=12:00:10Z) BEFORE flush -> MUST NOT stamp obs=12:00:10Z onto 24:00Z!
            for newer_ru in (t_1315.timestamp(), None):
                st8 = mk()
                st8.record_provider_embargo(t_1300.timestamp(), remaining=0, reset_at=t_1300.timestamp(), now=t_dur.timestamp(), observed_at=t_dur.timestamp(), remaining_until=t_1300.timestamp())
                ad8 = PitchApiLiveAdapter(client=object(), store=st8, clock=lambda: t_new, quota_reserve=3000, log=lambda _: None)
                try:
                    ad8._daily_paused_until = t_mid
                    ad8._queue_pending_embargo(t_mid.timestamp(), remaining=0, reset_at=t_mid.timestamp(), now=t_dur.timestamp(), observed_at=t_old.timestamp(), remaining_until=None, prev_daily_paused=None)
                    ad8._queue_pending_embargo(t_1315.timestamp(), remaining=0, reset_at=t_1315.timestamp(), now=t_new.timestamp(), observed_at=t_new.timestamp(), remaining_until=newer_ru)
                    stored = ad8._flush_pending_embargo(max_attempts=1, retry_sleep=0.0)
                    acct8 = st8.get_quota_account() or {}
                    self.assertEqual(float(acct8.get("provider_paused_until") or 0), t_1315.timestamp(), f"P1-8({label}, newer_ru={newer_ru}): flush must persist 13:15Z, NEVER midnight 24:00Z: {acct8}")
                    self.assertEqual(float((stored or {}).get("provider_paused_until") or 0), t_1315.timestamp())
                    self.assertLessEqual(ad8._daily_paused_until, t_1315, f"P1-8({label}, newer_ru={newer_ru}): local pause must be clamped <= 13:15Z: {ad8._daily_paused_until}")
                finally:
                    ad8.close()

            # P2-A: Equal observed_at parity in record_provider_embargo (preserve cap on None, retain min when both exist)
            st_a = mk()
            st_a.record_provider_embargo(t_1230.timestamp(), remaining=0, now=t_dur.timestamp(), observed_at=t_dur.timestamp(), remaining_until=t_1300.timestamp())
            o1 = st_a.record_provider_embargo(t_1245.timestamp(), remaining=0, now=t_dur.timestamp(), observed_at=t_dur.timestamp(), remaining_until=None)
            self.assertEqual(float(o1.get("provider_paused_until") or 0), t_1245.timestamp(), f"P2-A({label}): equal obs must advance paused_until: {o1}")
            self.assertEqual(float(o1.get("provider_remaining_until") or 0), t_1300.timestamp(), f"P2-A({label}): equal obs with None must preserve existing 13:00Z cap: {o1}")
            o2 = st_a.record_provider_embargo(t_1245.timestamp(), remaining=0, now=t_dur.timestamp(), observed_at=t_dur.timestamp(), remaining_until=t_1400.timestamp())
            self.assertEqual(float(o2.get("provider_remaining_until") or 0), t_1300.timestamp(), f"P2-A({label}): equal obs wider 14:00Z must retain min 13:00Z: {o2}")
            o3 = st_a.record_provider_embargo(t_1245.timestamp(), remaining=0, now=t_dur.timestamp(), observed_at=t_dur.timestamp(), remaining_until=t_1250.timestamp())
            self.assertEqual(float(o3.get("provider_remaining_until") or 0), t_1250.timestamp(), f"P2-A({label}): equal obs tighter 12:50Z must tighten to 12:50Z: {o3}")

    def test_R15_r2_P2_B_and_P2_C_post_lease_exception_expiry_and_claimed_handoff_extension(self):
        import tempfile
        from vega.live import ingestor as ing_mod
        from vega.live.store import DynamoStore, INGESTOR, MemoryStore

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"provider": "pitchapi", "fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            env_base = {
                "V2_LIVE_PROVIDER": "replay", "V2_LIVE_EXPOSURE": "off", "V2_DATABASE_URL": STREAM_DSN,
                "V2_LIVE_STATE_TABLE": "s", "V2_LIVE_EVENTS_TABLE": "e", "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_SCHEDULE_NAME": "vega-v2-live-ingestor",
                "V2_LIVE_WAIT_ROLLOVER": "1", "V2_LIVE_ROLLOVER_WAIT_SECONDS": "1", "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
            }
            for label, mk in (("memory", MemoryStore), ("dynamo", lambda: DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=self._make_r15_rollover_ddb()))):
                # P2-B(1): guard.check() raising an unexpected exception during post-lease recheck MUST release lease#ingestor!
                st_exc = mk()
                calls_exc = [0]
                class ExplodingPostLeaseGuard:
                    schedule_name = "vega-v2-live-ingestor"
                    _initial_td_id = "vega-v2-live:11"
                    last_observed_td_id = "vega-v2-live:11"
                    _last_check = None
                    _last_check_fresh = True
                    def check(self, now):
                        calls_exc[0] += 1
                        if calls_exc[0] == 2:
                            raise RuntimeError("unexpected guard crash")
                        return None
                with self.assertRaises(RuntimeError):
                    ing_mod.main(
                        ["--replay", feed_path, "--once"], env=env_base, store_factory=lambda _: st_exc,
                        connect_fn=lambda url: None, publisher_factory=TimedPublisher,
                        schedule_guard_factory=lambda _: ExplodingPostLeaseGuard(),
                    )
                self.assertEqual((st_exc.get_state(INGESTOR) or {}).get("lease_until"), 0, f"P2-B(1,{label}): exception in post-lease guard.check() must release lease#ingestor")

                # P2-B(2): Actual granted lease expired during post-lease recheck -> MUST NOT init DB, must release & exit 0!
                st_exp = mk()
                conn_exp = [0]
                now_box = [_utc()]
                class SlowPostLeaseGuard:
                    schedule_name = "vega-v2-live-ingestor"
                    _initial_td_id = "vega-v2-live:11"
                    last_observed_td_id = "vega-v2-live:11"
                    _last_check = None
                    _last_check_fresh = True
                    calls = 0
                    def check(self, now):
                        self.calls += 1
                        if self.calls == 2:
                            # Advance wall clock past granted 60s LEASE while post-lease check executes!
                            now_box[0] = now_box[0] + timedelta(seconds=65)
                        return None
                with patch.object(ing_mod, "_now", side_effect=lambda: now_box[0]):
                    out_exp = io.StringIO()
                    with contextlib.redirect_stdout(out_exp):
                        rc_exp = ing_mod.main(
                            ["--replay", feed_path, "--once"], env=env_base, store_factory=lambda _: st_exp,
                            connect_fn=lambda url: (conn_exp.__setitem__(0, conn_exp[0] + 1), None)[1],
                            publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: SlowPostLeaseGuard(),
                        )
                self.assertEqual(rc_exp, 0, out_exp.getvalue())
                self.assertEqual(conn_exp[0], 0, f"P2-B(2,{label}): expired granted lease during post-lease check must NOT start DB init:\n{out_exp.getvalue()}")
                self.assertEqual((st_exp.get_state(INGESTOR) or {}).get("lease_until"), 0, f"P2-B(2,{label}): must release lease#ingestor on post-lease expiry")

                # P2-C: Incumbent claims our rollover#ready sentinel, then GetSchedule fails transiently across initial
                #       lease_deadline -> MUST route through claimed-handoff extension (suppressing lease while unconfirmed)
                #       instead of force-clearing sentinel & exiting early, then acquire lease once GetSchedule recovers!
                st_c = mk()
                now_ts = _utc().timestamp()
                st_c.lease(INGESTOR, "inc-10", now_ts + 60.0, now_ts)
                sched_c_calls = [0]
                claimed_once = [False]
                conn_c = [0]
                orig_sig_c = st_c.signal_rollover_ready
                def claim_after_first_signal(owner, **kw):
                    ok = orig_sig_c(owner, **kw)
                    if not claimed_once[0]:
                        claimed_once[0] = True
                        st_c.claim_rollover_handoff(owner, "inc-10", now=_utc().timestamp(), expected_task_def="vega-v2-live:11")
                    return ok
                st_c.signal_rollover_ready = claim_after_first_signal
                t_start = [time.monotonic()]
                released_inc = [False]
                class FlakyAcrossDeadlineSched:
                    def get_schedule(self, Name):
                        sched_c_calls[0] += 1
                        if sched_c_calls[0] == 1:
                            return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"}}}
                        # Fail across initial 0.12s lease_deadline; recover after 0.22s (inside claimed extension)!
                        if time.monotonic() - t_start[0] < 0.22:
                            raise RuntimeError("transient GetSchedule blip across deadline")
                        if not released_inc[0]:
                            released_inc[0] = True
                            st_c.release_lease(INGESTOR, "inc-10", now=_utc().timestamp())
                        return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11"}}}
                guard_c = ing_mod.ScheduleGuard(
                    "vega-v2-live-ingestor", client=FlakyAcrossDeadlineSched(), interval=0.05,
                    initial_task_def_arn="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:11",
                    max_consecutive_errors=2, log=lambda _: None,
                )
                env_c = {
                    **env_base,
                    "V2_LIVE_ROLLOVER_WAIT_SECONDS": "0.12",
                    "V2_LIVE_ROLLOVER_CLAIM_EXTENSION_SECONDS": "1.0",
                    "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
                }
                t_start[0] = time.monotonic()
                out_c = io.StringIO()
                with contextlib.redirect_stdout(out_c):
                    rc_c = ing_mod.main(
                        ["--replay", feed_path, "--once"], env=env_c, store_factory=lambda _: st_c,
                        connect_fn=lambda url: (conn_c.__setitem__(0, conn_c[0] + 1), None)[1],
                        publisher_factory=TimedPublisher, schedule_guard_factory=lambda _: guard_c,
                    )
                self.assertEqual(rc_c, 0, out_c.getvalue())
                self.assertIn("outcome=rollover_claim_wait_extended", out_c.getvalue(), f"P2-C({label}): must extend deadline when incumbent claimed sentinel during transient guard failure:\n{out_c.getvalue()}")
                self.assertEqual(conn_c[0], 1, f"P2-C({label}): must recover after extension and acquire lease:\n{out_c.getvalue()}")
        finally:
            os.unlink(feed_path)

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
        """Auditor R1 P1/P2: main() uses safe_log everywhere (zero unlocked lambda/print), _release_post_lease_abort logs rollover_lease_unresolved, and PL-59 budget is monotonic."""
        import io
        from contextlib import redirect_stdout
        from vega.live import ingestor as ing_mod
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import safe_log
        from vega.pitchapi import PitchClient

        # 1) P1 (PL-60): ingestor.py:main() must NOT pass unlocked `lambda ...: print(...)` or bare `print(`!
        ing_src = (ROOT / "vega" / "live" / "ingestor.py").read_text()
        main_src = ing_src[ing_src.index("def main("):]
        self.assertNotIn("lambda l: print(", main_src, "PL-60: main() must pass safe_log, never unlocked lambda print")
        self.assertNotIn("lambda line: print(", main_src, "PL-60: main() must pass safe_log, never unlocked lambda print")
        self.assertNotIn("print(", main_src, "PL-60: main() must route all stdout logging through safe_log")
        # ScheduleGuard & PitchApiLiveAdapter.set_context must coerce print -> safe_log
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

        # 3) P2-3 (PL-59): post_budget_s formula must be monotonic (no 5.0s cliff!)
        self.assertNotIn("rem_lease_s - 5.0 if rem_lease_s > 5.0 else rem_lease_s", main_src)
        self.assertIn("max(0.0, rem_lease_s - 5.0)", main_src)

        # 4) P2-5 (PL-57): ROLLOVER_GRACE_DEFAULT >= 240.0 and no stale now+90s comment in deploy.sh
        self.assertGreaterEqual(ing_mod.ROLLOVER_GRACE_DEFAULT, 240.0)
        deploy_sh = (ROOT.parent / "infra" / "aws" / "deploy.sh").read_text()
        self.assertNotIn("(now+90s)", deploy_sh)


if __name__ == "__main__":
    unittest.main()
