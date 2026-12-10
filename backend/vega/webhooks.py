"""PitchAPI webhook queue consumer (worker side) and endpoint management CLI.

The public Lambda (`vega-v2-live-webhook`) verifies HMAC-SHA256 signatures and writes
minimal deduplicated wake-up records (`event_id`, `event_type`, `match_key`) into DynamoDB
(`vega-v2-live-webhooks`, GSI `by_state`). The ECS worker drains pending records here and
accelerates the canonical `ops.fetch_jobs` (`summary` / `lineups`) + `ops.match_watch`
slots, preserving all existing normalization, provenance and calculation guarantees while
eliminating polling lag.

Management CLI (never prints secrets):
    python -m vega.webhooks event-types
    python -m vega.webhooks list
    python -m vega.webhooks register --url https://<lambda-url>/hooks/events --ssm-param /vega/v2/pitchapi-webhook-secret
    python -m vega.webhooks deliveries <endpoint_id>
    python -m vega.webhooks redeliver <endpoint_id> <delivery_id>
    python -m vega.webhooks rotate-secret <endpoint_id> --ssm-param /vega/v2/pitchapi-webhook-secret
    python -m vega.webhooks delete <endpoint_id>
"""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import jobs
from .pitchapi import API_KEY, BASE_URL

WEBHOOK_PRIORITY = 25
DEFAULT_EVENTS = ("match.finished", "match.lineups", "match.status")
MATCH_KEY_RE = re.compile(r"^m_[A-Za-z0-9]{6}$")
ENDPOINT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,80}$")
DELIVERY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,80}$")
BY_STATE_INDEX = "by_state"


def _now():
    return datetime.now(timezone.utc)


def _attr_str(item, key):
    val = item.get(key)
    if isinstance(val, dict):
        return val.get("S")
    return val if isinstance(val, str) else None


def _attr_int(item, key):
    val = item.get(key)
    if isinstance(val, dict) and "N" in val:
        try:
            return int(val["N"])
        except (TypeError, ValueError):
            return None
    return val if isinstance(val, int) and not isinstance(val, bool) else None


class DynamoWebhookQueue:
    """Reads pending wake-up items from DynamoDB `vega-v2-live-webhooks` (GSI `by_state`)."""

    def __init__(self, table_name, *, client=None, region=None):
        if not table_name:
            raise ValueError("table_name is required")
        self.table_name = table_name
        self._region = region or os.environ.get("AWS_REGION")
        self._client = client

    def _ddb(self):
        if self._client is None:
            import boto3

            self._client = boto3.client("dynamodb", region_name=self._region)
        return self._client

    def list_pending(self, limit=50):
        client = self._ddb()
        try:
            resp = client.query(
                TableName=self.table_name,
                IndexName=BY_STATE_INDEX,
                KeyConditionExpression="#s = :pending",
                ExpressionAttributeNames={"#s": "state"},
                ExpressionAttributeValues={":pending": {"S": "pending"}},
                ScanIndexForward=True,
                Limit=max(1, min(int(limit), 100)),
            )
        except Exception as err:
            code = (getattr(err, "response", None) or {}).get("Error", {}).get("Code")
            if code == "ResourceNotFoundException":
                return []
            raise
        items = []
        for raw in resp.get("Items") or []:
            event_id = _attr_str(raw, "event_id")
            event_type = _attr_str(raw, "event_type")
            match_key = _attr_str(raw, "match_key")
            if not event_id or not event_type:
                continue
            items.append(
                {
                    "event_id": event_id,
                    "event_type": event_type,
                    "match_key": match_key,
                    "created_at": _attr_str(raw, "created_at"),
                    "received_at": _attr_int(raw, "received_at"),
                }
            )
        return items

    def mark_done(self, event_id, *, outcome, now=None):
        instant = jobs._aware(now) if now is not None else _now()
        self._ddb().update_item(
            TableName=self.table_name,
            Key={"event_id": {"S": str(event_id)}},
            UpdateExpression="SET #s = :done, outcome = :outcome, processed_at = :ts",
            ExpressionAttributeNames={"#s": "state"},
            ExpressionAttributeValues={
                ":done": {"S": "done"},
                ":outcome": {"S": str(outcome)[:64]},
                ":ts": {"N": str(int(instant.timestamp() * 1000))},
            },
        )


