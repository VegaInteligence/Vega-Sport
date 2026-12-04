"""In-memory PitchAPI transport. Never persists provider responses or credentials."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import math
import random
import re
import socket
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

import urllib3

BASE_URL = "https://api.pitchapi.dev/v1"
# After a 429 a client keeps at least one second between calls, then returns to its own
# interval once this long has passed without another 429. The worker and the backfill
# share one key: without the return, one 429 kept the backfill at half its pace for the
# rest of its run (10 November 2026: 3,400 jobs an hour instead of 5,700, 978,000 to do).
RECOVER_AFTER = 600
# A PitchAPI key's form: the client refuses any other value before it sends anything.
API_KEY = re.compile(r"pk_(?:live|test)_[A-Za-z0-9_-]+")
_ID = r"[A-Za-z0-9]{6}"
_ENDPOINTS = (
    r"/leagues",
    rf"/leagues/l_{_ID}",
    rf"/leagues/l_{_ID}/matches",
    r"/date/\d{4}-\d{2}-\d{2}",
    rf"/teams/t_{_ID}",
    rf"/players/p_{_ID}",
    *(
        rf"/matches/m_{_ID}" + suffix
        for suffix in (
            "",
            "/shots",
            "/events",
            "/lineups",
            "/momentum",
            "/stats",
            "/players",
            "/players/halves",
            "/h2h",
            "/advanced",
            "/advanced/players",
            "/advanced/network",
            "/heatmaps",
            "/live",
        )
    ),
)
assert len(_ENDPOINTS) == 20
# The push stream (GET /v1/matches/{id}/live/stream, Pro plan): the only route open_stream() accepts.
_STREAM_ENDPOINT = re.compile(rf"/matches/m_{_ID}/live/stream")
# Connect, then wait for headers/bytes: PitchAPI sends `: keepalive` every 15 s, so 25 s without a byte is a dead carrier.
STREAM_CONNECT_TIMEOUT = 5.0
STREAM_HANDSHAKE_TIMEOUT = 10.0
STREAM_ERROR_READ_SECONDS = 2.0
STREAM_READ_TIMEOUT = 25.0
STREAM_READ_BYTES = 64 * 1024
STREAM_ERROR_BYTES = 64 * 1024


def _stream_socket_options():
    """TCP_NODELAY + SO_KEEPALIVE (+ Linux keepalive probes) for SSE and low-latency pools."""
    opts = [
        (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),
        (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
    ]
    for opt_name, val in (("TCP_KEEPIDLE", 15), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 3)):
        opt = getattr(socket, opt_name, None)
        if opt is not None:
            opts.append((socket.IPPROTO_TCP, opt, val))
    return opts


def _set_response_read_timeout(resp, timeout):
    """Update the underlying socket read timeout on an open urllib3 response (HTTP or TLS)."""
    seen = set()
    candidates = [
        getattr(getattr(resp, "connection", None), "sock", None),
        getattr(getattr(getattr(getattr(resp, "_fp", None), "fp", None), "raw", None), "_sock", None),
    ]
    for sock in candidates:
        if sock is not None and id(sock) not in seen and hasattr(sock, "settimeout"):
            seen.add(id(sock))
            try:
                sock.settimeout(timeout)
            except Exception:
                pass


class PitchError(Exception):
    def __init__(
        self,
        code,
        status=None,
        envelope_shape=None,
        access_reason=None,
        retry_after=None,
        quota=None,
        received_at=None,
        retry_after_at=None,
    ):
        super().__init__(code)
        self.code, self.status, self.envelope_shape, self.access_reason = (
            code,
            status,
            envelope_shape,
            access_reason,
        )
        self.retry_after = retry_after
        self.quota = quota
        self.received_at = received_at
        self.retry_after_at = retry_after_at


@dataclass(frozen=True)
class PitchResult:
    data: object = None
    coverage: str = "ok"
    code: str | None = None
    quota: dict | None = None
    received_at: datetime | None = None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


MAX_RETRY_AFTER = 30.0
MAX_RAW_RETRY_AFTER = 86400.0
MAX_RESPONSE_BYTES = 32 * 1024 * 1024


def _default_jitter(base):
    return base * (1.0 + random.uniform(0.0, 0.5))


def _parse_retry_after(value, *, cap=MAX_RETRY_AFTER, now=None):
    """Parse Retry-After as (delay_seconds, absolute_utc_datetime_or_None).

    Numeric values return (clamped_delay, None). HTTP-date values anchor subtraction to `now`
    (e.g. headers_received_at) and also preserve the parsed absolute UTC deadline (`retry_after_at`)
    so elapsed HTTP-dates expire cleanly instead of falling back to UTC midnight (R10-P1-4).
    """
    if not value:
        return None, None
    limit = MAX_RAW_RETRY_AFTER if cap is None else cap
    try:
        number = float(value)
        if not math.isfinite(number):
            return None, None
        return min(max(0.0, number), limit), None
    except (ValueError, TypeError):
        try:
            timestamp = parsedate_to_datetime(value)
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            else:
                timestamp = timestamp.astimezone(timezone.utc)
            ref_now = now if now is not None else datetime.now(timezone.utc)
            raw_delay = (timestamp - ref_now).total_seconds()
            clamped_at = ref_now + timedelta(seconds=limit) if raw_delay > limit else timestamp
            return min(max(0.0, raw_delay), limit), clamped_at
        except (ValueError, TypeError, OverflowError):
            return None, None


def _retry_delay(value, *, cap=MAX_RETRY_AFTER, now=None):
    return _parse_retry_after(value, cap=cap, now=now)[0]


def _header(headers, name):
    if not headers:
        return None
    value = headers.get(name)
    if value is not None:
        return value
    target = name.lower()
    for key, val in headers.items():
        if isinstance(key, str) and key.lower() == target:
            return val
    return None


def _nonneg_int(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"\d+", text):
            return int(text)
    return None


def _parse_quota_headers(headers):
    """Parse X-Quota-Limit, X-Quota-Remaining, X-Quota-Reset (integer seconds until reset)."""
    limit = _nonneg_int(_header(headers, "X-Quota-Limit"))
    remaining = _nonneg_int(_header(headers, "X-Quota-Remaining"))
    reset_seconds = _nonneg_int(_header(headers, "X-Quota-Reset"))
    if limit is None and remaining is None and reset_seconds is None:
        return None
    return {"limit": limit, "remaining": remaining, "reset_seconds": reset_seconds}


class DbPacer:
    """Cross-process PitchAPI rate bucket backed by ops.rate_bucket (#162)."""

    def __init__(self, conn, *, bucket="pitchapi", clock=None):
        self.conn = conn
        self.bucket = bucket
        self.clock = clock

    def acquire(self, interval_seconds):
        interval_ms = max(50, round(float(interval_seconds) * 1000))
        if self.clock is not None:
            row = self.conn.execute(
                "SELECT ops.acquire_rate_slot(%s, %s, %s)",
                (self.bucket, interval_ms, self.clock()),
            ).fetchone()
        else:
            row = self.conn.execute(
                "SELECT ops.acquire_rate_slot(%s, %s)",
                (self.bucket, interval_ms),
            ).fetchone()
        return float(row[0]) if row and row[0] is not None else 0.0

    def slow(self, interval_seconds, for_seconds=RECOVER_AFTER):
        interval_ms = max(50, round(float(interval_seconds) * 1000))
        if self.clock is not None:
            self.conn.execute(
                "SELECT ops.slow_rate_bucket(%s, %s, %s, %s)",
                (self.bucket, interval_ms, int(for_seconds), self.clock()),
            )
        else:
            self.conn.execute(
                "SELECT ops.slow_rate_bucket(%s, %s, %s)",
                (self.bucket, interval_ms, int(for_seconds)),
            )


def _access_reason(value):
    # Only classify documented top-level diagnostic fields; never retain their text.
    if not isinstance(value, dict):
        return "unspecified"
    parts = [
        value.get(k) for k in ("message", "detail") if isinstance(value.get(k), str)
    ]
    text = " ".join(parts).lower()[:2048]
    if re.search(r"\b(expired|expiration|expiry)\b", text) and re.search(
        r"\b(key|token|credential)\b", text
    ):
        return "credential_expired"
    if re.search(r"\b(invalid|revoked|unauthori[sz]ed)\b", text) and re.search(
        r"\b(key|token|credential|auth)", text
    ):
        return "credential_invalid"
    if re.search(r"\b(rate.limit|too many requests|quota)\b", text):
        return "rate_limited"
    if re.search(r"\b(ip|address)\b", text) and re.search(
        r"\b(block|denied|allow|restrict)", text
    ):
        return "ip_restricted"
    if re.search(r"\b(firewall|waf|cloudflare)\b", text):
        return "firewall"
    if re.search(r"\b(auth|permission|access denied|forbidden)", text):
        return "access_denied"
    return "unspecified"


def open_http_stream(pool, url, headers, *, connect_timeout, read_timeout):
    """One GET kept open for an event stream: no redirect, no retry, the body left unread (preload_content=False).

    The default stream transport of PitchClient; tests call it with the documented host swapped for a local server,
    so the real reading path runs over a real socket."""
    try:
        return pool.request(
            "GET",
            url,
            headers=headers,
            timeout=urllib3.Timeout(connect=connect_timeout, read=read_timeout),
            redirect=False,
            retries=False,
            preload_content=False,
        )
    except urllib3.exceptions.HTTPError as error:
        raise OSError(type(error).__name__) from None


class PitchStream:
    """One open text/event-stream response.

    read() returns the next bytes as they arrive (b"" at the end of the stream) and raises
    PitchError("STREAM_IDLE_TIMEOUT") when no byte, keepalive included, came within the read timeout. abort() may be
    called from any thread and makes a read blocked in another thread return at once; close() releases the
    connection (idempotent). Nothing here retains the key or the body."""

    def __init__(self, response, *, quota=None, received_at=None):
        self._resp = response
        self.quota = quota
        self.received_at = received_at
        self._aborted = False
        self._closed = False
        self._lock = threading.Lock()

    def read(self, amt=STREAM_READ_BYTES):
        if self._aborted or self._closed:
            return b""
        try:
            data = self._resp.read1(amt)
        except (urllib3.exceptions.ReadTimeoutError, socket.timeout, TimeoutError):
            if self._aborted or self._closed:
                return b""
            raise PitchError("STREAM_IDLE_TIMEOUT") from None
        except Exception:
            if self._aborted or self._closed:
                return b""
            raise PitchError("TRANSPORT_ERROR") from None
        return data or b""

    def abort(self):
        self._aborted = True
        resp = self._resp
        try:
            resp.shutdown()
            return
        except Exception:
            pass
        try:
            resp.connection.sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
        resp = self._resp
        for release in (resp.close, resp.release_conn):
            try:
                release()
            except Exception:
                pass


def _stream_refusal(status, headers, raw, *, received_at=None):
    """A stream open answered with anything but 200 text/event-stream, classified with fetch()'s codes."""
    try:
        value = json.loads(raw) if raw else None
    except (ValueError, TypeError):
        value = None
    err = value.get("error") if isinstance(value, dict) else None
    code = err.get("code") if isinstance(err, dict) else None
    shape = "object_error" if isinstance(err, dict) else ("root_null_or_invalid_json" if value is None else "object_neither")
    retry_after, retry_after_at = _parse_retry_after(_header(headers, "Retry-After"), cap=None, now=received_at)
    quota = _parse_quota_headers(headers)

    def refusal(name, reason=None):
        return PitchError(
            name,
            status,
            shape,
            reason,
            retry_after=retry_after,
            quota=quota,
            received_at=received_at,
            retry_after_at=retry_after_at,
        )

    if code in ("UNAUTHORIZED", "SUBSCRIPTION_SUSPENDED"):
        return refusal(code)
    if status == 401:
        return refusal("UNAUTHORIZED")
    if status == 503 and code == "LIVE_UNAVAILABLE":
        return refusal("LIVE_UNAVAILABLE")
    if status == 429:
        if code == "DAILY_QUOTA_EXCEEDED":
            return refusal(code)
        # PitchAPI uses 429 for both its live request budget and its concurrent stream limit.
        # Only an unambiguous capacity diagnostic narrows Retry-After to stream opens (PL-63a).
        message = err.get("message") if isinstance(err, dict) else None
        # PL-63a: Only exempt "rate limit" when immediately preceded by a concurrency-qualified stream phrase
        # (e.g. "Concurrent stream rate limit exceeded"), never on compound words ("Upstream rate limit") or
        # bare endpoint rate limits ("Live stream rate limit exceeded").
        is_request_rate = isinstance(message, str) and bool(
            re.search(
                r"\b(?:requests?|per\s+(?:minute|second|hour|day)|rpm|qps|(?<!\bconcurrent\sstream\s)(?<!\bconcurrent\sstreams\s)(?<!\bsimultaneous\sstream\s)(?<!\bsimultaneous\sstreams\s)rate\s+limit)\b",
                message,
                re.I,
            )
        )
        capacity = (not is_request_rate) and isinstance(message, str) and bool(
            re.search(
                r"\b(?:"
                r"stream(?:s)?\s+(?:limit|cap|quota|slots?)"
                r"|(?:too\s+many|max(?:imum)?(?:\s+of)?|limit(?:\s+of)?)\s+(?:\d+\s+|eight\s+)?(?:(?:concurrent|simultaneous|open|active|live)\s+)*streams?\b"
                r"|(?:concurrent|simultaneous|eight|8)\s+(?:(?:live|active|concurrent|simultaneous|open)\s+)*streams?"
                r"|(?:open|active)\s+(?:(?:live|active|concurrent|simultaneous|open)\s+)*streams?\s+(?:limit|cap|quota|exceeded|reached|slots?)"
                r")\b",
                message,
                re.I,
            )
        )
        if code in ("STREAM_LIMIT_EXCEEDED", "STREAM_CAPACITY_EXCEEDED") or capacity:
            return refusal("STREAM_CAPACITY_EXCEEDED")
        return refusal("RATE_LIMIT_EXCEEDED")
    if 500 <= status <= 599:
        return refusal("HTTP_SERVER_ERROR")
    if status == 403:
        if code == "PLAN_UPGRADE_REQUIRED":
            return refusal(code)
        return refusal("HTTP_ACCESS_DENIED", _access_reason(err if isinstance(err, dict) else value))
    if status == 404:
        return refusal("RESOURCE_NOT_FOUND")
    if status == 400:
        return refusal("INVALID_PARAMETER")
    if status == 200:
        return refusal("STREAM_UNSUPPORTED")
    return refusal("PROVIDER_ERROR")


class PitchClient:
    def __init__(
        self,
        key,
        *,
        interval=0.5,
        retries=3,
        timeout=30,
        transport=None,
        sleep=time.sleep,
        monotonic=time.monotonic,
        on_attempt=None,
        max_requests=None,
        pacer=None,
        jitter=None,
        stop=None,
        max_retry_after=MAX_RETRY_AFTER,
        max_response_bytes=MAX_RESPONSE_BYTES,
        pool_maxsize=4,
        stream_transport=None,
        stream_connect_timeout=STREAM_CONNECT_TIMEOUT,
        stream_handshake_timeout=STREAM_HANDSHAKE_TIMEOUT,
        stream_read_timeout=STREAM_READ_TIMEOUT,
        stream_pool_maxsize=8,
    ):
        if not isinstance(key, str) or not API_KEY.fullmatch(key):
            raise PitchError("INVALID_API_KEY")
        # A bounded run (the isolated pilot, FAILURE_MODES_OPTIMISATIONS.md, GH194): every attempt counts, retries included; once
        # spent, the next attempt is refused before it is sent. None: no bound (the deployed worker).
        if max_requests is not None and (
            not isinstance(max_requests, int) or isinstance(max_requests, bool) or max_requests < 1
        ):
            raise PitchError("INVALID_REQUEST_BUDGET")
        self.max_requests = max_requests
        self._key, self.interval, self.retries, self.timeout = (
            key,
            interval,
            retries,
            timeout,
        )
        self._transport, self._sleep, self._clock = (
            transport or self._request,
            sleep,
            monotonic,
        )
        self._last = None
        self._last_actual = None
        self._own_interval, self._slowed_at = interval, None
        self._on_attempt = on_attempt
        self._pacer = pacer
        self._jitter = jitter or _default_jitter
        self._stop = stop
        self._max_retry_after = max_retry_after
        self._max_response_bytes = max_response_bytes
        self._pool = urllib3.PoolManager(num_pools=4, maxsize=max(4, int(pool_maxsize)), retries=False)
        self._lock = threading.Lock()
        self.requests = 0
        # Push streams (open_stream): their own pool, created on first use. A client given a stand-in REST
        # transport and no stream transport never opens a real stream (supports_streams is False).
        self._stream_transport_injected = stream_transport is not None
        self._stream_transport = stream_transport or self._stream_request
        self.stream_connect_timeout = float(stream_connect_timeout)
        self.stream_handshake_timeout = float(stream_handshake_timeout)
        self.stream_read_timeout = float(stream_read_timeout)
        self._stream_pool_maxsize = max(1, int(stream_pool_maxsize))
        self._stream_pool = None

    @property
    def supports_streams(self):
        return self._stream_transport_injected or self._transport == self._request

    def close(self):
        self._pool.clear()
        if self._stream_pool is not None:
            self._stream_pool.clear()

    def _stream_request(self, url, headers, connect_timeout, read_timeout):
        with self._lock:
            if self._stream_pool is None:
                self._stream_pool = urllib3.PoolManager(
                    num_pools=1,
                    maxsize=self._stream_pool_maxsize,
                    retries=False,
                    socket_options=_stream_socket_options(),
                )
            pool = self._stream_pool
        return open_http_stream(pool, url, headers, connect_timeout=connect_timeout, read_timeout=read_timeout)

    def open_stream(self, endpoint, *, wall_clock=None):
        """Open GET /v1/matches/{id}/live/stream (one request of the live allowance; frames are free).

        Returns a PitchStream once the answer is 200 text/event-stream. Any other answer raises PitchError with
        fetch()'s codes (STREAM_UNSUPPORTED for a 200 that is not an event stream); a failure to connect raises
        TRANSPORT_ERROR. No retry, no redirect, key in X-API-KEY only, a bounded error body."""
        if not isinstance(endpoint, str) or not _STREAM_ENDPOINT.fullmatch(endpoint):
            raise PitchError("INVALID_ENDPOINT")
        if self._stop and self._stop():
            raise PitchError("STOPPED")
        with self._lock:
            if self.max_requests is not None and self.requests >= self.max_requests:
                raise PitchError("REQUEST_BUDGET_EXHAUSTED")
            self.requests += 1
        started = self._clock()
        _wall = wall_clock if wall_clock is not None else (lambda: datetime.now(timezone.utc))

        def emit(status, code=None):
            if self._on_attempt:
                self._on_attempt(
                    {
                        "status": status,
                        "error_code": code,
                        "duration_ms": max(0, round((self._clock() - started) * 1000)),
                        "fetched_at": datetime.now(timezone.utc),
                        "request_id": None,
                    }
                )

        headers = {
            "X-API-KEY": self._key,
            "Accept": "text/event-stream",
            "Cache-Control": "no-store",
            "User-Agent": "VegaSport-V2Pilot/1.0",
        }
        handshake_read = min(self.stream_read_timeout, self.stream_handshake_timeout)
        try:
            resp = self._stream_transport(BASE_URL + endpoint, headers, self.stream_connect_timeout, handshake_read)
        except PitchError:
            raise
        except Exception:
            emit(None, "TRANSPORT_ERROR")
            raise PitchError("TRANSPORT_ERROR") from None
        # R9-P1-5: capture response header arrival timestamp BEFORE reading error body (which may cross UTC midnight)!
        headers_received_at = _wall()
        status = getattr(resp, "status", None)
        resp_headers = getattr(resp, "headers", None) or {}
        content_type = (_header(resp_headers, "Content-Type") or "").split(";", 1)[0].strip().lower()
        if status == 200 and content_type == "text/event-stream":
            _set_response_read_timeout(resp, self.stream_read_timeout)
            emit(status)
            return PitchStream(resp, quota=_parse_quota_headers(resp_headers), received_at=headers_received_at)
        raw = bytearray()
        try:
            err_deadline = time.monotonic() + min(STREAM_ERROR_READ_SECONDS, handshake_read)
            if hasattr(resp, "read1"):
                while len(raw) <= STREAM_ERROR_BYTES:
                    if self._stop and self._stop():
                        break
                    rem = err_deadline - time.monotonic()
                    if rem <= 0:
                        break
                    _set_response_read_timeout(resp, rem)
                    chunk = resp.read1(min(8192, STREAM_ERROR_BYTES + 1 - len(raw)))
                    if not chunk:
                        break
                    raw.extend(chunk)
            else:
                chunk = resp.read(STREAM_ERROR_BYTES + 1) or b""
                raw.extend(chunk)
        except Exception:
            pass
        finally:
            PitchStream(resp).close()
        raw_bytes = bytes(raw)
        if not isinstance(status, int):
            emit(None, "TRANSPORT_ERROR")
            raise PitchError("TRANSPORT_ERROR", received_at=headers_received_at)
        error = _stream_refusal(status, resp_headers, raw_bytes[:STREAM_ERROR_BYTES], received_at=headers_received_at)
        emit(status, error.code)
        raise error

    def _wait(self, seconds):
        if self._stop and self._stop():
            raise PitchError("STOPPED")
        if seconds <= 0:
            return
        if self._stop and self._sleep is time.sleep:
            until = self._clock() + seconds
            while True:
                if self._stop():
                    raise PitchError("STOPPED")
                rem = until - self._clock()
                if rem <= 0:
                    return
                self._sleep(min(0.5, rem))
        else:
            self._sleep(seconds)

    def _request(self, request, timeout, *, wall_clock=None):
        headers = {k: v for k, v in request.header_items()}
        resp = None
        fully_read = False
        try:
            resp = self._pool.request(
                "GET",
                request.full_url,
                headers=headers,
                timeout=timeout,
                redirect=False,
                preload_content=False,
            )
            # R10-P1-3: stamp header arrival BEFORE resp.read() so slow bodies crossing UTC midnight
            # never attribute previous-day quota headers to the next UTC day!
            headers_received_at = (wall_clock or (lambda: datetime.now(timezone.utc)))()
            try:
                raw = resp.read(self._max_response_bytes + 1)
            except (urllib3.exceptions.HTTPError, OSError, TimeoutError):
                # R11-P1-3: preserve actionable 4xx/5xx status, headers (Retry-After, X-Quota-*), and receipt
                # when body reading fails or times out (keeping fully_read=False so finally: closes the socket)!
                if isinstance(getattr(resp, "status", None), int) and resp.status >= 400:
                    out = (resp.status, resp.headers, b"", headers_received_at)
                    return out if wall_clock is not None else out[:3]
                raise
            if len(raw) > self._max_response_bytes:
                raise PitchError("RESPONSE_TOO_LARGE", received_at=headers_received_at)
            fully_read = True
            out = (resp.status, resp.headers, raw, headers_received_at)
            return out if wall_clock is not None else out[:3]
        except urllib3.exceptions.HTTPError as error:
            raise OSError(str(error)) from None
        finally:
            if resp is not None:
                if not fully_read:
                    resp.close()
                    if getattr(resp, "_connection", None) is not None:
                        resp._connection.close()
                resp.release_conn()

    def fetch(self, endpoint, params=None, *, timeout=None, wall_clock=None):
        if not isinstance(endpoint, str) or not any(
            re.fullmatch(pattern, endpoint) for pattern in _ENDPOINTS
        ):
            raise PitchError("INVALID_ENDPOINT")
        params = dict(params or {})
        allowed = (
            {"season", "status"}
            if endpoint.endswith("/matches") and endpoint.startswith("/leagues/")
            else (
                {"status"}
                if endpoint.startswith("/date/")
                else {"frame"} if endpoint.endswith("/heatmaps") else set()
            )
        )
        if set(params) - allowed:
            raise PitchError("INVALID_PARAMETER")
        if endpoint.endswith("/heatmaps"):
            if params.get("frame", "acting_ltr") != "acting_ltr":
                raise PitchError("INVALID_FRAME")
            params["frame"] = "acting_ltr"
        if "status" in params and params["status"] not in ("all", "played", "upcoming"):
            raise PitchError("INVALID_PARAMETER")
        if "season" in params and not re.fullmatch(
            r"\d{4}(?:/\d{4})?", str(params["season"])
        ):
            raise PitchError("INVALID_PARAMETER")
        url = BASE_URL + endpoint + ("?" + urlencode(params) if params else "")
        req_timeout = self.timeout if timeout is None else timeout
        for attempt in range(self.retries + 1):
            if self._stop and self._stop():
                raise PitchError("STOPPED")
            with self._lock:
                if self._slowed_at is not None and self._clock() - self._slowed_at >= RECOVER_AFTER:
                    self.interval, self._slowed_at = self._own_interval, None
                if self.max_requests is not None and self.requests >= self.max_requests:
                    raise PitchError("REQUEST_BUDGET_EXHAUSTED")
                cur_interval = self.interval
            if self._pacer is None and cur_interval > 0:
                # Astra P2-02: recheck _last_actual under _lock after waking so a delayed waiter
                # never collapses two physical request starts onto the same timestamp!
                while True:
                    if self._stop and self._stop():
                        raise PitchError("STOPPED")
                    with self._lock:
                        if self._slowed_at is not None and self._clock() - self._slowed_at >= RECOVER_AFTER:
                            self.interval, self._slowed_at = self._own_interval, None
                        if self.max_requests is not None and self.requests >= self.max_requests:
                            raise PitchError("REQUEST_BUDGET_EXHAUSTED")
                        cur_interval = self.interval
                        now_m = self._clock()
                        if cur_interval <= 0 or self._last_actual is None or (now_m - self._last_actual) >= cur_interval:
                            self._last_actual = now_m
                            self._last = now_m
                            self.requests += 1
                            started = now_m
                            break
                        wait_s = max(0.0, (self._last_actual + cur_interval) - now_m)
                    before_wait = now_m
                    self._wait(wait_s)
                    after_wait = self._clock()
                    if after_wait <= before_wait:
                        # Guard for unit-test doubles with a no-op sleep that does not advance clock().
                        with self._lock:
                            if self.max_requests is not None and self.requests >= self.max_requests:
                                raise PitchError("REQUEST_BUDGET_EXHAUSTED")
                            self._last_actual = max(after_wait, (self._last_actual or after_wait) + cur_interval)
                            self._last = self._last_actual
                            self.requests += 1
                            started = after_wait
                            break
            else:
                if self._pacer is not None and cur_interval > 0:
                    wait = self._pacer.acquire(cur_interval)
                    if wait > 0:
                        self._wait(wait)
                if self._stop and self._stop():
                    raise PitchError("STOPPED")
                with self._lock:
                    if self.max_requests is not None and self.requests >= self.max_requests:
                        raise PitchError("REQUEST_BUDGET_EXHAUSTED")
                    now_m = self._clock()
                    self._last = now_m
                    self._last_actual = now_m
                    self.requests += 1
                started = now_m

            def emit(status, code=None, request_id=None):
                if self._on_attempt:
                    self._on_attempt(
                        {
                            "status": status,
                            "error_code": code,
                            "duration_ms": max(
                                0, round((self._clock() - started) * 1000)
                            ),
                            "fetched_at": datetime.now(timezone.utc),
                            "request_id": request_id,
                        }
                    )

            _wall = wall_clock if wall_clock is not None else (lambda: datetime.now(timezone.utc))
            req_obj = Request(
                url,
                headers={
                    "X-API-KEY": self._key,
                    "Accept": "application/json",
                    "User-Agent": "VegaSport-V2Pilot/1.0",
                },
            )
            try:
                if self._transport == self._request:
                    try:
                        tr_res = self._request(req_obj, req_timeout, wall_clock=_wall)
                    except TypeError:
                        tr_res = self._request(req_obj, req_timeout)
                else:
                    tr_res = self._transport(req_obj, req_timeout)
                if len(tr_res) == 4:
                    status, headers, raw, headers_received_at = tr_res
                else:
                    status, headers, raw = tr_res
                    headers_received_at = _wall()
            except (URLError, OSError, TimeoutError):
                emit(None, "TRANSPORT_ERROR")
                if attempt < self.retries:
                    self._wait(self._jitter(0.5 * 2**attempt))
                    continue
                raise PitchError("TRANSPORT_ERROR") from None
            request_id = headers.get("X-Request-ID") or headers.get("X-Request-Id")
            if (
                not isinstance(request_id, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", request_id)
                or request_id.startswith("pk_")
                or self._key in request_id
            ):
                request_id = None
            try:
                value = json.loads(raw)
            except (ValueError, TypeError):
                value = None
            code = (
                value.get("error", {}).get("code")
                if isinstance(value, dict) and isinstance(value.get("error"), dict)
                else None
            )
            known = (
                "RESOURCE_NOT_FOUND",
                "INVALID_PARAMETER",
                "UNAUTHORIZED",
                "SUBSCRIPTION_SUSPENDED",
                "RATE_LIMIT_EXCEEDED",
                "ANALYTICS_UNAVAILABLE",
                "HALVES_UNAVAILABLE",
                "INTERNAL_SERVER_ERROR",
                "PLAN_UPGRADE_REQUIRED",
            )
            data_present = (
                isinstance(value, dict)
                and "data" in value
                and value["data"] is not None
            )
            error_present = (
                isinstance(value, dict)
                and "error" in value
                and value["error"] is not None
            )
            valid = isinstance(value, dict) and data_present != error_present
            if value is None:
                shape = "root_null_or_invalid_json"
            elif isinstance(value, list):
                shape = "root_array"
            elif not isinstance(value, dict):
                shape = "root_scalar"
            elif data_present and error_present:
                shape = "object_both"
            elif not data_present and not error_present:
                shape = "object_neither"
            elif data_present:
                shape = "object_data"
            else:
                shape = "object_error"
            safe_code = (
                code
                if code in known
                else (
                    (
                        "INVALID_JSON"
                        if value is None
                        else "INVALID_ENVELOPE" if not valid else "PROVIDER_ERROR"
                    )
                    if not (200 <= status < 300 and valid and data_present)
                    else None
                )
            )
            raw_retry_after, raw_retry_after_at = _parse_retry_after(
                _header(headers, "Retry-After"), cap=None, now=headers_received_at
            )
            quota = _parse_quota_headers(headers)
            if status == 503 and code == "LIVE_UNAVAILABLE":
                emit(status, "LIVE_UNAVAILABLE", request_id)
                if attempt < self.retries:
                    delay = _retry_delay(_header(headers, "Retry-After"), cap=self._max_retry_after, now=_wall())
                    self._wait(max(self._jitter(0.5 * 2**attempt), delay or 0))
                    continue
                raise PitchError(
                    "LIVE_UNAVAILABLE",
                    status,
                    shape,
                    retry_after=raw_retry_after,
                    quota=quota,
                    received_at=headers_received_at,
                    retry_after_at=raw_retry_after_at,
                )
            if status == 429 and code == "DAILY_QUOTA_EXCEEDED":
                emit(status, "DAILY_QUOTA_EXCEEDED", request_id)
                raise PitchError(
                    "DAILY_QUOTA_EXCEEDED",
                    status,
                    shape,
                    retry_after=raw_retry_after,
                    quota=quota,
                    received_at=headers_received_at,
                    retry_after_at=raw_retry_after_at,
                )
            if status in (401, 403) and code == "SUBSCRIPTION_SUSPENDED":
                emit(status, "SUBSCRIPTION_SUSPENDED", request_id)
                raise PitchError(
                    "SUBSCRIPTION_SUSPENDED",
                    status,
                    shape,
                    retry_after=raw_retry_after,
                    quota=quota,
                    received_at=headers_received_at,
                    retry_after_at=raw_retry_after_at,
                )
            if status == 429 and (self._own_interval > 0 or self._pacer is not None):
                with self._lock:
                    self.interval = max(self.interval, 1.0)
                    self._slowed_at = self._clock()
                    slowed_interval = self.interval
                if self._pacer is not None:
                    self._pacer.slow(slowed_interval, RECOVER_AFTER)
            if 500 <= status <= 599:
                safe_code = "HTTP_SERVER_ERROR"
            elif status == 401 and code not in known:
                safe_code = "UNAUTHORIZED"
            elif status == 429 and code not in known:
                safe_code = "RATE_LIMIT_EXCEEDED"
            elif status == 403 and code not in known:
                safe_code = "HTTP_ACCESS_DENIED"
            emit(status, safe_code, request_id)
            if (status == 429 or 500 <= status <= 599) and attempt < self.retries:
                delay = _retry_delay(_header(headers, "Retry-After"), cap=self._max_retry_after, now=_wall())
                self._wait(max(self._jitter(0.5 * 2**attempt), delay or 0))
                continue
            if 500 <= status <= 599:
                raise PitchError(
                    "HTTP_SERVER_ERROR",
                    status,
                    shape,
                    retry_after=raw_retry_after,
                    quota=quota,
                    received_at=headers_received_at,
                    retry_after_at=raw_retry_after_at,
                )
            if status == 401:
                # R11-P1-3: classify HTTP 401 BEFORE INVALID_JSON so bodyless/HTML/timed-out 401s still trigger UNAUTHORIZED!
                auth_code = code if code in ("UNAUTHORIZED", "SUBSCRIPTION_SUSPENDED") else "UNAUTHORIZED"
                raise PitchError(
                    auth_code,
                    status,
                    shape,
                    retry_after=raw_retry_after,
                    quota=quota,
                    received_at=headers_received_at,
                    retry_after_at=raw_retry_after_at,
                )
            if status == 429:
                # R11-P1-3: classify HTTP 429 (after retries, non-daily) BEFORE INVALID_JSON so Retry-After & quota headers apply!
                raise PitchError(
                    "RATE_LIMIT_EXCEEDED",
                    status,
                    shape,
                    retry_after=raw_retry_after,
                    quota=quota,
                    received_at=headers_received_at,
                    retry_after_at=raw_retry_after_at,
                )
            if status == 403 and code == "PLAN_UPGRADE_REQUIRED":
                # "this league is on the Pro plan": the plan in use does not hold the league the
                # entity belongs to. For a player seen in a match of ours (a profile of a league
                # we do not collect) that is the answer: no profile under this plan, 1,949 players
                # on 12 November 2026. For anything else the plan no longer covers what we
                # collect, and that must show as an error.
                if re.fullmatch(rf"/players/p_{_ID}", endpoint):
                    return PitchResult(coverage="unavailable", code=code, quota=quota, received_at=headers_received_at)
                raise PitchError(
                    "PLAN_UPGRADE_REQUIRED",
                    status,
                    shape,
                    retry_after=raw_retry_after,
                    quota=quota,
                    received_at=headers_received_at,
                    retry_after_at=raw_retry_after_at,
                )
            if status == 403 and code not in known:
                raise PitchError(
                    "HTTP_ACCESS_DENIED",
                    status,
                    shape,
                    _access_reason(value),
                    retry_after=raw_retry_after,
                    quota=quota,
                    received_at=headers_received_at,
                    retry_after_at=raw_retry_after_at,
                )
            if value is None:
                raise PitchError(
                    "INVALID_JSON",
                    status,
                    shape,
                    retry_after=raw_retry_after,
                    quota=quota,
                    received_at=headers_received_at,
                    retry_after_at=raw_retry_after_at,
                )
            if not valid:
                raise PitchError(
                    "INVALID_ENVELOPE",
                    status,
                    shape,
                    retry_after=raw_retry_after,
                    quota=quota,
                    received_at=headers_received_at,
                    retry_after_at=raw_retry_after_at,
                )
            if 200 <= status < 300 and data_present:
                return PitchResult(data=value["data"], quota=quota, received_at=headers_received_at)
            if status == 404 and code in (
                "ANALYTICS_UNAVAILABLE",
                "HALVES_UNAVAILABLE",
            ):
                return PitchResult(coverage="unavailable", code=code, quota=quota, received_at=headers_received_at)
            raise PitchError(
                (
                    code
                    if code
                    in (
                        "RESOURCE_NOT_FOUND",
                        "INVALID_PARAMETER",
                        "UNAUTHORIZED",
                        "SUBSCRIPTION_SUSPENDED",
                        "RATE_LIMIT_EXCEEDED",
                    )
                    else "PROVIDER_ERROR"
                ),
                status,
                shape,
                retry_after=raw_retry_after,
                quota=quota,
                received_at=headers_received_at,
                retry_after_at=raw_retry_after_at,
            )
        raise PitchError("PROVIDER_ERROR")
