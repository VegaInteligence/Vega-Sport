"""Bounded client for public sources: HTTPS only, no redirect off the host, retries
with backoff on 429/5xx, a minimum interval between calls. JSON by default; an
adapter that reads a page (FIFA's edition catalogue) asks for text, one that checks a
file's digest (football-data.co.uk's season files) for its bytes. A body is at most MAX_BYTES, or the cap the call
names (max_bytes: transfermarkt-datasets' 45 MB appearances file)."""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import random
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

import urllib3

from . import SourceError

MAX_BYTES = 8 * 1024 * 1024
MAX_REDIRECTS = 5
MAX_RETRY_AFTER = 30.0
_DEFAULT_BUILD_OPENER = build_opener


class _SameHost(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlparse(newurl).hostname != urlparse(req.full_url).hostname:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _retry_after(value):
    if not value:
        return 0.0
    try:
        n = float(value)
        return min(max(0.0, n), MAX_RETRY_AFTER) if math.isfinite(n) else 0.0
    except (ValueError, TypeError):
        try:
            dt = parsedate_to_datetime(value)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return min(max(0.0, (dt - datetime.now(timezone.utc)).total_seconds()), MAX_RETRY_AFTER)
        except (ValueError, TypeError, OverflowError):
            return 0.0


def _jitter(base):
    return base * (1.0 + random.uniform(0.0, 0.5))


def json_getter(*, interval=0.5, retries=3, timeout=30, sleep=time.sleep, clock=time.monotonic):
    pool = urllib3.PoolManager(num_pools=16, maxsize=8, retries=False)
    opener = build_opener(_SameHost()) if build_opener is not _DEFAULT_BUILD_OPENER else None
    last = [None]

    def _fetch_pool(url, hdrs, max_bytes):
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            resp = None
            fully_read = False
            try:
                resp = pool.request(
                    "GET", current, headers=hdrs, timeout=timeout, redirect=False, preload_content=False
                )
                status = resp.status
                location = resp.headers.get("Location")
                if status in (301, 302, 303, 307, 308) and location:
                    target = urljoin(current, location)
                    if urlparse(target).scheme != "https" or urlparse(target).hostname != urlparse(current).hostname:
                        raise HTTPError(current, status, "redirect refused", resp.headers, None)
                    current = target
                    continue
                if status >= 400:
                    raise HTTPError(current, status, "http error", resp.headers, None)
                body = resp.read(max_bytes + 1)
                if len(body) <= max_bytes:
                    fully_read = True
                return body
            except urllib3.exceptions.HTTPError:
                raise OSError("urllib3 transport error") from None
            finally:
                if resp is not None:
                    if not fully_read:
                        resp.close()
                        if getattr(resp, "_connection", None) is not None:
                            resp._connection.close()
                    resp.release_conn()
        raise SourceError("TOO_MANY_REDIRECTS")

    def get(url, *, as_text=False, as_bytes=False, headers=None, max_bytes=MAX_BYTES):
        if urlparse(url).scheme != "https":
            raise SourceError("HTTPS_REQUIRED")
        for attempt in range(retries + 1):
            if last[0] is not None:
                wait = max(0, interval - (clock() - last[0]))
                if wait > 0:
                    sleep(wait)
            last[0] = clock()
            try:
                accept = "text/csv" if as_bytes else "text/html" if as_text else "application/json"
                hdrs = {"Accept": accept, "User-Agent": "VegaSport-V2/1.0", **(headers or {})}
                if opener is not None:
                    with opener.open(Request(url, headers=hdrs), timeout=timeout) as r:
                        body = r.read(max_bytes + 1)
                else:
                    body = _fetch_pool(url, hdrs, max_bytes)
                if len(body) > max_bytes:
                    raise SourceError("TOO_LARGE")
                if as_bytes:
                    return body
                return body.decode("utf-8") if as_text else json.loads(body)
            except HTTPError as error:
                if (error.code == 429 or error.code >= 500) and attempt < retries:
                    ra = _retry_after(error.headers.get("Retry-After") if error.headers else None)
                    sleep(max(_jitter(0.5 * 2**attempt), ra))
                    continue
                raise SourceError(f"HTTP_{error.code}") from None
            except (URLError, OSError, TimeoutError):
                if attempt < retries:
                    sleep(_jitter(0.5 * 2**attempt))
                    continue
                raise SourceError("TRANSPORT_ERROR") from None
            except ValueError:  # JSON, or UTF-8 of a page
                raise SourceError("INVALID_JSON") from None
        raise SourceError("TRANSPORT_ERROR")

    get.pool = pool
    return get
