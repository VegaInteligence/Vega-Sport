"""PitchAPI push streams: reader threads and the mailbox they share with the ingestor's main thread (GH #360 / VI-192).

A reader thread owns exactly one connection. It opens one validated route through PitchClient.open_stream, reads
bytes, parses SSE (sse.py) and JSON, and posts to the mailbox: an `opened` notice, every snapshot document, and
one final `failed` or `closed` notice. It never reads or writes PostgreSQL, DynamoDB, leases, quotas or schedules;
every decision and every write stays on the main thread (pitchapi_adapter.PitchApiLiveAdapter.service_streams).

The mailbox holds at most one waiting frame per stream. If the coordinator is busy, the reader waits for space
before posting the next change, including a retraction of a just-received goal. Each post wakes the coordinator.
"""

from collections import deque
from datetime import datetime, timezone
import json
import math
import threading
import time

from ..pitchapi import STREAM_READ_BYTES, PitchError
from .sse import SseError, SseParser

MAX_EVENT_BYTES = 4 * 1024 * 1024
MAX_RETRY_AFTER = 86400.0  # preserve up to 24 h daily-quota embargoes while preventing OverflowError (R2-P2-5)


class StreamSlot:
    """One stream attempt for one match. The main thread owns everything but the reader's fields below."""

    def __init__(self, sid, key, match, fixture, dispatched_at, *, generation=None):
        self.sid = sid
        self.key = key
        self.match = match
        self.generation = generation
        self.fixture = fixture
        self.dispatched_at = dispatched_at
        self.dispatched_mono = time.monotonic()
        self.state = "connecting"
        self.opened_at = None
        self.opened_mono = None
        self.opened_received = False  # set by mailbox.control("opened") under _space
        self.handshake_done = False  # set by mailbox.control("opened"|"failed") under _space (R1-P2-5)
        self.frames = 0  # consumed on the coordinator thread
        self.fresh_frames = 0  # fresh accepted non-stale frames consumed on coordinator thread (R1-P2-1)
        self.received_frames = 0  # accepted by the reader under the mailbox lock
        self.applied = 0
        self.last_lease_check_at = None
        self.last_snapshot_at = None
        self.last_fresh_fetched_at = None
        self.last_document = None
        self.half_time_since = None
        self.pending_confirmation = None  # (deadline, REST snapshot) while waiting for the push to catch up
        # Written by the reader thread only (single assignments; read by the main thread for health checks).
        self.last_byte = time.monotonic()
        self.keepalives = 0
        self.bytes = 0
        self.stop = threading.Event()
        self.stream = None
        self.thread = None

    def abort(self):
        """From the main thread: stop this attempt; a read blocked in the reader returns at once."""
        self.stop.set()
        stream = self.stream
        if stream is not None:
            stream.abort()


class StreamMailbox:
    def __init__(self, wake):
        self._space = threading.Condition()
        self._entries = deque()
        self._pending = set()
        self._wake = wake

    def frame(self, slot, doc, received_at, received_mono):
        with self._space:
            if slot.stop.is_set():
                return
            slot.received_frames += 1
            while slot.sid in self._pending and not slot.stop.is_set():
                self._space.wait(timeout=0.1)
            if slot.stop.is_set():
                return
            self._pending.add(slot.sid)
            self._entries.append(("frame", slot, doc, received_at, received_mono))
        self._wake.set()

    def control(self, slot, kind, **info):
        with self._space:
            if kind == "opened":
                slot.opened_received = True
                slot.handshake_done = True
            elif kind == "failed":
                slot.handshake_done = True
            self._entries.append(("control", slot, kind, info))
        self._wake.set()

    def stop_if_not_opened(self, slot):
        """Arbitrate open_timeout against an `opened` or `failed` control notice queued since take_batch() snapshotted size (PL-39, R1-P2-5)."""
        with self._space:
            if slot.stop.is_set() or slot.handshake_done or slot.opened_received or slot.stream is not None:
                return False
            slot.stop.set()
            self._space.notify_all()
            return True

    def stop_if_no_frame_received(self, slot):
        """Arbitrate no_first_frame against a first frame queued since take_batch() snapshotted size (PL-39)."""
        with self._space:
            if slot.stop.is_set() or slot.received_frames > 0:
                return False
            slot.stop.set()
            self._space.notify_all()
            return True

    def stop_if_no_frame_since(self, slot, frames):
        """Arbitrate a REST demotion against a frame arriving while the confirmation is being applied."""
        with self._space:
            if slot.received_frames != frames or slot.stop.is_set():
                return False
            slot.stop.set()
            self._space.notify_all()
            return True

    def has_input(self):
        with self._space:
            return bool(self._entries)

    def take_batch(self):
        """Yield one entry at a time so a stop or lost lease leaves unread account notices for close()."""
        with self._space:
            size = len(self._entries)
        for _ in range(size):
            with self._space:
                entry = self._entries.popleft()
                if entry[0] == "frame":
                    self._pending.discard(entry[1].sid)
                    self._space.notify_all()
            yield entry


