"""The live store (doc "Live", "Tables temporaires": typed attributes, the
core ids once linked, a revision on everything).

Three tables (doc "Tables temporaires"), typed attributes, a revision and expires_at
(epoch seconds, DynamoDB's TTL attribute; reads filter on it, the deletion takes days):
- state  (match): match_id (core id), status, minute, minute_added, period, home_score,
  away_score, revision, generation, updated_at, the core teams, the families core already
  has, freshness timestamps (last_contact_at, last_fetched_at, last_fresh_at,
  last_polled_at, unconfirmed_fresh_since), unresolved_score_drop, and the match's lease
  (lease_owner, lease_until);
- events (match, seq): provider_event_id, revision, generation, event_type, minute,
  minute_added, team_id, player_id, related_player_id, player_name, is_cancelled,
  removed, received_at;
- team stats (match, team_id): possession_pct, total_shots, shots_on_target, corners,
  fouls, revision, generation.
`match` is the public core id the site and the routes know (m_…).

Every fenced write commits in a single TransactWriteItems transaction guarded by a
ConditionCheck on `lease#ingestor` and `revision = :prev` on StateTable.
"""

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import math
import sys
import threading
import time

_UNSET = object()
_STDOUT_LOCK = threading.Lock()


def safe_log(message):
    """Atomic line-buffered stdout logger serialized across main & worker threads (PL-60)."""
    line = f"{message}\n"
    with _STDOUT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def _parse_iso_ts(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None

STATE, EVENTS, STATS = "state", "events", "stats"
INGESTOR = "lease#ingestor"  # the single ingestor's own lease, in the state table
QUOTA_PREFIX = "quota#utc#"  # durable UTC-day provider quota counters, in the state table
QUOTA_ACCOUNT_KEY = "quota#account"  # account-wide monotonic embargo across UTC midnight & restarts
BACKUP_PREFIX = "backup#"  # immutable committed-generation child backup partition during staged writes (Astra P1-01)
ROLLOVER_READY_KEY = f"{BACKUP_PREFIX}rollover#ready"  # successor rollover readiness signal; backup# prefix keeps rolling-upgrade compat with ff8d886c (R5-P1-1)
ROLLOVER_CLAIM_STALE_SECONDS = 90.0  # claimed sentinel expires after LEASE (60s) + 30s margin if claiming incumbent dies (R7-P1-4)
HANDOFF_AUDIT_PREFIX = "audit#handoff#"  # durable per-day discovery->comparison funnel totals (Track A P1-4 / F10)
HANDOFF_AUDIT_TTL_SECONDS = 30 * 86400
VIEW_PREFIX = f"{BACKUP_PREFIX}view#"  # TTL-expiring viewer-demand sentinels; backup# prefix keeps rolling-upgrade compat with origin/main (R5-P1-1 / P1-1)
VIEW_TTL_SECONDS = 120
MAX_TX_ITEMS = 100
STAGE_CHUNK_SIZE = 90
MAX_ITEM_BYTES = 380 * 1024
MAX_TX_BYTES = int(3.5 * 1024 * 1024)
WATERMARK_FIELDS = frozenset((
    "last_polled_at",
    "last_stream_open_at",  # fenced dispatch of a push-stream open (its own restart-safe 10 s floor, GH #360)
    "last_contact_at",
    "last_live_contact_at",
    "last_fetched_at",
    "last_fresh_at",
    "unconfirmed_fresh_since",
    "unresolved_score_drop",
    "core_status",
))
_MONOTONIC_WATERMARK_FIELDS = frozenset((
    "last_polled_at",
    "last_stream_open_at",
    "last_contact_at",
    "last_live_contact_at",
    "last_fetched_at",
    "last_fresh_at",
))


class LeaseLostError(RuntimeError):
    """Raised strictly when a fenced write fails the global lease#ingestor ownership check."""


class MatchFenceError(RuntimeError):
    """Raised when a per-match lease owner, revision, or staging fence fails (non-fatal to the ingestor process)."""


def _strip_ephemeral(item):
    """Strip ephemeral in-memory fields (detail_viewed_at) before persisting any match-parent row (P2-3)."""
    if isinstance(item, dict) and "detail_viewed_at" in item:
        return {k: v for k, v in item.items() if k != "detail_viewed_at"}
    return item


def _is_meta_key(key):
    return (
        key == INGESTOR
        or key == ROLLOVER_READY_KEY
        or key == "rollover#ready"
        or key == QUOTA_ACCOUNT_KEY
        or (
            isinstance(key, str)
            and (
                key.startswith(QUOTA_PREFIX)
                or key.startswith(BACKUP_PREFIX)
                or key.startswith(HANDOFF_AUDIT_PREFIX)
                or key.startswith(VIEW_PREFIX)
                or key.startswith("view#")
            )
        )
    )


def _utc_day_end_ts(utc_day):
    try:
        dt = datetime.strptime(utc_day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return dt.timestamp() + 86400.0
    except (TypeError, ValueError):
        return 0.0


def _quota_block_until(utc_day, item):
    """Effective quota block deadline: min(provider_reset_at or UTC day end, provider_remaining_until) (R10-P1-1)."""
    raw_reset = item.get("provider_reset_at")
    reset_at = _utc_day_end_ts(utc_day) if raw_reset is None else float(raw_reset)
    raw_rem_until = item.get("provider_remaining_until")
    if isinstance(raw_rem_until, (int, float)) and not isinstance(raw_rem_until, bool):
        return min(reset_at, float(raw_rem_until))
    return reset_at


def _merge_handoff_funnel_doc(
    existing,
    key,
    provider,
    utc_day,
    match,
    *,
    eligible,
    compared,
    matched,
    mismatched,
    skipped_reasons,
    mismatch_count,
    resolved_count,
    now,
    check_seq=None,
    resolved_by_seq=None,
):
    prev = dict(existing) if isinstance(existing, dict) else {}
    by_match = dict(prev.get("by_match") or {})
    prev_entry = by_match.get(match) if isinstance(by_match.get(match), dict) else {}
    prev_seq = int(prev_entry.get("check_seq", 0) or 0)
    # Preserve cumulative resolved_count across successive checks without double-counting retries (PL-54).
    if isinstance(resolved_by_seq, dict) and resolved_by_seq:
        delta_resolved = sum(int(cnt or 0) for seq_k, cnt in resolved_by_seq.items() if int(seq_k) > prev_seq)
        seq_values = [prev_seq, *(int(seq_k) for seq_k in resolved_by_seq.keys())]
        if check_seq is not None:
            seq_values.append(int(check_seq))
        next_seq = max(seq_values)
    elif check_seq is not None:
        cur_seq = int(check_seq)
        delta_resolved = 0 if cur_seq <= prev_seq else int(resolved_count or 0)
        next_seq = max(prev_seq, cur_seq)
    else:
        delta_resolved = int(resolved_count or 0)
        next_seq = prev_seq
    cum_resolved = int(prev_entry.get("resolved_count", 0) or 0) + delta_resolved
    entry = {
        "eligible": bool(eligible),
        "compared": bool(compared),
        "matched": bool(matched),
        "mismatched": bool(mismatched),
        "skipped_reasons": list(skipped_reasons or ()),
        "mismatch_count": int(mismatch_count or 0),
        "resolved_count": cum_resolved,
        "at": int(now),
    }
    if next_seq > 0:
        entry["check_seq"] = next_seq
    by_match[match] = entry
    # Bound by_match size safely well under DynamoDB's 380 KB item cap (drop oldest matches if ever > 1500/day).
    if len(by_match) > 1500:
        oldest = sorted(by_match.items(), key=lambda kv: int(kv[1].get("at", 0)))[: len(by_match) - 1500]
        for old_k, _ in oldest:
            by_match.pop(old_k, None)
    skip_totals = {}
    elig_n = comp_n = match_n = mism_n = tot_mism = tot_res = 0
    for entry in by_match.values():
        if entry.get("eligible"):
            elig_n += 1
        if entry.get("compared"):
            comp_n += 1
        if entry.get("matched"):
            match_n += 1
        if entry.get("mismatched"):
            mism_n += 1
        tot_mism += int(entry.get("mismatch_count", 0) or 0)
        tot_res += int(entry.get("resolved_count", 0) or 0)
        for reason in entry.get("skipped_reasons") or ():
            skip_totals[reason] = skip_totals.get(reason, 0) + 1
    return {
        "match": key,
        "provider": provider,
        "utc_day": utc_day,
        "audit_rev": int(prev.get("audit_rev", 0) or 0) + 1,
        "eligible": elig_n,
        "compared": comp_n,
        "matched": match_n,
        "mismatched": mism_n,
        "skipped_reasons": skip_totals,
        "total_mismatches": tot_mism,
        "total_resolved": tot_res,
        "by_match": by_match,
        "updated_at": int(now),
        "expires_at": int(now + HANDOFF_AUDIT_TTL_SECONDS),
    }


def _is_conflict_only_cancel(error):
    """True when DynamoDB rejected a transaction strictly due to TransactionConflict (safe to retry boundedly)."""
    code = error.response.get("Error", {}).get("Code")
    if code == "TransactionConflictException":
        return True
    if code == "TransactionCanceledException":
        reasons = error.response.get("CancellationReasons") or []
        non_none = [r.get("Code") for r in reasons if r.get("Code") not in (None, "None")]
        return bool(non_none) and all(c == "TransactionConflict" for c in non_none)
    return False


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


def _ddb_value(value):
    """Recursively normalize Python floats to Decimal for boto3 DynamoDB TypeSerializer (PR #375 Codex P1)."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _ddb_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_ddb_value(v) for v in value]
    if isinstance(value, set):
        return {_ddb_value(v) for v in value}
    return value


def _free(item, owner, now):
    return not item or item.get("lease_owner") in (None, owner) or item.get("lease_until", 0) < now


def _item_bytes(item):
    return len(json.dumps(item, default=str).encode("utf-8"))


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
        size = _item_bytes(item)
        if size > MAX_ITEM_BYTES:
            raise ValueError(f"item exceeds {MAX_ITEM_BYTES} bytes ({size})")
        total += size
    return total


def _chunks(state, events, stats, *, has_fence):
    """Split (events, stats) into transactions honoring BOTH <= MAX_TX_ITEMS and <= MAX_TX_BYTES."""
    overhead_items = 2 if has_fence else 1
    state_bytes = _item_bytes(state) + (512 if has_fence else 0)
    ev_list = list(events)
    st_list = list(stats)
    ev_sizes = [_item_bytes(e) for e in ev_list]
    st_sizes = [_item_bytes(s) for s in st_list]
    total_items = len(ev_list) + len(st_list) + overhead_items
    total_bytes = state_bytes + sum(ev_sizes) + sum(st_sizes)
    if total_items <= MAX_TX_ITEMS and total_bytes <= MAX_TX_BYTES:
        return [(ev_list, st_list, False)]

    # Multi-chunk staged write: pack children respecting BOTH item count (<= STAGE_CHUNK_SIZE)
    # and serialized byte budget (<= MAX_TX_BYTES), clearing staging=False ONLY on the final chunk.
    max_children = min(STAGE_CHUNK_SIZE, MAX_TX_ITEMS - overhead_items)
    combined = [("e", item, sz) for item, sz in zip(ev_list, ev_sizes)] + [
        ("s", item, sz) for item, sz in zip(st_list, st_sizes)
    ]
    out = []
    idx = 0
    while idx < len(combined):
        chunk_ev, chunk_st = [], []
        chunk_bytes = state_bytes
        while idx < len(combined) and (len(chunk_ev) + len(chunk_st)) < max_children:
            kind, item, sz = combined[idx]
            if (len(chunk_ev) + len(chunk_st)) > 0 and (chunk_bytes + sz) > MAX_TX_BYTES:
                break
            if (chunk_bytes + sz) > MAX_TX_BYTES:
                raise ValueError(f"single transaction exceeds {MAX_TX_BYTES} bytes ({chunk_bytes + sz})")
            if kind == "e":
                chunk_ev.append(item)
            else:
                chunk_st.append(item)
            chunk_bytes += sz
            idx += 1
        is_staging = idx < len(combined)
        out.append((chunk_ev, chunk_st, is_staging))
    if not out:
        return [([], [], False)]
    return out


def needs_staging(state, events, stats, *, has_fence):
    """Return True when writing (state, events, stats) requires multi-chunk staged transactions."""
    return len(_chunks(state, events, stats, has_fence=has_fence)) > 1


def _staging_manifest(events, stats):
    """Deterministic manifest identifying every staged child key, generation, and revision."""
    h = hashlib.sha256()
    entries = sorted(
        [("e", str(e["seq"]), int(e.get("generation", 0)), int(e.get("revision", 0))) for e in events]
        + [("s", str(s["team_id"]), int(s.get("generation", 0)), int(s.get("revision", 0))) for s in stats]
    )
    for kind, key, gen, rev in entries:
        h.update(f"{kind}:{key}:{gen}:{rev}\n".encode("utf-8"))
    return h.hexdigest()[:32]


def _staging_parent(state, prev_state, prev_revision, staging_gen, total_chunks, manifest, completed_chunks, staging_backup_key=None):
    """Build intermediate staging StateTable item preserving OLD generation/revision/status/freshness/terminal flags."""
    if prev_state is not None:
        doc = dict(_strip_ephemeral(prev_state))
    else:
        safe_keys = (
            "match", "match_id", "provider", "provider_match", "home_name", "away_name",
            "home_key", "away_key", "home_team", "away_team", "home_canon_id", "away_canon_id",
            "core_source", "is_neutral", "kickoff_at", "core_families", "expires_at",
            "children_expires_at", "lease_owner", "lease_until", "generation", "next_seq",
            "staging_backup_key",
        )
        doc = {k: state[k] for k in safe_keys if k in state}
        doc.setdefault("status", "scheduled")
    if prev_revision is not None:
        doc["revision"] = prev_revision
    elif "revision" not in doc:
        doc["revision"] = 0
    doc["staging"] = True
    doc["staging_generation"] = int(staging_gen)
    doc["staging_manifest"] = manifest
    doc["staging_chunks"] = int(total_chunks)
    doc["staging_completed_chunks"] = int(completed_chunks)
    if staging_backup_key:
        doc["staging_backup_key"] = staging_backup_key
    return doc


def _classify_tx_cancel(error, *, lease_index=0, cond_index=None, match_fence_index=None, state_fence=False):
    """Inspect DynamoDB TransactionCanceledException CancellationReasons accurately.

    - ConditionalCheckFailed on INGESTOR lease (`lease_index`) -> raises LeaseLostError (global exit 0).
    - ConditionalCheckFailed on match state fence (`match_fence_index` or `state_fence`) -> raises MatchFenceError.
    - ConditionalCheckFailed on expected conditional item (`cond_index`) -> returns 'condition_failed'.
    - Throttling / TransactionConflict / other transient reasons -> RE-RAISES original ClientError!
    """
    reasons = error.response.get("CancellationReasons") or []
    codes = [r.get("Code") for r in reasons]
    if lease_index is not None and lease_index < len(codes) and codes[lease_index] == "ConditionalCheckFailed":
        raise LeaseLostError("ingestor lease lost") from None
    if match_fence_index is not None and match_fence_index < len(codes) and codes[match_fence_index] == "ConditionalCheckFailed":
        raise MatchFenceError("match fence failed") from None
    if cond_index is not None and cond_index < len(codes) and codes[cond_index] == "ConditionalCheckFailed":
        return "condition_failed"
    if state_fence and any(c == "ConditionalCheckFailed" for c in codes):
        raise MatchFenceError("fenced state condition failed") from None
    raise error


class MemoryStore:
    """The same interface in memory (tests, dry runs)."""

    def __init__(self):
        self.tables = {STATE: {}, EVENTS: {}, STATS: {}}
        self.last_prior_lease = None

    def get_state(self, match):
        item = self.tables[STATE].get(match)
        return dict(item) if item else None

    def states(self):
        return [dict(v) for k, v in self.tables[STATE].items() if not _is_meta_key(k)]

    def touch_detail_view(self, match, *, now=None, ttl_seconds=VIEW_TTL_SECONDS):
        ts = time.time() if now is None else float(now)
        key = f"{VIEW_PREFIX}{match}"
        self.tables[STATE][key] = {
            "match": key,
            "target": match,
            "detail_viewed_at": int(ts),
            "expires_at": int(ts) + int(ttl_seconds),
        }
        return True

    def detail_views(self, *, now=None, matches=None):
        now_ts = time.time() if now is None else float(now)
        out = {}
        allowed = None if matches is None else set(m for m in matches if isinstance(m, str) and m)
        if allowed is not None and not allowed:
            return out
        for k, v in self.tables[STATE].items():
            if not (isinstance(k, str) and k.startswith(VIEW_PREFIX)):
                continue
            if (v.get("expires_at") or 0) <= now_ts:
                continue
            target = v.get("target") or k[len(VIEW_PREFIX):]
            if allowed is not None and target not in allowed:
                continue
            viewed_at = v.get("detail_viewed_at")
            if target and isinstance(viewed_at, (int, float)) and not isinstance(viewed_at, bool):
                out[target] = float(viewed_at)
        return out

    def states_and_views(self, *, now=None):
        return self.states(), self.detail_views(now=now)

    def _check_ingestor_lease(self, owner, now):
        ing = self.tables[STATE].get(INGESTOR)
        if not ing or ing.get("lease_owner") != owner or ing.get("lease_until", 0) < now:
            raise LeaseLostError("ingestor lease lost")

    def put_state(self, item, *, owner=None, now=None):
        item = _strip_ephemeral(item)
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

    def delete_unplayed_abandoned_state(self, match, *, owner=None, revision=None, now=None):
        """Conditionally remove a finalized, scoreless abandoned row when core returns to active/scheduled (PL-82)."""
        if owner is not None:
            self._check_ingestor_lease(owner, 0 if now is None else now)
        existing = self.tables[STATE].get(match)
        if existing is None or existing.get("status") != "abandoned":
            return False
        if existing.get("home_score") is not None or existing.get("away_score") is not None:
            return False
        if revision is not None and existing.get("revision", 0) != revision:
            return False
        del self.tables[STATE][match]
        return True

    def touch_watermarks(self, match, fields, *, owner=None, now=None, prev_last_fetched_at=_UNSET, prev_revision=None):
        clean = {k: v for k, v in fields.items() if k in WATERMARK_FIELDS}
        if not clean:
            return True
        if owner is not None:
            self._check_ingestor_lease(owner, 0 if now is None else now)
        existing = self.tables[STATE].get(match)
        if existing is None:
            return False
        if owner is not None and existing.get("lease_owner") is not None and existing.get("lease_owner") != owner:
            return False
        if prev_revision is not None and int(existing.get("revision", 0) or 0) != int(prev_revision):
            return False
        if prev_last_fetched_at is not _UNSET:
            if prev_last_fetched_at is None:
                if existing.get("last_fetched_at") is not None:
                    return False
            elif existing.get("last_fetched_at") != prev_last_fetched_at:
                return False
        for k, v in clean.items():
            if v is None:
                existing.pop(k, None)
            elif k in _MONOTONIC_WATERMARK_FIELDS and existing.get(k) is not None:
                new_dt, cur_dt = _parse_iso_ts(v), _parse_iso_ts(existing[k])
                if new_dt is not None and cur_dt is not None:
                    if new_dt < cur_dt:
                        continue
                elif str(v) < str(existing[k]):
                    continue
                existing[k] = v
            else:
                existing[k] = v
        return True

    def events(self, match):
        return sorted((dict(v) for (m, _), v in self.tables[EVENTS].items() if m == match), key=lambda e: e["seq"])

    def stats(self, match):
        return sorted((dict(v) for (m, _), v in self.tables[STATS].items() if m == match), key=lambda s: s["team_id"])

    def backup_committed_children(
        self,
        match,
        committed_gen,
        committed_events,
        committed_stats,
        *,
        expires_at,
        owner=None,
        now=None,
        state_revision=None,
        before_chunk=None,
        staging_gen=None,
    ):
        """Persist an immutable copy of committed-generation children under backup#<match>#<gen>[#<staging_gen>[#<state_revision>]] (Astra P1-01, Claude R4 P2-9, R5 P2-4)."""
        if not committed_events and not committed_stats:
            return None
        if staging_gen is not None and state_revision is not None:
            backup_key = f"{BACKUP_PREFIX}{match}#{int(committed_gen)}#{int(staging_gen)}#{int(state_revision)}"
        elif staging_gen is not None:
            backup_key = f"{BACKUP_PREFIX}{match}#{int(committed_gen)}#{int(staging_gen)}"
        else:
            backup_key = f"{BACKUP_PREFIX}{match}#{int(committed_gen)}"
        exp_int = int(expires_at)
        ev_copies = [{**e, "match": backup_key, "expires_at": exp_int} for e in committed_events]
        st_copies = [{**s, "match": backup_key, "expires_at": exp_int} for s in committed_stats]
        combined = [("e", item, max(512, _item_bytes(item))) for item in ev_copies] + [
            ("s", item, max(512, _item_bytes(item))) for item in st_copies
        ]
        batch_cap = MAX_TX_ITEMS - (2 if owner is not None else 0)
        batches = []
        cur_batch, cur_bytes = [], 4096
        for kind, item, sz in combined:
            if cur_batch and (len(cur_batch) >= batch_cap or cur_bytes + sz > MAX_TX_BYTES):
                batches.append(cur_batch)
                cur_batch, cur_bytes = [], 4096
            cur_batch.append((kind, item))
            cur_bytes += sz
        if cur_batch:
            batches.append(cur_batch)

        for batch in batches:
            chunk_now = 0 if now is None else now
            if before_chunk is not None:
                fresh_ts = before_chunk()
                if fresh_ts is not None:
                    chunk_now = fresh_ts
            if owner is not None:
                self._check_ingestor_lease(owner, chunk_now)
                cur = self.tables[STATE].get(match)
                if cur is None:
                    raise MatchFenceError("match state missing during backup")
                if state_revision is not None and cur.get("revision", 0) != state_revision:
                    raise MatchFenceError("match revision mismatch during backup")
                if cur.get("lease_owner") is not None and cur.get("lease_owner") != owner:
                    raise MatchFenceError("match lease owner mismatch during backup")
            for kind, item in batch:
                if kind == "e":
                    self.tables[EVENTS][(item["match"], item["seq"])] = dict(item)
                else:
                    self.tables[STATS][(item["match"], item["team_id"])] = dict(item)
        return backup_key

    def write_round(
        self,
        state,
        events,
        stats,
        *,
        owner=None,
        prev_revision=None,
        now=None,
        prev_state=None,
        allow_clear_staging=False,
        staging_backup_key=None,
        before_chunk=None,
    ):
        state = _strip_ephemeral(state)
        prev_state = _strip_ephemeral(prev_state)
        _validate_round_items(state, events, stats)
        existing = self.tables[STATE].get(state["match"])
        base_prev = dict(prev_state) if prev_state is not None else (dict(existing) if existing is not None else None)
        was_staging = bool((base_prev or {}).get("staging"))
        prev_staging_gen = (base_prev or {}).get("staging_generation")
        if was_staging and allow_clear_staging and isinstance(prev_staging_gen, int):
            if int(state.get("generation", 0)) <= prev_staging_gen:
                raise ValueError("STAGING_RECOVERY_REQUIRES_NEW_GENERATION")

        chunks = _chunks(state, events, stats, has_fence=owner is not None)
        staged_mode = len(chunks) > 1
        committed_gen = int((base_prev or {}).get("generation", state.get("generation", 0)) or 0)
        prev_stg_int = int(prev_staging_gen) if isinstance(prev_staging_gen, int) else 0
        eff_backup_key = staging_backup_key or (base_prev or {}).get("staging_backup_key")
        if staged_mode:
            req_gen = int(state.get("generation", 0) or 0)
            staging_gen = req_gen if req_gen > max(committed_gen, prev_stg_int) else max(committed_gen, prev_stg_int, req_gen) + 1
            staged_chunks = [
                (
                    [{**e, "generation": staging_gen} for e in ev_c],
                    [{**s, "generation": staging_gen} for s in st_c],
                    is_stg,
                )
                for ev_c, st_c, is_stg in chunks
            ]
            manifest = _staging_manifest(
                [e for ev_c, _, _ in staged_chunks for e in ev_c],
                [s for _, st_c, _ in staged_chunks for s in st_c],
            )
        else:
            staging_gen = None
            staged_chunks = chunks
            manifest = None

        for chunk_idx, (ev_chunk, st_chunk, is_staging) in enumerate(staged_chunks):
            now_val = 0 if now is None else now
            if before_chunk is not None:
                fresh_ts = before_chunk()
                if fresh_ts is not None:
                    now_val = fresh_ts
            cur = self.tables[STATE].get(state["match"])
            if owner is not None:
                self._check_ingestor_lease(owner, now_val)
                if cur is None:
                    raise MatchFenceError("match state missing")
                if prev_revision is not None and cur.get("revision", 0) != prev_revision:
                    raise MatchFenceError("match revision mismatch")
                if cur.get("lease_owner") is not None and cur.get("lease_owner") != owner:
                    raise MatchFenceError("match lease owner mismatch")
                if chunk_idx == 0 and not events and not stats and not allow_clear_staging and not was_staging:
                    if cur.get("staging") is True:
                        raise MatchFenceError("match is currently staging")
                if chunk_idx > 0:
                    if (
                        cur.get("staging") is not True
                        or cur.get("staging_generation") != staging_gen
                        or cur.get("staging_manifest") != manifest
                        or cur.get("staging_completed_chunks") != chunk_idx
                    ):
                        raise MatchFenceError("staging manifest fence mismatch")
            for item in ev_chunk:
                self.tables[EVENTS][(item["match"], item["seq"])] = dict(item)
            for item in st_chunk:
                self.tables[STATS][(item["match"], item["team_id"])] = dict(item)
            if is_staging:
                st_doc = _staging_parent(
                    state, base_prev, prev_revision, staging_gen, len(staged_chunks), manifest, chunk_idx + 1,
                    staging_backup_key=eff_backup_key,
                )
            else:
                st_doc = dict(state)
                if staging_gen is not None:
                    st_doc["generation"] = staging_gen
                if was_staging and not events and not stats and not allow_clear_staging:
                    # Block state-only writes (e.g. hand_over) from finalizing an interrupted staged write!
                    st_doc["staging"] = True
                elif staged_mode or "staging" in st_doc or was_staging:
                    st_doc["staging"] = False
                    for k in ("staging_generation", "staging_manifest", "staging_chunks", "staging_completed_chunks", "staging_backup_key"):
                        st_doc.pop(k, None)
            self.tables[STATE][state["match"]] = st_doc

    def lease(self, match, owner, until, now, *, retry_conflict=False):
        """Take or renew the lease of a match (or of the ingestor); False if another holds it."""
        item = self.tables[STATE].get(match)
        if match != INGESTOR and item is None:
            self.last_prior_lease = None
            return False
        if not _free(item, owner, now):
            self.last_prior_lease = None
            return False
        prior = dict(item) if item is not None else None
        if item is None:
            item = self.tables[STATE][match] = {"match": match}
        item.update(lease_owner=owner, lease_until=until)
        item.pop("released_at", None)  # R2-P2-7a: clear stale release timestamp on acquisition/renewal
        self.last_prior_lease = prior
        return True

    def release_lease(self, match, owner, *, now=None):
        item = self.tables[STATE].get(match)
        if item is not None and item.get("lease_owner") == owner:
            item["lease_until"] = 0
            item["released_at"] = float(time.time() if now is None else now)
            return True
        return False

    def signal_rollover_ready(self, owner, *, now, expires_at, valid_until=None, task_def=None):
        now_f = float(now)
        valid_f = float(expires_at if valid_until is None else valid_until)
        exp_i = int(math.ceil(float(expires_at)))
        claim_exp = now_f - ROLLOVER_CLAIM_STALE_SECONDS
        td_s = str(task_def) if task_def else None
        cur = self.tables[STATE].get(ROLLOVER_READY_KEY)
        if cur is not None:
            if cur.get("ready_owner") == owner:
                # R6-P1-4 / R10-P2-1 / R13-P2-2: preserve claimed_by/claimed_at when refreshing our own heartbeat,
                # store exact float valid_until alongside integer TTL expires_at, and record ready_task_def!
                cur["ready_at"] = now_f
                cur["expires_at"] = exp_i
                cur["valid_until"] = valid_f
                if td_s is not None:
                    cur["ready_task_def"] = td_s
                return True
            # R7-P1-4(a): never let a 2nd overlapping successor overwrite an active or claimed sentinel!
            claimed_by = cur.get("claimed_by")
            claimed_at = cur.get("claimed_at")
            cur_vu = cur.get("valid_until")
            exp_val = float(cur_vu) if isinstance(cur_vu, (int, float)) else float(cur.get("expires_at") or 0)
            replaceable = (
                (exp_val <= now_f and claimed_by is None)
                or (claimed_by is not None and isinstance(claimed_at, (int, float)) and float(claimed_at) <= claim_exp)
            )
            if not replaceable:
                return False
        doc = {
            "match": ROLLOVER_READY_KEY,
            "ready_owner": owner,
            "ready_at": now_f,
            "expires_at": exp_i,
            "valid_until": valid_f,
        }
        if td_s is not None:
            doc["ready_task_def"] = td_s
        self.tables[STATE][ROLLOVER_READY_KEY] = doc
        return True

    def get_rollover_ready(self):
        return self.get_state(ROLLOVER_READY_KEY)

    def claim_rollover_handoff(self, ready_owner, incumbent, *, now, expected_task_def=None):
        item = self.tables[STATE].get(ROLLOVER_READY_KEY)
        if item is None or item.get("ready_owner") != ready_owner:
            return False
        # R13-P2-2: when incumbent knows the expected replacement task definition, require ready_task_def match!
        if expected_task_def and item.get("ready_task_def") != str(expected_task_def):
            return False
        # R8-P1-5: idempotent for the same (ready_owner, incumbent) pair after a lost claim ACK!
        if item.get("claimed_by") not in (None, incumbent):
            return False
        cur_vu = item.get("valid_until")
        eff_valid = float(cur_vu) if isinstance(cur_vu, (int, float)) else float(item.get("expires_at") or 0)
        if eff_valid <= float(now):
            return False
        item["claimed_by"] = incumbent
        if item.get("claimed_at") is None:
            item["claimed_at"] = float(now)
        return True

    def refresh_rollover_claim(self, owner, incumbent, *, now, expires_at, valid_until=None):
        # R9-P1-3 / R10-P2-1: refresh ONLY ready_at/expires_at/valid_until when sentinel is owned by `owner` and claimed by `incumbent`!
        cur = self.tables[STATE].get(ROLLOVER_READY_KEY)
        if cur is None or cur.get("ready_owner") != owner or cur.get("claimed_by") != incumbent:
            return False
        valid_f = float(expires_at if valid_until is None else valid_until)
        cur["ready_at"] = float(now)
        cur["expires_at"] = int(math.ceil(float(expires_at)))
        cur["valid_until"] = valid_f
        return True

    def clear_rollover_ready(self, owner, *, force=False):
        item = self.tables[STATE].get(ROLLOVER_READY_KEY)
        if item is not None and item.get("ready_owner") == owner:
            if not force and item.get("claimed_by") is not None:
                return False
            self.tables[STATE].pop(ROLLOVER_READY_KEY, None)
            return True
        return False

    def set_expiry(self, match, expires_at, *, owner=None, now=None, events=None, stats=None, state_revision=None, before_chunk=None):
        now_val = 0 if now is None else now
        if before_chunk is not None:
            fresh_ts = before_chunk()
            if fresh_ts is not None:
                now_val = fresh_ts
        if owner is not None:
            self._check_ingestor_lease(owner, now_val)
        st = self.tables[STATE].get(match)
        if owner is not None:
            if st is None:
                raise MatchFenceError("match state missing during expiry propagation")
            if state_revision is not None and st.get("revision", 0) != state_revision:
                raise MatchFenceError("state revision changed during expiry propagation")
            if st.get("lease_owner") is not None and st.get("lease_owner") != owner:
                raise MatchFenceError("match lease owner mismatch")
        # Child-first idempotent propagation, NEVER resurrecting removed=True tombstones!
        for key, item in self.tables[EVENTS].items():
            if key[0] == match and not item.get("removed"):
                item["expires_at"] = expires_at
        for key, item in self.tables[STATS].items():
            if key[0] == match and not item.get("removed"):
                item["expires_at"] = expires_at
        if st is not None:
            st["expires_at"] = expires_at
            st["children_expires_at"] = expires_at

    def get_daily_quota(self, utc_day):
        return self.get_state(f"{QUOTA_PREFIX}{utc_day}")

    def get_quota_account(self):
        return self.get_state(QUOTA_ACCOUNT_KEY)

    def record_provider_embargo(self, paused_until, *, remaining=None, limit=None, reset_at=None, now, observed_at=None, remaining_until=None):
        item = self.tables[STATE].setdefault(QUOTA_ACCOUNT_KEY, {"match": QUOTA_ACCOUNT_KEY})
        eff_paused = float(paused_until) if paused_until is not None else None
        eff_reset = float(reset_at) if reset_at is not None else None
        older_obs = False
        if observed_at is not None:
            obs_f = float(observed_at)
            cur_obs = item.get("provider_observed_at")
            if isinstance(cur_obs, (int, float)) and not isinstance(cur_obs, bool) and float(cur_obs) > obs_f:
                older_obs = True
                # R15-P1-4(ii): atomically clamp older observation against strictly newer active remaining_until cap!
                cur_ru = item.get("provider_remaining_until")
                if isinstance(cur_ru, (int, float)) and not isinstance(cur_ru, bool):
                    cur_ru_f = float(cur_ru)
                    if eff_paused is not None:
                        eff_paused = min(eff_paused, cur_ru_f)
                    if eff_reset is not None:
                        eff_reset = min(eff_reset, cur_ru_f)
                if eff_paused is None or eff_paused <= float(item.get("provider_paused_until") or 0):
                    return dict(item)
        if eff_paused is not None:
            cur = float(item.get("provider_paused_until") or 0)
            if eff_paused > cur:
                item["provider_paused_until"] = eff_paused
        if remaining is not None:
            item["provider_remaining"] = int(remaining)
        if eff_reset is not None:
            cur_rst = float(item.get("provider_reset_at") or 0)
            if eff_reset > cur_rst:
                item["provider_reset_at"] = eff_reset
        if limit is not None:
            item["provider_limit"] = int(limit)
        # R14-P1-4: persist monotonic provider_observed_at and active cap provider_remaining_until on quota#account
        # so even a throttled UTC day-row write cannot be widened to midnight by an older delayed refusal!
        if observed_at is not None and not older_obs:
            obs_f = float(observed_at)
            cur_obs = item.get("provider_observed_at")
            if not isinstance(cur_obs, (int, float)) or isinstance(cur_obs, bool) or obs_f > float(cur_obs):
                item["provider_observed_at"] = obs_f
                if remaining_until is not None:
                    item["provider_remaining_until"] = float(remaining_until)
                else:
                    item.pop("provider_remaining_until", None)
            elif obs_f == float(cur_obs) and remaining_until is not None:
                cur_ru = item.get("provider_remaining_until")
                if not isinstance(cur_ru, (int, float)) or isinstance(cur_ru, bool) or float(remaining_until) < float(cur_ru):
                    item["provider_remaining_until"] = float(remaining_until)
        item["expires_at"] = int(now + 48 * 3600)
        return dict(item)

    def can_consume_daily_quota(self, utc_day, budget, *, now, reserve=0, inflight=0):
        """Read-only durable quota check (zero mutation / zero charge — Claude R4 P2-6, PL-46)."""
        acct = self.tables[STATE].get(QUOTA_ACCOUNT_KEY)
        if acct is not None:
            paused_until = acct.get("provider_paused_until") or 0
            if paused_until > now:
                return False, dict(acct)
        key = f"{QUOTA_PREFIX}{utc_day}"
        item = self.tables[STATE].get(key)
        if item is not None:
            rem = item.get("provider_remaining")
            # R4-P2-3 / R10-P1-1: cap block deadline with min(provider_reset_at or UTC day end, provider_remaining_until).
            block_until = _quota_block_until(utc_day, item)
            if rem is not None and (rem - max(0, int(inflight))) <= reserve and block_until > now:
                return False, dict(item)
            if budget > 0 and item.get("live_calls", 0) >= budget:
                return False, dict(item)
        return True, dict(item) if item else {"match": key, "live_calls": 0}

    def consume_daily_quota(self, utc_day, budget, *, now, reserve=0, skip_reads=False):
        if not skip_reads:
            allowed, item = self.can_consume_daily_quota(utc_day, budget, now=now, reserve=reserve)
            if not allowed:
                return False, item
        key = f"{QUOTA_PREFIX}{utc_day}"
        item = self.tables[STATE].get(key)
        if budget <= 0:
            return True, dict(item) if item else {"match": key, "live_calls": 0}
        if item is None:
            item = self.tables[STATE][key] = {"match": key, "live_calls": 0, "expires_at": int(now + 48 * 3600)}
        if item.get("live_calls", 0) >= budget:
            return False, dict(item)
        item["live_calls"] = item.get("live_calls", 0) + 1
        item["expires_at"] = int(now + 48 * 3600)
        return True, dict(item)

    def record_provider_quota(self, utc_day, *, remaining, reset_at, limit=None, now, paused_until=None, remaining_until=None):
        # Astra P1-07: durably establish monotonic account-wide embargo FIRST before UTC-day telemetry!
        if paused_until is not None:
            self.record_provider_embargo(paused_until, remaining=remaining, limit=limit, reset_at=reset_at, now=now)
        key = f"{QUOTA_PREFIX}{utc_day}"
        item = self.tables[STATE].setdefault(key, {"match": key, "live_calls": 0})
        now_f = float(now)
        cur_rst = item.get("provider_reset_at")
        # R2-P2-4c / R12-P1-4: ignore stale responses belonging to a strictly older reset window (float 60.0 s)!
        if cur_rst is not None and reset_at is not None and float(reset_at) < float(cur_rst) - 60.0:
            return dict(item)
        # R12-P1-3 / R13-P1-4 / R13-P1-5: reject observations strictly older than provider_window_floor
        # (or carrying an explicit reset_at <= provider_window_floor)!
        cur_floor = item.get("provider_window_floor")
        if isinstance(cur_floor, (int, float)) and (
            now_f < float(cur_floor) or (reset_at is not None and float(reset_at) <= float(cur_floor))
        ):
            return dict(item)
        # R15-P1-1 / R15-R2-P1-2: expired stored reset (cur_rst <= now_f) with incoming reset_at >= now_f and
        # reset_at > cur_rst (including reset_seconds=0 where reset_at == now_f) is a window boundary crossing!
        new_window = (
            cur_rst is not None
            and reset_at is not None
            and (
                float(reset_at) > float(cur_rst) + 60.0
                or (float(cur_rst) <= now_f and float(reset_at) >= now_f and float(reset_at) > float(cur_rst))
            )
        )
        expired_window = (
            cur_rst is not None
            and reset_at is None
            and float(cur_rst) <= now_f
        )
        cur_rem_until = item.get("provider_remaining_until")
        expired_rem_until = isinstance(cur_rem_until, (int, float)) and float(cur_rem_until) <= now_f
        crossed_candidates = []
        if cur_rst is not None and float(cur_rst) <= now_f and (expired_window or new_window):
            crossed_candidates.append(float(cur_rst))
        if expired_rem_until and remaining is not None:
            crossed_candidates.append(float(cur_rem_until))
        if remaining is not None:
            cur_rem = item.get("provider_remaining")
            rem_i = int(remaining)
            replaced = cur_rem is None or new_window or expired_window or expired_rem_until
            lowered = (not replaced) and rem_i < int(cur_rem)
            if replaced:
                item["provider_remaining"] = rem_i
                if expired_window:
                    item.pop("provider_reset_at", None)
            elif lowered:
                item["provider_remaining"] = rem_i
            if crossed_candidates and replaced:
                new_floor = max(crossed_candidates)
                item["provider_window_floor"] = max(float(cur_floor), new_floor) if isinstance(cur_floor, (int, float)) else new_floor
            prev_obs = item.get("provider_observed_at")
            has_prev_obs = isinstance(prev_obs, (int, float)) and not isinstance(prev_obs, bool)
            is_older_obs = has_prev_obs and float(prev_obs) > now_f
            has_cur_ru = isinstance(cur_rem_until, (int, float)) and not isinstance(cur_rem_until, bool)
            if replaced:
                if remaining_until is not None:
                    item["provider_remaining_until"] = float(remaining_until)
                else:
                    item.pop("provider_remaining_until", None)
            elif lowered:
                if remaining_until is not None:
                    # R15-R2-P1-5(b): older observation lowering remaining NEVER widens a tighter newer cap!
                    ru_f = float(remaining_until)
                    item["provider_remaining_until"] = min(float(cur_rem_until), ru_f) if (is_older_obs and has_cur_ru) else ru_f
                elif not is_older_obs:
                    # R14-P1-3: when an older observation lowers remaining without replacing the window,
                    # preserve the newer observation's active provider_remaining_until cap!
                    item.pop("provider_remaining_until", None)
            elif (
                remaining_until is not None
                and cur_rem is not None
                and rem_i == int(cur_rem)
            ):
                # R15-R2-P1-5(a): equal-count same-window write installs missing provider_remaining_until or tightens cap
                # (and extends only for newer/equal observations, never widening a tighter newer cap)!
                ru_f = float(remaining_until)
                if not has_cur_ru or ru_f < float(cur_rem_until) or (not is_older_obs and ru_f > float(cur_rem_until)):
                    item["provider_remaining_until"] = ru_f
            # R10-P1-2: record monotonic provider_observed_at whenever a valid remaining header is observed!
            if replaced or lowered or (cur_rem is not None and rem_i == int(cur_rem)):
                item["provider_observed_at"] = max(float(prev_obs), now_f) if isinstance(prev_obs, (int, float)) else now_f
        elif new_window:
            # R4-P1-1a / R13-P1-4 / R14-P1-2: reset-only window advance MUST clear stale previous-window
            # provider_remaining & provider_remaining_until and persist max(expired cur_rst, expired cur_rem_until) as provider_window_floor!
            ro_crossed = []
            if cur_rst is not None and float(cur_rst) <= now_f:
                ro_crossed.append(float(cur_rst))
            if expired_rem_until:
                ro_crossed.append(float(cur_rem_until))
            if ro_crossed:
                new_floor = max(ro_crossed)
                item["provider_window_floor"] = max(float(cur_floor), new_floor) if isinstance(cur_floor, (int, float)) else new_floor
            item.pop("provider_remaining", None)
            item.pop("provider_remaining_until", None)
        if reset_at is not None:
            rst_f = float(reset_at)
            if cur_rst is None or rst_f > float(cur_rst):
                item["provider_reset_at"] = rst_f
        if limit is not None:
            item["provider_limit"] = int(limit)
        item["expires_at"] = int(now_f + 48 * 3600)
        return dict(item)

    def record_handoff_funnel(
        self,
        provider,
        utc_day,
        match,
        *,
        eligible,
        compared,
        matched,
        mismatched,
        skipped_reasons=(),
        mismatch_count=0,
        resolved_count=0,
        now=None,
        check_seq=None,
        resolved_by_seq=None,
    ):
        key = f"{HANDOFF_AUDIT_PREFIX}{provider}#{utc_day}"
        now_ts = int(time.time() if now is None else now)
        doc = _merge_handoff_funnel_doc(
            self.tables[STATE].get(key),
            key,
            provider,
            utc_day,
            match,
            eligible=eligible,
            compared=compared,
            matched=matched,
            mismatched=mismatched,
            skipped_reasons=skipped_reasons,
            mismatch_count=mismatch_count,
            resolved_count=resolved_count,
            now=now_ts,
            check_seq=check_seq,
            resolved_by_seq=resolved_by_seq,
        )
        self.tables[STATE][key] = doc
        return dict(doc)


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
        self.last_prior_lease = None

    def _item(self, item):
        return {k: self._to.serialize(_ddb_value(v)) for k, v in item.items() if v is not None}

    def _plain(self, item):
        return _plain({k: self._from.deserialize(v) for k, v in item.items()})

    def _transact_write_with_retry(self, tx, *, max_attempts=3):
        """Execute DynamoDB TransactWriteItems with bounded retry on conflict-only TransactionConflict errors (Claude P2-2)."""
        from botocore.exceptions import ClientError

        for attempt in range(max_attempts):
            try:
                return self.client.transact_write_items(TransactItems=tx)
            except ClientError as error:
                if _is_conflict_only_cancel(error) and attempt + 1 < max_attempts:
                    time.sleep(0.02 * (2 ** attempt))
                    continue
                raise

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

    def states_and_views(self, *, now=None):
        now_ts = time.time() if now is None else float(now)
        items, start = [], None
        while True:
            args = {"TableName": self.names[STATE], "ConsistentRead": True}
            if start:
                args["ExclusiveStartKey"] = start
            page = self.client.scan(**args)
            items += [self._plain(i) for i in page.get("Items", [])]
            start = page.get("LastEvaluatedKey")
            if not start:
                break
        states_out = []
        views_out = {}
        for item in items:
            key = item.get("match")
            if isinstance(key, str) and key.startswith(VIEW_PREFIX):
                if (item.get("expires_at") or 0) > now_ts:
                    target = item.get("target") or key[len(VIEW_PREFIX):]
                    viewed_at = item.get("detail_viewed_at")
                    if target and isinstance(viewed_at, (int, float)) and not isinstance(viewed_at, bool):
                        views_out[target] = float(viewed_at)
            elif not _is_meta_key(key):
                states_out.append(item)
        return states_out, views_out

    def touch_detail_view(self, match, *, now=None, ttl_seconds=VIEW_TTL_SECONDS):
        ts = time.time() if now is None else float(now)
        key = f"{VIEW_PREFIX}{match}"
        item = {
            "match": key,
            "target": match,
            "detail_viewed_at": int(ts),
            "expires_at": int(ts) + int(ttl_seconds),
        }
        self.client.put_item(TableName=self.names[STATE], Item=self._item(item))
        return True

    def detail_views(self, *, now=None, matches=None):
        now_ts = time.time() if now is None else float(now)
        out = {}
        # FM-COST-9: when caller passes active match keys, use targeted BatchGetItem on backup#view#<m>
        # instead of scanning the entire StateTable (avoids reading ~130 KB of audit#handoff# blobs every 15 s).
        if matches is not None:
            targets = list(dict.fromkeys(m for m in matches if isinstance(m, str) and m))
            if not targets:
                return out
            table = self.names[STATE]
            for offset in range(0, len(targets), 100):
                keys = [{"match": {"S": f"{VIEW_PREFIX}{m}"}} for m in targets[offset : offset + 100]]
                pending = {table: {"Keys": keys}}
                for attempt in range(5):
                    resp = self.client.batch_get_item(RequestItems=pending)
                    for raw in (resp.get("Responses") or {}).get(table, []):
                        item = self._plain(raw)
                        key = item.get("match")
                        if not (isinstance(key, str) and key.startswith(VIEW_PREFIX)):
                            continue
                        if (item.get("expires_at") or 0) <= now_ts:
                            continue
                        target = item.get("target") or key[len(VIEW_PREFIX):]
                        viewed_at = item.get("detail_viewed_at")
                        if target and isinstance(viewed_at, (int, float)) and not isinstance(viewed_at, bool):
                            out[target] = float(viewed_at)
                    unproc = (resp.get("UnprocessedKeys") or {}).get(table)
                    if not unproc or not unproc.get("Keys"):
                        break
                    pending = {table: unproc}
                    if attempt < 4:
                        time.sleep(0.05 * (attempt + 1))
            return out
        start = None
        while True:
            args = {
                "TableName": self.names[STATE],
                "FilterExpression": "begins_with(#m, :vp)",
                "ExpressionAttributeNames": {"#m": "match"},
                "ExpressionAttributeValues": {":vp": {"S": VIEW_PREFIX}},
            }
            if start:
                args["ExclusiveStartKey"] = start
            page = self.client.scan(**args)
            for raw in page.get("Items", []):
                item = self._plain(raw)
                key = item.get("match")
                if not (isinstance(key, str) and key.startswith(VIEW_PREFIX)):
                    continue
                if (item.get("expires_at") or 0) <= now_ts:
                    continue
                target = item.get("target") or key[len(VIEW_PREFIX):]
                viewed_at = item.get("detail_viewed_at")
                if target and isinstance(viewed_at, (int, float)) and not isinstance(viewed_at, bool):
                    out[target] = float(viewed_at)
            start = page.get("LastEvaluatedKey")
            if not start:
                return out

    def put_state(self, item, *, owner=None, now=None):
        item = _strip_ephemeral(item)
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
            self._transact_write_with_retry(tx)
            return True
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                if _classify_tx_cancel(error, lease_index=0, cond_index=1) == "condition_failed":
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
                self._transact_write_with_retry(tx)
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
                if _classify_tx_cancel(error, lease_index=0, cond_index=1) == "condition_failed":
                    return False
            if code == "ConditionalCheckFailedException":
                return False
            raise

    def delete_unplayed_abandoned_state(self, match, *, owner=None, revision=None, now=None):
        """Conditionally remove a finalized, scoreless abandoned row when core returns to active/scheduled (PL-82)."""
        from botocore.exceptions import ClientError

        cond = "#s = :ab AND attribute_not_exists(home_score) AND attribute_not_exists(away_score)"
        names = {"#s": "status"}
        vals = {":ab": {"S": "abandoned"}}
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
                self._transact_write_with_retry(tx)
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
                if _classify_tx_cancel(error, lease_index=0, cond_index=1) == "condition_failed":
                    return False
            if code == "ConditionalCheckFailedException":
                return False
            raise

    def touch_watermarks(self, match, fields, *, owner=None, now=None, prev_last_fetched_at=_UNSET, prev_revision=None):
        """Fenced non-revision-bumping watermark update on StateTable with parsed timestamp check & CAS equality (PL-37, R1-P1-6, R2-P2-6)."""
        from botocore.exceptions import ClientError

        clean = {k: v for k, v in fields.items() if k in WATERMARK_FIELDS}
        if not clean:
            return True
        if "last_fetched_at" in clean:
            if prev_last_fetched_at is _UNSET:
                existing = self.get_state(match)
                if existing is None:
                    return False
                prev_last_fetched_at = existing.get("last_fetched_at")
            if clean["last_fetched_at"] is not None and prev_last_fetched_at is not None:
                new_dt, cur_dt = _parse_iso_ts(clean["last_fetched_at"]), _parse_iso_ts(prev_last_fetched_at)
                if new_dt is not None and cur_dt is not None:
                    if new_dt < cur_dt:
                        return False
                elif str(clean["last_fetched_at"]) < str(prev_last_fetched_at):
                    return False
        sets, removes = [], []
        names = {"#m": "match"}
        vals = {}
        extra_conds = []
        for idx, (k, v) in enumerate(sorted(clean.items())):
            nk = f"#w{idx}"
            names[nk] = k
            if v is None:
                removes.append(nk)
            else:
                vk = f":w{idx}"
                sets.append(f"{nk} = {vk}")
                vals[vk] = self._to.serialize(_ddb_value(v))
        if prev_revision is not None:
            extra_conds.append("revision = :prev_rev")
            vals[":prev_rev"] = {"N": str(int(prev_revision))}
        if prev_last_fetched_at is not _UNSET:
            names["#plf"] = "last_fetched_at"
            if prev_last_fetched_at is None:
                extra_conds.append("attribute_not_exists(#plf)")
            else:
                extra_conds.append("#plf = :plf")
                vals[":plf"] = {"S": str(prev_last_fetched_at)}
        expr_parts = []
        if sets:
            expr_parts.append("SET " + ", ".join(sets))
        if removes:
            expr_parts.append("REMOVE " + ", ".join(removes))
        update_expr = " ".join(expr_parts)
        cond = "attribute_exists(#m)"
        if owner is not None:
            cond += " AND (attribute_not_exists(lease_owner) OR lease_owner = :o)"
            vals[":o"] = {"S": owner}
        for ec in extra_conds:
            cond += f" AND {ec}"
        update_op = {
            "TableName": self.names[STATE],
            "Key": {"match": {"S": match}},
            "UpdateExpression": update_expr,
            "ConditionExpression": cond,
            "ExpressionAttributeNames": names,
        }
        if vals:
            update_op["ExpressionAttributeValues"] = vals
        try:
            if owner is not None:
                tx = [self._ingestor_check(owner, 0 if now is None else now), {"Update": update_op}]
                self._transact_write_with_retry(tx)
            else:
                self.client.update_item(**update_op)
            return True
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if code == "TransactionCanceledException":
                if _classify_tx_cancel(error, lease_index=0, cond_index=1) == "condition_failed":
                    return False
            if code == "ConditionalCheckFailedException":
                return False
            raise

    def events(self, match):
        return sorted(self._query(EVENTS, match), key=lambda e: e["seq"])

    def stats(self, match):
        return sorted(self._query(STATS, match), key=lambda s: s["team_id"])

    def backup_committed_children(
        self,
        match,
        committed_gen,
        committed_events,
        committed_stats,
        *,
        expires_at,
        owner=None,
        now=None,
        state_revision=None,
        before_chunk=None,
        staging_gen=None,
    ):
        """Persist an immutable copy of committed-generation children under backup#<match>#<gen>[#<staging_gen>[#<state_revision>]] (Astra P1-01, Claude R4 P2-9, R5 P2-4)."""
        from botocore.exceptions import ClientError

        if not committed_events and not committed_stats:
            return None
        if staging_gen is not None and state_revision is not None:
            backup_key = f"{BACKUP_PREFIX}{match}#{int(committed_gen)}#{int(staging_gen)}#{int(state_revision)}"
        elif staging_gen is not None:
            backup_key = f"{BACKUP_PREFIX}{match}#{int(committed_gen)}#{int(staging_gen)}"
        else:
            backup_key = f"{BACKUP_PREFIX}{match}#{int(committed_gen)}"
        exp_int = int(expires_at)
        ev_copies = [{**e, "match": backup_key, "expires_at": exp_int} for e in committed_events]
        st_copies = [{**s, "match": backup_key, "expires_at": exp_int} for s in committed_stats]
        ops = [
            ({"Put": {"TableName": self.names[EVENTS], "Item": self._item(item)}}, max(512, _item_bytes(item)))
            for item in ev_copies
        ] + [
            ({"Put": {"TableName": self.names[STATS], "Item": self._item(item)}}, max(512, _item_bytes(item)))
            for item in st_copies
        ]
        batch_cap = MAX_TX_ITEMS - (2 if owner is not None else 0)
        batches = []
        cur_batch, cur_bytes = [], 4096
        for op, sz in ops:
            if cur_batch and (len(cur_batch) >= batch_cap or cur_bytes + sz > MAX_TX_BYTES):
                batches.append(cur_batch)
                cur_batch, cur_bytes = [], 4096
            cur_batch.append(op)
            cur_bytes += sz
        if cur_batch:
            batches.append(cur_batch)

        for batch in batches:
            chunk_now = int(0 if now is None else now)
            if before_chunk is not None:
                fresh_ts = before_chunk()
                if fresh_ts is not None:
                    chunk_now = int(fresh_ts)
            tx = []
            if owner is not None:
                tx.append(self._ingestor_check(owner, chunk_now))
                tx.append(self._state_fence_check(match, owner, state_revision))
            tx.extend(batch)
            assert len(tx) <= MAX_TX_ITEMS
            try:
                self._transact_write_with_retry(tx)
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                    _classify_tx_cancel(error, lease_index=0 if owner is not None else None, match_fence_index=1 if owner is not None else None)
                raise
        return backup_key

    def write_round(
        self,
        state,
        events,
        stats,
        *,
        owner=None,
        prev_revision=None,
        now=None,
        prev_state=None,
        allow_clear_staging=False,
        staging_backup_key=None,
        before_chunk=None,
    ):
        from botocore.exceptions import ClientError

        state = _strip_ephemeral(state)
        prev_state = _strip_ephemeral(prev_state)
        _validate_round_items(state, events, stats)
        has_fence = owner is not None
        now_int = int(0 if now is None else now)
        was_staging = bool((prev_state or {}).get("staging"))
        prev_staging_gen = (prev_state or {}).get("staging_generation")
        if was_staging and allow_clear_staging and isinstance(prev_staging_gen, int):
            if int(state.get("generation", 0)) <= prev_staging_gen:
                raise ValueError("STAGING_RECOVERY_REQUIRES_NEW_GENERATION")

        chunks = _chunks(state, events, stats, has_fence=has_fence)
        staged_mode = len(chunks) > 1
        committed_gen = int((prev_state or {}).get("generation", state.get("generation", 0)) or 0)
        prev_stg_int = int(prev_staging_gen) if isinstance(prev_staging_gen, int) else 0
        eff_backup_key = staging_backup_key or (prev_state or {}).get("staging_backup_key")
        if staged_mode:
            req_gen = int(state.get("generation", 0) or 0)
            staging_gen = req_gen if req_gen > max(committed_gen, prev_stg_int) else max(committed_gen, prev_stg_int, req_gen) + 1
            staged_chunks = [
                (
                    [{**e, "generation": staging_gen} for e in ev_c],
                    [{**s, "generation": staging_gen} for s in st_c],
                    is_stg,
                )
                for ev_c, st_c, is_stg in chunks
            ]
            manifest = _staging_manifest(
                [e for ev_c, _, _ in staged_chunks for e in ev_c],
                [s for _, st_c, _ in staged_chunks for s in st_c],
            )
        else:
            staging_gen = None
            staged_chunks = chunks
            manifest = None

        for chunk_idx, (ev_chunk, st_chunk, is_staging) in enumerate(staged_chunks):
            chunk_now = now_int
            if before_chunk is not None:
                fresh_ts = before_chunk()
                if fresh_ts is not None:
                    chunk_now = int(fresh_ts)
            tx = []
            if has_fence:
                tx.append(self._ingestor_check(owner, chunk_now))
            tx += [{"Put": {"TableName": self.names[EVENTS], "Item": self._item(e)}} for e in ev_chunk]
            tx += [{"Put": {"TableName": self.names[STATS], "Item": self._item(s)}} for s in st_chunk]
            if is_staging:
                st_doc = _staging_parent(
                    state, prev_state, prev_revision, staging_gen, len(staged_chunks), manifest, chunk_idx + 1,
                    staging_backup_key=eff_backup_key,
                )
            else:
                st_doc = dict(state)
                if staging_gen is not None:
                    st_doc["generation"] = staging_gen
                if was_staging and not events and not stats and not allow_clear_staging:
                    st_doc["staging"] = True
                elif staged_mode or "staging" in st_doc or was_staging:
                    st_doc["staging"] = False
                    for k in ("staging_generation", "staging_manifest", "staging_chunks", "staging_completed_chunks", "staging_backup_key"):
                        st_doc.pop(k, None)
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
                if chunk_idx == 0 and not events and not stats and not allow_clear_staging and not was_staging:
                    cond_parts.append("(attribute_not_exists(staging) OR staging = :f)")
                    attr_vals[":f"] = {"BOOL": False}
                if chunk_idx > 0:
                    # Verify every prior chunk of this exact staged manifest committed under the parent fence!
                    cond_parts.append(
                        "staging = :t AND staging_generation = :sg AND staging_manifest = :sm AND staging_completed_chunks = :prev_done"
                    )
                    attr_vals[":t"] = {"BOOL": True}
                    attr_vals[":sg"] = {"N": str(int(staging_gen))}
                    attr_vals[":sm"] = {"S": manifest}
                    attr_vals[":prev_done"] = {"N": str(int(chunk_idx))}
                state_put["ConditionExpression"] = " AND ".join(cond_parts)
                state_put["ExpressionAttributeNames"] = attr_names
                state_put["ExpressionAttributeValues"] = attr_vals
            tx.append({"Put": state_put})
            assert len(tx) <= MAX_TX_ITEMS
            try:
                self._transact_write_with_retry(tx)
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                    _classify_tx_cancel(error, lease_index=0 if has_fence else None, state_fence=True)
                raise

    def lease(self, match, owner, until, now, *, retry_conflict=False):
        from botocore.exceptions import ClientError

        cond = "attribute_not_exists(lease_owner) OR lease_owner = :o OR lease_until < :n"
        args = {
            "TableName": self.names[STATE],
            "Key": {"match": {"S": match}},
            "UpdateExpression": "SET lease_owner = :o, lease_until = :u REMOVE released_at",
            "ConditionExpression": cond,
            "ExpressionAttributeValues": {":o": {"S": owner}, ":u": {"N": str(int(until))}, ":n": {"N": str(int(now))}},
            "ReturnValues": "ALL_OLD",
        }
        if match != INGESTOR:
            args["ConditionExpression"] = f"attribute_exists(#m) AND ({cond})"
            args["ExpressionAttributeNames"] = {"#m": "match"}
        # Claude R4 P2-8: retry TransactionConflictException boundedly on renewals, while initial startup
        # acquisition returns False immediately so duplicate scheduled tasks exit 0 cleanly!
        attempts = 3 if retry_conflict else 1
        for attempt in range(attempts):
            try:
                res = self.client.update_item(**args)
                old = res.get("Attributes") if isinstance(res, dict) else None
                self.last_prior_lease = self._plain(old) if old else None
                return True
            except ClientError as error:
                code = error.response.get("Error", {}).get("Code")
                if code == "ConditionalCheckFailedException":
                    self.last_prior_lease = None
                    return False
                if code == "TransactionConflictException":
                    if attempt + 1 < attempts:
                        time.sleep(0.02 * (2 ** attempt))
                        continue
                    self.last_prior_lease = None
                    return False
                raise

    def release_lease(self, match, owner, *, now=None):
        from botocore.exceptions import ClientError

        # R4-P2-5: preserve subsecond precision in released_at so RolloverGapSeconds is accurate to milliseconds!
        rel_ts = float(time.time() if now is None else now)
        for attempt in range(3):
            try:
                self.client.update_item(
                    TableName=self.names[STATE],
                    Key={"match": {"S": match}},
                    UpdateExpression="SET lease_until = :z, released_at = :r",
                    ConditionExpression="lease_owner = :o",
                    ExpressionAttributeValues={":o": {"S": owner}, ":z": {"N": "0"}, ":r": {"N": f"{rel_ts:.3f}"}},
                )
                return True
            except ClientError as error:
                code = error.response.get("Error", {}).get("Code")
                if code == "ConditionalCheckFailedException":
                    return False
                if code == "TransactionConflictException" and attempt < 2:
                    time.sleep(0.02 * (2 ** attempt))
                    continue
                raise

    def signal_rollover_ready(self, owner, *, now, expires_at, valid_until=None, task_def=None):
        from botocore.exceptions import ClientError

        now_f = float(now)
        valid_f = float(expires_at if valid_until is None else valid_until)
        exp_i = int(math.ceil(float(expires_at)))
        claim_exp = now_f - ROLLOVER_CLAIM_STALE_SECONDS
        td_s = str(task_def) if task_def else None
        # R6-P1-4 / R10-P2-1 / R13-P2-2: refresh same-owner sentinel via UpdateItem first so any concurrent incumbent claim (claimed_by) is preserved!
        upd_sets = "SET ready_at = :now, expires_at = :exp, valid_until = :vu"
        upd_vals = {
            ":o": {"S": owner},
            ":now": {"N": f"{now_f:.6f}"},
            ":exp": {"N": str(exp_i)},
            ":vu": {"N": f"{valid_f:.6f}"},
        }
        if td_s is not None:
            upd_sets += ", ready_task_def = :td"
            upd_vals[":td"] = {"S": td_s}
        try:
            self.client.update_item(
                TableName=self.names[STATE],
                Key={"match": {"S": ROLLOVER_READY_KEY}},
                UpdateExpression=upd_sets,
                ConditionExpression="ready_owner = :o",
                ExpressionAttributeValues=upd_vals,
            )
            return True
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
        # R7-P1-4(a) / R10-P2-1 / R13-P2-2: condition fallback PutItem so a 2nd overlapping successor NEVER overwrites an active or claimed sentinel!
        put_doc = {
            "match": ROLLOVER_READY_KEY,
            "ready_owner": owner,
            "ready_at": now_f,
            "expires_at": exp_i,
            "valid_until": valid_f,
        }
        if td_s is not None:
            put_doc["ready_task_def"] = td_s
        try:
            self.client.put_item(
                TableName=self.names[STATE],
                Item=self._item(put_doc),
                ConditionExpression=(
                    "attribute_not_exists(#m) "
                    "OR (attribute_not_exists(claimed_by) AND ((attribute_exists(valid_until) AND valid_until <= :now) OR (attribute_not_exists(valid_until) AND expires_at <= :now))) "
                    "OR (claimed_at <= :claim_exp)"
                ),
                ExpressionAttributeNames={"#m": "match"},
                ExpressionAttributeValues={
                    ":now": {"N": f"{now_f:.6f}"},
                    ":claim_exp": {"N": f"{claim_exp:.6f}"},
                },
            )
            return True
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def get_rollover_ready(self):
        return self.get_state(ROLLOVER_READY_KEY)

    def claim_rollover_handoff(self, ready_owner, incumbent, *, now, expected_task_def=None):
        from botocore.exceptions import ClientError

        cond = (
            "ready_owner = :ro AND (attribute_not_exists(claimed_by) OR claimed_by = :inc) "
            "AND ((attribute_exists(valid_until) AND valid_until > :now) OR (attribute_not_exists(valid_until) AND expires_at > :now))"
        )
        vals = {
            ":ro": {"S": ready_owner},
            ":inc": {"S": incumbent},
            ":now": {"N": f"{float(now):.6f}"},
        }
        if expected_task_def:
            cond += " AND ready_task_def = :etd"
            vals[":etd"] = {"S": str(expected_task_def)}
        try:
            self.client.update_item(
                TableName=self.names[STATE],
                Key={"match": {"S": ROLLOVER_READY_KEY}},
                UpdateExpression="SET claimed_by = :inc, claimed_at = if_not_exists(claimed_at, :now)",
                ConditionExpression=cond,
                ExpressionAttributeValues=vals,
            )
            return True
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def refresh_rollover_claim(self, owner, incumbent, *, now, expires_at, valid_until=None):
        from botocore.exceptions import ClientError

        valid_f = float(expires_at if valid_until is None else valid_until)
        exp_i = int(math.ceil(float(expires_at)))
        # R9-P1-3 / R10-P2-1: refresh ONLY ready_at/expires_at/valid_until for a confirmed (owner, incumbent) claim (NO PutItem fallback!).
        try:
            self.client.update_item(
                TableName=self.names[STATE],
                Key={"match": {"S": ROLLOVER_READY_KEY}},
                UpdateExpression="SET ready_at = :now, expires_at = :exp, valid_until = :vu",
                ConditionExpression="ready_owner = :o AND claimed_by = :inc",
                ExpressionAttributeValues={
                    ":o": {"S": owner},
                    ":inc": {"S": incumbent},
                    ":now": {"N": f"{float(now):.6f}"},
                    ":exp": {"N": str(exp_i)},
                    ":vu": {"N": f"{valid_f:.6f}"},
                },
            )
            return True
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def clear_rollover_ready(self, owner, *, force=False):
        from botocore.exceptions import ClientError

        cond = "ready_owner = :o" if force else "ready_owner = :o AND attribute_not_exists(claimed_by)"
        try:
            self.client.delete_item(
                TableName=self.names[STATE],
                Key={"match": {"S": ROLLOVER_READY_KEY}},
                ConditionExpression=cond,
                ExpressionAttributeValues={":o": {"S": owner}},
            )
            return True
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def _state_fence_check(self, match, owner, state_revision):
        cond_parts = ["attribute_exists(#m)", "(attribute_not_exists(lease_owner) OR lease_owner = :o)"]
        vals = {":o": {"S": owner}}
        if state_revision is not None:
            cond_parts.append("revision = :rev")
            vals[":rev"] = {"N": str(int(state_revision))}
        return {
            "ConditionCheck": {
                "TableName": self.names[STATE],
                "Key": {"match": {"S": match}},
                "ConditionExpression": " AND ".join(cond_parts),
                "ExpressionAttributeNames": {"#m": "match"},
                "ExpressionAttributeValues": vals,
            }
        }

    def set_expiry(self, match, expires_at, *, owner=None, now=None, events=None, stats=None, state_revision=None, before_chunk=None):
        from botocore.exceptions import ClientError

        exp_val = {"N": str(int(expires_at))}
        now_int = int(0 if now is None else now)
        ev_items = events if events is not None else self.events(match)
        st_items = stats if stats is not None else self.stats(match)
        # Skip removed=True tombstones so they are NEVER resurrected! Track full stored item bytes for DynamoDB's 4 MB tx cap (Astra P2-03).
        child_entries = [
            (
                {
                    "Update": {
                        "TableName": self.names[EVENTS],
                        "Key": {"match": {"S": match}, "seq": {"N": str(e["seq"])}},
                        "UpdateExpression": "SET expires_at = :e",
                        "ConditionExpression": "attribute_exists(#m) AND (attribute_not_exists(removed) OR removed = :f)",
                        "ExpressionAttributeNames": {"#m": "match"},
                        "ExpressionAttributeValues": {":e": exp_val, ":f": {"BOOL": False}},
                    }
                },
                max(512, _item_bytes(e)),
            )
            for e in ev_items
            if not e.get("removed")
        ]
        child_entries += [
            (
                {
                    "Update": {
                        "TableName": self.names[STATS],
                        "Key": {"match": {"S": match}, "team_id": {"S": s["team_id"]}},
                        "UpdateExpression": "SET expires_at = :e",
                        "ConditionExpression": "attribute_exists(#m) AND (attribute_not_exists(removed) OR removed = :f)",
                        "ExpressionAttributeNames": {"#m": "match"},
                        "ExpressionAttributeValues": {":e": exp_val, ":f": {"BOOL": False}},
                    }
                },
                max(512, _item_bytes(s)),
            )
            for s in st_items
            if not s.get("removed")
        ]
        # 1. Update children FIRST, packed by BOTH item count AND aggregate stored item bytes, fenced on INGESTOR + StateTable.
        if owner is not None:
            batch_cap = MAX_TX_ITEMS - 2
            fence_bytes = 4096
            batches = []
            cur_batch, cur_bytes = [], fence_bytes
            for op, sz in child_entries:
                if cur_batch and (len(cur_batch) >= batch_cap or cur_bytes + sz > MAX_TX_BYTES):
                    batches.append(cur_batch)
                    cur_batch, cur_bytes = [], fence_bytes
                cur_batch.append(op)
                cur_bytes += sz
            if cur_batch:
                batches.append(cur_batch)
            for batch in batches:
                chunk_now = now_int
                if before_chunk is not None:
                    fresh_ts = before_chunk()
                    if fresh_ts is not None:
                        chunk_now = int(fresh_ts)
                fences = [self._ingestor_check(owner, chunk_now), self._state_fence_check(match, owner, state_revision)]
                try:
                    self._transact_write_with_retry(fences + batch)
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") != "TransactionCanceledException":
                        raise
                    reasons = error.response.get("CancellationReasons") or []
                    codes = [r.get("Code") for r in reasons]
                    if len(codes) >= 1 and codes[0] == "ConditionalCheckFailed":
                        raise LeaseLostError("ingestor lease lost") from None
                    if len(codes) >= 2 and codes[1] == "ConditionalCheckFailed":
                        raise MatchFenceError("state fence failed during expiry propagation") from None
                    if not any(c == "ConditionalCheckFailed" for c in codes[2:]):
                        raise
                    # A specific child disappeared or became removed: update remaining children one-by-one fenced.
                    for single in batch:
                        try:
                            self._transact_write_with_retry(fences + [single])
                        except ClientError as single_err:
                            if single_err.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                                res = _classify_tx_cancel(single_err, lease_index=0, match_fence_index=1, cond_index=2)
                                if res == "condition_failed":
                                    continue
                            raise
        else:
            for op, _ in child_entries:
                u = op["Update"]
                try:
                    self.client.update_item(**u)
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                        continue
                    raise
        # 2. Update StateTable LAST (marking children_expires_at = expires_at), fenced on INGESTOR + match owner/revision.
        if owner is not None:
            chunk_now = now_int
            if before_chunk is not None:
                fresh_ts = before_chunk()
                if fresh_ts is not None:
                    chunk_now = int(fresh_ts)
            cond_parts = ["attribute_exists(#m)", "(attribute_not_exists(lease_owner) OR lease_owner = :o)"]
            vals = {":e": exp_val, ":o": {"S": owner}}
            if state_revision is not None:
                cond_parts.append("revision = :rev")
                vals[":rev"] = {"N": str(int(state_revision))}
            tx = [
                self._ingestor_check(owner, chunk_now),
                {
                    "Update": {
                        "TableName": self.names[STATE],
                        "Key": {"match": {"S": match}},
                        "UpdateExpression": "SET expires_at = :e, children_expires_at = :e",
                        "ConditionExpression": " AND ".join(cond_parts),
                        "ExpressionAttributeNames": {"#m": "match"},
                        "ExpressionAttributeValues": vals,
                    }
                },
            ]
            try:
                self._transact_write_with_retry(tx)
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                    _classify_tx_cancel(error, lease_index=0, match_fence_index=1)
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

    def get_quota_account(self):
        return self.get_state(QUOTA_ACCOUNT_KEY)

    def record_provider_embargo(self, paused_until, *, remaining=None, limit=None, reset_at=None, now, observed_at=None, remaining_until=None):
        """Monotonically advance account-wide provider_paused_until (and optional observed_at / remaining_until cap) on quota#account."""
        from botocore.exceptions import ClientError

        sets = ["expires_at = :ttl"]
        removes = []
        vals = {":ttl": {"N": str(int(now + 48 * 3600))}}
        conds = []
        if paused_until is not None:
            sets.append("provider_paused_until = :until")
            vals[":until"] = {"N": f"{float(paused_until):.6f}"}
            conds.append("(attribute_not_exists(provider_paused_until) OR provider_paused_until < :until)")
        if remaining is not None:
            sets.append("provider_remaining = :rem")
            vals[":rem"] = {"N": str(int(remaining))}
        if reset_at is not None:
            sets.append("provider_reset_at = :rst")
            vals[":rst"] = {"N": f"{float(reset_at):.6f}"}
        if limit is not None:
            sets.append("provider_limit = :lim")
            vals[":lim"] = {"N": str(int(limit))}
        if observed_at is not None:
            obs_f = float(observed_at)
            sets.append("provider_observed_at = :obs")
            vals[":obs"] = {"N": f"{obs_f:.6f}"}
            # R15-R2-P2-A: strict < :obs on Attempt 1 so equal observed_at routes to dedicated parity branch
            # (preserving existing provider_remaining_until when incoming is None and retaining min when both exist)!
            conds.append("(attribute_not_exists(provider_observed_at) OR provider_observed_at < :obs)")
            if remaining_until is not None:
                sets.append("provider_remaining_until = :rem_until")
                vals[":rem_until"] = {"N": f"{float(remaining_until):.6f}"}
            else:
                removes.append("provider_remaining_until")
        expr = "SET " + ", ".join(sets) + ((" REMOVE " + ", ".join(removes)) if removes else "")
        args = {
            "TableName": self.names[STATE],
            "Key": {"match": {"S": QUOTA_ACCOUNT_KEY}},
            "UpdateExpression": expr,
            "ExpressionAttributeValues": vals,
            "ReturnValues": "ALL_NEW",
        }
        if conds:
            args["ConditionExpression"] = " AND ".join(conds)
        try:
            res = self.client.update_item(**args)
            return self._plain(res.get("Attributes", {}))
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
        cur = self.get_quota_account() or {"match": QUOTA_ACCOUNT_KEY}
        if observed_at is not None:
            obs_f = float(observed_at)
            cur_obs = cur.get("provider_observed_at")
            if isinstance(cur_obs, (int, float)) and not isinstance(cur_obs, bool) and float(cur_obs) > obs_f:
                # R15-P1-4(ii): atomically clamp older observation against strictly newer active remaining_until cap,
                # and guard the fallback ConditionExpression on provider_remaining_until so concurrent caps never widen!
                cur_ru = cur.get("provider_remaining_until")
                has_cur_ru = isinstance(cur_ru, (int, float)) and not isinstance(cur_ru, bool)
                eff_paused = float(paused_until) if paused_until is not None else None
                eff_reset = float(reset_at) if reset_at is not None else None
                if has_cur_ru:
                    cur_ru_f = float(cur_ru)
                    if eff_paused is not None:
                        eff_paused = min(eff_paused, cur_ru_f)
                    if eff_reset is not None:
                        eff_reset = min(eff_reset, cur_ru_f)
                if eff_paused is not None and eff_paused > float(cur.get("provider_paused_until") or 0):
                    fb_sets = ["expires_at = :ttl", "provider_paused_until = :until"]
                    fb_vals = {":ttl": {"N": str(int(now + 48 * 3600))}, ":until": {"N": f"{eff_paused:.6f}"}}
                    fb_conds = ["(attribute_not_exists(provider_paused_until) OR provider_paused_until < :until)"]
                    if has_cur_ru:
                        fb_conds.append("provider_remaining_until = :cur_ru")
                        fb_vals[":cur_ru"] = {"N": f"{float(cur_ru):.6f}"}
                    else:
                        fb_conds.append("attribute_not_exists(provider_remaining_until)")
                    if remaining is not None:
                        fb_sets.append("provider_remaining = :rem")
                        fb_vals[":rem"] = {"N": str(int(remaining))}
                    if eff_reset is not None and eff_reset > float(cur.get("provider_reset_at") or 0):
                        fb_sets.append("provider_reset_at = :rst")
                        fb_vals[":rst"] = {"N": f"{eff_reset:.6f}"}
                    if limit is not None:
                        fb_sets.append("provider_limit = :lim")
                        fb_vals[":lim"] = {"N": str(int(limit))}
                    try:
                        res = self.client.update_item(
                            TableName=self.names[STATE],
                            Key={"match": {"S": QUOTA_ACCOUNT_KEY}},
                            UpdateExpression="SET " + ", ".join(fb_sets),
                            ConditionExpression=" AND ".join(fb_conds),
                            ExpressionAttributeValues=fb_vals,
                            ReturnValues="ALL_NEW",
                        )
                        return self._plain(res.get("Attributes", {}))
                    except ClientError as error:
                        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                            raise
                        return self.get_quota_account() or {"match": QUOTA_ACCOUNT_KEY}
                return cur
            if isinstance(cur_obs, (int, float)) and not isinstance(cur_obs, bool) and float(cur_obs) == obs_f:
                # R15-R2-P2-A: equal observed_at parity with MemoryStore — preserve existing provider_remaining_until
                # when incoming is None, install/retain min when incoming is provided, and advance paused_until if higher!
                cur_ru = cur.get("provider_remaining_until")
                has_cur_ru = isinstance(cur_ru, (int, float)) and not isinstance(cur_ru, bool)
                adv_paused = paused_until is not None and float(paused_until) > float(cur.get("provider_paused_until") or 0)
                upd_ru = remaining_until is not None and (not has_cur_ru or float(remaining_until) < float(cur_ru))
                if adv_paused or upd_ru:
                    eq_sets = ["expires_at = :ttl"]
                    eq_vals = {":ttl": {"N": str(int(now + 48 * 3600))}, ":obs": {"N": f"{obs_f:.6f}"}}
                    eq_conds = ["provider_observed_at = :obs"]
                    if adv_paused:
                        eq_sets.append("provider_paused_until = :until")
                        eq_vals[":until"] = {"N": f"{float(paused_until):.6f}"}
                        eq_conds.append("(attribute_not_exists(provider_paused_until) OR provider_paused_until < :until)")
                        if remaining is not None:
                            eq_sets.append("provider_remaining = :rem")
                            eq_vals[":rem"] = {"N": str(int(remaining))}
                        if reset_at is not None and float(reset_at) > float(cur.get("provider_reset_at") or 0):
                            eq_sets.append("provider_reset_at = :rst")
                            eq_vals[":rst"] = {"N": f"{float(reset_at):.6f}"}
                        if limit is not None:
                            eq_sets.append("provider_limit = :lim")
                            eq_vals[":lim"] = {"N": str(int(limit))}
                    if upd_ru:
                        eq_sets.append("provider_remaining_until = :rem_until")
                        eq_vals[":rem_until"] = {"N": f"{float(remaining_until):.6f}"}
                        eq_conds.append("(attribute_not_exists(provider_remaining_until) OR provider_remaining_until > :rem_until)")
                    try:
                        res = self.client.update_item(
                            TableName=self.names[STATE],
                            Key={"match": {"S": QUOTA_ACCOUNT_KEY}},
                            UpdateExpression="SET " + ", ".join(eq_sets),
                            ConditionExpression=" AND ".join(eq_conds),
                            ExpressionAttributeValues=eq_vals,
                            ReturnValues="ALL_NEW",
                        )
                        return self._plain(res.get("Attributes", {}))
                    except ClientError as error:
                        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                            raise
                        return self.get_quota_account() or {"match": QUOTA_ACCOUNT_KEY}
                return cur
            if not isinstance(cur_obs, (int, float)) or obs_f > float(cur_obs):
                obs_sets = ["expires_at = :ttl", "provider_observed_at = :obs"]
                obs_removes = []
                obs_vals = {":ttl": {"N": str(int(now + 48 * 3600))}, ":obs": {"N": f"{obs_f:.6f}"}}
                if remaining_until is not None:
                    obs_sets.append("provider_remaining_until = :rem_until")
                    obs_vals[":rem_until"] = {"N": f"{float(remaining_until):.6f}"}
                else:
                    obs_removes.append("provider_remaining_until")
                obs_expr = "SET " + ", ".join(obs_sets) + ((" REMOVE " + ", ".join(obs_removes)) if obs_removes else "")
                try:
                    res = self.client.update_item(
                        TableName=self.names[STATE],
                        Key={"match": {"S": QUOTA_ACCOUNT_KEY}},
                        UpdateExpression=obs_expr,
                        ConditionExpression="attribute_not_exists(provider_observed_at) OR provider_observed_at < :obs",
                        ExpressionAttributeValues=obs_vals,
                        ReturnValues="ALL_NEW",
                    )
                    return self._plain(res.get("Attributes", {}))
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                        raise
                    return self.get_quota_account() or {"match": QUOTA_ACCOUNT_KEY}
        return cur

    def can_consume_daily_quota(self, utc_day, budget, *, now, reserve=0, inflight=0):
        """Read-only durable quota check (zero mutation / zero charge — Claude R4 P2-6, PL-46)."""
        acct = self.get_quota_account()
        if acct is not None:
            paused_until = acct.get("provider_paused_until") or 0
            if paused_until > now:
                return False, acct
        key = f"{QUOTA_PREFIX}{utc_day}"
        existing = self.get_state(key)
        if existing is not None:
            rem = existing.get("provider_remaining")
            # R4-P2-3 / R10-P1-1: cap block deadline with min(provider_reset_at or UTC day end, provider_remaining_until).
            block_until = _quota_block_until(utc_day, existing)
            if rem is not None and (rem - max(0, int(inflight))) <= reserve and block_until > now:
                return False, existing
            if budget > 0 and existing.get("live_calls", 0) >= budget:
                return False, existing
        return True, existing or {"match": key, "live_calls": 0}

    def consume_daily_quota(self, utc_day, budget, *, now, reserve=0, skip_reads=False):
        from botocore.exceptions import ClientError

        key = f"{QUOTA_PREFIX}{utc_day}"
        existing = None
        if not skip_reads:
            allowed, existing = self.can_consume_daily_quota(utc_day, budget, now=now, reserve=reserve)
            if not allowed:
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

    def record_provider_quota(self, utc_day, *, remaining, reset_at, limit=None, now, paused_until=None, remaining_until=None):
        from botocore.exceptions import ClientError

        # Astra P1-07: durably establish monotonic account-wide embargo FIRST before UTC-day telemetry!
        if paused_until is not None:
            self.record_provider_embargo(paused_until, remaining=remaining, limit=limit, reset_at=reset_at, now=now)
        key = f"{QUOTA_PREFIX}{utc_day}"
        now_f = float(now)
        obs_str = f"{now_f:.6f}"
        rem_until_str = f"{float(remaining_until):.6f}" if remaining_until is not None else None
        base_sets = ["expires_at = :ttl"]
        base_vals = {":ttl": {"N": str(int(now_f + 48 * 3600))}}
        if limit is not None:
            base_sets.append("provider_limit = :lim")
            base_vals[":lim"] = {"N": str(int(limit))}

        def _try_update(sets, vals, *, cond=None, removes=()):
            expr = "SET " + ", ".join(sets)
            if removes:
                expr += " REMOVE " + ", ".join(removes)
            kwargs = {
                "TableName": self.names[STATE],
                "Key": {"match": {"S": key}},
                "UpdateExpression": expr,
                "ExpressionAttributeValues": vals,
                "ReturnValues": "ALL_NEW",
            }
            if cond is not None:
                kwargs["ConditionExpression"] = cond
            res = self.client.update_item(**kwargs)
            return self._plain(res.get("Attributes", {}))

        def _try_update_atomic_obs(sets, vals, *, cond, removes=(), preserve_rem_until_on_older=True):
            # R12-P2-1 / R14-P1-3: commit BOTH quota values AND provider_observed_at = :obs in ONE atomic UpdateItem first!
            # ONLY on ConditionalCheckFailedException, read get_state(key) once: if cur_obs > now_f, retry WITHOUT
            # touching provider_observed_at — and unless crossing an expired boundary or advancing to a strictly newer
            # window, preserve any newer observation's active provider_remaining_until cap!
            try:
                return _try_update(
                    sets + ["provider_observed_at = :obs"],
                    {**vals, ":obs": {"N": obs_str}},
                    cond=f"({cond}) AND (attribute_not_exists(provider_observed_at) OR provider_observed_at <= :obs)",
                    removes=removes,
                )
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise
            cur = self.get_state(key)
            cur_obs = cur.get("provider_observed_at") if isinstance(cur, dict) else None
            if isinstance(cur_obs, (int, float)) and not isinstance(cur_obs, bool) and float(cur_obs) > now_f:
                cur_rst = cur.get("provider_reset_at") if isinstance(cur, dict) else None
                advancing_window = (
                    isinstance(cur_rst, (int, float))
                    and reset_at is not None
                    and (
                        float(cur_rst) < float(reset_at) - 60.0
                        or (float(cur_rst) <= now_f and float(reset_at) >= now_f and float(reset_at) > float(cur_rst))
                    )
                )
                fb_vals = dict(vals)
                fb_cond = cond
                if preserve_rem_until_on_older and not advancing_window:
                    fb_removes = tuple(a for a in removes if a != "provider_remaining_until")
                    # R15-R2-P1-5(b): when an older observation carries remaining_until, preserve min(cur_ru, remaining_until)
                    # and guard provider_remaining_until atomically so a tighter newer cap is NEVER widened!
                    if remaining_until is not None and ":rem_until" in fb_vals:
                        cur_ru = cur.get("provider_remaining_until")
                        if isinstance(cur_ru, (int, float)) and not isinstance(cur_ru, bool):
                            cur_ru_f = float(cur_ru)
                            eff_ru_f = min(cur_ru_f, float(remaining_until))
                            fb_vals[":rem_until"] = {"N": f"{eff_ru_f:.6f}"}
                            fb_vals[":cur_ru"] = {"N": f"{cur_ru_f:.6f}"}
                            fb_cond = f"({cond}) AND provider_remaining_until = :cur_ru"
                        else:
                            fb_cond = f"({cond}) AND attribute_not_exists(provider_remaining_until)"
                else:
                    fb_removes = removes
                return _try_update(sets, fb_vals, cond=fb_cond, removes=fb_removes)
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": "cond"}}, "UpdateItem")

        rem_extra_sets = ["provider_remaining_until = :rem_until"] if rem_until_str is not None else []
        rem_extra_vals = {":rem_until": {"N": rem_until_str}} if rem_until_str is not None else {}
        rem_extra_removes = () if rem_until_str is not None else ("provider_remaining_until",)
        rem_cond = (
            "(attribute_not_exists(provider_remaining) OR provider_remaining > :rem "
            "OR (provider_remaining = :rem AND (attribute_not_exists(provider_remaining_until) OR provider_remaining_until < :rem_until OR provider_remaining_until > :rem_until)))"
            if rem_until_str is not None
            else "(attribute_not_exists(provider_remaining) OR provider_remaining > :rem)"
        )
        floor_guard = "(attribute_not_exists(provider_window_floor) OR provider_window_floor <= :now_f)"
        floor_guard_rst = "(attribute_not_exists(provider_window_floor) OR (provider_window_floor <= :now_f AND provider_window_floor < :rst))"
        rem_until_active = "(attribute_not_exists(provider_remaining_until) OR provider_remaining_until > :now_f)"

        # R1-P2-3 / R2-P2-4c / R3-P2-3 / R4-P1-1 / R10-P1-1 / R10-P1-2 / R11-P1-2 / R12-P1-3 / R12-P1-4 / R12-P2-1 /
        # R13-P1-3 / R13-P1-4 / R13-P1-5 / R13-P2-1 / R15-P1-1 / R15-R2-P1-1 / R15-R2-P1-2 / R15-R2-P1-5:
        if remaining is not None and reset_at is not None:
            rst_f = float(reset_at)
            rst_str = f"{rst_f:.6f}"
            rst_cutoff_str = f"{rst_f - 60.0:.6f}"
            rst_plus_60_str = f"{rst_f + 60.0:.6f}"
            rem_i = int(remaining)
            for _attempt in range(3):
                try:
                    # Attempt 1: active-window / non-expired-boundary fast path (1 atomic UpdateItem).
                    return _try_update_atomic_obs(
                        base_sets + ["provider_remaining = :rem", "provider_reset_at = :rst"] + rem_extra_sets,
                        {
                            **base_vals,
                            **rem_extra_vals,
                            ":rem": {"N": str(rem_i)},
                            ":rst": {"N": rst_str},
                            ":rst_cutoff": {"N": rst_cutoff_str},
                            ":now_f": {"N": obs_str},
                        },
                        cond=(
                            f"{floor_guard_rst} AND {rem_until_active} AND ("
                            f"(attribute_not_exists(provider_reset_at) AND {rem_cond}) "
                            f"OR (provider_reset_at > :now_f AND provider_reset_at <= :rst AND ({rem_cond} OR provider_reset_at < :rst_cutoff))"
                            ")"
                        ),
                        removes=rem_extra_removes,
                    )
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                        raise
                try:
                    # Attempt 2: active same-window jitter (cur_rst in (rst, rst + 60.0]) -> lower remaining / install cap ONLY without rewinding provider_reset_at!
                    return _try_update_atomic_obs(
                        base_sets + ["provider_remaining = :rem"] + rem_extra_sets,
                        {
                            **base_vals,
                            **rem_extra_vals,
                            ":rem": {"N": str(rem_i)},
                            ":rst": {"N": rst_str},
                            ":rst_plus_60": {"N": rst_plus_60_str},
                            ":now_f": {"N": obs_str},
                        },
                        cond=(
                            f"{floor_guard_rst} AND {rem_until_active} "
                            "AND provider_reset_at > :rst AND provider_reset_at <= :rst_plus_60 "
                            f"AND {rem_cond}"
                        ),
                        removes=rem_extra_removes,
                    )
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                        raise
                # Boundary-crossing step (R13-P1-4 / R15-P1-1 / R15-R2-P1-1 / R15-R2-P1-2): handle expired provider_reset_at
                # (incoming rst_f >= now_f and rst_f > old_rst, incl. reset_seconds=0, OR explicit > 60.0 s) or expired
                # provider_remaining_until recovery atomically while recording provider_window_floor = max(prev_floor, crossed)!
                cur_row = self.get_state(key)
                if isinstance(cur_row, dict):
                    old_rst = cur_row.get("provider_reset_at")
                    old_rem_until = cur_row.get("provider_remaining_until")
                    old_rst_expired_new_win = (
                        isinstance(old_rst, (int, float))
                        and float(old_rst) <= now_f
                        and (
                            (rst_f >= now_f and rst_f > float(old_rst))
                            or float(old_rst) < rst_f - 60.0
                        )
                    )
                    old_rem_until_expired = (
                        isinstance(old_rem_until, (int, float))
                        and float(old_rem_until) <= now_f
                        and not (isinstance(old_rst, (int, float)) and float(old_rst) > rst_f + 60.0)
                    )
                    if old_rst_expired_new_win or old_rem_until_expired:
                        crossed = []
                        if old_rst_expired_new_win:
                            crossed.append(float(old_rst))
                        if old_rem_until_expired:
                            crossed.append(float(old_rem_until))
                        prev_floor = cur_row.get("provider_window_floor")
                        new_floor_f = max(crossed + ([float(prev_floor)] if isinstance(prev_floor, (int, float)) else []))
                        bc_sets = base_sets + ["provider_remaining = :rem", "provider_window_floor = :floor"] + rem_extra_sets
                        bc_vals = {
                            **base_vals,
                            **rem_extra_vals,
                            ":rem": {"N": str(rem_i)},
                            ":rst": {"N": rst_str},
                            ":now_f": {"N": obs_str},
                            ":floor": {"N": f"{new_floor_f:.6f}"},
                        }
                        bc_conds = [floor_guard_rst]
                        if isinstance(old_rst, (int, float)):
                            bc_conds.append("provider_reset_at = :old_rst")
                            bc_vals[":old_rst"] = {"N": f"{float(old_rst):.6f}"}
                            if rst_f >= float(old_rst):
                                bc_sets.append("provider_reset_at = :rst")
                        else:
                            bc_conds.append("attribute_not_exists(provider_reset_at)")
                            bc_sets.append("provider_reset_at = :rst")
                        if old_rem_until_expired:
                            bc_conds.append("provider_remaining_until = :old_rem_until")
                            bc_vals[":old_rem_until"] = {"N": f"{float(old_rem_until):.6f}"}
                        try:
                            return _try_update_atomic_obs(
                                bc_sets,
                                bc_vals,
                                cond=" AND ".join(bc_conds),
                                removes=rem_extra_removes,
                                preserve_rem_until_on_older=False,
                            )
                        except ClientError as error:
                            if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                                raise
                            if _attempt < 2:
                                continue
                break
            same_win_rst_cond = (
                "(attribute_not_exists(provider_reset_at) OR (provider_reset_at >= :rst_cutoff AND provider_reset_at < :rst AND provider_reset_at > :now_f))"
                if rst_f >= now_f
                else "(attribute_not_exists(provider_reset_at) OR (provider_reset_at >= :rst_cutoff AND provider_reset_at < :rst))"
            )
            try:
                # Attempt 3 (R5-P1-2 / R13-P2-1 / R15-P1-1): out-of-order STRICTLY HIGHER remaining (provider_remaining < :rem)
                # initializes or advances same-window provider_reset_at ONLY (preserves Attempt3Ddb 3-call contract!).
                return _try_update(
                    base_sets + ["provider_reset_at = :rst"],
                    {
                        **base_vals,
                        ":rem": {"N": str(rem_i)},
                        ":rst": {"N": rst_str},
                        ":rst_cutoff": {"N": rst_cutoff_str},
                        ":now_f": {"N": obs_str},
                    },
                    cond=(
                        f"{floor_guard_rst} "
                        "AND (attribute_not_exists(provider_remaining) OR provider_remaining < :rem) "
                        f"AND {same_win_rst_cond}"
                    ),
                )
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise
            try:
                # Attempt 4a (R13-P1-3 / R13-P2-1 / R15-P1-1): equal-remaining reset fill/advance commits BOTH provider_reset_at
                # AND monotonic provider_observed_at in ONE atomic write, NEVER removing provider_remaining_until!
                return _try_update_atomic_obs(
                    base_sets + ["provider_reset_at = :rst"],
                    {
                        **base_vals,
                        ":rem": {"N": str(rem_i)},
                        ":rst": {"N": rst_str},
                        ":rst_cutoff": {"N": rst_cutoff_str},
                        ":now_f": {"N": obs_str},
                    },
                    cond=(
                        f"{floor_guard_rst} AND provider_remaining = :rem "
                        f"AND {same_win_rst_cond}"
                    ),
                )
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise
            try:
                # Attempt 4b (R11-P1-2): equal-remaining same-window observation (provider_reset_at already >= :rst) advances provider_observed_at!
                return _try_update(
                    base_sets + ["provider_observed_at = :obs"],
                    {
                        **base_vals,
                        ":obs": {"N": obs_str},
                        ":now_f": {"N": obs_str},
                        ":rem": {"N": str(rem_i)},
                        ":rst": {"N": rst_str},
                        ":rst_plus_60": {"N": rst_plus_60_str},
                    },
                    cond=(
                        f"{floor_guard_rst} "
                        "AND (attribute_not_exists(provider_reset_at) OR provider_reset_at <= :rst_plus_60) "
                        "AND provider_remaining = :rem "
                        "AND (attribute_not_exists(provider_observed_at) OR provider_observed_at < :obs)"
                    ),
                )
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                    return self.get_state(key) or {"match": key}
                raise

        if remaining is not None:
            rem_i = int(remaining)
            for _attempt in range(3):
                try:
                    active_cond = (
                        f"{floor_guard} AND {rem_until_active} AND (attribute_not_exists(provider_reset_at) OR provider_reset_at > :now_f) "
                        f"AND {rem_cond}"
                    )
                    return _try_update_atomic_obs(
                        base_sets + ["provider_remaining = :rem"] + rem_extra_sets,
                        {**base_vals, **rem_extra_vals, ":rem": {"N": str(rem_i)}, ":now_f": {"N": obs_str}},
                        cond=active_cond,
                        removes=rem_extra_removes,
                    )
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                        raise
                # R12-P1-3 / R13-P1-4: previous reset_at OR provider_remaining_until already expired -> capture exact boundary,
                # persist provider_window_floor = max(prev_floor, crossed), replace remaining, and REMOVE expired attributes atomically!
                cur_row = self.get_state(key)
                if isinstance(cur_row, dict):
                    old_rst = cur_row.get("provider_reset_at")
                    old_rem_until = cur_row.get("provider_remaining_until")
                    old_rst_expired = isinstance(old_rst, (int, float)) and float(old_rst) <= now_f
                    old_rem_until_expired = isinstance(old_rem_until, (int, float)) and float(old_rem_until) <= now_f
                    if old_rst_expired or old_rem_until_expired:
                        crossed = []
                        if old_rst_expired:
                            crossed.append(float(old_rst))
                        if old_rem_until_expired:
                            crossed.append(float(old_rem_until))
                        prev_floor = cur_row.get("provider_window_floor")
                        new_floor_f = max(crossed + ([float(prev_floor)] if isinstance(prev_floor, (int, float)) else []))
                        bc_vals = {
                            **base_vals,
                            **rem_extra_vals,
                            ":rem": {"N": str(rem_i)},
                            ":now_f": {"N": obs_str},
                            ":floor": {"N": f"{new_floor_f:.6f}"},
                        }
                        bc_conds = [floor_guard]
                        bc_removes = rem_extra_removes
                        if old_rst_expired:
                            bc_conds.append("provider_reset_at = :old_rst")
                            bc_vals[":old_rst"] = {"N": f"{float(old_rst):.6f}"}
                            bc_removes = ("provider_reset_at",) + bc_removes
                        else:
                            bc_conds.append("(attribute_not_exists(provider_reset_at) OR provider_reset_at > :now_f)")
                        if old_rem_until_expired:
                            bc_conds.append("provider_remaining_until = :old_rem_until")
                            bc_vals[":old_rem_until"] = {"N": f"{float(old_rem_until):.6f}"}
                        try:
                            return _try_update_atomic_obs(
                                base_sets + ["provider_remaining = :rem", "provider_window_floor = :floor"] + rem_extra_sets,
                                bc_vals,
                                cond=" AND ".join(bc_conds),
                                removes=bc_removes,
                                preserve_rem_until_on_older=False,
                            )
                        except ClientError as error:
                            if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                                raise
                            if _attempt < 2:
                                continue
                break
            try:
                # Equal-remaining observation in active window (>= provider_window_floor) advances provider_observed_at!
                return _try_update(
                    base_sets + ["provider_observed_at = :obs"],
                    {
                        **base_vals,
                        ":obs": {"N": obs_str},
                        ":rem": {"N": str(rem_i)},
                        ":now_f": {"N": obs_str},
                    },
                    cond=(
                        f"{floor_guard} AND (attribute_not_exists(provider_reset_at) OR provider_reset_at > :now_f) "
                        "AND provider_remaining = :rem "
                        "AND (attribute_not_exists(provider_observed_at) OR provider_observed_at < :obs)"
                    ),
                )
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                    return self.get_state(key) or {"match": key}
                raise

        if reset_at is not None:
            rst_f = float(reset_at)
            rst_str = f"{rst_f:.6f}"
            rst_cutoff_str = f"{rst_f - 60.0:.6f}"
            for _attempt in range(3):
                try:
                    # Attempt 1 (R4-P1-1a / R14-P1-2): strictly newer window (non-expired cur_rst & non-expired remaining_until)
                    # -> advance provider_reset_at AND REMOVE stale provider_remaining!
                    return _try_update(
                        base_sets + ["provider_reset_at = :rst"],
                        {**base_vals, ":rst": {"N": rst_str}, ":rst_cutoff": {"N": rst_cutoff_str}, ":now_f": {"N": obs_str}},
                        cond=f"{floor_guard_rst} AND {rem_until_active} AND attribute_exists(provider_reset_at) AND provider_reset_at < :rst_cutoff AND provider_reset_at > :now_f",
                        removes=("provider_remaining", "provider_remaining_until"),
                    )
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                        raise
                # Boundary-crossing step (R13-P1-4 / R14-P1-2 / R15-P1-1 / R15-R2-P1-1 / R15-R2-P1-2) for reset-only new_window
                # across expired cur_rst <= now_f (incl. reset_seconds=0 where rst_f == now_f > cur_rst) and/or expired provider_remaining_until <= now_f!
                cur_row = self.get_state(key)
                old_rst = cur_row.get("provider_reset_at") if isinstance(cur_row, dict) else None
                old_rem_until = cur_row.get("provider_remaining_until") if isinstance(cur_row, dict) else None
                old_rst_new_win = (
                    isinstance(old_rst, (int, float))
                    and (
                        float(old_rst) < rst_f - 60.0
                        or (float(old_rst) <= now_f and rst_f >= now_f and rst_f > float(old_rst))
                    )
                )
                old_rst_expired = old_rst_new_win and float(old_rst) <= now_f
                old_rem_until_expired = old_rst_new_win and isinstance(old_rem_until, (int, float)) and float(old_rem_until) <= now_f
                if old_rst_expired or old_rem_until_expired:
                    crossed = []
                    if old_rst_expired:
                        crossed.append(float(old_rst))
                    if old_rem_until_expired:
                        crossed.append(float(old_rem_until))
                    prev_floor = cur_row.get("provider_window_floor")
                    new_floor_f = max(crossed + ([float(prev_floor)] if isinstance(prev_floor, (int, float)) else []))
                    bc_conds = [floor_guard_rst, "provider_reset_at = :old_rst"]
                    bc_vals = {
                        **base_vals,
                        ":rst": {"N": rst_str},
                        ":now_f": {"N": obs_str},
                        ":old_rst": {"N": f"{float(old_rst):.6f}"},
                        ":floor": {"N": f"{new_floor_f:.6f}"},
                    }
                    if old_rem_until_expired:
                        bc_conds.append("provider_remaining_until = :old_rem_until")
                        bc_vals[":old_rem_until"] = {"N": f"{float(old_rem_until):.6f}"}
                    try:
                        return _try_update(
                            base_sets + ["provider_reset_at = :rst", "provider_window_floor = :floor"],
                            bc_vals,
                            cond=" AND ".join(bc_conds),
                            removes=("provider_remaining", "provider_remaining_until"),
                        )
                    except ClientError as error:
                        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                            raise
                        if _attempt < 2:
                            continue
                break
            ro_same_win_cond = (
                "(attribute_not_exists(provider_reset_at) OR (provider_reset_at >= :rst_cutoff AND provider_reset_at < :rst AND provider_reset_at > :now_f))"
                if rst_f >= now_f
                else "(attribute_not_exists(provider_reset_at) OR (provider_reset_at >= :rst_cutoff AND provider_reset_at < :rst))"
            )
            try:
                # Attempt 2: first-time or same-window monotonic advance (provider_reset_at < :rst) keeping provider_remaining!
                return _try_update(
                    base_sets + ["provider_reset_at = :rst"],
                    {**base_vals, ":rst": {"N": rst_str}, ":rst_cutoff": {"N": rst_cutoff_str}, ":now_f": {"N": obs_str}},
                    cond=f"{floor_guard_rst} AND {ro_same_win_cond}",
                )
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                    return self.get_state(key) or {"match": key}
                raise

        return _try_update(base_sets, base_vals)

    def record_handoff_funnel(
        self,
        provider,
        utc_day,
        match,
        *,
        eligible,
        compared,
        matched,
        mismatched,
        skipped_reasons=(),
        mismatch_count=0,
        resolved_count=0,
        now=None,
        check_seq=None,
        resolved_by_seq=None,
    ):
        from botocore.exceptions import ClientError

        key = f"{HANDOFF_AUDIT_PREFIX}{provider}#{utc_day}"
        now_ts = int(time.time() if now is None else now)
        for attempt in range(3):
            existing = self.get_state(key)
            prev_rev = int(existing.get("audit_rev", 0) or 0) if existing else None
            doc = _merge_handoff_funnel_doc(
                existing,
                key,
                provider,
                utc_day,
                match,
                eligible=eligible,
                compared=compared,
                matched=matched,
                mismatched=mismatched,
                skipped_reasons=skipped_reasons,
                mismatch_count=mismatch_count,
                resolved_count=resolved_count,
                now=now_ts,
                check_seq=check_seq,
                resolved_by_seq=resolved_by_seq,
            )
            args = {"TableName": self.names[STATE], "Item": self._item(doc)}
            if prev_rev is None:
                args["ConditionExpression"] = "attribute_not_exists(#m)"
                args["ExpressionAttributeNames"] = {"#m": "match"}
            else:
                args["ConditionExpression"] = "audit_rev = :prev"
                args["ExpressionAttributeValues"] = {":prev": {"N": str(prev_rev)}}
            try:
                self.client.put_item(**args)
                return doc
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException" and attempt < 2:
                    continue
                raise
        return self.get_state(key) or {"match": key}
