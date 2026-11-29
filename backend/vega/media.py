"""Copies of display images in S3, same rules as the previous pipeline's aws_assets.py (main).

Only images of the known providers are copied (PitchAPI CDN, Wikimedia Commons,
TheSports team and competition logos). A copy is a PNG, JPEG or WebP file of at
most 4 MB, recognised by its bytes (never by the announced type), stored once under
sources/v2/images/<sha256>.<ext>; CloudFront serves it at data/<key>, the pattern
the read API accepts. A failure is retried later (1 h, doubling, at most 30 days).
"""

from datetime import timedelta
import hashlib
import re
import struct
import time
from urllib.parse import urljoin, urlsplit
import urllib.error
import urllib.request

import urllib3

# The known providers' paths, and UEFA's club logos in their exact form only (VI-27: a club's crest
# from its own UEFA id, FAILURE_MODES.md §21). Read by Python and by PostgreSQL (`~`).
ALLOWED = (r"^https://(cdn\.pitchapi\.dev/|upload\.wikimedia\.org/wikipedia/commons/|img\.thesports\.com/football/(team|competition)/"
           r"|img\.uefa\.com/imgml/TP/teams/logos/70x70/[0-9]+\.png$)")


def allowed(url):
    """Whether the mirror may fetch this URL (no whitespace anywhere: Python's `$` also matches before a final
    newline, PostgreSQL's does not; §22)."""
    return isinstance(url, str) and re.search(r"\s", url) is None and re.match(ALLOWED, url) is not None
MAX_BYTES = 4 * 1024 * 1024
PREFIX = "sources/v2/images/"
OBJECT_PREFIX = "data/"
USER_AGENT = "VegaSport/2.0 (https://github.com/VegaInteligence/Vega-Sport)"
TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}


class MediaError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def sniff(body):
    """(extension, width, height) of a PNG, JPEG or WebP image; MediaError otherwise."""
    if body[:8] == b"\x89PNG\r\n\x1a\n" and body[12:16] == b"IHDR" and len(body) >= 24:
        width, height = struct.unpack(">II", body[16:24])
        return "png", width, height
    if body[:3] == b"\xff\xd8\xff":
        i = 2
        while i + 9 < len(body):
            if body[i] != 0xFF:
                i += 1
                continue
            marker = body[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7 or marker == 0xFF:
                i += 1 if marker == 0xFF else 2
                continue
            length = struct.unpack(">H", body[i + 2:i + 4])[0]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height, width = struct.unpack(">HH", body[i + 5:i + 9])
                return "jpg", width, height
            i += 2 + length
        return "jpg", None, None
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP" and len(body) >= 30:
        chunk = body[12:16]
        if chunk == b"VP8X":
            return "webp", 1 + int.from_bytes(body[24:27], "little"), 1 + int.from_bytes(body[27:30], "little")
        if chunk == b"VP8L" and body[20] == 0x2F:
            bits = int.from_bytes(body[21:25], "little")
            return "webp", 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)
        if chunk == b"VP8 " and body[23:26] == b"\x9d\x01\x2a":
            width, height = struct.unpack("<HH", body[26:30])
            return "webp", width & 0x3FFF, height & 0x3FFF
        return "webp", None, None
    raise MediaError("NOT_AN_IMAGE")


def _dimension(value):
    return value if value is not None and 0 < value <= 32767 else None


def downloader(*, timeout=20, commons_interval=0.3):
    """HTTPS GET of an allowed URL, at most MAX_BYTES, no redirect to another host;
    reuses pooled TLS connections via urllib3 (#163); Wikimedia requests are spaced as on main."""
    last = {}
    pool = urllib3.PoolManager(num_pools=8, maxsize=8, retries=False)

    def get(url):
        if not allowed(url):
            raise MediaError("SOURCE_NOT_ALLOWED")
        host = urlsplit(url).hostname
        if host == "upload.wikimedia.org":
            wait = max(0.0, commons_interval - (time.monotonic() - last.get(host, 0.0)))
            if wait > 0:
                time.sleep(wait)
            last[host] = time.monotonic()
        current = url
        for _ in range(6):
            resp = None
            fully_read = False
            try:
                resp = pool.request(
                    "GET",
                    current,
                    headers={"User-Agent": USER_AGENT},
                    timeout=timeout,
                    redirect=False,
                    preload_content=False,
                )
                status = resp.status
                location = resp.headers.get("Location")
                if status in (301, 302, 303, 307, 308) and location:
                    newurl = urljoin(current, location)
                    if (
                        urlsplit(newurl).scheme != "https"
                        or urlsplit(newurl).hostname != urlsplit(current).hostname
                        or not allowed(newurl)
                    ):
                        raise MediaError("REDIRECT_REFUSED")
                    current = newurl
                    continue
                if status >= 400:
                    raise MediaError(f"HTTP_{status}")
                body = resp.read(MAX_BYTES + 1)
                if len(body) > MAX_BYTES:
                    raise MediaError("TOO_LARGE")
                fully_read = True
                return body
            except MediaError:
                raise
            except (urllib3.exceptions.HTTPError, TimeoutError, OSError):
                raise MediaError("TRANSPORT_ERROR") from None
            finally:
                if resp is not None:
                    if not fully_read:
                        resp.close()
                        if getattr(resp, "_connection", None) is not None:
                            resp._connection.close()
                    resp.release_conn()
        raise MediaError("REDIRECT_REFUSED")

    get.pool = pool
    return get


