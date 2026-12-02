"""Loopback timing run from the real Vega live daemon, using the repository's isolated PostgreSQL test setup."""

import argparse
import contextlib
import json
import os
import statistics
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from template_base import fresh
from test_live_pitchapi_e2e import PitchApiLivePostgresE2ETest
from vega import pitchapi
from vega.live import ingestor
from vega.live.broadcast import MemoryPublisher
from vega.live.store import MemoryStore

parser = argparse.ArgumentParser()
parser.add_argument("transport", choices=["poll", "stream"])
parser.add_argument("output", type=Path)
args = parser.parse_args()


def now():
    return datetime.now(UTC)


source_id = "m_wire01"
kickoff = now() - timedelta(minutes=10)
dsn = os.environ["VEGA_V2_LIVE_TEST_DSN"].rsplit("/", 1)[0] + "/vega_v2_wire_benchmark"
local = urlparse(dsn)
assert local.hostname == "127.0.0.1" and local.path == "/vega_v2_wire_benchmark"
seed = PitchApiLivePostgresE2ETest()
seed.db = fresh(dsn)
seed.setUp()
seed._insert_match(70, source_id, status="in_play", kickoff=kickoff)
seed.db.close()

offsets = (1.0, 4.0, 9.0, 13.0)
started = time.monotonic()
condition = threading.Condition()
ready = threading.Event()
stop = threading.Event()
zero = []
released = []
fetched = [now()]
written = {}
sent = {}
calls = []


def payload(count):
    return {
        "data": {
            "match_id": source_id,
            "status": "started",
            "clock": {"period": "1H", "minute": 10 + count},
            "live": True,
            "stale": False,
            "fetched_at": fetched[count].isoformat(),
            "age_seconds": 0,
            "score_home": count,
            "score_away": 0,
            "home_team": {"id": "t_lyon01", "name": "Olympique Lyonnais"},
            "away_team": {"id": "t_psg001", "name": "Paris Saint-Germain"},
            "events": [
                {
                    "type": "goal",
                    "minute": 10 + index,
                    "team_id": "t_lyon01",
                    "player": {"name": "Scorer " + str(index)},
                }
                for index in range(1, count + 1)
            ],
            "stats": [],
        }
    }


class FixtureHTTP(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *values):
        pass

    def do_GET(self):
        if self.headers.get("X-API-KEY") != "pk_test_loopback":
            self.send_error(401)
            return
        base = "/v1/matches/" + source_id + "/live"
        kind = {base: "poll", base + "/stream": "stream"}.get(self.path)
        if not kind:
            self.send_error(404)
            return
        with condition:
            calls.append([kind, time.monotonic() - started])
            if kind == args.transport and not ready.is_set():
                zero.append(time.monotonic())
                ready.set()
        if kind == "poll":
            with condition:
                raw = json.dumps(payload(len(released))).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        last = -1
        try:
            while not stop.is_set():
                with condition:
                    condition.wait_for(
                        lambda previous=last: len(released) != previous or stop.is_set(), timeout=0.4
                    )
                    if stop.is_set():
                        break
                    current = len(released)
                    if current == last:
                        continue
                    data = json.dumps(payload(current), separators=(",", ":"))
                frame = ("event: snapshot\ndata: " + data + "\n\n").encode()
                self.wfile.write(f"{len(frame):x}\r\n".encode() + frame + b"\r\n")
                self.wfile.flush()
                last = current
            self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, OSError):
            pass


class RecordStore(MemoryStore):
    def write_round(self, state, events, stats, *args, **kwargs):
        result = super().write_round(state, events, stats, *args, **kwargs)
        complete = time.monotonic()
        for event in events:
            if event.get("event_type") == "goal":
                written.setdefault(event["minute"] - 10, complete)
        return result


class RecordPublisher(MemoryPublisher):
    def publish(self, match, messages):
        super().publish(match, messages)
        current_time = time.monotonic()
        for message in messages:
            for event in message.get("events", []):
                if event["event_type"] == "goal":
                    sent.setdefault(event["minute"] - 10, current_time)
        if len(sent) == len(offsets):
            stop.set()


def produce():
    if not ready.wait(45):
        stop.set()
        return
    for offset in offsets:
        if stop.wait(max(0.0, zero[0] + offset - time.monotonic())):
            return
        with condition:
            released.append(time.monotonic())
            fetched.append(now())
            condition.notify_all()


class EndAtCompletion:
    def check(self, current_time):
        if time.monotonic() - started > 65 or stop.is_set():
            stop.set()
            return "timing_complete"
        return None


def only_loopback(event, arguments):
    if (
        event == "socket.connect"
        and isinstance(arguments[1], tuple)
        and arguments[1][0] not in ("127.0.0.1", "::1")
    ):
        raise RuntimeError("The benchmark only connects to loopback")


sys.addaudithook(only_loopback)
server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHTTP)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
threading.Thread(target=produce, daemon=True).start()
store = RecordStore()
publisher = RecordPublisher()
env = {
    "V2_DATABASE_URL": dsn,
    "PITCHAPI_API_KEY": "pk_test_loopback",
    "V2_LIVE_PROVIDER": "pitchapi",
    "V2_LIVE_STATE_TABLE": "local",
    "V2_LIVE_EVENTS_TABLE": "local",
    "V2_LIVE_STATS_TABLE": "local",
    "V2_LIVE_SCHEDULE_NAME": "timing",
    "V2_LIVE_EXPOSURE": "public",
    "V2_LIVE_STREAM": "off" if args.transport == "poll" else "auto",
}
try:
    with (
        patch.dict(os.environ, env),
        patch.object(pitchapi, "BASE_URL", f"http://127.0.0.1:{server.server_port}/v1"),
        contextlib.redirect_stdout(sys.stderr),
    ):
        status = ingestor.main(
            [],
            env=os.environ,
            store_factory=lambda _: store,
            publisher_factory=lambda: publisher,
            schedule_guard_factory=lambda _: EndAtCompletion(),
        )
finally:
    stop.set()
    with condition:
        condition.notify_all()
    server.shutdown()
    server.server_close()
all_ids = set(range(1, len(offsets) + 1))
local_states = store.states()
state = next((x for x in local_states if x.get("provider_match") == source_id), {})
rows = []
for i in sorted(written):
    rows.append(
        {
            "goal": i,
            "release_s": round(released[i - 1] - zero[0], 3),
            "commit_lag_ms": round((written[i] - released[i - 1]) * 1000, 3),
            "publish_lag_ms": round((sent.get(i, written[i]) - released[i - 1]) * 1000, 3),
        }
    )
result = {
    "requested": args.transport,
    "entrypoint": "vega.live.ingestor.main",
    "inputs": "loopback HTTP and isolated PostgreSQL; MemoryStore and MemoryPublisher",
    "status": status,
    "goals": rows,
    "calls": [[kind, round(t, 3)] for kind, t in calls],
    "final_score": [state.get("home_score"), state.get("away_score")],
    "revision": state.get("revision"),
    "pass": set(written) == all_ids and set(sent) == all_ids and state.get("home_score") == 4 and status == 0,
}
if rows:
    result["median_commit_ms"] = round(statistics.median(r["commit_lag_ms"] for r in rows), 3)
args.output.write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result))
sys.exit(0 if result["pass"] else 1)
