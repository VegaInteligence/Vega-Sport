"""Broadcast of live changes (doc "Diffusion": AppSync Events, channel /live/match/{id}).

Only the ingestor publishes, signed with its task role (IAM); browsers subscribe with the
public API key and read the full state from GET /live/matches/{id} (CloudFront, 2 s).
One message per revision, carrying the match and its revision: a browser applies them in
order and reloads the full state when one is missing (doc "Écriture réussie, diffusion
ratée").

Track D Upgrade #1 (PL-51): AppSyncPublisher reuses persistent HTTPS keep-alive sockets via
urllib3.PoolManager (TCP_NODELAY + SO_KEEPALIVE), and when async_mode=True (used by the
live ingestor), dispatches broadcasts off the main thread onto bounded per-match FIFO
worker threads so a slow match publish never head-of-line blocks sibling matches while
strictly preserving per-match revision ordering.
"""

from collections import deque
from datetime import datetime, timezone
import json
import socket
import threading
import time
import urllib.request

import urllib3

from .store import safe_log

# Keep safely below AWS AppSync Events' 240 KB per-event hard limit.
MAX_EVENT_BYTES = 200 * 1024
DEFAULT_PUBLISH_TIMEOUT = 4.0
DEFAULT_CONNECT_TIMEOUT = 2.0
DEFAULT_ASYNC_WORKERS = 4
DEFAULT_MAX_QUEUE = 256


def _socket_options():
    opts = [
        (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),
        (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
    ]
    for opt_name, val in (("TCP_KEEPIDLE", 15), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 3)):
        opt = getattr(socket, opt_name, None)
        if opt is not None:
            opts.append((socket.IPPROTO_TCP, opt, val))
    return opts


def channel(match):
    """/live/match/{id}; AppSync channel segments take letters, digits and dashes only, so
    the id's underscore is written as a dash (m_2fkSwK -> m-2fkSwK)."""
    return f"/live/match/{match.replace('_', '-')}"


class MemoryPublisher:
    def __init__(self):
        self.sent = []

    def publish(self, match, events):
        self.sent.append((channel(match), [dict(e) for e in events]))


