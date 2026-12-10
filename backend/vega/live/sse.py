"""Incremental text/event-stream parser (WHATWG HTML "Server-sent events", event stream interpretation).

Bytes go in as they arrive from the socket, in any split: a line is only decoded once complete, so a read ending
inside a UTF-8 character or between a CR and its LF changes nothing. Lines end with CRLF, LF or CR; one leading
BOM is ignored; `:` lines are comments (PitchAPI's `: keepalive`, counted in `comments`); `event`, `data`, `id`
(ignored when it holds NUL) and `retry` (ASCII digits only) are read, other fields ignored; a blank line dispatches.
An unterminated event at end of stream is never dispatched (the caller simply stops feeding).

One deliberate deviation (FAILURE_MODES.md PL-34): an event with an `event:` field but no `data:` line is still
dispatched with empty data, so PitchAPI's `event: end` cannot be lost whether or not it carries data.

Memory is bounded: a partial line above `max_line_bytes` or an event's data above `max_event_bytes` raises SseError.
"""

from dataclasses import dataclass
import re

_EOL = re.compile(rb"\r\n|\r|\n")
_BOM = b"\xef\xbb\xbf"


class SseError(ValueError):
    """The stream broke a bound (line or event too large): the caller closes it."""


@dataclass(frozen=True)
class SseEvent:
    event: str
    data: str
    id: str | None = None


class SseParser:
    def __init__(self, *, max_line_bytes, max_event_bytes):
        self.max_line_bytes = int(max_line_bytes)
        self.max_event_bytes = int(max_event_bytes)
        self._buf = bytearray()
        self._skip_lf = False
        self._bom_checked = False
        self._event = ""
        self._data = []
        self._data_bytes = 0
        self.last_event_id = None
        self.retry = None
        self.comments = 0

    def feed(self, chunk):
        """The events completed by `chunk` (bytes), in order."""
        if not chunk:
            return []
        data = bytes(chunk)
        if self._skip_lf:
            self._skip_lf = False
            if data[:1] == b"\n":
                data = data[1:]
        buf = self._buf
        scan_from = len(buf)  # the partial line kept so far holds no line end
        buf += data
        if not self._bom_checked:
            if len(buf) < len(_BOM) and _BOM.startswith(bytes(buf)):
                return []
            if buf[: len(_BOM)] == _BOM:
                del buf[: len(_BOM)]
                scan_from = max(0, scan_from - len(_BOM))
            self._bom_checked = True
        events = []
        start = 0
        for match in _EOL.finditer(buf, scan_from):
            if match.start() - start > self.max_line_bytes:
                raise SseError("SSE_LINE_TOO_LONG")
            line = bytes(buf[start:match.start()])
            start = match.end()
            if match.group() == b"\r" and start == len(buf):
                self._skip_lf = True  # a CR ending this read: an LF starting the next one belongs to it
            event = self._line(line)
            if event is not None:
                events.append(event)
        if start:
            del buf[:start]
        if len(buf) > self.max_line_bytes:
            raise SseError("SSE_LINE_TOO_LONG")
        return events

    def _line(self, line):
        if not line:
            return self._dispatch()
        if line[:1] == b":":
            self.comments += 1
            return None
        text = line.decode("utf-8", "replace")
        field, colon, value = text.partition(":")
        if colon and value.startswith(" "):
            value = value[1:]
        if field == "event":
            self._event = value
        elif field == "data":
            self._data_bytes += len(line) + 1
            if self._data_bytes > self.max_event_bytes:
                raise SseError("SSE_EVENT_TOO_LARGE")
            self._data.append(value)
        elif field == "id":
            if "\x00" not in value:
                self.last_event_id = value
        elif field == "retry":
            if value.isascii() and value.isdigit():
                self.retry = int(value)
        return None

    def _dispatch(self):
        if not self._data and not self._event:
            return None
        event = SseEvent(event=self._event or "message", data="\n".join(self._data), id=self.last_event_id)
        self._event, self._data, self._data_bytes = "", [], 0
        return event