class _Done(Exception):
    pass


def _error_of(value):
    err = value.get("error") if isinstance(value, dict) else None
    code = err.get("code") if isinstance(err, dict) else None
    retry_after = err.get("retry_after") if isinstance(err, dict) else None
    retry_val = None
    if isinstance(retry_after, int) and not isinstance(retry_after, bool) and retry_after > 0:
        retry_val = float(min(int(MAX_RETRY_AFTER), retry_after))
    elif isinstance(retry_after, float) and math.isfinite(retry_after) and retry_after > 0:
        retry_val = min(MAX_RETRY_AFTER, retry_after)
    if code == "STREAM_LIMIT_EXCEEDED":
        code = "STREAM_CAPACITY_EXCEEDED"
    return PitchError(code if isinstance(code, str) and code else "PROVIDER_ERROR", retry_after=retry_val)


def run_stream(slot, open_stream, mailbox, *, max_event_bytes=MAX_EVENT_BYTES, read_bytes=STREAM_READ_BYTES, clock=None):
    """The reader thread's body: open, read until the end or a stop, post what came and why it ended."""
    _clk = clock if clock is not None else (lambda: datetime.now(timezone.utc))
    try:
        stream = open_stream()
    except PitchError as error:
        mailbox.control(slot, "failed", error=error, received_at=getattr(error, "received_at", None) or _clk())
        return
    except Exception:
        mailbox.control(slot, "failed", error=PitchError("TRANSPORT_ERROR"), received_at=_clk())
        return
    slot.stream = stream
    mailbox.control(slot, "opened", quota=stream.quota, received_at=getattr(stream, "received_at", None) or _clk())
    if slot.stop.is_set():
        stream.close()
        mailbox.control(slot, "closed", reason="stopped", error=None, retry=None)
        return
    slot.last_byte = time.monotonic()
    parser = SseParser(max_line_bytes=max_event_bytes, max_event_bytes=max_event_bytes)
    reason, error, error_received_at = "eof", None, None
    try:
        while not slot.stop.is_set():
            chunk = stream.read(read_bytes)
            if not chunk:
                break
            got = time.monotonic()
            # R7-P1-1 / R9-P2-1: capture both chunk_rcpt (adapter clock) and chunk_wall (real wall-clock EMF)
            # ONCE right when stream.read() returns so same-chunk mailbox backpressure never shifts either!
            chunk_rcpt = _clk()
            chunk_wall = datetime.now(timezone.utc)
            slot.last_byte = got
            slot.bytes += len(chunk)
            comments = parser.comments
            events = parser.feed(chunk)
            slot.keepalives += parser.comments - comments
            for event in events:
                if event.event in ("snapshot", "message", "end", "error"):
                    try:
                        value = json.loads(event.data) if event.data.strip() else None
                    except ValueError:
                        value = None
                        if event.event == "snapshot":
                            reason = "invalid_frame"
                            raise _Done
                    if event.event == "error" or (isinstance(value, dict) and "error" in value and "data" not in value):
                        error_received_at = chunk_rcpt
                        reason, error = "error", _error_of(value)
                        raise _Done
                    if event.event == "snapshot" or (isinstance(value, dict) and "data" in value):
                        # `message` only counts when it carries the documented envelope; an unnamed event of
                        # anything else is ignored, never taken for a snapshot.
                        mailbox.frame(slot, value, chunk_wall, got)
                if event.event == "end":
                    reason = "end"
                    raise _Done
    except _Done:
        pass
    except SseError:
        reason = "oversized"
    except PitchError as err:
        reason = "idle_timeout" if err.code == "STREAM_IDLE_TIMEOUT" else "transport_error"
    except Exception:
        reason = "transport_error"
    finally:
        stream.close()
    if slot.stop.is_set() and reason in ("eof", "idle_timeout", "transport_error"):
        reason = "stopped"
    mailbox.control(
        slot,
        "closed",
        reason=reason,
        error=error,
        retry=parser.retry,
        received_at=error_received_at,
    )
