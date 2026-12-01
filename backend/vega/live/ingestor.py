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
   tracked matches by stable internal `match_id` every 60 s;
3. follow: poll due matches (bounded 4-worker HTTP pool for PitchAPI), enforce freshness
   monotonicity, reconcile events onto a durable per-match `seq` ledger (zero fabricated
   VAR cancellations), merge team stats non-destructively, commit atomically, and
   broadcast strict public allowlist payloads on /live/match/{id};
4. hand over: read coherent REPEATABLE READ core state, commit ops.live_discrepancies in
   PostgreSQL FIRST, then checkpoint DynamoDB state and shorten TTL child-first.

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
LEASE = timedelta(seconds=60)  # renewed every 20 s on a fresh clock
LEASE_RENEW_INTERVAL = 20.0
TRACK_INTERVAL = 60.0
STATE_REFRESH_INTERVAL = 60.0
SCHEDULE_CHECK_INTERVAL = 30.0
PLAYER_POS_TTL = 900.0  # 15 minutes
PLAYER_NEG_TTL = 120.0  # 2 minutes
DB_RECONNECT_MAX_SECONDS = 600.0

STATE_FIELDS = ("status", "minute", "minute_added", "period", "home_score", "away_score")
EVENT_FIELDS = ("event_type", "minute", "minute_added", "period", "team_id", "player_id", "related_player_id", "player_name", "is_cancelled")
PUBLIC_EVENT_FIELDS = ("seq", "revision", "event_type", "minute", "minute_added", "period", "team_id", "player_id", "related_player_id", "player_name", "is_cancelled")
PUBLIC_STAT_FIELDS = ("team_id", "revision", *TEAM_STATS)
_DEFAULT_PLAYER = player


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


