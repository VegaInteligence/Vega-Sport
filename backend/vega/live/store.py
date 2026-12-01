"""The live store (doc "Store live": DynamoDB, on demand), never core.

Three tables (doc "Tables temporaires"), typed attributes, a revision and expires_at
(epoch seconds, DynamoDB's TTL attribute; reads filter on it, the deletion takes days):
- state  (match): match_id (core id), status, minute, minute_added, period, home_score,
  away_score, revision, updated_at, the core teams, the families core already has,
  freshness timestamps (last_contact_at, last_fetched_at, last_fresh_at, last_polled_at),
  and the match's lease (lease_owner, lease_until);
- events (match, seq): provider_event_id, revision, event_type, minute, minute_added,
  team_id, player_id, related_player_id, player_name, is_cancelled, received_at;
- team stats (match, team_id): possession_pct, total_shots, shots_on_target, corners,
  fouls, revision.
`match` is the public core id the site and the routes know (m_…).

Every fenced write commits in a single TransactWriteItems transaction guarded by a
ConditionCheck on `lease#ingestor` and `revision = :prev` on StateTable.
"""

from decimal import Decimal
import json

STATE, EVENTS, STATS = "state", "events", "stats"
INGESTOR = "lease#ingestor"  # the single ingestor's own lease, in the state table
QUOTA_PREFIX = "quota#utc#"  # durable UTC-day provider quota counters, in the state table
MAX_TX_ITEMS = 100
STAGE_CHUNK_SIZE = 90
MAX_ITEM_BYTES = 380 * 1024
MAX_TX_BYTES = int(3.5 * 1024 * 1024)


class LeaseLostError(RuntimeError):
    """Raised when a fenced write fails its INGESTOR lease or revision check."""


def _is_meta_key(key):
    return key == INGESTOR or (isinstance(key, str) and key.startswith(QUOTA_PREFIX))