def resolve_match_id(conn, match_key):
    """Map an opaque PitchAPI match key (`m_xxxxxx`) to `core.matches.id`, preferring current keys."""
    if not isinstance(match_key, str) or not MATCH_KEY_RE.fullmatch(match_key):
        return None
    row = conn.execute(
        """SELECT entity_id FROM core.provider_ids
           WHERE entity_type = 'match' AND provider = 'pitchapi' AND provider_key = %s
           ORDER BY is_current DESC, entity_id ASC
           LIMIT 1""",
        (match_key,),
    ).fetchone()
    return int(row[0]) if row else None


def process_event(conn, event, *, now=None):
    """Translate one verified webhook wake-up event into immediate worker queue priority.

    Caller owns transaction boundaries. Returns a short outcome tag.
    """
    instant = jobs._aware(now) if now is not None else _now()
    event_type = event.get("event_type")
    match_key = event.get("match_key")
    if event_type not in DEFAULT_EVENTS:
        return "ignored_type"
    match_id = resolve_match_id(conn, match_key)
    if match_id is None:
        return "unknown_match"

    if event_type in ("match.finished", "match.status"):
        conn.execute(
            """UPDATE ops.match_watch
               SET next_check_at = LEAST(COALESCE(next_check_at, %s), %s),
                   updated_at = %s
               WHERE match_id = %s AND state IN ('scheduled', 'waiting_final')""",
            (instant, instant, instant, match_id),
        )
        jobs.enqueue_or_accelerate(
            conn,
            "score",
            "summary",
            entity_type="match",
            entity_id=match_id,
            run_after=instant,
            priority=WEBHOOK_PRIORITY,
        )
        return "woke_summary"

    # match.lineups
    jobs.enqueue_or_accelerate(
        conn,
        "details",
        "lineups",
        entity_type="match",
        entity_id=match_id,
        run_after=instant,
        priority=WEBHOOK_PRIORITY,
    )
    return "woke_lineups"


def drain(conn, queue, *, now=None, limit=50):
    """Drain up to `limit` pending webhook events from `queue` into `ops.fetch_jobs`."""
    counts = Counter()
    pending = queue.list_pending(limit=limit)
    if not pending:
        return counts
    instant = jobs._aware(now) if now is not None else _now()
    for event in pending:
        with conn.transaction():
            outcome = process_event(conn, event, now=instant)
        queue.mark_done(event["event_id"], outcome=outcome, now=instant)
        counts[outcome] += 1
    return counts


# --- PitchAPI Webhook Endpoints Management API & CLI ------------------------------------------------------------------


class WebhookApiError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