class AppSyncPublisher:
    """POST https://<http domain>/event, SigV4 (service appsync) with the task's credentials."""

    def __init__(
        self,
        http_domain,
        region,
        session=None,
        opener=None,
        log=safe_log,
        *,
        scheme="https",
        timeout=DEFAULT_PUBLISH_TIMEOUT,
        connect_timeout=DEFAULT_CONNECT_TIMEOUT,
        async_mode=False,
        max_workers=DEFAULT_ASYNC_WORKERS,
        max_queue=DEFAULT_MAX_QUEUE,
        on_published=None,
        should_stop=None,
    ):
        import boto3

        self.url = f"{scheme}://{http_domain}/event"
        self.region = region
        self.session = session or boto3.Session()
        self.opener = opener
        self.log = safe_log if log is print else log
        self.timeout = float(timeout)
        self.connect_timeout = float(connect_timeout)
        self.async_mode = bool(async_mode)
        self._max_workers = max(1, int(max_workers))
        self._max_queue = max(1, int(max_queue))
        self._on_published = on_published
        self._should_stop = should_stop
        self._pool = (
            None
            if opener is not None
            else urllib3.PoolManager(
                num_pools=2,
                maxsize=max(8, self._max_workers * 2),
                retries=False,
                socket_options=_socket_options(),
            )
        )
        self._cond = threading.Condition()
        self._cred_lock = threading.Lock()
        self._match_queues = {}  # match -> deque[(safe_events, committed_at)]
        self._active_matches = set()
        self._scheduled_matches = set()  # matches currently queued in _ready_matches (strictly <= 1 entry per match)
        self._ready_matches = deque()
        self._queued_count = 0
        self._in_flight_posts = 0
        self._pool_closed = False
        self._closed = False
        self._aborted = False
        self._workers = []
        if self.async_mode:
            for idx in range(self._max_workers):
                t = threading.Thread(
                    target=self._worker_loop,
                    name=f"appsync-pub-{idx + 1}",
                    daemon=True,
                )
                t.start()
                self._workers.append(t)

    def _signed_payload(self, match, events):
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest

        body = json.dumps({"channel": channel(match), "events": [json.dumps(e, separators=(",", ":")) for e in events]})
        req = AWSRequest(method="POST", url=self.url, data=body, headers={"Content-Type": "application/json"})
        with self._cred_lock:
            creds = self.session.get_credentials().get_frozen_credentials()
        SigV4Auth(creds, "appsync", self.region).add_auth(req)
        return body.encode("utf-8"), dict(req.headers.items())

    def request(self, match, events):
        body_bytes, headers = self._signed_payload(match, events)
        return urllib.request.Request(self.url, data=body_bytes, headers=headers, method="POST")

    def _filter_events(self, match, events):
        safe_events = []
        for event in events:
            encoded = json.dumps(event, separators=(",", ":")).encode("utf-8")
            if len(encoded) > MAX_EVENT_BYTES:
                self.log(f"live match={match} outcome=broadcast_oversized bytes={len(encoded)}")
                continue
            safe_events.append(event)
        return safe_events

    def _check_response(self, status, raw):
        if status != 200:
            raise RuntimeError(f"appsync publish {status}")
        if raw:
            try:
                parsed = json.loads(raw)
            except (ValueError, TypeError):
                raise RuntimeError("appsync publish invalid json") from None
            if isinstance(parsed, dict) and parsed.get("failed"):
                raise RuntimeError(f"appsync publish failed {len(parsed['failed'])}")

    def _stopped(self):
        return self._aborted or (self._should_stop is not None and bool(self._should_stop()))

    def _publish_sync(self, match, safe_events):
        # AppSync Events takes at most 5 events per publish request.
        # Returns True if every batch was posted, False if fenced by abort/should_stop before a POST started (R1-P1-3, R2-P1-2).
        for i in range(0, len(safe_events), 5):
            batch = safe_events[i:i + 5]
            if self.opener is not None:
                if self._stopped():
                    return False
                req = self.request(match, batch)
                with self._cond:
                    if self._stopped():
                        return False
                    self._in_flight_posts += 1
                try:
                    with self.opener(req, timeout=self.timeout) as response:
                        raw = response.read() if hasattr(response, "read") else b""
                        self._check_response(response.status, raw)
                finally:
                    self._release_post_slot()
            else:
                if self._stopped():
                    return False
                body_bytes, headers = self._signed_payload(match, batch)
                headers["Connection"] = "keep-alive"
                with self._cond:
                    if self._stopped() or self._pool_closed or self._pool is None:
                        return False
                    self._in_flight_posts += 1
                try:
                    response = self._pool.request(
                        "POST",
                        self.url,
                        body=body_bytes,
                        headers=headers,
                        timeout=urllib3.Timeout(connect=self.connect_timeout, read=self.timeout),
                        redirect=False,
                        retries=False,
                    )
                    self._check_response(response.status, response.data)
                finally:
                    self._release_post_slot()
        return True

    def _release_post_slot(self):
        pool_to_clear = None
        with self._cond:
            self._in_flight_posts = max(0, self._in_flight_posts - 1)
            if self._in_flight_posts == 0:
                self._cond.notify_all()
                if self._aborted and self._pool is not None and not self._pool_closed:
                    self._pool_closed = True
                    pool_to_clear = self._pool
        if pool_to_clear is not None:
            pool_to_clear.clear()

    def _worker_loop(self):
        while True:
            with self._cond:
                while not self._ready_matches and not self._closed and not self._aborted:
                    self._cond.wait(timeout=0.5)
                if self._aborted or (not self._ready_matches and self._closed):
                    return
                match = self._ready_matches.popleft()
                self._scheduled_matches.discard(match)
                if match in self._active_matches:
                    continue
                q = self._match_queues.get(match)
                if not q:
                    self._match_queues.pop(match, None)
                    continue
                safe_events, committed_at = q.popleft()
                self._queued_count = max(0, self._queued_count - 1)
                self._active_matches.add(match)
            posted = False
            try:
                posted = self._publish_sync(match, safe_events)
            except Exception as err:
                self.log(f"live match={match} outcome=broadcast_error error={type(err).__name__}")
            if posted and self._on_published is not None:
                try:
                    self._on_published(match, committed_at, datetime.now(timezone.utc))
                except Exception as err:
                    self.log(f"live match={match} outcome=broadcast_callback_error error={type(err).__name__}")
            with self._cond:
                self._active_matches.discard(match)
                q = self._match_queues.get(match)
                if q and not self._aborted:
                    if match not in self._scheduled_matches:
                        self._ready_matches.append(match)
                        self._scheduled_matches.add(match)
                        self._cond.notify()
                elif not q:
                    self._match_queues.pop(match, None)
                if self._queued_count == 0 and not self._active_matches:
                    self._cond.notify_all()

    def publish(self, match, events, *, committed_at=None):
        if not events:
            return
        safe_events = self._filter_events(match, events)
        if not safe_events:
            return
        if not self.async_mode:
            if self._publish_sync(match, safe_events) and self._on_published is not None:
                try:
                    self._on_published(match, committed_at, datetime.now(timezone.utc))
                except Exception as err:
                    self.log(f"live match={match} outcome=broadcast_callback_error error={type(err).__name__}")
            return
        with self._cond:
            if self._closed or self._stopped():
                return
            q = self._match_queues.get(match)
            if q is None:
                q = deque()
                self._match_queues[match] = q
            q.append((safe_events, committed_at))
            self._queued_count += 1
            if self._queued_count > self._max_queue:
                # Bounded backpressure (R1-P1-3, R2-P2-3): consider the incoming item when selecting the victim so
                # `[A9, B1] + B2` evicts B1 (depth 2) and preserves A9's sole final revision for browser gap-refetch!
                multi = [m for m, mq in self._match_queues.items() if len(mq) >= 2]
                candidates = multi if multi else [m for m, mq in self._match_queues.items() if mq]
                victim_match = max(candidates, key=lambda m: len(self._match_queues[m]), default=None)
                if victim_match is not None and self._match_queues[victim_match]:
                    self._match_queues[victim_match].popleft()
                    self._queued_count = max(0, self._queued_count - 1)
                    if not self._match_queues[victim_match]:
                        self._match_queues.pop(victim_match, None)
                    self.log(f"live match={victim_match} outcome=broadcast_queue_dropped max_queue={self._max_queue}")
            if match in self._match_queues and match not in self._active_matches and match not in self._scheduled_matches:
                self._ready_matches.append(match)
                self._scheduled_matches.add(match)
                self._cond.notify()

    def flush(self, timeout=1.5):
        """Wait boundedly for all queued and in-flight async publishes to finish."""
        if not self.async_mode:
            return True
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            while self._queued_count > 0 or self._active_matches:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                self._cond.wait(timeout=min(0.1, rem))
            return True

    def close(self, timeout=1.5):
        """Drain boundedly up to `timeout` s (skipping flush immediately if stopped/lease_lost), fence new POSTs, and clear pool once idle (R1-P1-3, R2-P1-2)."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        if self.async_mode:
            skip_flush = self._stopped()
            with self._cond:
                self._closed = True
                if skip_flush:
                    self._aborted = True
                    self._ready_matches.clear()
                    self._scheduled_matches.clear()
                    self._match_queues.clear()
                    self._queued_count = 0
                self._cond.notify_all()
            if not skip_flush:
                self.flush(timeout=max(0.0, deadline - time.monotonic()))
            with self._cond:
                self._aborted = True
                self._ready_matches.clear()
                self._scheduled_matches.clear()
                self._match_queues.clear()
                self._queued_count = 0
                self._cond.notify_all()
            for t in list(self._workers):
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                t.join(timeout=rem)
            self._workers = [t for t in self._workers if t.is_alive()]
        pool_to_clear = None
        with self._cond:
            self._aborted = True
            if self._in_flight_posts == 0 and self._pool is not None and not self._pool_closed:
                self._pool_closed = True
                pool_to_clear = self._pool
        if pool_to_clear is not None:
            pool_to_clear.clear()
