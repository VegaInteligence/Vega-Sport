"""The live ingestor (doc "Live"): the only process that talks to the live provider.

One feed per match in progress, never one per viewer. EventBridge Scheduler starts it
before the day's first kick-off (live.yaml); it stops by itself once no match is under
way or waiting for core (--until-idle), or within <= 30 s when its schedule is disabled
or its TaskDefinitionArn changes.

Each round:
1. lease: the ingestor holds its own lease (acquired before PostgreSQL connects) and
   renews it on a fresh clock every 20 s; every DynamoDB write is transactionally fenced
   on `lease#ingestor` and `revision = :prev`;
2. track: discover upcoming / in-play fixtures (zero HTTP for PitchAPI) and refresh all
   tracked matches by stable internal `match_id` every 60 s (including key rotation
   partition migration and competition eligibility checks);
3. follow: poll due matches (wave-by-wave bounded 4-worker HTTP pool for PitchAPI),
   enforce freshness monotonicity with durable watermarks, reconcile events onto a
   durable per-match `seq` ledger (zero fabricated VAR cancellations, persisted
   unresolved score drops, tombstone removal), merge team stats non-destructively,
   commit atomically, and broadcast strict public allowlist payloads on /live/match/{id}
   (gated on V2_LIVE_EXPOSURE == "public");
4. hand over: read coherent REPEATABLE READ core state (throttled per settled match),
   commit ops.live_discrepancies in PostgreSQL FIRST, then checkpoint DynamoDB state
   and shorten TTL child-first without resurrecting tombstones.

    python -m vega.live --until-idle             # the provider named by V2_LIVE_PROVIDER
    python -m vega.live --replay feed.json --once  # a recorded feed, through the real circuit
"""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import signal
import socket
import sys
import time
from urllib.request import urlopen
import uuid

import psycopg

from ..sources import normalize as normalize_name
from . import handoff
from .adapters import ADAPTERS, ReplayAdapter
from .broadcast import AppSyncPublisher
from .link import link, player, players_by_keys, public_id
from .model import FAMILIES, GOAL_TYPES, TEAM_STATS, Fixture, LiveError
from .pitchapi_adapter import AuthFailedError, PROVISIONAL_FINISH_WAIT
from .store import INGESTOR, DynamoStore, LeaseLostError

AHEAD = timedelta(minutes=30)  # a match is tracked from 30 minutes before kick-off
MATCH_SPAN = timedelta(hours=3)  # standard span before timeout cut
MAX_LIVE_SPAN = timedelta(hours=4, minutes=30)  # weather-delay ceiling when provider stays live
WEATHER_CONTACT_WINDOW = timedelta(minutes=30)
HANDOFF_MAX_WAIT = timedelta(hours=6)  # cap --until-idle wait when core never settles (#170)
HANDOFF_CHECK_INTERVAL = 30.0  # throttle core_view() per settled match (P2-13)
LEASE = timedelta(seconds=60)  # renewed every 20 s on a fresh clock
LEASE_RENEW_INTERVAL = 20.0
TRACK_INTERVAL = 60.0
STATE_REFRESH_INTERVAL = 60.0
SCHEDULE_CHECK_INTERVAL = 30.0
SCHEDULE_MAX_CONSECUTIVE_ERRORS = 3
SCHEDULE_MAX_ERROR_SECONDS = 90.0
PLAYER_POS_TTL = 900.0  # 15 minutes
PLAYER_NEG_TTL = 120.0  # 2 minutes
DB_RECONNECT_MAX_SECONDS = 600.0

STATE_FIELDS = ("status", "minute", "minute_added", "period", "home_score", "away_score")
EVENT_FIELDS = ("event_type", "minute", "minute_added", "period", "team_id", "player_id", "related_player_id", "player_name", "is_cancelled")
PUBLIC_EVENT_FIELDS = ("seq", "revision", "event_type", "minute", "minute_added", "period", "team_id", "player_id", "related_player_id", "player_name", "is_cancelled")
PUBLIC_STAT_FIELDS = ("team_id", "revision", *TEAM_STATS)
_WATERMARK_NEWEST_KEYS = ("last_fetched_at", "last_fresh_at", "last_live_contact_at", "last_contact_at", "last_polled_at")
_META_CACHE_KEYS = ("home_canon_id", "away_canon_id", "core_source", "is_neutral", "is_current_season")
_DEFAULT_PLAYER = player


class NoopPublisher:
    """Shadow-mode publisher: never emits to AppSync Events while V2_LIVE_EXPOSURE != 'public'."""

    def publish(self, match, messages):
        return None


def _now():
    return datetime.now(timezone.utc)


def _iso(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _when(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _td_id(arn_or_id):
    if not isinstance(arn_or_id, str) or not arn_or_id.strip():
        return None
    text = arn_or_id.strip()
    if "/" in text:
        return text.rsplit("/", 1)[-1]
    return text


def _ecs_task_definition_id(timeout=2.0):
    """Read this running ECS task's own family:revision from Task Metadata V4 (P1-03 / Fable P2-9)."""
    uri = os.environ.get("ECS_CONTAINER_METADATA_URI_V4")
    if not uri:
        return None
    try:
        with urlopen(uri.rstrip("/") + "/task", timeout=timeout) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    if not isinstance(doc, dict):
        return None
    if doc.get("TaskDefinitionArn"):
        return _td_id(doc["TaskDefinitionArn"])
    family, rev = doc.get("Family"), doc.get("Revision")
    if family and rev is not None:
        return f"{family}:{rev}"
    return None


def _event_category(event_type):
    if event_type in GOAL_TYPES:
        return "goal"
    # Keep yellow_card and red_card strictly separate (P1-09: never morph yellow into red!).
    if event_type == "yellow_card":
        return "yellow_card"
    if event_type == "red_card":
        return "red_card"
    if event_type == "substitution":
        return "substitution"
    return event_type


def _actor_key(player_id, player_name):
    if player_id:
        return ("id", player_id)
    if player_name:
        norm = normalize_name(player_name)
        if norm:
            return ("name", norm)
    return None


def _same_actor(a_pid, a_name, b_pid, b_name):
    if a_pid and b_pid:
        return a_pid == b_pid
    a_norm = normalize_name(a_name) if a_name else ""
    b_norm = normalize_name(b_name) if b_name else ""
    return bool(a_norm and b_norm and a_norm == b_norm)


def _public_event(item):
    out = {k: item[k] for k in PUBLIC_EVENT_FIELDS if k in item and item[k] is not None}
    out["is_cancelled"] = bool(item.get("is_cancelled", False))
    return out


def _public_stat(item):
    return {k: item.get(k) for k in PUBLIC_STAT_FIELDS if k in item and item.get(k) is not None}


def _merge_state_cache(loaded, cached):
    """Merge newest-wins freshness watermarks & in-memory core metadata onto a store-loaded state."""
    if not cached:
        return dict(loaded)
    merged = dict(loaded)
    for k in _META_CACHE_KEYS:
        if k not in merged and k in cached:
            merged[k] = cached[k]
    for k in _WATERMARK_NEWEST_KEYS:
        c_val = cached.get(k)
        l_val = merged.get(k)
        if c_val is not None:
            if l_val is None or _when(c_val) > _when(l_val):
                merged[k] = c_val
    # Preserve earliest unconfirmed_fresh_since while no fresh frame has been confirmed yet.
    if not merged.get("last_fresh_at"):
        c_unc, l_unc = cached.get("unconfirmed_fresh_since"), merged.get("unconfirmed_fresh_since")
        if c_unc is not None and (l_unc is None or _when(c_unc) < _when(l_unc)):
            merged["unconfirmed_fresh_since"] = c_unc
    return merged


def _emit_freshness_emf(age_seconds, now, log=print):
    if os.environ.get("VEGA_EMF_METRICS") != "1":
        return
    payload = {
        "_aws": {
            "Timestamp": int(now.timestamp() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": "Vega/Live",
                    "Dimensions": [[]],
                    "Metrics": [{"Name": "MaxFreshnessAgeSeconds", "Unit": "Seconds"}],
                }
            ],
        },
        "MaxFreshnessAgeSeconds": max(0, int(round(age_seconds))),
    }
    log(json.dumps(payload, separators=(",", ":")))


class ScheduleGuard:
    """Layer 1 kill-switch & task-definition rollout watcher (polls scheduler:GetSchedule every 30 s)."""

    def __init__(
        self,
        schedule_name,
        *,
        client=None,
        region=None,
        interval=SCHEDULE_CHECK_INTERVAL,
        initial_task_def_arn=None,
        metadata_fn=None,
        max_consecutive_errors=SCHEDULE_MAX_CONSECUTIVE_ERRORS,
        max_error_seconds=SCHEDULE_MAX_ERROR_SECONDS,
        log=print,
    ):
        self.schedule_name = schedule_name
        self._client = client
        self._region = region
        self.interval = float(interval)
        self.max_consecutive_errors = int(max_consecutive_errors)
        self.max_error_seconds = float(max_error_seconds)
        if initial_task_def_arn is not None:
            self._initial_td_id = _td_id(initial_task_def_arn)
        else:
            fn = metadata_fn if metadata_fn is not None else _ecs_task_definition_id
            self._initial_td_id = _td_id(fn())
        self._last_check = None
        self._consecutive_errors = 0
        self._error_since = None
        self.log = log

    def _get_client(self):
        if self._client is None:
            import boto3
            from botocore.config import Config

            self._client = boto3.client(
                "scheduler",
                region_name=self._region,
                config=Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 1}),
            )
        return self._client

    def check(self, now):
        if not self.schedule_name:
            return None
        if self._last_check is not None and (now - self._last_check).total_seconds() < self.interval:
            return None
        self._last_check = now
        try:
            resp = self._get_client().get_schedule(Name=self.schedule_name)
        except Exception as err:
            self._consecutive_errors += 1
            if self._error_since is None:
                self._error_since = now
            self.log(f"live schedule={self.schedule_name} outcome=schedule_check_error count={self._consecutive_errors} error={type(err).__name__}")
            if (
                self._consecutive_errors >= self.max_consecutive_errors
                or (now - self._error_since).total_seconds() >= self.max_error_seconds
            ):
                self.log(f"live schedule={self.schedule_name} outcome=schedule_check_failed")
                return "schedule_check_failed"
            return None
        self._consecutive_errors = 0
        self._error_since = None
        if resp.get("State") == "DISABLED":
            self.log(f"live schedule={self.schedule_name} outcome=schedule_disabled")
            return "schedule_disabled"
        td_arn = ((resp.get("Target") or {}).get("EcsParameters") or {}).get("TaskDefinitionArn")
        td_id = _td_id(td_arn)
        if self._initial_td_id is None:
            self._initial_td_id = td_id
        elif td_id and td_id != self._initial_td_id:
            self.log(f"live schedule={self.schedule_name} outcome=task_def_changed from={self._initial_td_id} to={td_id}")
            return "task_def_changed"
        return None