class WebhookApiClient:
    """Thin HTTPS client for `/v1/webhook-endpoints*` (management plane only)."""

    def __init__(self, api_key, *, base_url=BASE_URL, timeout=15):
        if not api_key or not API_KEY.fullmatch(api_key):
            raise ValueError("valid PitchAPI key (pk_live_... or pk_test_...) required")
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._timeout = timeout

    def _request(self, method, path, body=None):
        headers = {
            "X-API-KEY": self._key,
            "Accept": "application/json",
            "User-Agent": "VegaSport-Webhooks/1",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = Request(self._base + path, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=self._timeout) as resp:
                raw = resp.read()
                if resp.status == 204 or not raw:
                    return None
                parsed = json.loads(raw.decode("utf-8"))
                return parsed.get("data", parsed)
        except HTTPError as err:
            detail = ""
            try:
                body_err = json.loads(err.read().decode("utf-8"))
                detail = body_err.get("error", {}).get("code") or body_err.get("error", {}).get("message") or str(err.reason)
            except Exception:
                detail = str(err.reason)
            raise WebhookApiError(err.code, detail) from None
        except URLError as err:
            raise WebhookApiError(0, str(err.reason)) from None

    def event_types(self):
        return self._request("GET", "/webhook-endpoints/event-types")

    def list(self):
        return self._request("GET", "/webhook-endpoints")

    def create(self, *, url, events=DEFAULT_EVENTS, description="Vega-Sport production webhook receiver"):
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError("webhook URL must start with https://")
        return self._request(
            "POST",
            "/webhook-endpoints",
            {"url": url, "events": list(events), "description": description},
        )

    def update(self, endpoint_id, **fields):
        if not ENDPOINT_ID_RE.fullmatch(endpoint_id or ""):
            raise ValueError("invalid endpoint_id")
        return self._request("PATCH", f"/webhook-endpoints/{endpoint_id}", fields)

    def delete(self, endpoint_id):
        if not ENDPOINT_ID_RE.fullmatch(endpoint_id or ""):
            raise ValueError("invalid endpoint_id")
        return self._request("DELETE", f"/webhook-endpoints/{endpoint_id}")

    def rotate_secret(self, endpoint_id):
        if not ENDPOINT_ID_RE.fullmatch(endpoint_id or ""):
            raise ValueError("invalid endpoint_id")
        return self._request("POST", f"/webhook-endpoints/{endpoint_id}/secret")

    def deliveries(self, endpoint_id):
        if not ENDPOINT_ID_RE.fullmatch(endpoint_id or ""):
            raise ValueError("invalid endpoint_id")
        return self._request("GET", f"/webhook-endpoints/{endpoint_id}/deliveries")

    def redeliver(self, endpoint_id, delivery_id):
        if not ENDPOINT_ID_RE.fullmatch(endpoint_id or "") or not DELIVERY_ID_RE.fullmatch(delivery_id or ""):
            raise ValueError("invalid endpoint_id or delivery_id")
        return self._request("POST", f"/webhook-endpoints/{endpoint_id}/deliveries/{delivery_id}/redeliver")


def _load_api_key(ssm_key_param=None, region=None):
    key = os.environ.get("PITCHAPI_API_KEY", "").strip()
    if key:
        return key
    if ssm_key_param:
        import boto3

        ssm = boto3.client("ssm", region_name=region or os.environ.get("AWS_REGION") or "us-east-2")
        return ssm.get_parameter(Name=ssm_key_param, WithDecryption=True)["Parameter"]["Value"].strip()
    raise RuntimeError("set PITCHAPI_API_KEY or pass --api-key-ssm /vega/v2/pitchapi-key")


def _put_ssm_secret(param_name, secret_value, *, region=None, keep_previous=False):
    import boto3

    ssm = boto3.client("ssm", region_name=region or os.environ.get("AWS_REGION") or "us-east-2")
    value = secret_value.strip()
    if keep_previous:
        try:
            prev = ssm.get_parameter(Name=param_name, WithDecryption=True)["Parameter"]["Value"].strip()
            existing = [s for s in re.split(r"[\s,]+", prev) if s and s != value]
            if existing:
                value = f"{value},{existing[0]}"
        except Exception as err:
            code = (getattr(err, "response", None) or {}).get("Error", {}).get("Code")
            if code != "ParameterNotFound":
                raise
    ssm.put_parameter(
        Name=param_name,
        Value=value,
        Type="SecureString",
        Overwrite=True,
        Description="PitchAPI webhook HMAC-SHA256 signing secret (managed by vega.webhooks)",
    )


def _redact_secret(obj):
    if isinstance(obj, dict):
        return {k: ("<stored>" if k == "secret" else _redact_secret(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_secret(v) for v in obj]
    return obj


def main(argv=None):
    parser = argparse.ArgumentParser(description="Manage PitchAPI webhook endpoints for Vega-Sport")
    parser.add_argument("--api-key-ssm", default="/vega/v2/pitchapi-key", help="SSM param fallback when PITCHAPI_API_KEY env is unset")
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-2"))
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("event-types")
    sub.add_parser("list")

    reg = sub.add_parser("register")
    reg.add_argument("--url", required=True)
    reg.add_argument("--events", default=",".join(DEFAULT_EVENTS))
    reg.add_argument("--description", default="Vega-Sport production webhook receiver")
    reg.add_argument("--ssm-param", default="/vega/v2/pitchapi-webhook-secret")

    rot = sub.add_parser("rotate-secret")
    rot.add_argument("endpoint_id")
    rot.add_argument("--ssm-param", default="/vega/v2/pitchapi-webhook-secret")
    rot.add_argument("--keep-previous", action="store_true", help="Keep previous secret alongside new one during rollout")

    deliv = sub.add_parser("deliveries")
    deliv.add_argument("endpoint_id")

    redel = sub.add_parser("redeliver")
    redel.add_argument("endpoint_id")
    redel.add_argument("delivery_id")

    upd = sub.add_parser("update")
    upd.add_argument("endpoint_id")
    upd.add_argument("--url")
    upd.add_argument("--events")
    upd.add_argument("--description")
    upd.add_argument("--active", choices=("true", "false"))

    rm = sub.add_parser("delete")
    rm.add_argument("endpoint_id")

    args = parser.parse_args(argv)
    api = WebhookApiClient(_load_api_key(args.api_key_ssm, region=args.region))

    if args.command == "event-types":
        print(json.dumps(api.event_types(), indent=2))
        return 0
    if args.command == "list":
        print(json.dumps(api.list(), indent=2))
        return 0
    if args.command == "register":
        events = [e.strip() for e in args.events.split(",") if e.strip()]
        listed = api.list()
        existing = listed.get("endpoints") if isinstance(listed, dict) else listed
        existing = existing if isinstance(existing, list) else []
        match = next((ep for ep in existing if ep.get("url") == args.url), None)
        if match:
            if not match.get("active") or sorted(match.get("events") or []) != sorted(events):
                updated = api.update(match["id"], events=events, active=True, description=args.description)
                print(json.dumps({"status": "updated_existing", "endpoint": _redact_secret(updated)}, indent=2))
            else:
                print(json.dumps({"status": "already_registered", "endpoint": _redact_secret(match)}, indent=2))
            return 0
        created = api.create(url=args.url, events=events, description=args.description)
        secret = (created or {}).get("secret", "")
        if not secret:
            raise RuntimeError("PitchAPI did not return signing secret on endpoint creation")
        _put_ssm_secret(args.ssm_param, secret, region=args.region, keep_previous=False)
        print(json.dumps({"status": "created", "ssm_param": args.ssm_param, "endpoint": _redact_secret(created)}, indent=2))
        return 0
    if args.command == "rotate-secret":
        rotated = api.rotate_secret(args.endpoint_id)
        secret = (rotated or {}).get("secret", "")
        if not secret:
            raise RuntimeError("PitchAPI did not return rotated signing secret")
        _put_ssm_secret(args.ssm_param, secret, region=args.region, keep_previous=args.keep_previous)
        print(json.dumps({"status": "rotated", "ssm_param": args.ssm_param, "endpoint_id": args.endpoint_id}, indent=2))
        return 0
    if args.command == "deliveries":
        print(json.dumps(api.deliveries(args.endpoint_id), indent=2))
        return 0
    if args.command == "redeliver":
        print(json.dumps(api.redeliver(args.endpoint_id, args.delivery_id), indent=2))
        return 0
    if args.command == "update":
        fields = {}
        if args.url:
            fields["url"] = args.url
        if args.events:
            fields["events"] = [e.strip() for e in args.events.split(",") if e.strip()]
        if args.description is not None:
            fields["description"] = args.description
        if args.active is not None:
            fields["active"] = args.active == "true"
        print(json.dumps(_redact_secret(api.update(args.endpoint_id, **fields)), indent=2))
        return 0
    if args.command == "delete":
        api.delete(args.endpoint_id)
        print(json.dumps({"status": "deleted", "endpoint_id": args.endpoint_id}, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