def _event_category(event_type):
    if event_type in GOAL_TYPES:
        return "goal"
    if event_type in ("yellow_card", "red_card"):
        return "card"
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

    def __init__(self, schedule_name, *, client=None, region=None, interval=SCHEDULE_CHECK_INTERVAL, initial_task_def_arn=None, log=print):
        self.schedule_name = schedule_name
        self._client = client
        self._region = region
        self.interval = float(interval)
        self._initial_td_arn = initial_task_def_arn
        self._last_check = None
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
            self.log(f"live schedule={self.schedule_name} outcome=schedule_check_error error={type(err).__name__}")
            return None
        if resp.get("State") == "DISABLED":
            self.log(f"live schedule={self.schedule_name} outcome=schedule_disabled")
            return "schedule_disabled"
        td_arn = ((resp.get("Target") or {}).get("EcsParameters") or {}).get("TaskDefinitionArn")
        if self._initial_td_arn is None:
            self._initial_td_arn = td_arn
        elif td_arn and td_arn != self._initial_td_arn:
            self.log(f"live schedule={self.schedule_name} outcome=task_def_changed")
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
        state_refresh_interval=STATE_REFRESH_INTERVAL,
        track_interval=TRACK_INTERVAL,
    ):
        self.conn, self.adapter, self.store, self.publisher, self.clock, self.log = conn, adapter, store, publisher, clock, log
        self.owner = owner or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.schedule_guard = schedule_guard
        self.state_refresh_interval = float(state_refresh_interval)
        self.track_interval = float(track_interval)
        self._player_cache = {}
        self._states_cache = {}
        self._events_cache = {}
        self._stats_cache = {}
        self._absence_counts = {}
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
            self._states_cache = {s["match"]: s for s in loaded}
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
            # Hydrate core team/neutral metadata in memory for neutral-venue reversal checks.
            for k in ("home_canon_id", "away_canon_id", "core_source", "is_neutral"):
                if row.get(k) is not None:
                    state[k] = row[k]
            new_key = row.get("provider_key")
            core_status = row.get("status")
            new_kickoff = row.get("kickoff_at")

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

            changed = False
            # 2. Key rotation or retirement.
            if new_key is None and not state.get("live_finalized"):
                state["live_finalized"] = True
                changed = True
                self.log(f"live provider={self.adapter.name} match={match} outcome=key_retired")
            elif new_key is not None and new_key != state.get("provider_match"):
                state["provider_match"] = new_key
                changed = True
                self.log(f"live provider={self.adapter.name} match={match} provider_match={new_key} outcome=key_rotated")

            # 3. Core terminal transition.
            if core_status == "finished" or core_status in handoff.SETTLED_STATUSES:
                target_status = "finished" if core_status == "finished" else "abandoned"
                if state["status"] != target_status or not state.get("live_finalized"):
                    if state["status"] not in ("finished", "abandoned") and target_status == "finished":
                        # Live feed never observed a natural final whistle; suppress false mid-match discrepancies.
                        state["forced_finish"] = True
                    state["status"] = target_status
                    state["live_finalized"] = True
                    if target_status == "finished" and not state.get("finished_at"):
                        state["finished_at"] = _iso(now)
                    changed = True

            # 4. Rescheduled within <= AHEAD -> update kickoff_at and propagate expiry.
            old_kickoff = _when(state["kickoff_at"])
            new_expiry = None
            if new_kickoff is not None and new_kickoff != old_kickoff and state["status"] == "scheduled":
                state["kickoff_at"] = _iso(new_kickoff)
                new_expiry = int(handoff.expiry(new_kickoff).timestamp())
                state["expires_at"] = new_expiry
                changed = True

            if changed:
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
        """One round. Returns False when another ingestor holds the lease or nothing remains
        to follow/hand over (--until-idle)."""
        now = self.clock()
        if self.schedule_guard is not None:
            reason = self.schedule_guard.check(now)
            if reason:
                self.stop_reason = reason
                return False
        if not self._renew_ingestor_lease(initial=True):
            return False

        states = self._get_states(now)
        tracked_this_round = False
        if self._last_track_at is None or (now - self._last_track_at).total_seconds() >= self.track_interval:
            self.track(now, states=states)
            self._last_track_at = now
            tracked_this_round = True

        # Refresh active view from cache (track() may have added or deleted items).
        states = list(self._states_cache.values())
        busy = False
        active_states = [s for s in states if s["expires_at"] > now.timestamp()]
        active_in_play = sum(1 for s in active_states if s["status"] == "in_play" and not s.get("core_complete_at"))
        probe_overhead = sum(1 for s in active_states if s["status"] in ("scheduled", "half_time", "finished") and self._needs_polling(s, now))

        due_items = []
        for state in active_states:
            self._renew_ingestor_lease()
            if self.schedule_guard is not None:
                reason = self.schedule_guard.check(self.clock())
                if reason:
                    self.stop_reason = reason
                    return False

            kickoff = _when(state["kickoff_at"])
            if self._needs_polling(state, now):
                busy = True
                if self._adapter_poll_due(state, now, active_in_play=active_in_play, probe_overhead=probe_overhead):
                    if self.store.lease(state["match"], self.owner, (self.clock() + LEASE).timestamp(), self.clock().timestamp()):
                        fresh_state = self.store.get_state(state["match"]) or dict(state)
                        # Preserve in-memory core metadata hydrated from discovery/refresh.
                        for meta_k in ("home_canon_id", "away_canon_id", "core_source", "is_neutral", "last_live_contact_at", "last_contact_at", "last_polled_at"):
                            if meta_k not in fresh_state and meta_k in state:
                                fresh_state[meta_k] = state[meta_k]
                        self._states_cache[state["match"]] = fresh_state
                        due_items.append(fresh_state)
            else:
                # If span expired naturally without terminal status, mark forced_finish=True before hand_over.
                if state["status"] not in ("finished", "abandoned") and now >= kickoff + self._effective_span(state, now):
                    self._force_finish(state, now)
                elif state["status"] == "finished" and not state.get("live_finalized") and not self._explicit_cancellations():
                    self._finalize_provisional(state, now)
                self.hand_over(state, now)
                settled = bool(state.get("core_complete_at")) or now >= kickoff + MAX_LIVE_SPAN + HANDOFF_MAX_WAIT
                busy = busy or not settled

        # Poll due matches (concurrent 4-worker HTTP pool if adapter provides poll_batch, else sequential).
        if due_items:
            if hasattr(self.adapter, "poll_batch"):
                ordered = sorted(
                    due_items,
                    key=lambda s: (self._adapter_next_poll_at(s, now, active_in_play=active_in_play, probe_overhead=probe_overhead) or now, s["match"]),
                )
                pairs = [(st, self._fixture_of(st)) for st in ordered]
                batch_results = self.adapter.poll_batch(pairs, now)
                for st, snap, err in batch_results:
                    self._renew_ingestor_lease()
                    if err is not None:
                        if isinstance(err, LiveError):
                            self.log(f"live provider={self.adapter.name} fixture={st['provider_match']} error={err}")
                            continue
                        raise err
                    if snap is not None:
                        self._apply_snapshot(st, snap, self.clock())
            else:
                for st in due_items:
                    self._renew_ingestor_lease()
                    self.follow(st, self.clock())

        # Emit freshness EMF metric while any match is actively in_play.
        in_play_ages = []
        fresh_now = self.clock()
        for s in self._states_cache.values():
            if s["expires_at"] > fresh_now.timestamp() and s["status"] == "in_play" and not s.get("core_complete_at"):
                ref = _when(s.get("last_fresh_at")) or _when(s.get("updated_at"))
                if ref is not None:
                    in_play_ages.append(max(0.0, (fresh_now - ref).total_seconds()))
        if in_play_ages:
            _emit_freshness_emf(max(in_play_ages), fresh_now, log=self.log)

        # Never exit --until-idle on a throttled track() skip: run one fresh check first!
        if not busy and not tracked_this_round:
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
        )

    def _force_finish(self, state, now):
        match = state["match"]
        if not self.store.lease(match, self.owner, (now + LEASE).timestamp(), now.timestamp()):
            return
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
        self.store.write_round(state, [], [], **self._fenced_kwargs(state=state, now=now, prev_revision=prev_rev))
        self._states_cache[match] = dict(state)
        self.log(f"live provider={self.adapter.name} match={match} outcome=forced_finish")

    def _finalize_provisional(self, state, now):
        match = state["match"]
        if not self.store.lease(match, self.owner, (now + LEASE).timestamp(), now.timestamp()):
            return
        prev_rev = state.get("revision", 0)
        state["lease_owner"] = self.owner
        state["lease_until"] = (now + LEASE).timestamp()
        state.update(live_finalized=True, revision=prev_rev + 1, updated_at=_iso(now))
        self.store.write_round(state, [], [], **self._fenced_kwargs(state=state, now=now, prev_revision=prev_rev))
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
                "kickoff_at": _iso(fixture.kickoff_at),
                "status": "scheduled",
                "revision": 0,
                "core_families": [],
                "updated_at": _iso(now),
                "expires_at": expires_at,
                "children_expires_at": expires_at,
            }
            created = self.store.put_state(item, **self._fenced_kwargs(now=now))
            if created:
                self._states_cache[pub_match] = dict(item)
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
        stored = {e["provider_event_id"]: e for e in self._get_events(match)}
        next_seq = max((e["seq"] for e in stored.values()), default=0) + 1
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
                    **values,
                    "received_at": _iso(now),
                    "expires_at": state["expires_at"],
                }
            )
        return mutated, False

    def _reconcile_durable(self, state, snap, teams, resolved_players, prev_fetched, new_home, new_away, now):
        """Durable per-match seq ledger + 4-tier bidirectional matching + score-drop VAR gate (§4.5)."""
        match = state["match"]
        stored_list = self._get_events(match)
        active_stored = [e for e in stored_list if e.get("expires_at", 0) > now.timestamp() and not e.get("is_cancelled")]
        cancelled_goals = [e for e in stored_list if e.get("expires_at", 0) > now.timestamp() and e.get("is_cancelled") and e.get("event_type") in GOAL_TYPES]
        next_seq = max((e["seq"] for e in stored_list), default=0) + 1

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
                    if m1 is None or m2 is None or abs(m1 - m2) <= 5:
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
                    and (
                        _actor_key(st.get("player_id"), st.get("player_name")) == _actor_key(inc["player_id"], inc["player_name"])
                    )
                ):
                    pair(inc, st)
                    break

        # Tier 1b: Exact match against previously cancelled goal if side's score increased back up to accommodate it.
        prev_scores = {"home": state.get("home_score"), "away": state.get("away_score")}
        new_scores = {"home": new_home, "away": new_away}
        for inc in incoming:
            if inc["_idx"] in matched_inc or inc["event_type"] not in GOAL_TYPES:
                continue
            side = inc["side"]
            if side not in ("home", "away"):
                continue
            ps, ns = prev_scores.get(side), new_scores.get(side)
            if ps is None or ns is None or ns <= ps:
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

        # Tier 2: Unambiguous 1-to-1 bidirectional enrichment (same category, same team, identifiable actor).
        rem_inc = [inc for inc in incoming if inc["_idx"] not in matched_inc]
        rem_st = [st for st in active_stored if st["seq"] not in matched_seq]

        def tier2_compat(inc, st):
            # Also allow ambiguous missed_penalty to stay paired with prior penalty_goal if same actor/team.
            cat_i, cat_s = _event_category(inc["event_type"]), _event_category(st["event_type"])
            same_cat = cat_i == cat_s or (inc["event_type"] == "missed_penalty" and st["event_type"] == "penalty_goal")
            if not same_cat or st.get("team_id") != inc["team_id"]:
                return False
            if not _actor_key(inc["player_id"], inc["player_name"]) or not _actor_key(st.get("player_id"), st.get("player_name")):
                return False
            return _same_actor(inc["player_id"], inc["player_name"], st.get("player_id"), st.get("player_name"))

        # Group by (category, team_id) and pair bidirectionally.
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
                    # Strictly 1-to-1 in both directions: handles arbitrary minute shifts (e.g. 48' -> 45+3')!
                    if inc["event_type"] == "missed_penalty" and st["event_type"] == "penalty_goal":
                        inc["event_type"] = "penalty_goal"
                    pair(inc, st)
                    continue
            # Multiple unmatched candidates on either side (e.g. striker scores a 2nd goal while 1st goal shifts):
            # pair ONLY on unique strict nearest neighbor within |new_min - old_min| <= 5 in BOTH directions!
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
                        if inc["event_type"] == "missed_penalty" and best["event_type"] == "penalty_goal":
                            inc["event_type"] = "penalty_goal"
                        pair(inc, best)

        # Tier 3: Unambiguous scorer / own-goal side reassignment (goals only, unchanged/non-decreasing total score).
        prev_total = (prev_scores["home"] + prev_scores["away"]) if (prev_scores["home"] is not None and prev_scores["away"] is not None) else None
        new_total = (new_home + new_away) if (new_home is not None and new_away is not None) else None
        if prev_total is None or new_total is None or new_total >= prev_total:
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
                self._absence_counts.pop((match, st["seq"]), None)
                if all(st.get(k) == v for k, v in values.items()) and st.get("expires_at") == state["expires_at"]:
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
                    **values,
                    "received_at": _iso(now),
                    "expires_at": state["expires_at"],
                }
            )

        # Tier 5: Disappearance handling (ALL 4 strict preconditions required!).
        soft_removed_non_goal = False
        can_check_disappearance = (
            snap.is_live is True
            and snap.is_stale is False
            and snap.fetched_at is not None
            and (prev_fetched is None or snap.fetched_at > prev_fetched)
            and not (len(snap.events) == 0 and ((new_home or 0) + (new_away or 0)) > 0)
        )
        if can_check_disappearance:
            unmatched_stored = [st for st in active_stored if st["seq"] not in matched_seq]
            # 5a. Goals: ONLY cancel when side's score ACTUALLY decreased (drop > 0) AND incoming active goals <= new_s!
            for side in ("home", "away"):
                team_pub = teams.get(side)
                ps, ns = prev_scores.get(side), new_scores.get(side)
                if team_pub is None or ps is None or ns is None or ns >= ps:
                    continue
                drop = ps - ns
                inc_side_goals = sum(
                    1 for inc in incoming
                    if inc["event_type"] in GOAL_TYPES and inc.get("period") != "penalties" and inc.get("team_id") == team_pub
                )
                if inc_side_goals > ns:
                    continue
                vanished_goals = sorted(
                    (
                        st for st in unmatched_stored
                        if st["event_type"] in GOAL_TYPES and st.get("period") != "penalties" and st.get("team_id") == team_pub
                    ),
                    key=lambda e: (e.get("minute") if e.get("minute") is not None else -1, e["seq"]),
                    reverse=True,
                )
                for st in vanished_goals[:drop]:
                    cancelled = dict(st)
                    cancelled["is_cancelled"] = True
                    cancelled["received_at"] = _iso(now)
                    cancelled["expires_at"] = state["expires_at"]
                    mutated.append(cancelled)

            # 5b. Cards & Substitutions: NEVER set is_cancelled=True! Soft-remove (expires_at=0) after 2 distinct newer frames.
            if len(snap.events) > 0:
                for st in unmatched_stored:
                    if st["event_type"] in GOAL_TYPES:
                        continue
                    key = (match, st["seq"])
                    count = self._absence_counts.get(key, 0) + 1
                    if count >= 2:
                        self._absence_counts.pop(key, None)
                        removed = dict(st)
                        removed["is_cancelled"] = False
                        removed["expires_at"] = 0
                        removed["received_at"] = _iso(now)
                        mutated.append(removed)
                        soft_removed_non_goal = True
                    else:
                        self._absence_counts[key] = count
        return mutated, soft_removed_non_goal

    def _apply_snapshot(self, state, snap, now):
        match = state["match"]
        prev_rev = state.get("revision", 0)
        prev_fetched = _when(state.get("last_fetched_at"))

        # Always update in-memory contact/poll timestamps.
        state["last_polled_at"] = _iso(now)
        state["last_contact_at"] = _iso(now)
        if snap.is_live:
            state["last_live_contact_at"] = _iso(now)

        # 1. Strict older/repeated fetched_at rejection (zero overwrite, zero mutation, zero revision bump).
        if prev_fetched is not None and snap.fetched_at is not None and snap.fetched_at <= prev_fetched:
            self._states_cache[match] = dict(state)
            return

        # 2. Stale frame rules.
        if snap.is_stale:
            if prev_rev > 0 and (snap.fetched_at is None or (prev_fetched is not None and snap.fetched_at <= prev_fetched)):
                self._states_cache[match] = dict(state)
                return

        # 3. Undated frame rules (non-explicit-cancellation feeds).
        undated_guarded = (not self._explicit_cancellations()) and (snap.fetched_at is None)
        if undated_guarded and prev_rev > 0 and (not snap.is_live or snap.is_stale):
            self._states_cache[match] = dict(state)
            return

        # Compute effective state fields with null-score preservation & stale/undated non-regression guards.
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

        if snap.is_stale or (undated_guarded and prev_rev > 0):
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

        # Exact stop condition for PitchAPI: live_finalized ONLY when status=='finished' AND is_live==False AND is_stale==False.
        live_finalized = bool(state.get("live_finalized", False))
        provisional_since = state.get("provisional_finished_since")
        if self._explicit_cancellations():
            if eff_status in ("finished", "abandoned"):
                live_finalized = True
        else:
            if eff_status == "abandoned" and not snap.is_stale:
                live_finalized = True
            elif eff_status == "finished" and not snap.is_stale and snap.fetched_at is not None:
                if snap.is_live is False:
                    live_finalized = True
                elif provisional_since is None:
                    provisional_since = _iso(now)

        finalized_changed = live_finalized != bool(state.get("live_finalized", False))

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
            events, soft_removed = self._reconcile_explicit(state, snap, teams, resolved_players, prev_rev + 1, now)
        else:
            events, soft_removed = self._reconcile_durable(state, snap, teams, resolved_players, prev_fetched, eff_home, eff_away, now)

        # Non-destructive team stats merge (incoming keys merge onto existing stored stats!).
        current_stats = {s["team_id"]: s for s in self._get_stats(match)}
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
                stats.append({"match": match, "team_id": team, **merged, "expires_at": state["expires_at"]})

        if not (state_changed or events or stats or finalized_changed):
            # Persist fresher timestamps in memory even when no public revision changed.
            if snap.fetched_at is not None:
                state["last_fetched_at"] = _iso(snap.fetched_at)
            if not snap.is_stale:
                state["last_fresh_at"] = _iso(now)
            self._states_cache[match] = dict(state)
            return

        # Advance revision (+2 on card/sub soft-removal so subscribed browsers trigger gap-refetch!).
        revision = prev_rev + (2 if soft_removed else 1)
        for e in events:
            e["revision"] = revision
        for s in stats:
            s["revision"] = revision

        state.update(fresh, revision=revision, updated_at=_iso(now), live_finalized=live_finalized)
        if provisional_since is not None:
            state["provisional_finished_since"] = provisional_since
        if snap.fetched_at is not None:
            state["last_fetched_at"] = _iso(snap.fetched_at)
        if not snap.is_stale:
            state["last_fresh_at"] = _iso(now)
        if eff_status == "finished" and not state.get("finished_at"):
            state["finished_at"] = _iso(now)

        self.store.write_round(
            state,
            events,
            stats,
            **self._fenced_kwargs(state=state, now=now, prev_revision=prev_rev),
        )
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

        # Public WebSocket broadcast using strict explicit allowlist (NEVER leaks provider_event_id or provider!).
        message = {"match": match, "revision": revision, "state": {**fresh, "finished_at": state.get("finished_at")}}
        broadcast_events = [_public_event(e) for e in events if e.get("expires_at", 0) > 0]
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
        match = state["match"]
        self.store.set_expiry(
            match,
            expires,
            events=self._get_events(match),
            stats=self._get_stats(match),
            **self._fenced_kwargs(state=state, now=now),
        )
        state["expires_at"] = expires
        state["children_expires_at"] = expires
        self._states_cache[match] = dict(state)
        if match in self._events_cache:
            for e in self._events_cache[match]:
                if e.get("expires_at", 0) > 0:
                    e["expires_at"] = expires
        if match in self._stats_cache:
            for s in self._stats_cache[match]:
                s["expires_at"] = expires

    def hand_over(self, state, now):
        match = state["match"]
        match_id = state["match_id"]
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
            found = handoff.discrepancies(state, self._get_events(match), view, public, log=self.log)
            handoff.reconcile_discrepancies(self.conn, match_id, state["provider"], found, now)

        # 2. Checkpoint DynamoDB StateTable ONLY AFTER Postgres commit succeeds.
        families_changed = families != state.get("core_families")
        core_settled_status = None
        if view is not None and view.get("status") in handoff.SETTLED_STATUSES and state.get("status") != "abandoned":
            core_settled_status = "abandoned"
        elif view is not None and view.get("status") == "finished" and state.get("status") != "finished":
            core_settled_status = "finished"

        if families_changed or should_complete or need_discrepancy_check or core_settled_status:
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
            if check_key is not None and not state.get("forced_finish"):
                state["discrepancy_checked_key"] = check_key
            self.store.write_round(
                state,
                [],
                [],
                **self._fenced_kwargs(state=state, now=now, prev_revision=prev_rev),
            )
            self._states_cache[match] = dict(state)
            if families_changed or should_complete:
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

    region = environ.get("AWS_REGION", "us-east-2")
    schedule_name = environ.get("V2_LIVE_SCHEDULE_NAME", "")
    guard = (
        schedule_guard_factory(schedule_name)
        if schedule_guard_factory is not None
        else (ScheduleGuard(schedule_name, region=region, log=lambda l: print(l, flush=True)) if schedule_name else None)
    )
    publisher = (
        publisher_factory()
        if publisher_factory is not None
        else AppSyncPublisher(environ["V2_LIVE_EVENTS_HTTP"], region, log=lambda l: print(l, flush=True))
    )
    adapter = ReplayAdapter(args.replay) if args.replay else ADAPTERS[name](stop=lambda: stop_requested[0])
    conn = None
    ingestor = None
    exit_code = 0
    disconnect_since = None

    try:
        conn = _connect_live_db(environ["V2_DATABASE_URL"], connect_fn=connect_fn)
        ingestor = Ingestor(
            conn,
            adapter,
            store,
            publisher,
            log=lambda line: print(line, flush=True),
            owner=owner,
            schedule_guard=guard,
        )
        ingestor._has_ingestor_lease = True
        ingestor._last_lease_at = start_now

        while not stop_requested[0]:
            try:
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
                time.sleep(min(10.0, max(2.0, elapsed / 4.0)))
                if stop_requested[0]:
                    break
                try:
                    conn = _connect_live_db(environ["V2_DATABASE_URL"], connect_fn=connect_fn)
                    ingestor.set_conn(conn)
                except (psycopg.OperationalError, psycopg.InterfaceError):
                    continue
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