def s3_writer(bucket, client=None):
    """put(key, body, content_type): idempotent, content-addressed, checked by MD5 & SHA-256 (#169 B4)."""
    import base64
    import boto3
    from botocore.exceptions import ClientError

    s3 = client or boto3.client("s3")

    def put(key, body, content_type):
        name = OBJECT_PREFIX + key
        sha256_digest = hashlib.sha256(body).digest()
        sha256_b64 = base64.b64encode(sha256_digest).decode("ascii")
        try:
            try:
                head = s3.head_object(Bucket=bucket, Key=name, ChecksumMode="ENABLED") or {}
            except TypeError:
                head = s3.head_object(Bucket=bucket, Key=name) or {}
            if head.get("ChecksumSHA256") is not None:
                if head.get("ChecksumSHA256") != sha256_b64 or head.get("ContentLength") not in (None, len(body)):
                    raise MediaError("STORAGE_CHECKSUM")
                return False
            # Pre-existing object without stored ChecksumSHA256: fall back to reading bytes back (§22).
            if hashlib.sha256(s3.get_object(Bucket=bucket, Key=name)["Body"].read()).digest() != sha256_digest:
                raise MediaError("STORAGE_CHECKSUM")
            return False
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") not in ("404", "NoSuchKey", "NotFound"):
                raise MediaError("STORAGE_ERROR") from None
        except Exception as error:
            if isinstance(error, MediaError):
                raise
            if "404" not in str(error) and "NotFound" not in str(error) and "NoSuchKey" not in str(error):
                raise
        md5 = hashlib.md5(body).digest()
        result = s3.put_object(
            Bucket=bucket, Key=name, Body=body, ContentType=content_type,
            ContentMD5=base64.b64encode(md5).decode(),
            ChecksumAlgorithm="SHA256",
            ChecksumSHA256=sha256_b64,
            CacheControl="public, max-age=31536000, immutable",
        )
        if result.get("ETag", "").strip('"') != md5.hex():
            raise MediaError("STORAGE_CHECKSUM")
        return True

    return put


def mirror(conn, get, put, now, *, limit=200):
    """Copy up to `limit` due images; returns {code: count} ("ok" for copies)."""
    rows = conn.execute(
        """SELECT a.id, a.source_url FROM core.assets a
           LEFT JOIN ops.asset_mirror m ON m.asset_id = a.id
           WHERE a.s3_key IS NULL AND a.source_url IS NOT NULL AND a.source_url ~ %s
             AND (m.asset_id IS NULL OR m.next_attempt_at <= %s)
           ORDER BY m.attempts NULLS FIRST, a.id LIMIT %s""",
        (ALLOWED, now, limit),
    ).fetchall()
    outcomes = {}
    for asset_id, url in rows:
        try:
            body = get(url)
            ext, width, height = sniff(body)
            digest = hashlib.sha256(body).digest()
            key = f"{PREFIX}{digest.hex()}.{ext}"
            put(key, body, TYPES[ext])
            with conn.transaction():
                conn.execute(
                    """UPDATE core.assets SET s3_key=%s, sha256=%s, content_type=%s, width=%s, height=%s, updated_at=now()
                       WHERE id=%s""",
                    (key, digest, TYPES[ext], _dimension(width), _dimension(height), asset_id),
                )
                conn.execute("DELETE FROM ops.asset_mirror WHERE asset_id=%s", (asset_id,))
            code = "ok"
        except MediaError as error:
            code = error.code
            with conn.transaction():
                conn.execute(
                    """INSERT INTO ops.asset_mirror(asset_id, attempts, next_attempt_at, error_code, updated_at)
                       VALUES (%s, 1, %s, %s, now())
                       ON CONFLICT (asset_id) DO UPDATE SET attempts = least(ops.asset_mirror.attempts + 1, 32000),
                         next_attempt_at = %s + least(interval '30 days', interval '1 hour' * power(2, ops.asset_mirror.attempts)),
                         error_code = EXCLUDED.error_code, updated_at = now()""",
                    (asset_id, now + timedelta(hours=1), code, now),
                )
        outcomes[code] = outcomes.get(code, 0) + 1
    return outcomes