class Ingestor:
    def __init__(
        self,
        conn,
        adapter,
        store,
        publisher,
        clock=_now,
        log=print,
        owner=None,
        *,
        schedule_guard=None,
        stop=None,
        state_refresh_interval=STATE_REFRESH_INTERVAL,
        track_interval=TRACK_INTERVAL,
    ):
        self.conn, self.adapter, self.store, self.publisher, self.clock, self.log = conn, adapter, store, publisher, clock, log
        self.owner = owner or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.schedule_guard = schedule_guard
        self._stop = stop
        self.state_refresh_interval = float(state_refresh_interval)
        self.track_interval = float(track_interval)
        self._player_cache = {}
        self._states_cache = {}
        self._events_cache = {}
        self._stats_cache = {}
        self._absence_frames = {}  # (match, seq) -> set of distinct fetched_at ISO strings
        self._handoff_next_check = {}  # match -> datetime for P2-13 settled-match throttling
        self._last_lease_at = None
        self._last_state_refresh = None
        self._last_track_at = None
        self._has_ingestor_lease = False
        self.stop_reason = None
        if hasattr(self.adapter, "set_context"):
            self.adapter.set_context(conn=self.conn, store=self.store, clock=self.clock, log=self.log)

    def set_conn(self, conn):
        self.conn = conn
        if hasattr(self.adapter, "set_context"):
            self.adapter.set_context(conn=conn)

    def _clear_caches(self):
        self._states_cache.clear()
        self._events_cache.clear()
        self._stats_cache.clear()
        self._last_state_refresh = None
        self._last_track_at = None

    def _should_stop(self, now=None):
        if self._stop and self._stop():
            self.stop_reason = self.stop_reason or "signal"
            return True
        if self.schedule_guard is not None:
            reason = self.schedule_guard.check(now or self.clock())
            if reason:
                self.stop_reason = reason
                return True
        return False

    def _fenced_kwargs(self, state=None, now=None, prev_revision=None):
        fenced = self._has_ingestor_lease or isinstance(self.store, DynamoStore) or (state is not None and state.get("lease_owner") is not None)
        if not fenced:
            return {}
        now_ts = (now or self.clock()).timestamp()
        out = {"owner": self.owner, "now": now_ts}
        if prev_revision is not None:
            out["prev_revision"] = prev_revision
        return out

    def _renew_ingestor_lease(self, *, initial=False):
        fresh_now = self.clock()
        if not initial and self._last_lease_at is not None and (fresh_now - self._last_lease_at).total_seconds() < LEASE_RENEW_INTERVAL:
            return True
        ok = self.store.lease(INGESTOR, self.owner, (fresh_now + LEASE).timestamp(), fresh_now.timestamp())
        if not ok:
            self._has_ingestor_lease = False
            self._clear_caches()
            if initial:
                self.log(f"live owner={self.owner} outcome=another-ingestor-runs")
                return False
            raise LeaseLostError("ingestor lease lost during renewal")
        self._last_lease_at = fresh_now
        self._has_ingestor_lease = True
        return True

    def _get_states(self, now, *, force=False):
        if force or self._last_state_refresh is None or (now - self._last_state_refresh).total_seconds() >= self.state_refresh_interval:
            loaded = list(self.store.states())
            prev_cache = self._states_cache
            self._states_cache = {
                s["match"]: _merge_state_cache(s, prev_cache.get(s["match"]))
                for s in loaded
            }
            self._last_state_refresh = now
        return list(self._states_cache.values())

    def _get_events(self, match):
        if match not in self._events_cache:
            self._events_cache[match] = list(self.store.events(match))
        return list(self._events_cache[match])

    def _get_stats(self, match):
        if match not in self._stats_cache:
            self._stats_cache[match] = list(self.store.stats(match))
        return list(self._stats_cache[match])

    def _persist_watermarks(self, state, updates, now):
        """Fenced non-revision-bumping watermark write so unchanged/stale polls survive reloads & restarts."""
        match = state["match"]
        dirty = {}
        for k, v in updates.items():
            if v is None:
                if k in state:
                    state.pop(k, None)
                    dirty[k] = None
            else:
                if state.get(k) != v:
                    state[k] = v
                    dirty[k] = v
        self._states_cache[match] = dict(state)
        if dirty and hasattr(self.store, "touch_watermarks"):
            self.store.touch_watermarks(match, dirty, **self._fenced_kwargs(state=state, now=now))

    def _resolve_players_batch(self, keys, now):
        provider = self.adapter.provider
        now_ts = now.timestamp()
        uncached = []
        for key in keys:
            if key is None:
                continue
            ck = (provider, key)
            entry = self._player_cache.get(ck)
            if entry is not None and entry[1] > now_ts:
                continue
            uncached.append(key)
        if uncached:
            unique = sorted(set(uncached))
            if player is _DEFAULT_PLAYER:
                resolved_map = players_by_keys(self.conn, provider, unique) if self.conn is not None else {}
                for k in unique:
                    val = resolved_map.get(k)
                    ttl = PLAYER_POS_TTL if val is not None else PLAYER_NEG_TTL
                    self._player_cache[(provider, k)] = (val, now_ts + ttl)
            else:
                for k in unique:
                    val = player(self.conn, provider, k)
                    ttl = PLAYER_POS_TTL if val is not None else PLAYER_NEG_TTL
                    self._player_cache[(provider, k)] = (val, now_ts + ttl)
        return {k: self._player_cache[(provider, k)][0] for k in keys if k is not None}

    def _resolve_player(self, key, now=None):
        if key is None:
            return None
        return self._resolve_players_batch([key], now or self.clock()).get(key)

    def _explicit_cancellations(self):
        return getattr(self.adapter, "explicit_cancellations", True)

    def _adapter_poll_due(self, state, now, **kwargs):
        fn = getattr(self.adapter, "poll_due", None)
        return fn(state, now, **kwargs) if fn is not None else True

    def _adapter_next_poll_at(self, state, now, **kwargs):
        fn = getattr(self.adapter, "next_poll_at", None)
        return fn(state, now, **kwargs) if fn is not None else now

    def _migrate_rotated_partition(self, state, new_key, now, states):
        """Migrate live state, events, and stats from old public partition `m_old` to `m_new` (P1-14 / Fable P2-10)."""
        old_match = state["match"]
        prev_rev = state.get("revision", 0)
        old_events = self._get_events(old_match)
        old_stats = self._get_stats(old_match)
        existing_new = self.store.get_state(new_key)
        new_gen = max(int((existing_new or {}).get("generation", 0)) + 1, int(now.timestamp()))
        new_rev = prev_rev + 1

        new_state = dict(state)
        new_state["match"] = new_key
        new_state["provider_match"] = new_key
        new_state["key_retired"] = False
        new_state["generation"] = new_gen
        new_state["revision"] = 0 if (old_events or old_stats) else new_rev
        new_state["updated_at"] = _iso(now)
        new_state.pop("replaced_by", None)
        new_state.pop("lease_owner", None)
        new_state.pop("lease_until", None)

        created = self.store.put_state(new_state, **self._fenced_kwargs(now=now))
        if not created:
            # Target partition already active; ensure provider_match points to new_key.
            return False
        if old_events or old_stats:
            if self.store.lease(new_key, self.owner, (now + LEASE).timestamp(), now.timestamp()):
                new_state["lease_owner"] = self.owner
                new_state["lease_until"] = (now + LEASE).timestamp()
            migrated_events = []
            for e in old_events:
                ne = dict(e)
                ne["match"] = new_key
                ne["generation"] = new_gen
                ne["revision"] = new_rev
                migrated_events.append(ne)
            migrated_stats = []
            for s in old_stats:
                ns = dict(s)
                ns["match"] = new_key
                ns["generation"] = new_gen
                ns["revision"] = new_rev
                migrated_stats.append(ns)
            prev_new = dict(new_state)
            new_state["revision"] = new_rev
            self.store.write_round(
                new_state,
                migrated_events,
                migrated_stats,
                prev_state=prev_new,
                **self._fenced_kwargs(state=new_state, now=now, prev_revision=0),
            )
            self._events_cache[new_key] = migrated_events
            self._stats_cache[new_key] = migrated_stats
        else:
            self._events_cache[new_key] = []
            self._stats_cache[new_key] = []

        # Retire/expire the old partition so readers and the ingestor stop using m_old.
        retired_old = dict(state)
        if self.store.lease(old_match, self.owner, (now + LEASE).timestamp(), now.timestamp()):
            retired_old["lease_owner"] = self.owner
            retired_old["lease_until"] = (now + LEASE).timestamp()
        retired_old["revision"] = prev_rev + 1
        retired_old["expires_at"] = max(1, int(now.timestamp()) - 60)
        retired_old["children_expires_at"] = retired_old["expires_at"]
        retired_old["live_finalized"] = True
        retired_old["replaced_by"] = new_key
        retired_old["updated_at"] = _iso(now)
        self.store.write_round(
            retired_old,
            [],
            [],
            prev_state=state,
            **self._fenced_kwargs(state=retired_old, now=now, prev_revision=prev_rev),
        )
        self._states_cache[old_match] = dict(retired_old)
        self._states_cache[new_key] = dict(new_state)
        if states is not None:
            if state in states:
                states.remove(state)
            states.append(new_state)
        self.log(f"live provider={self.adapter.name} match={old_match} new_match={new_key} outcome=key_rotated_migrated")
        return True

    def _refresh_tracked(self, now, states):
        refresh_fn = getattr(self.adapter, "refresh_tracked", None)
        if self.conn is None or not states or refresh_fn is None:
            return
        active = [s for s in states if s["expires_at"] > now.timestamp() and s.get("match_id") is not None]
        if not active:
            return
        info = refresh_fn(self.conn, [s["match_id"] for s in active])
        if not info:
            return
        for state in list(active):
            match = state["match"]
            row = info.get(state["match_id"])
            if row is None:
                continue
            prev_state_copy = dict(state)
            # Hydrate core team/neutral/season metadata in memory.
            for k in _META_CACHE_KEYS:
                if row.get(k) is not None:
                    state[k] = row[k]
            new_key = row.get("provider_key")
            core_status = row.get("status")
            new_kickoff = row.get("kickoff_at")
            eligible = row.get("eligible", True)

            # 1. Rescheduled > AHEAD while still scheduled -> conditionally delete row so --until-idle exits.
            if state["status"] == "scheduled" and new_kickoff is not None and new_kickoff > now + AHEAD:
                if self.store.delete_scheduled_state(
                    match,
                    revision=state.get("revision", 0),
                    **self._fenced_kwargs(state=state, now=now),
                ):
                    self._states_cache.pop(match, None)
                    self._events_cache.pop(match, None)
                    self._stats_cache.pop(match, None)
                    if state in states:
                        states.remove(state)
                    self.log(f"live provider={self.adapter.name} match={match} outcome=untracked_rescheduled")
                continue

            # 2. Mid-game key rotation onto a new public id (m_old -> m_new): migrate live partition!
            if new_key is not None and new_key != match and not state.get("staging"):
                if self._migrate_rotated_partition(state, new_key, now, states):
                    continue

            changed = False
            # 3. Competition eligibility change (P2-07: moved to removed/archive/cup competition).
            new_oos = not bool(eligible)
            if bool(state.get("out_of_scope", False)) != new_oos:
                state["out_of_scope"] = new_oos
                changed = True
                self.log(f"live provider={self.adapter.name} match={match} outcome={'out_of_scope' if new_oos else 'in_scope'}")

            # 4. Temporary key retirement vs restoration (P1-14: tracked separately from terminal live_finalized!).
            if new_key is None and not state.get("key_retired"):
                state["key_retired"] = True
                changed = True
                self.log(f"live provider={self.adapter.name} match={match} outcome=key_retired")
            elif new_key is not None:
                if state.get("key_retired"):
                    state["key_retired"] = False
                    changed = True
                    self.log(f"live provider={self.adapter.name} match={match} provider_match={new_key} outcome=key_restored")
                if new_key != state.get("provider_match"):
                    state["provider_match"] = new_key
                    changed = True
                    self.log(f"live provider={self.adapter.name} match={match} provider_match={new_key} outcome=key_rotated")

            # 5. Core terminal transition.
            if core_status == "finished" or core_status in handoff.SETTLED_STATUSES:
                target_status = "finished" if core_status == "finished" else "abandoned"
                if state["status"] != target_status or not state.get("live_finalized"):
                    if state["status"] not in ("finished", "abandoned") and target_status == "finished":
                        state["forced_finish"] = True
                    state["status"] = target_status
                    state["live_finalized"] = True
                    if target_status == "finished" and not state.get("finished_at"):
                        state["finished_at"] = _iso(now)
                    changed = True

            # 6. Rescheduled within <= AHEAD -> update kickoff_at and propagate expiry.
            old_kickoff = _when(state["kickoff_at"])
            new_expiry = None
            if new_kickoff is not None and new_kickoff != old_kickoff and state["status"] == "scheduled":
                state["kickoff_at"] = _iso(new_kickoff)
                new_expiry = int(handoff.expiry(new_kickoff).timestamp())
                state["expires_at"] = new_expiry
                changed = True

            if changed and not state.get("staging"):
                prev_rev = state.get("revision", 0)
                if self.store.lease(match, self.owner, (now + LEASE).timestamp(), now.timestamp()):
                    state["lease_owner"] = self.owner
                    state["lease_until"] = (now + LEASE).timestamp()
                    state["revision"] = prev_rev + 1
                    state["updated_at"] = _iso(now)
                    self.store.write_round(
                        state,
                        [],
                        [],
                        prev_state=prev_state_copy,
                        **self._fenced_kwargs(state=state, now=now, prev_revision=prev_rev),
                    )
                    self._states_cache[match] = dict(state)
                    if new_expiry is not None and new_expiry != state.get("children_expires_at"):
                        self._propagate_expiry(state, new_expiry, now)

    def _effective_span(self, state, now):
        if state.get("status") in ("in_play", "half_time"):
            last_live = _when(state.get("last_live_contact_at"))
            if last_live is not None and (now - last_live) <= WEATHER_CONTACT_WINDOW:
                return MAX_LIVE_SPAN
        return MATCH_SPAN

    def _needs_polling(self, state, now):
        if state.get("core_complete_at"):
            return False
        if state["status"] == "abandoned":
            return False
        if state.get("key_retired") or state.get("out_of_scope"):
            return False
        # Interrupted multi-chunk staged write MUST re-poll to complete cleanly (P1-11).
        if state.get("staging") is True:
            return True
        if state.get("live_finalized"):
            return False
        kickoff = _when(state["kickoff_at"])
        if state["status"] == "finished":
            if self._explicit_cancellations():
                return False
            prov_since = _when(state.get("provisional_finished_since") or state.get("finished_at"))
            return prov_since is not None and now < prov_since + PROVISIONAL_FINISH_WAIT
        return now < kickoff + self._effective_span(state, now)

    def step(self):
        """One round. Returns False when another ingestor holds the lease, stop is requested,
        or nothing remains to follow/hand over (--until-idle)."""
        now = self.clock()
        if self._should_stop(now):
            return False
        if not self._renew_ingestor_lease(initial=True):
            return False

        states = self._get_states(now)
        tracked_this_round = False
        if self._last_track_at is None or (now - self._last_track_at).total_seconds() >= self.track_interval:
            self.track(now, states=states)
            self._last_track_at = now
            tracked_this_round = True

        # Refresh active view from cache (track() may have added, rotated, or deleted items).
        states = list(self._states_cache.values())
        busy = False
        active_states = [s for s in states if s["expires_at"] > now.timestamp()]
        active_in_play = sum(1 for s in active_states if s["status"] == "in_play" and not s.get("core_complete_at"))
        probe_overhead = sum(1 for s in active_states if s["status"] in ("scheduled", "half_time", "finished") and self._needs_polling(s, now))

        due_items = []
        for state in active_states:
            self._renew_ingestor_lease()
            if self._should_stop():
                return False

            # Retry any stranded child expiry propagation (e.g. crash after kickoff reschedule — P1-12).
            if (
                not state.get("staging")
                and state.get("children_expires_at") is not None
                and state["children_expires_at"] != state["expires_at"]
            ):
                self._propagate_expiry(state, state["expires_at"], self.clock())

            kickoff = _when(state["kickoff_at"])
            if self._needs_polling(state, now):
                busy = True
                if self._adapter_poll_due(state, now, active_in_play=active_in_play, probe_overhead=probe_overhead):
                    if self.store.lease(state["match"], self.owner, (self.clock() + LEASE).timestamp(), self.clock().timestamp()):
                        loaded = self.store.get_state(state["match"]) or dict(state)
                        fresh_state = _merge_state_cache(loaded, state)
                        self._states_cache[state["match"]] = fresh_state
                        due_items.append(fresh_state)
            else:
                # If span expired naturally without terminal status, mark forced_finish=True before hand_over.
                if (
                    not state.get("staging")
                    and not state.get("key_retired")
                    and not state.get("out_of_scope")
                    and state["status"] not in ("finished", "abandoned")
                    and now >= kickoff + self._effective_span(state, now)
                ):
                    self._force_finish(state, now)
                elif (
                    not state.get("staging")
                    and state["status"] == "finished"
                    and not state.get("live_finalized")
                    and not self._explicit_cancellations()
                ):
                    self._finalize_provisional(state, now)
                if not state.get("staging"):
                    self.hand_over(state, now)
                settled = (
                    bool(state.get("core_complete_at"))
                    or bool(state.get("out_of_scope"))
                    or now >= kickoff + MAX_LIVE_SPAN + HANDOFF_MAX_WAIT
                )
                busy = busy or not settled

        # Poll due matches (wave-by-wave concurrent 4-worker HTTP pool if adapter provides poll_batch, else sequential).
        if due_items:
            if hasattr(self.adapter, "poll_batch"):
                ordered = sorted(
                    due_items,
                    key=lambda s: (self._adapter_next_poll_at(s, now, active_in_play=active_in_play, probe_overhead=probe_overhead) or now, s["match"]),
                )
                pairs = [(st, self._fixture_of(st)) for st in ordered]

                def _on_wave():
                    self._renew_ingestor_lease()
                    return not self._should_stop()

                batch_results = self.adapter.poll_batch(pairs, now, on_wave=_on_wave)
                for st, snap, err in batch_results:
                    self._renew_ingestor_lease()
                    if self._should_stop():
                        return False
                    if err is not None:
                        if isinstance(err, (LiveError, ValueError, TypeError)):
                            self.log(f"live provider={self.adapter.name} fixture={st['provider_match']} error={err}")
                            continue
                        raise err
                    if snap is not None:
                        self._apply_snapshot(st, snap, self.clock())
            else:
                for st in due_items:
                    self._renew_ingestor_lease()
                    if self._should_stop():
                        return False
                    self.follow(st, self.clock())

        # Emit freshness EMF metric while any match is actively in_play (uses unconfirmed_fresh_since during stale outages — P2-11).
        in_play_ages = []
        fresh_now = self.clock()
        for s in self._states_cache.values():
            if s["expires_at"] > fresh_now.timestamp() and s["status"] == "in_play" and not s.get("core_complete_at"):
                ref = _when(s.get("last_fresh_at")) or _when(s.get("unconfirmed_fresh_since")) or _when(s.get("updated_at"))
                if ref is not None:
                    in_play_ages.append(max(0.0, (fresh_now - ref).total_seconds()))
        if in_play_ages:
            _emit_freshness_emf(max(in_play_ages), fresh_now, log=self.log)

        # Never exit --until-idle on a throttled track() skip: run one fresh check first!
        if not busy and not tracked_this_round and not self._should_stop():
            fresh_states = self._get_states(self.clock(), force=True)
            linked_any = self.track(self.clock(), states=fresh_states)
            self._last_track_at = self.clock()
            if linked_any:
                busy = True

        return busy

    def _fixture_of(self, state):
        return Fixture(
            key=state["provider_match"],
            kickoff_at=_when(state["kickoff_at"]),
            home=state["home_name"],
            away=state["away_name"],
            home_key=state.get("home_key"),
            away_key=state.get("away_key"),
            match_id=state.get("match_id"),
            home_canon_id=state.get("home_canon_id"),
            away_canon_id=state.get("away_canon_id"),
            core_source=state.get("core_source"),
            is_neutral=bool(state.get("is_neutral", False)),
            is_current_season=bool(state.get("is_current_season", True)),
        )

    def _force_finish(self, state, now):
        match = state["match"]
        if not self.store.lease(match, self.owner, (now + LEASE).timestamp(), now.timestamp()):
            return
        prev_state_copy = dict(state)
        prev_rev = state.get("revision", 0)
        state["lease_owner"] = self.owner
        state["lease_until"] = (now + LEASE).timestamp()
        state.update(
            status="finished",
            live_finalized=True,
            forced_finish=True,
            finished_at=state.get("finished_at") or _iso(now),
            revision=prev_rev + 1,
            updated_at=_iso(now),
        )
        self.store.write_round(
            state,
            [],
            [],
            prev_state=prev_state_copy,
            **self._fenced_kwargs(state=state, now=now, prev_revision=prev_rev),
        )
        self._states_cache[match] = dict(state)
        self.log(f"live provider={self.adapter.name} match={match} outcome=forced_finish")

    def _finalize_provisional(self, state, now):
        match = state["match"]
        if not self.store.lease(match, self.owner, (now + LEASE).timestamp(), now.timestamp()):
            return
        prev_state_copy = dict(state)
        prev_rev = state.get("revision", 0)
        state["lease_owner"] = self.owner
        state["lease_until"] = (now + LEASE).timestamp()
        state.update(live_finalized=True, revision=prev_rev + 1, updated_at=_iso(now))
        self.store.write_round(
            state,
            [],
            [],
            prev_state=prev_state_copy,
            **self._fenced_kwargs(state=state, now=now, prev_revision=prev_rev),
        )
        self._states_cache[match] = dict(state)

    def track(self, now, *, states=None):
        current_states = states if states is not None else self._get_states(now)
        self._refresh_tracked(now, current_states)
        # Exclude expired rows from known so a replayed postponed match can re-track cleanly!
        active_states = [s for s in current_states if s["expires_at"] > now.timestamp()]
        known_provider_keys = {s["provider_match"] for s in active_states}
        known_match_ids = {s.get("match_id") for s in active_states if s.get("match_id") is not None}
        linked_any = False
        for fixture in self.adapter.fixtures(now - MAX_LIVE_SPAN, now + AHEAD):
            if fixture.kickoff_at is None:
                self.log(f"live provider={self.adapter.name} fixture={fixture.key} outcome=skipped_null_kickoff")
                continue
            if fixture.key in known_provider_keys or (fixture.match_id is not None and fixture.match_id in known_match_ids):
                linked_any = True
                continue
            match_id = fixture.match_id if fixture.match_id is not None else link(self.conn, fixture, self.adapter.provider)
            if match_id is None:
                self.log(f"live provider={self.adapter.name} fixture={fixture.key} outcome=unlinked")
                continue
            row = self.conn.execute(
                """SELECT m.home_team_id, m.away_team_id,
                          coalesce(ht.merged_into, m.home_team_id), coalesce(awt.merged_into, m.away_team_id),
                          m.source::text, coalesce(m.is_neutral, false)
                   FROM core.matches m
                   JOIN core.teams ht ON ht.id = m.home_team_id
                   JOIN core.teams awt ON awt.id = m.away_team_id
                   WHERE m.id = %s""",
                (match_id,),
            ).fetchone()
            if row is None:
                continue
            home, away, home_canon, away_canon, core_source, is_neutral = row
            pub_match = public_id(self.conn, "match", match_id, "m")
            expires_at = int(handoff.expiry(fixture.kickoff_at).timestamp())
            # Monotonic generation prevents old-generation leftover children from triggering 503 on re-track (P1-13)!
            prev_row = self.store.get_state(pub_match)
            generation = max(int((prev_row or {}).get("generation", 0)) + 1, int(now.timestamp()))
            item = {
                "match": pub_match,
                "match_id": match_id,
                "provider": self.adapter.name,
                "provider_match": fixture.key,
                "home_name": fixture.home,
                "away_name": fixture.away,
                "home_key": fixture.home_key,
                "away_key": fixture.away_key,
                "home_team": public_id(self.conn, "team", home, "t"),
                "away_team": public_id(self.conn, "team", away, "t"),
                "home_canon_id": fixture.home_canon_id if fixture.home_canon_id is not None else home_canon,
                "away_canon_id": fixture.away_canon_id if fixture.away_canon_id is not None else away_canon,
                "core_source": fixture.core_source or core_source,
                "is_neutral": bool(fixture.is_neutral or is_neutral),
                "is_current_season": bool(fixture.is_current_season),
                "kickoff_at": _iso(fixture.kickoff_at),
                "status": "scheduled",
                "revision": 0,
                "generation": generation,
                "core_families": [],
                "updated_at": _iso(now),
                "expires_at": expires_at,
                "children_expires_at": expires_at,
            }
            created = self.store.put_state(item, **self._fenced_kwargs(now=now))
            if created:
                self._states_cache[pub_match] = dict(item)
                self._events_cache[pub_match] = []
                self._stats_cache[pub_match] = []
                if states is not None:
                    states.append(item)
                known_provider_keys.add(fixture.key)
                known_match_ids.add(match_id)
                linked_any = True
                self.log(f"live provider={self.adapter.name} fixture={fixture.key} match_id={match_id} outcome=linked")
        return linked_any

    def follow(self, state, now):
        fixture = self._fixture_of(state)
        try:
            snap = self.adapter.poll(fixture)
        except LiveError as error:
            self.log(f"live provider={self.adapter.name} fixture={fixture.key} error={error}")
            return
        if snap is None:
            return
        self._apply_snapshot(state, snap, now)

    def _reconcile_explicit(self, state, snap, teams, resolved_players, revision, now):
        match = state["match"]
        gen = state.get("generation", 0)
        stored = {e["provider_event_id"]: e for e in self._get_events(match) if e.get("generation", 0) == gen}
        next_seq = max((e["seq"] for e in self._get_events(match)), default=0) + 1
        mutated = []
        for event in snap.events:
            values = {
                "event_type": event.event_type,
                "minute": event.minute,
                "minute_added": event.minute_added,
                "period": event.period,
                "team_id": teams.get(event.side),
                "player_id": resolved_players.get(event.player_key),
                "related_player_id": resolved_players.get(event.related_player_key),
                "player_name": event.player_name,
                "is_cancelled": event.is_cancelled,
            }
            known = stored.get(event.provider_event_id)
            if known and all(known.get(k) == v for k, v in values.items()):
                continue
            seq = known["seq"] if known else next_seq
            if not known:
                next_seq += 1
            mutated.append(
                {
                    "match": match,
                    "seq": seq,
                    "provider_event_id": event.provider_event_id,
                    "revision": revision,
                    "generation": gen,
                    **values,
                    "received_at": _iso(now),
                    "expires_at": state["expires_at"],
                }
            )
        return mutated, False, None

    def _reconcile_durable(self, state, snap, teams, resolved_players, prev_fetched, new_home, new_away, now):
        """Durable per-match seq ledger + 4-tier bidirectional matching + persisted score-drop VAR gate (§4.5)."""
        match = state["match"]
        gen = state.get("generation", 0)
        all_stored = self._get_events(match)
        gen_stored = [e for e in all_stored if e.get("generation", 0) == gen]
        active_stored = [
            e for e in gen_stored
            if not e.get("removed") and e.get("expires_at", 0) > now.timestamp() and not e.get("is_cancelled")
        ]
        cancelled_goals = [
            e for e in gen_stored
            if not e.get("removed") and e.get("expires_at", 0) > now.timestamp() and e.get("is_cancelled") and e.get("event_type") in GOAL_TYPES
        ]
        next_seq = max((e["seq"] for e in all_stored), default=0) + 1

        prev_scores = {"home": state.get("home_score"), "away": state.get("away_score")}
        new_scores = {"home": new_home, "away": new_away}

        # Track unresolved score drops across frames (P1-10).
        raw_drops = state.get("unresolved_score_drop") if isinstance(state.get("unresolved_score_drop"), dict) else {}
        pending_drops = {"home": int(raw_drops.get("home", 0) or 0), "away": int(raw_drops.get("away", 0) or 0)}
        if snap.is_live is True and snap.is_stale is False and snap.fetched_at is not None and (prev_fetched is None or snap.fetched_at > prev_fetched):
            for side in ("home", "away"):
                ps, ns = prev_scores.get(side), new_scores.get(side)
                if ps is not None and ns is not None:
                    if ns < ps:
                        pending_drops[side] += (ps - ns)
                    elif ns > ps and pending_drops[side] > 0:
                        pending_drops[side] = max(0, pending_drops[side] - (ns - ps))

        incoming = []
        for idx, ev in enumerate(snap.events):
            incoming.append(
                {
                    "_idx": idx,
                    "event_type": ev.event_type,
                    "minute": ev.minute,
                    "minute_added": ev.minute_added,
                    "period": ev.period,
                    "side": ev.side,
                    "team_id": teams.get(ev.side),
                    "player_id": resolved_players.get(ev.player_key),
                    "related_player_id": resolved_players.get(ev.related_player_key),
                    "player_name": ev.player_name,
                    "is_cancelled": False,
                    "unclassified_penalty": bool(getattr(ev, "unclassified_penalty", False)),
                }
            )

        matched_inc = {}  # inc idx -> stored dict
        matched_seq = set()

        def pair(inc, st):
            matched_inc[inc["_idx"]] = st
            matched_seq.add(st["seq"])

        # Cross-frame identifiable-player dismissal dedup (second_yellow / red_card against active stored red_card).
        for inc in incoming:
            if inc["event_type"] != "red_card":
                continue
            if not _actor_key(inc["player_id"], inc["player_name"]):
                continue
            for st in active_stored:
                if st["seq"] in matched_seq or st["event_type"] != "red_card" or st.get("team_id") != inc["team_id"]:
                    continue
                if _same_actor(inc["player_id"], inc["player_name"], st.get("player_id"), st.get("player_name")):
                    m1, m2 = inc["minute"], st.get("minute")
                    if m1 is not None and m2 is not None and abs(m1 - m2) <= 5:
                        pair(inc, st)
                        break

        # Tier 1: Exact match (1-to-1) on (event_type, team_id, actor, related_player_id, minute, minute_added).
        for inc in incoming:
            if inc["_idx"] in matched_inc:
                continue
            for st in active_stored:
                if st["seq"] in matched_seq:
                    continue
                if (
                    st["event_type"] == inc["event_type"]
                    and st.get("team_id") == inc["team_id"]
                    and st.get("minute") == inc["minute"]
                    and st.get("minute_added") == inc["minute_added"]
                    and st.get("related_player_id") == inc["related_player_id"]
                    and _actor_key(st.get("player_id"), st.get("player_name")) == _actor_key(inc["player_id"], inc["player_name"])
                ):
                    pair(inc, st)
                    break

        # Tier 1b: Reinstatement of a previously cancelled goal returning verbatim when side's score accommodates it (P1-10).
        for inc in incoming:
            if inc["_idx"] in matched_inc or inc["event_type"] not in GOAL_TYPES:
                continue
            side = inc["side"]
            if side not in ("home", "away"):
                continue
            ns = new_scores.get(side)
            if ns is None or ns <= 0:
                continue
            inc_side_goals = sum(
                1 for x in incoming
                if x["event_type"] in GOAL_TYPES and x.get("period") != "penalties" and x["side"] == side
            )
            if inc_side_goals > ns:
                continue
            for st in cancelled_goals:
                if st["seq"] in matched_seq:
                    continue
                if (
                    st["event_type"] == inc["event_type"]
                    and st.get("team_id") == inc["team_id"]
                    and st.get("minute") == inc["minute"]
                    and st.get("minute_added") == inc["minute_added"]
                    and _actor_key(st.get("player_id"), st.get("player_name")) == _actor_key(inc["player_id"], inc["player_name"])
                ):
                    pair(inc, st)
                    break

        # Tier 2: Unambiguous 1-to-1 bidirectional enrichment (same subtype category, same team, identifiable actor).
        rem_inc = [inc for inc in incoming if inc["_idx"] not in matched_inc]
        rem_st = [st for st in active_stored if st["seq"] not in matched_seq]

        def _within_5m(inc, st):
            m1, m2 = inc.get("minute"), st.get("minute")
            return m1 is not None and m2 is not None and abs(m1 - m2) <= 5

        def tier2_compat(inc, st):
            cat_i, cat_s = _event_category(inc["event_type"]), _event_category(st["event_type"])
            # Preserve penalty_goal ONLY for genuinely ambiguous unclassified penalties (P1-09)!
            unclassified_pen_match = (
                inc["event_type"] == "missed_penalty"
                and inc["unclassified_penalty"] is True
                and st["event_type"] == "penalty_goal"
            )
            if not (cat_i == cat_s or unclassified_pen_match):
                return False
            if st.get("team_id") != inc["team_id"]:
                return False
            if not _actor_key(inc["player_id"], inc["player_name"]) or not _actor_key(st.get("player_id"), st.get("player_name")):
                return False
            if not _same_actor(inc["player_id"], inc["player_name"], st.get("player_id"), st.get("player_name")):
                return False
            # Cards/dismissals ALWAYS require <= 5m bound on every path (P1-09)!
            if cat_i in ("yellow_card", "red_card") and not _within_5m(inc, st):
                return False
            # Goals: when side's score increased (partial frame with only a new goal), require <= 5m so
            # an 80' goal NEVER hijacks an established 10' goal's seq (P1-09)!
            if cat_i == "goal" and inc["side"] in ("home", "away"):
                ps, ns = prev_scores.get(inc["side"]), new_scores.get(inc["side"])
                if ps is not None and ns is not None and ns > ps and not _within_5m(inc, st):
                    return False
            return True

        inc_cands = {inc["_idx"]: [st for st in rem_st if tier2_compat(inc, st)] for inc in rem_inc}
        st_cands = {st["seq"]: [inc for inc in rem_inc if tier2_compat(inc, st)] for st in rem_st}
        for inc in rem_inc:
            if inc["_idx"] in matched_inc:
                continue
            cands = [st for st in inc_cands[inc["_idx"]] if st["seq"] not in matched_seq]
            if not cands:
                continue
            if len(cands) == 1:
                st = cands[0]
                rev_cands = [x for x in st_cands[st["seq"]] if x["_idx"] not in matched_inc]
                if len(rev_cands) == 1:
                    if inc["event_type"] == "missed_penalty" and inc["unclassified_penalty"] and st["event_type"] == "penalty_goal":
                        inc["event_type"] = "penalty_goal"
                    pair(inc, st)
                    continue
            # Multiple unmatched candidates: pair ONLY on unique strict nearest neighbor within <= 5m in BOTH directions!
            if inc["minute"] is not None:
                scored = sorted(
                    ((abs(inc["minute"] - st["minute"]), st) for st in cands if st.get("minute") is not None and abs(inc["minute"] - st["minute"]) <= 5),
                    key=lambda x: x[0],
                )
                if len(scored) == 1 or (len(scored) >= 2 and scored[0][0] < scored[1][0]):
                    best = scored[0][1]
                    rev_cands = [x for x in st_cands[best["seq"]] if x["_idx"] not in matched_inc and x["minute"] is not None and abs(x["minute"] - best["minute"]) <= 5]
                    rev_scored = sorted(((abs(x["minute"] - best["minute"]), x) for x in rev_cands), key=lambda x: x[0])
                    if rev_scored and rev_scored[0][1]["_idx"] == inc["_idx"] and (len(rev_scored) == 1 or rev_scored[0][0] < rev_scored[1][0]):
                        if inc["event_type"] == "missed_penalty" and inc["unclassified_penalty"] and best["event_type"] == "penalty_goal":
                            inc["event_type"] = "penalty_goal"
                        pair(inc, best)

        # Tier 3: Unambiguous scorer / own-goal side reassignment (goals only, unchanged total score so equalisers aren't hijacked).
        prev_total = (prev_scores["home"] + prev_scores["away"]) if (prev_scores["home"] is not None and prev_scores["away"] is not None) else None
        new_total = (new_home + new_away) if (new_home is not None and new_away is not None) else None
        if prev_total is None or new_total is None or new_total == prev_total:
            rem_goal_inc = [inc for inc in incoming if inc["_idx"] not in matched_inc and inc["event_type"] in GOAL_TYPES and inc["minute"] is not None]
            rem_goal_st = [st for st in active_stored if st["seq"] not in matched_seq and st["event_type"] in GOAL_TYPES and st.get("minute") is not None]
            for inc in rem_goal_inc:
                if inc["_idx"] in matched_inc:
                    continue
                close_st = [st for st in rem_goal_st if st["seq"] not in matched_seq and abs(inc["minute"] - st["minute"]) <= 2]
                if len(close_st) == 1:
                    st = close_st[0]
                    close_inc = [x for x in rem_goal_inc if x["_idx"] not in matched_inc and abs(x["minute"] - st["minute"]) <= 2]
                    if len(close_inc) == 1:
                        pair(inc, st)

        # Build updates for matched & new events.
        mutated = []
        for inc in incoming:
            values = {k: inc[k] for k in EVENT_FIELDS}
            if inc["_idx"] in matched_inc:
                st = matched_inc[inc["_idx"]]
                self._absence_frames.pop((match, st["seq"]), None)
                if all(st.get(k) == v for k, v in values.items()) and st.get("expires_at") == state["expires_at"] and not st.get("removed"):
                    continue
                seq = st["seq"]
            else:
                seq = next_seq
                next_seq += 1
            mutated.append(
                {
                    "match": match,
                    "seq": seq,
                    "provider_event_id": f"ev:{seq}",
                    "generation": gen,
                    **values,
                    "received_at": _iso(now),
                    "expires_at": state["expires_at"],
                }
            )

        # Tier 5: Disappearance handling & authoritative phantom cleanup (ALL strict preconditions required!).
        soft_removed = False
        tombstone_ttl = max(1, int(now.timestamp()) - 60)
        can_check_disappearance = (
            snap.is_live is True
            and snap.is_stale is False
            and snap.fetched_at is not None
            and (prev_fetched is None or snap.fetched_at > prev_fetched)
            and not (len(snap.events) == 0 and ((new_home or 0) + (new_away or 0)) > 0)
        )
        if can_check_disappearance:
            unmatched_stored = [st for st in active_stored if st["seq"] not in matched_seq]
            cancelled_seqs = set()

            # 5a. Goals (VAR cancellation): ONLY when pending_drops[side] > 0 AND frame carries complete goal evidence (inc_side_goals == ns)!
            for side in ("home", "away"):
                team_pub = teams.get(side)
                ns = new_scores.get(side)
                if team_pub is None or ns is None:
                    continue
                inc_side_goals = sum(
                    1 for inc in incoming
                    if inc["event_type"] in GOAL_TYPES and inc.get("period") != "penalties" and inc.get("team_id") == team_pub
                )
                vanished_goals = sorted(
                    (
                        st for st in unmatched_stored
                        if st["event_type"] in GOAL_TYPES and st.get("period") != "penalties" and st.get("team_id") == team_pub
                    ),
                    key=lambda e: (e.get("minute") if e.get("minute") is not None else -1, e["seq"]),
                    reverse=True,
                )
                need_cancel = pending_drops[side]
                if need_cancel > 0 and inc_side_goals == ns and vanished_goals:
                    to_cancel = vanished_goals[:need_cancel]
                    for st in to_cancel:
                        cancelled = dict(st)
                        cancelled["generation"] = gen
                        cancelled["is_cancelled"] = True
                        cancelled["received_at"] = _iso(now)
                        cancelled["expires_at"] = state["expires_at"]
                        mutated.append(cancelled)
                        cancelled_seqs.add(st["seq"])
                    pending_drops[side] = max(0, need_cancel - len(to_cancel))

                # 5a-ii. Authoritative phantom cleanup (Fable P2-1): if pending_drops == 0 and incoming has exact
                # goal count == ns, soft-remove excess unmatched phantom stored goals beyond ns (NEVER VAR-cancel!).
                rem_unmatched_goals = [st for st in vanished_goals if st["seq"] not in cancelled_seqs]
                if pending_drops[side] == 0 and inc_side_goals == ns and rem_unmatched_goals:
                    excess = (inc_side_goals + len(rem_unmatched_goals)) - ns
                    if excess > 0:
                        # Remove oldest unmatched phantom goals (ascending seq).
                        phantoms = sorted(rem_unmatched_goals, key=lambda e: e["seq"])[:excess]
                        for st in phantoms:
                            tomb = dict(st)
                            tomb["generation"] = gen
                            tomb["is_cancelled"] = False
                            tomb["removed"] = True
                            tomb["expires_at"] = tombstone_ttl
                            tomb["received_at"] = _iso(now)
                            mutated.append(tomb)
                            soft_removed = True

            # 5b. Cards & Substitutions: NEVER set is_cancelled=True! Track absences by DISTINCT fetched_at ISO (Fable P1-2)!
            if len(snap.events) > 0:
                frame_iso = _iso(snap.fetched_at)
                for st in unmatched_stored:
                    if st["event_type"] in GOAL_TYPES:
                        continue
                    key = (match, st["seq"])
                    seen_frames = self._absence_frames.setdefault(key, set())
                    seen_frames.add(frame_iso)
                    if len(seen_frames) >= 2:
                        self._absence_frames.pop(key, None)
                        removed = dict(st)
                        removed["generation"] = gen
                        removed["is_cancelled"] = False
                        removed["removed"] = True
                        removed["expires_at"] = tombstone_ttl
                        removed["received_at"] = _iso(now)
                        mutated.append(removed)
                        soft_removed = True

        next_drops = pending_drops if any(pending_drops.values()) else None
        return mutated, soft_removed, next_drops

    def _apply_snapshot(self, state, snap, now):
        match = state["match"]
        prev_state_copy = dict(state)
        prev_rev = state.get("revision", 0)
        prev_fetched = _when(state.get("last_fetched_at"))
        gen = state.get("generation", 0)

        # Always compute contact/poll watermarks.
        wm_updates = {
            "last_polled_at": _iso(now),
            "last_contact_at": _iso(now),
        }
        if snap.is_live:
            wm_updates["last_live_contact_at"] = _iso(now)

        # 1. Strict older/repeated fetched_at rejection (zero overwrite, zero mutation, zero revision bump, durable contact watermark!).
        if prev_fetched is not None and snap.fetched_at is not None and snap.fetched_at <= prev_fetched:
            self._persist_watermarks(state, wm_updates, now)
            return

        # 2. Stale frame rules.
        if snap.is_stale:
            if prev_rev > 0 and (snap.fetched_at is None or (prev_fetched is not None and snap.fetched_at <= prev_fetched)):
                self._persist_watermarks(state, wm_updates, now)
                return

        # 3. Undated frame rules (non-explicit-cancellation feeds).
        undated_guarded = (not self._explicit_cancellations()) and (snap.fetched_at is None)
        if undated_guarded and prev_rev > 0 and (not snap.is_live or snap.is_stale):
            self._persist_watermarks(state, wm_updates, now)
            return

        # Compute effective state fields with null-score preservation & stale/undated non-regression guards (P1-08: ALSO at rev 0!).
        eff_status = snap.status
        eff_home = snap.home_score
        eff_away = snap.away_score
        eff_minute = snap.minute
        eff_added = snap.minute_added
        eff_period = snap.period

        if eff_status in ("in_play", "half_time", "finished"):
            if eff_home is None and state.get("home_score") is not None:
                eff_home = state["home_score"]
            if eff_away is None and state.get("away_score") is not None:
                eff_away = state["away_score"]

        if snap.is_stale or undated_guarded:
            if eff_status == "finished" and state.get("status") not in ("finished", "abandoned"):
                eff_status = state.get("status") if prev_rev > 0 else "in_play"
            if state.get("home_score") is not None and (eff_home is None or eff_home < state["home_score"]):
                eff_home = state["home_score"]
            if state.get("away_score") is not None and (eff_away is None or eff_away < state["away_score"]):
                eff_away = state["away_score"]

        fresh = {
            "status": eff_status,
            "minute": eff_minute,
            "minute_added": eff_added,
            "period": eff_period,
            "home_score": eff_home,
            "away_score": eff_away,
        }
        state_changed = any(state.get(f) != v for f, v in fresh.items())

        # Exact stop condition for PitchAPI + provisional finish reset when play resumes (P1-08 / Fable P2-8).
        live_finalized = bool(state.get("live_finalized", False))
        provisional_since = state.get("provisional_finished_since")
        clear_provisional = False
        if self._explicit_cancellations():
            if eff_status in ("finished", "abandoned"):
                live_finalized = True
        else:
            if eff_status in ("in_play", "half_time"):
                if provisional_since is not None or state.get("finished_at") is not None or live_finalized:
                    provisional_since = None
                    live_finalized = False
                    clear_provisional = True
            elif eff_status == "abandoned" and not snap.is_stale:
                live_finalized = True
            elif eff_status == "finished" and not snap.is_stale and snap.fetched_at is not None:
                if snap.is_live is False:
                    live_finalized = True
                elif provisional_since is None:
                    provisional_since = _iso(now)

        finalized_changed = (
            live_finalized != bool(state.get("live_finalized", False))
            or provisional_since != state.get("provisional_finished_since")
            or clear_provisional
        )

        # Freshness watermarks for this accepted observation (P2-11: track unconfirmed_fresh_since during stale outages).
        if snap.fetched_at is not None:
            wm_updates["last_fetched_at"] = _iso(snap.fetched_at)
        if not snap.is_stale:
            wm_updates["last_fresh_at"] = _iso(now)
            wm_updates["unconfirmed_fresh_since"] = None
        elif eff_status == "in_play" and not state.get("last_fresh_at"):
            wm_updates["unconfirmed_fresh_since"] = state.get("unconfirmed_fresh_since") or _iso(now)

        # Batched player resolution for all keys in this snapshot (1 SQL query, positive+negative TTL cache).
        player_keys = []
        for ev in snap.events:
            if ev.player_key:
                player_keys.append(ev.player_key)
            if ev.related_player_key:
                player_keys.append(ev.related_player_key)
        resolved_players = self._resolve_players_batch(player_keys, now)

        teams = {"home": state.get("home_team"), "away": state.get("away_team")}
        if self._explicit_cancellations():
            events, soft_removed, next_drops = self._reconcile_explicit(state, snap, teams, resolved_players, prev_rev + 1, now)
        else:
            events, soft_removed, next_drops = self._reconcile_durable(state, snap, teams, resolved_players, prev_fetched, eff_home, eff_away, now)
        wm_updates["unresolved_score_drop"] = next_drops

        # Non-destructive team stats merge (incoming keys merge onto existing stored stats!).
        current_stats = {s["team_id"]: s for s in self._get_stats(match) if s.get("generation", 0) == gen}
        stats = []
        for team_stats in snap.stats:
            team = teams.get(team_stats.side)
            if team is None:
                continue
            existing = current_stats.get(team, {})
            existing_vals = {k: existing[k] for k in TEAM_STATS if existing.get(k) is not None}
            incoming_vals = {k: v for k, v in team_stats.values.items() if v is not None}
            merged = {**existing_vals, **incoming_vals}
            if any(existing_vals.get(k) != v for k, v in merged.items()):
                stats.append({"match": match, "team_id": team, "generation": gen, **merged, "expires_at": state["expires_at"]})

        # If state was previously interrupted in staging=True, ALWAYS commit a complete round to clear staging!
        was_staging = bool(state.get("staging"))
        if not (state_changed or events or stats or finalized_changed or was_staging):
            # Fenced non-revision-bumping watermark write (Fable P1-2, Astra P1-07)!
            self._persist_watermarks(state, wm_updates, now)
            return

        # Advance revision (+2 on soft-removal so subscribed browsers trigger gap-refetch!).
        revision = prev_rev + (2 if soft_removed else 1)
        for e in events:
            e["revision"] = revision
        for s in stats:
            s["revision"] = revision

        state.update(fresh, revision=revision, updated_at=_iso(now), live_finalized=live_finalized)
        for k, v in wm_updates.items():
            if v is None:
                state.pop(k, None)
            else:
                state[k] = v
        if provisional_since is not None:
            state["provisional_finished_since"] = provisional_since
        else:
            state.pop("provisional_finished_since", None)
        if clear_provisional:
            state.pop("finished_at", None)
        elif eff_status == "finished" and not state.get("finished_at"):
            state["finished_at"] = _iso(now)

        self.store.write_round(
            state,
            events,
            stats,
            prev_state=prev_state_copy,
            allow_clear_staging=True,
            **self._fenced_kwargs(state=state, now=now, prev_revision=prev_rev),
        )
        state.pop("staging", None)
        state.pop("staging_generation", None)
        state.pop("staging_chunks", None)
        # Update in-memory caches immediately after commit.
        self._states_cache[match] = dict(state)
        if events:
            ev_map = {e["seq"]: e for e in self._get_events(match)}
            for e in events:
                ev_map[e["seq"]] = dict(e)
            self._events_cache[match] = sorted(ev_map.values(), key=lambda e: e["seq"])
        if stats:
            st_map = {s["team_id"]: s for s in self._get_stats(match)}
            for s in stats:
                st_map[s["team_id"]] = dict(s)
            self._stats_cache[match] = sorted(st_map.values(), key=lambda s: s["team_id"])

        # Service schedule guard / SIGTERM right before public broadcast (P1-03).
        if self._should_stop():
            return

        # Public WebSocket broadcast using strict explicit allowlist (NEVER leaks provider_event_id or provider!).
        message = {"match": match, "revision": revision, "state": {**fresh, "finished_at": state.get("finished_at")}}
        broadcast_events = [_public_event(e) for e in events if not e.get("removed") and e.get("expires_at", 0) > now.timestamp()]
        if broadcast_events:
            message["events"] = broadcast_events
        if stats:
            message["stats"] = [_public_stat(s) for s in stats]
        self._publish_safe(match, [message])

    def _publish_safe(self, match, messages):
        try:
            self.publisher.publish(match, messages)
        except Exception as err:
            self.log(f"live provider={self.adapter.name} match={match} outcome=broadcast_error error={type(err).__name__}")

    def _propagate_expiry(self, state, expires, now):
        if self._should_stop(now):
            return
        match = state["match"]
        self.store.set_expiry(
            match,
            expires,
            events=self._get_events(match),
            stats=self._get_stats(match),
            state_revision=state.get("revision"),
            **self._fenced_kwargs(state=state, now=now),
        )
        state["expires_at"] = expires
        state["children_expires_at"] = expires
        self._states_cache[match] = dict(state)
        if match in self._events_cache:
            for e in self._events_cache[match]:
                if not e.get("removed"):
                    e["expires_at"] = expires
        if match in self._stats_cache:
            for s in self._stats_cache[match]:
                if not s.get("removed"):
                    s["expires_at"] = expires

    def hand_over(self, state, now):
        # Never finalize or touch an interrupted staged snapshot (P1-11).
        if state.get("staging") is True:
            return
        match = state["match"]
        match_id = state["match_id"]

        # Always finish pending child expiry propagation even when core_view() is throttled!
        if state.get("core_complete_at"):
            expires = int(handoff.expiry(_when(state["kickoff_at"]), _when(state["core_complete_at"])).timestamp())
            if expires < state["expires_at"] or expires != state.get("children_expires_at"):
                self._propagate_expiry(state, expires, now)
            # P2-13: throttle core_view() to once per 30s per settled match!
            next_allowed = self._handoff_next_check.get(match)
            if next_allowed is not None and now < next_allowed:
                return
            self._handoff_next_check[match] = now + timedelta(seconds=HANDOFF_CHECK_INTERVAL)

        view = handoff.core_view(self.conn, match_id)
        families = handoff.families(view)
        settled = handoff.is_settled(view, state.get("status"))
        should_complete = settled and not state.get("core_complete_at")

        check_key = None
        if view is not None:
            sig_src = json.dumps(
                {
                    "rev": state.get("revision", 0),
                    "core_rev": view.get("core_revision"),
                    "status": view.get("status"),
                    "score": view.get("score"),
                    "pen": view.get("penalty_score"),
                    "fams": families,
                    "goals": view.get("goals", []),
                },
                separators=(",", ":"),
            ).encode("utf-8")
            check_key = f"{state.get('revision', 0)}:{view.get('core_revision')}:{','.join(families)}:{hashlib.sha256(sig_src).hexdigest()[:12]}"

        need_discrepancy_check = (
            view is not None
            and check_key != state.get("discrepancy_checked_key")
            and not state.get("forced_finish")
            and (families != state.get("core_families") or should_complete or state.get("discrepancy_checked_key") is not None)
        )
        # 1. Postgres-FIRST discrepancy reconciliation (zero lost discrepancies on DynamoDB/AppSync failure!).
        if need_discrepancy_check:
            public = {("team", t): public_id(self.conn, "team", t, "t") for t, _, _ in (view or {}).get("goals", []) if t}
            public.update({("player", p): public_id(self.conn, "player", p, "p") for _, _, p in (view or {}).get("goals", []) if p})
            gen = state.get("generation", 0)
            cur_events = [e for e in self._get_events(match) if e.get("generation", 0) == gen and not e.get("removed")]
            found = handoff.discrepancies(state, cur_events, view, public, log=self.log)
            handoff.reconcile_discrepancies(self.conn, match_id, state["provider"], found, now)

        # 2. Checkpoint DynamoDB StateTable ONLY AFTER Postgres commit succeeds.
        families_changed = families != state.get("core_families")
        core_settled_status = None
        if view is not None and view.get("status") in handoff.SETTLED_STATUSES and state.get("status") != "abandoned":
            core_settled_status = "abandoned"
        elif view is not None and view.get("status") == "finished" and state.get("status") != "finished":
            core_settled_status = "finished"

        if families_changed or should_complete or need_discrepancy_check or core_settled_status:
            prev_state_copy = dict(state)
            prev_rev = state.get("revision", 0)
            revision = prev_rev + (1 if (families_changed or should_complete or core_settled_status) else 0)
            if self.store.lease(match, self.owner, (now + LEASE).timestamp(), now.timestamp()):
                state["lease_owner"] = self.owner
                state["lease_until"] = (now + LEASE).timestamp()
            state.update(core_families=families, revision=revision, updated_at=_iso(now))
            if core_settled_status:
                state["status"] = core_settled_status
                state["live_finalized"] = True
            if should_complete:
                state["core_complete_at"] = _iso(now)
                self._handoff_next_check[match] = now + timedelta(seconds=HANDOFF_CHECK_INTERVAL)
            if check_key is not None and not state.get("forced_finish"):
                state["discrepancy_checked_key"] = check_key
            self.store.write_round(
                state,
                [],
                [],
                prev_state=prev_state_copy,
                **self._fenced_kwargs(state=state, now=now, prev_revision=prev_rev),
            )
            self._states_cache[match] = dict(state)
            if (families_changed or should_complete) and not self._should_stop():
                self._publish_safe(match, [{"match": match, "revision": revision, "families": families}])

        # 3. Idempotent child-first TTL propagation (tracked via children_expires_at).
        if state.get("core_complete_at"):
            expires = int(handoff.expiry(_when(state["kickoff_at"]), _when(state["core_complete_at"])).timestamp())
            if expires < state["expires_at"] or expires != state.get("children_expires_at"):
                self._propagate_expiry(state, expires, now)

    def next_sleep_seconds(self, default_interval):
        now = self.clock()
        candidates = [float(default_interval)]
        if self._last_lease_at is not None:
            candidates.append(max(1.0, LEASE_RENEW_INTERVAL - (now - self._last_lease_at).total_seconds()))
        if self._last_track_at is not None:
            candidates.append(max(1.0, self.track_interval - (now - self._last_track_at).total_seconds()))
        active = [s for s in self._states_cache.values() if s["expires_at"] > now.timestamp()]
        active_in_play = sum(1 for s in active if s["status"] == "in_play" and not s.get("core_complete_at"))
        probe_overhead = sum(1 for s in active if s["status"] in ("scheduled", "half_time", "finished") and self._needs_polling(s, now))
        for s in active:
            if self._needs_polling(s, now):
                due = self._adapter_next_poll_at(s, now, active_in_play=active_in_play, probe_overhead=probe_overhead)
                if due is not None:
                    candidates.append(max(1.0, (due - now).total_seconds()))
        return max(1.0, min(15.0, min(candidates)))