def _plain(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, set):
        return sorted(_plain(v) for v in value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def _free(item, owner, now):
    return not item or item.get("lease_owner") in (None, owner) or item.get("lease_until", 0) < now


def _validate_round_items(state, events, stats):
    seen_events = set()
    for item in events:
        key = (item["match"], item["seq"])
        if key in seen_events:
            raise ValueError(f"duplicate event key {key}")
        seen_events.add(key)
    seen_stats = set()
    for item in stats:
        key = (item["match"], item["team_id"])
        if key in seen_stats:
            raise ValueError(f"duplicate stat key {key}")
        seen_stats.add(key)
    total = 0
    for item in (*events, *stats, state):
        size = len(json.dumps(item, default=str).encode("utf-8"))
        if size > MAX_ITEM_BYTES:
            raise ValueError(f"item exceeds {MAX_ITEM_BYTES} bytes ({size})")
        total += size
    return total


def _chunks(events, stats, *, has_fence):
    overhead = 2 if has_fence else 1
    if len(events) + len(stats) + overhead <= MAX_TX_ITEMS:
        return [(list(events), list(stats), False)]
    # Adversarial >95-event cold start: stage events in <=90-item transactions with staging=True,
    # clearing staging=False only on the final complete commit.
    out = []
    ev_list = list(events)
    idx = 0
    while idx < len(ev_list):
        remaining_ev = len(ev_list) - idx
        if remaining_ev + len(stats) + overhead <= MAX_TX_ITEMS:
            out.append((ev_list[idx:], list(stats), False))
            return out
        take = min(STAGE_CHUNK_SIZE, MAX_TX_ITEMS - overhead)
        out.append((ev_list[idx:idx + take], [], True))
        idx += take
    out.append(([], list(stats), False))
    return out


class MemoryStore:
    """The same interface in memory (tests, dry runs)."""

    def __init__(self):
        self.tables = {STATE: {}, EVENTS: {}, STATS: {}}

    def get_state(self, match):
        item = self.tables[STATE].get(match)
        return dict(item) if item else None

    def states(self):
        return [dict(v) for k, v in self.tables[STATE].items() if not _is_meta_key(k)]

    def _check_ingestor_lease(self, owner, now):
        ing = self.tables[STATE].get(INGESTOR)
        if not ing or ing.get("lease_owner") != owner or ing.get("lease_until", 0) < now:
            raise LeaseLostError("ingestor lease lost")

    def put_state(self, item, *, owner=None, now=None):
        if owner is not None:
            now_val = 0 if now is None else now
            self._check_ingestor_lease(owner, now_val)
            existing = self.tables[STATE].get(item["match"])
            if existing is not None and existing.get("expires_at", 0) > now_val:
                return False
        self.tables[STATE][item["match"]] = dict(item)
        return True

    def delete_scheduled_state(self, match, *, owner=None, revision=None, now=None):
        if owner is not None:
            self._check_ingestor_lease(owner, 0 if now is None else now)
        existing = self.tables[STATE].get(match)
        if existing is None or existing.get("status") != "scheduled":
            return False
        if revision is not None and existing.get("revision", 0) != revision:
            return False
        del self.tables[STATE][match]
        return True

    def events(self, match):
        return sorted((dict(v) for (m, _), v in self.tables[EVENTS].items() if m == match), key=lambda e: e["seq"])

    def stats(self, match):
        return sorted((dict(v) for (m, _), v in self.tables[STATS].items() if m == match), key=lambda s: s["team_id"])

    def write_round(self, state, events, stats, *, owner=None, prev_revision=None, now=None):
        _validate_round_items(state, events, stats)
        if owner is not None:
            now_val = 0 if now is None else now
            self._check_ingestor_lease(owner, now_val)
            existing = self.tables[STATE].get(state["match"])
            if existing is None:
                raise LeaseLostError("match state missing")
            if prev_revision is not None and existing.get("revision", 0) != prev_revision:
                raise LeaseLostError("match revision mismatch")
            if existing.get("lease_owner") is not None and existing.get("lease_owner") != owner:
                raise LeaseLostError("match lease owner mismatch")
        for ev_chunk, st_chunk, is_staging in _chunks(events, stats, has_fence=owner is not None):
            for item in ev_chunk:
                self.tables[EVENTS][(item["match"], item["seq"])] = dict(item)
            for item in st_chunk:
                self.tables[STATS][(item["match"], item["team_id"])] = dict(item)
            st_doc = dict(state)
            if is_staging:
                st_doc["staging"] = True
                if prev_revision is not None:
                    st_doc["revision"] = prev_revision
            elif "staging" in st_doc or len(events) > STAGE_CHUNK_SIZE:
                st_doc["staging"] = False
            self.tables[STATE][state["match"]] = st_doc

    def lease(self, match, owner, until, now):
        """Take or renew the lease of a match (or of the ingestor); False if another holds it."""
        item = self.tables[STATE].get(match)
        if match != INGESTOR and item is None:
            return False
        if not _free(item, owner, now):
            return False
        if item is None:
            item = self.tables[STATE][match] = {"match": match}
        item.update(lease_owner=owner, lease_until=until)
        return True

    def release_lease(self, match, owner):
        item = self.tables[STATE].get(match)
        if item is not None and item.get("lease_owner") == owner:
            item["lease_until"] = 0
            return True
        return False

    def set_expiry(self, match, expires_at, *, owner=None, now=None, events=None, stats=None):
        if owner is not None:
            self._check_ingestor_lease(owner, 0 if now is None else now)
        # Child-first idempotent propagation.
        for key, item in self.tables[EVENTS].items():
            if key[0] == match:
                item["expires_at"] = expires_at
        for key, item in self.tables[STATS].items():
            if key[0] == match:
                item["expires_at"] = expires_at
        st = self.tables[STATE].get(match)
        if st is not None:
            st["expires_at"] = expires_at
            st["children_expires_at"] = expires_at

    def get_daily_quota(self, utc_day):
        return self.get_state(f"{QUOTA_PREFIX}{utc_day}")

    def consume_daily_quota(self, utc_day, budget, *, now, reserve=0):
        key = f"{QUOTA_PREFIX}{utc_day}"
        item = self.tables[STATE].get(key)
        if item is not None:
            rem = item.get("provider_remaining")
            reset_at = item.get("provider_reset_at") or 0
            if rem is not None and rem <= reserve and reset_at > now:
                return False, dict(item)
        if budget <= 0:
            return True, dict(item) if item else {"match": key, "live_calls": 0}
        if item is None:
            item = self.tables[STATE][key] = {"match": key, "live_calls": 0, "expires_at": int(now + 48 * 3600)}
        if item.get("live_calls", 0) >= budget:
            return False, dict(item)
        item["live_calls"] = item.get("live_calls", 0) + 1
        item["expires_at"] = int(now + 48 * 3600)
        return True, dict(item)

    def record_provider_quota(self, utc_day, *, remaining, reset_at, limit=None, now):
        key = f"{QUOTA_PREFIX}{utc_day}"
        item = self.tables[STATE].setdefault(key, {"match": key, "live_calls": 0})
        if remaining is not None:
            item["provider_remaining"] = int(remaining)
        if reset_at is not None:
            item["provider_reset_at"] = int(reset_at)
        if limit is not None:
            item["provider_limit"] = int(limit)
        item["expires_at"] = int(now + 48 * 3600)
        return dict(item)


class DynamoStore:
    """The live tables in DynamoDB (infra/aws/live.yaml)."""

    def __init__(self, names, client=None):
        import boto3
        from botocore.config import Config
        from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

        self.names = names  # {"state": table, "events": table, "stats": table}
        self.client = client or boto3.client(
            "dynamodb",
            config=Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 2}),
        )
        self._to, self._from = TypeSerializer(), TypeDeserializer()

    def _item(self, item):
        return {k: self._to.serialize(Decimal(str(v)) if isinstance(v, float) else v) for k, v in item.items() if v is not None}

    def _plain(self, item):
        return _plain({k: self._from.deserialize(v) for k, v in item.items()})

    def _ingestor_check(self, owner, now):
        return {
            "ConditionCheck": {
                "TableName": self.names[STATE],
                "Key": {"match": {"S": INGESTOR}},
                "ConditionExpression": "lease_owner = :o AND lease_until >= :n",
                "ExpressionAttributeValues": {":o": {"S": owner}, ":n": {"N": str(int(now))}},
            }
        }

    def _query(self, table, match):
        items, start = [], None
        while True:
            args = {"TableName": self.names[table], "KeyConditionExpression": "#m = :m", "ConsistentRead": True,
                    "ExpressionAttributeNames": {"#m": "match"}, "ExpressionAttributeValues": {":m": {"S": match}}}
            if start:
                args["ExclusiveStartKey"] = start
            page = self.client.query(**args)
            items += [self._plain(i) for i in page.get("Items", [])]
            start = page.get("LastEvaluatedKey")
            if not start:
                return items

    def get_state(self, match):
        item = self.client.get_item(TableName=self.names[STATE], Key={"match": {"S": match}}, ConsistentRead=True).get("Item")
        return self._plain(item) if item else None

    def states(self):
        items, start = [], None
        while True:
            args = {"TableName": self.names[STATE], "ConsistentRead": True}
            if start:
                args["ExclusiveStartKey"] = start
            page = self.client.scan(**args)
            items += [self._plain(i) for i in page.get("Items", [])]
            start = page.get("LastEvaluatedKey")
            if not start:
                return [i for i in items if not _is_meta_key(i.get("match"))]

    def put_state(self, item, *, owner=None, now=None):
        if owner is None:
            self.client.put_item(TableName=self.names[STATE], Item=self._item(item))
            return True
        from botocore.exceptions import ClientError

        now_int = int(0 if now is None else now)
        tx = [
            self._ingestor_check(owner, now_int),
            {
                "Put": {
                    "TableName": self.names[STATE],
                    "Item": self._item(item),
                    "ConditionExpression": "attribute_not_exists(#m) OR expires_at <= :n",
                    "ExpressionAttributeNames": {"#m": "match"},
                    "ExpressionAttributeValues": {":n": {"N": str(now_int)}},
                }
            },
        ]
        try:
            self.client.transact_write_items(TransactItems=tx)
            return True
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                reasons = error.response.get("CancellationReasons") or []
                if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                    raise LeaseLostError("ingestor lease lost") from None
                return False
            raise

    def delete_scheduled_state(self, match, *, owner=None, revision=None, now=None):
        from botocore.exceptions import ClientError

        cond = "#s = :sched"
        names = {"#s": "status"}
        vals = {":sched": {"S": "scheduled"}}
        if revision is not None:
            cond += " AND revision = :rev"
            vals[":rev"] = {"N": str(int(revision))}
        delete_op = {
            "Delete": {
                "TableName": self.names[STATE],
                "Key": {"match": {"S": match}},
                "ConditionExpression": cond,
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": vals,
            }
        }
        try:
            if owner is not None:
                tx = [self._ingestor_check(owner, 0 if now is None else now), delete_op]
                self.client.transact_write_items(TransactItems=tx)
            else:
                self.client.delete_item(
                    TableName=self.names[STATE],
                    Key={"match": {"S": match}},
                    ConditionExpression=cond,
                    ExpressionAttributeNames=names,
                    ExpressionAttributeValues=vals,
                )
            return True
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if code == "TransactionCanceledException":
                reasons = error.response.get("CancellationReasons") or []
                if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                    raise LeaseLostError("ingestor lease lost") from None
                return False
            if code == "ConditionalCheckFailedException":
                return False
            raise

    def events(self, match):
        return sorted(self._query(EVENTS, match), key=lambda e: e["seq"])

    def stats(self, match):
        return sorted(self._query(STATS, match), key=lambda s: s["team_id"])

    def write_round(self, state, events, stats, *, owner=None, prev_revision=None, now=None):
        from botocore.exceptions import ClientError

        total_bytes = _validate_round_items(state, events, stats)
        if total_bytes > MAX_TX_BYTES and len(events) + len(stats) <= STAGE_CHUNK_SIZE:
            raise ValueError(f"transaction exceeds {MAX_TX_BYTES} bytes ({total_bytes})")
        has_fence = owner is not None
        now_int = int(0 if now is None else now)
        chunks = _chunks(events, stats, has_fence=has_fence)
        staged_mode = len(chunks) > 1
        for ev_chunk, st_chunk, is_staging in chunks:
            tx = []
            if has_fence:
                tx.append(self._ingestor_check(owner, now_int))
            tx += [{"Put": {"TableName": self.names[EVENTS], "Item": self._item(e)}} for e in ev_chunk]
            tx += [{"Put": {"TableName": self.names[STATS], "Item": self._item(s)}} for s in st_chunk]
            st_doc = dict(state)
            if is_staging:
                st_doc["staging"] = True
                if prev_revision is not None:
                    st_doc["revision"] = prev_revision
            elif staged_mode or "staging" in st_doc:
                st_doc["staging"] = False
            state_put = {"TableName": self.names[STATE], "Item": self._item(st_doc)}
            if has_fence:
                cond_parts = ["attribute_exists(#m)"]
                attr_names = {"#m": "match"}
                attr_vals = {}
                if prev_revision is not None:
                    cond_parts.append("revision = :prev")
                    attr_vals[":prev"] = {"N": str(int(prev_revision))}
                cond_parts.append("(attribute_not_exists(lease_owner) OR lease_owner = :o)")
                attr_vals[":o"] = {"S": owner}
                state_put["ConditionExpression"] = " AND ".join(cond_parts)
                state_put["ExpressionAttributeNames"] = attr_names
                state_put["ExpressionAttributeValues"] = attr_vals
            tx.append({"Put": state_put})
            assert len(tx) <= MAX_TX_ITEMS
            try:
                self.client.transact_write_items(TransactItems=tx)
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                    raise LeaseLostError("fenced transaction canceled") from None
                raise

    def lease(self, match, owner, until, now):
        from botocore.exceptions import ClientError

        cond = "attribute_not_exists(lease_owner) OR lease_owner = :o OR lease_until < :n"
        args = {
            "TableName": self.names[STATE],
            "Key": {"match": {"S": match}},
            "UpdateExpression": "SET lease_owner = :o, lease_until = :u",
            "ConditionExpression": cond,
            "ExpressionAttributeValues": {":o": {"S": owner}, ":u": {"N": str(int(until))}, ":n": {"N": str(int(now))}},
        }
        if match != INGESTOR:
            args["ConditionExpression"] = f"attribute_exists(#m) AND ({cond})"
            args["ExpressionAttributeNames"] = {"#m": "match"}
        try:
            self.client.update_item(**args)
            return True
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def release_lease(self, match, owner):
        from botocore.exceptions import ClientError

        try:
            self.client.update_item(
                TableName=self.names[STATE],
                Key={"match": {"S": match}},
                UpdateExpression="SET lease_until = :z",
                ConditionExpression="lease_owner = :o",
                ExpressionAttributeValues={":o": {"S": owner}, ":z": {"N": "0"}},
            )
            return True
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def set_expiry(self, match, expires_at, *, owner=None, now=None, events=None, stats=None):
        from botocore.exceptions import ClientError

        exp_val = {"N": str(int(expires_at))}
        ev_items = events if events is not None else self.events(match)
        st_items = stats if stats is not None else self.stats(match)
        child_keys = [(EVENTS, {"match": {"S": match}, "seq": {"N": str(e["seq"])}}) for e in ev_items]
        child_keys += [(STATS, {"match": {"S": match}, "team_id": {"S": s["team_id"]}}) for s in st_items]
        # 1. Update children FIRST with attribute_exists(#m) so deleted items are never recreated as ghosts.
        for table, key in child_keys:
            try:
                self.client.update_item(
                    TableName=self.names[table],
                    Key=key,
                    UpdateExpression="SET expires_at = :e",
                    ConditionExpression="attribute_exists(#m)",
                    ExpressionAttributeNames={"#m": "match"},
                    ExpressionAttributeValues={":e": exp_val},
                )
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                    continue
                raise
        # 2. Update StateTable LAST (marking children_expires_at = expires_at), fenced on INGESTOR when owner set.
        if owner is not None:
            now_int = int(0 if now is None else now)
            tx = [
                self._ingestor_check(owner, now_int),
                {
                    "Update": {
                        "TableName": self.names[STATE],
                        "Key": {"match": {"S": match}},
                        "UpdateExpression": "SET expires_at = :e, children_expires_at = :e",
                        "ConditionExpression": "attribute_exists(#m)",
                        "ExpressionAttributeNames": {"#m": "match"},
                        "ExpressionAttributeValues": {":e": exp_val},
                    }
                },
            ]
            try:
                self.client.transact_write_items(TransactItems=tx)
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                    reasons = error.response.get("CancellationReasons") or []
                    if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                        raise LeaseLostError("ingestor lease lost") from None
                    return
                raise
        else:
            try:
                self.client.update_item(
                    TableName=self.names[STATE],
                    Key={"match": {"S": match}},
                    UpdateExpression="SET expires_at = :e, children_expires_at = :e",
                    ConditionExpression="attribute_exists(#m)",
                    ExpressionAttributeNames={"#m": "match"},
                    ExpressionAttributeValues={":e": exp_val},
                )
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                    return
                raise

    def get_daily_quota(self, utc_day):
        return self.get_state(f"{QUOTA_PREFIX}{utc_day}")

    def consume_daily_quota(self, utc_day, budget, *, now, reserve=0):
        from botocore.exceptions import ClientError

        key = f"{QUOTA_PREFIX}{utc_day}"
        existing = self.get_state(key)
        if existing is not None:
            rem = existing.get("provider_remaining")
            reset_at = existing.get("provider_reset_at") or 0
            if rem is not None and rem <= reserve and reset_at > now:
                return False, existing
        if budget <= 0:
            return True, existing or {"match": key, "live_calls": 0}
        try:
            res = self.client.update_item(
                TableName=self.names[STATE],
                Key={"match": {"S": key}},
                UpdateExpression="ADD live_calls :one SET expires_at = :ttl",
                ConditionExpression="attribute_not_exists(live_calls) OR live_calls < :budget",
                ExpressionAttributeValues={
                    ":one": {"N": "1"},
                    ":budget": {"N": str(int(budget))},
                    ":ttl": {"N": str(int(now + 48 * 3600))},
                },
                ReturnValues="ALL_NEW",
            )
            return True, self._plain(res.get("Attributes", {}))
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False, self.get_state(key) or {"match": key, "live_calls": budget}
            raise

    def record_provider_quota(self, utc_day, *, remaining, reset_at, limit=None, now):
        key = f"{QUOTA_PREFIX}{utc_day}"
        sets = ["expires_at = :ttl"]
        vals = {":ttl": {"N": str(int(now + 48 * 3600))}}
        if remaining is not None:
            sets.append("provider_remaining = :rem")
            vals[":rem"] = {"N": str(int(remaining))}
        if reset_at is not None:
            sets.append("provider_reset_at = :rst")
            vals[":rst"] = {"N": str(int(reset_at))}
        if limit is not None:
            sets.append("provider_limit = :lim")
            vals[":lim"] = {"N": str(int(limit))}
        res = self.client.update_item(
            TableName=self.names[STATE],
            Key={"match": {"S": key}},
            UpdateExpression="SET " + ", ".join(sets),
            ExpressionAttributeValues=vals,
            ReturnValues="ALL_NEW",
        )
        return self._plain(res.get("Attributes", {}))