def _connect_live_db(url, connect_fn=None):
    if connect_fn is not None:
        return connect_fn(url)
    from ..worker import connect

    return connect(url, connect_timeout=5, options="-c statement_timeout=5000")


def main(
    argv=None,
    *,
    env=None,
    store_factory=None,
    connect_fn=None,
    publisher_factory=None,
    schedule_guard_factory=None,
):
    environ = os.environ if env is None else env
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--replay", help="a recorded feed (JSON) instead of V2_LIVE_PROVIDER")
    parser.add_argument("--interval", type=float, default=5.0, help="base seconds between rounds (1 to 15 s dynamic)")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--until-idle", action="store_true", help="stop once no match is under way, upcoming or waiting for core")
    args = parser.parse_args(argv)
    name = "replay" if args.replay else environ.get("V2_LIVE_PROVIDER", "")
    if not name:
        print("live provider=none: no live provider is configured (V2_LIVE_PROVIDER)", flush=True)
        return 2
    if name not in ADAPTERS:
        print(f"live provider={name} outcome=unknown", flush=True)
        return 2

    # 1. Generate ONE owner token & acquire lease#ingestor BEFORE connecting to PostgreSQL (0 RDS on dup!).
    owner = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    table_names = {t: environ[f"V2_LIVE_{t.upper()}_TABLE"] for t in ("state", "events", "stats")}
    store = store_factory(table_names) if store_factory is not None else DynamoStore(table_names)
    start_now = _now()
    if not store.lease(INGESTOR, owner, (start_now + LEASE).timestamp(), start_now.timestamp()):
        print(f"live owner={owner} outcome=another-ingestor-runs", flush=True)
        return 0

    stop_requested = [False]

    def _on_signal(signum, frame):
        stop_requested[0] = True

    try:
        signal.signal(signal.SIGTERM, _on_signal)
        signal.signal(signal.SIGINT, _on_signal)
    except ValueError:
        pass  # non-main thread in tests

    adapter = None
    conn = None
    ingestor = None
    exit_code = 0
    disconnect_since = None

    try:
        # Place ALL initialization (guard, publisher, adapter env parsing, initial DB connect) inside
        # try/finally so lease#ingestor is ALWAYS released on startup failure (P2-01, P2-09)!
        region = environ.get("AWS_REGION", "us-east-2")
        schedule_name = environ.get("V2_LIVE_SCHEDULE_NAME", "")
        guard = (
            schedule_guard_factory(schedule_name)
            if schedule_guard_factory is not None
            else (ScheduleGuard(schedule_name, region=region, log=lambda l: print(l, flush=True)) if schedule_name else None)
        )
        exposed = environ.get("V2_LIVE_EXPOSURE", "off") == "public"
        if publisher_factory is not None:
            publisher = publisher_factory()
        elif exposed and environ.get("V2_LIVE_EVENTS_HTTP"):
            publisher = AppSyncPublisher(environ["V2_LIVE_EVENTS_HTTP"], region, log=lambda l: print(l, flush=True))
        else:
            # Stage 1A Shadow Mode (V2_LIVE_EXPOSURE != 'public'): zero AppSync publishes (P1-17)!
            publisher = NoopPublisher()

        adapter_env_kwargs = {}
        if not args.replay and name == "pitchapi":
            for env_key, kw_name in (
                ("V2_LIVE_POLL_INTERVAL", "poll_interval"),
                ("V2_LIVE_MAX_RPM", "max_rpm"),
                ("V2_LIVE_DAILY_BUDGET", "daily_budget"),
                ("V2_LIVE_QUOTA_RESERVE", "quota_reserve"),
            ):
                if env_key in environ and environ[env_key] != "":
                    adapter_env_kwargs[kw_name] = environ[env_key]
        adapter = ReplayAdapter(args.replay) if args.replay else ADAPTERS[name](stop=lambda: stop_requested[0], **adapter_env_kwargs)

        while not stop_requested[0]:
            try:
                if conn is None:
                    conn = _connect_live_db(environ["V2_DATABASE_URL"], connect_fn=connect_fn)
                    if ingestor is None:
                        ingestor = Ingestor(
                            conn,
                            adapter,
                            store,
                            publisher,
                            log=lambda line: print(line, flush=True),
                            owner=owner,
                            schedule_guard=guard,
                            stop=lambda: stop_requested[0],
                        )
                        ingestor._has_ingestor_lease = True
                        ingestor._last_lease_at = start_now
                    else:
                        ingestor.set_conn(conn)
                busy = ingestor.step()
                disconnect_since = None
            except AuthFailedError as err:
                print(f"live owner={owner} outcome=auth_failed code={err.code}", flush=True)
                exit_code = 3
                break
            except LeaseLostError:
                print(f"live owner={owner} outcome=lease_lost", flush=True)
                exit_code = 0
                break
            except psycopg.errors.QueryCanceled as err:
                # 5s statement_timeout cancels only the slow query; preserve healthy DB connection (Fable P0-1)!
                print(f"live owner={owner} outcome=db_query_timeout error={type(err).__name__}", flush=True)
                if conn is not None and getattr(conn, "closed", False):
                    conn = None
                time.sleep(min(2.0, args.interval))
                continue
            except (psycopg.OperationalError, psycopg.InterfaceError) as err:
                now_mono = time.monotonic()
                if disconnect_since is None:
                    disconnect_since = now_mono
                elapsed = now_mono - disconnect_since
                if elapsed >= DB_RECONNECT_MAX_SECONDS:
                    print(f"live owner={owner} outcome=db_reconnect_exhausted error={type(err).__name__}", flush=True)
                    exit_code = 1
                    break
                print(f"live owner={owner} outcome=db_reconnecting elapsed_s={int(elapsed)}", flush=True)
                try:
                    if conn is not None:
                        conn.close()
                except Exception:
                    pass
                conn = None
                # Keep lease alive during transient DB outage!
                rn = _now()
                if not store.lease(INGESTOR, owner, (rn + LEASE).timestamp(), rn.timestamp()):
                    print(f"live owner={owner} outcome=lease_lost", flush=True)
                    exit_code = 0
                    break
                if guard is not None and guard.check(rn):
                    print(f"live owner={owner} outcome=stopped reason=schedule_guard", flush=True)
                    exit_code = 0
                    break
                time.sleep(min(10.0, max(2.0, elapsed / 4.0)))
                continue

            if ingestor.stop_reason:
                print(f"live owner={owner} outcome=stopped reason={ingestor.stop_reason}", flush=True)
                break
            if args.once or (args.until_idle and not busy):
                print(f"live owner={owner} outcome=stopped", flush=True)
                break

            sleep_for = ingestor.next_sleep_seconds(args.interval)
            deadline = time.monotonic() + sleep_for
            while not stop_requested[0] and time.monotonic() < deadline:
                time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
    finally:
        if adapter is not None:
            try:
                adapter.close()
            except Exception:
                pass
        try:
            store.release_lease(INGESTOR, owner)
        except Exception:
            pass
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
