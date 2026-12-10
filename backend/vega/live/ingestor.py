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
3. follow: keep a push stream open for eligible PitchAPI matches (GH #360 / VI-192) and poll the
   others (wave-by-wave bounded 4-worker HTTP pool), applying each stream frame and each completed
   poll the moment it arrives (between rounds too: the idle wait wakes on input),
   enforce freshness monotonicity with durable watermarks, reconcile events onto a
   durable per-match `seq` ledger (zero fabricated VAR cancellations, persisted
   unresolved score drops, tombstone removal), merge team stats non-destructively,
   commit atomically, and broadcast strict public allowlist payloads on /live/match/{id}
   (gated on V2_LIVE_EXPOSURE == "public");
4. hand over: serialize per-match pg_advisory_xact_lock + single-statement atomic core read
   (throttled per settled match), commit ops.live_discrepancies in PostgreSQL FIRST, then
   checkpoint DynamoDB state and shorten TTL child-first without resurrecting tombstones.

    python -m vega.live --until-idle             # the provider named by V2_LIVE_PROVIDER
    python -m vega.live --replay feed.json --once  # a recorded feed, through the real circuit
"""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import inspect
import json
import math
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
from .pitchapi_adapter import AuthFailedError, PROVISIONAL_FINISH_WAIT, clean_player_name
from .store import INGESTOR, DynamoStore, LeaseLostError, MatchFenceError, needs_staging, safe_log

AHEAD = timedelta(minutes=30)  # a match is tracked from 30 minutes before kick-off
MATCH_SPAN = timedelta(hours=3)  # standard span before timeout cut
MAX_LIVE_SPAN = timedelta(hours=4, minutes=30)  # weather-delay ceiling when provider stays live
WEATHER_CONTACT_WINDOW = timedelta(minutes=30)
HANDOFF_MAX_WAIT = timedelta(hours=6)  # cap --until-idle wait when core never settles (#170)
HANDOFF_CHECK_INTERVAL = 30.0  # fast initial handoff cadence for newly finished matches & open mismatches (P2-13)
SETTLED_HANDOFF_CHECK_INTERVAL = 1800.0  # 30-min audit cadence once core_complete_at is set and clean (60x less idle DDB/SQL)
UNSETTLED_HANDOFF_FAST_CHECKS = 10  # keep 30s cadence for first ~5 min after finish, then back off to 10 min
UNSETTLED_HANDOFF_MAX_INTERVAL = 600.0
LEASE = timedelta(seconds=60)  # renewed every 20 s on a fresh clock
LEASE_RENEW_INTERVAL = 20.0
TRACK_INTERVAL = 60.0
STATE_REFRESH_INTERVAL = 60.0
DETAIL_VIEWS_REFRESH_INTERVAL = 15.0
SCHEDULE_CHECK_INTERVAL = 30.0
ROLLOVER_GRACE_DEFAULT = 240.0
ROLLOVER_READY_POLL_SECONDS = 2.0
ROLLOVER_READY_TTL_SECONDS = 20.0
ROLLOVER_CLAIM_EXTENSION_SECONDS = 75.0
_CONFIRMED_ROLLOVER_STOP_REASONS = frozenset(("task_def_changed", "schedule_disabled", "exposure_disabled"))
SCHEDULE_MAX_CONSECUTIVE_ERRORS = 3
SCHEDULE_MAX_ERROR_SECONDS = 90.0
PLAYER_POS_TTL = 900.0  # 15 minutes
PLAYER_NEG_TTL = 120.0  # 2 minutes
DB_RECONNECT_MAX_SECONDS = 600.0

STATE_FIELDS = ("status", "minute", "minute_added", "period", "home_score", "away_score", "home_red_cards", "away_red_cards")
EVENT_FIELDS = ("event_type", "minute", "minute_added", "period", "team_id", "player_id", "related_player_id", "player_name", "related_player_name", "is_cancelled")
PUBLIC_EVENT_FIELDS = ("seq", "revision", "event_type", "minute", "minute_added", "period", "team_id", "player_id", "related_player_id", "player_name", "related_player_name", "is_cancelled")
PUBLIC_STAT_FIELDS = ("team_id", "revision", *TEAM_STATS)
_MAJOR_EVENT_TYPES = frozenset(("goal", "own_goal", "penalty_goal", "missed_penalty", "red_card", "var"))
_WATERMARK_NEWEST_KEYS = ("last_fetched_at", "last_fresh_at", "last_live_contact_at", "last_contact_at", "last_polled_at", "last_stream_open_at")
_CONTACT_ONLY_WATERMARKS = frozenset(("last_contact_at", "last_live_contact_at"))
CONTACT_WATERMARK_THROTTLE_SECONDS = 15.0
_META_CACHE_KEYS = (
    "home_canon_id",
    "away_canon_id",
    "core_source",
    "is_neutral",
    "is_current_season",
    "core_status",
    "competition_tier",
    "competition_kind",
    "competition_country",
    "competition_key",
    "last_major_event_at",
    "half_time_since",
    "detail_viewed_at",
)
_DEFAULT_PLAYER = player


class _StopWriteError(RuntimeError):
    """Internal control exception raised by _guard_chunk() when stop_reason triggers between multi-tx chunks (Astra P1-05)."""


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
    cleaned = clean_player_name(player_name)
    if cleaned:
        norm = normalize_name(cleaned)
        if norm:
            return ("name", norm)
    return None


def _same_actor(a_pid, a_name, b_pid, b_name):
    if a_pid and b_pid:
        return a_pid == b_pid
    a_clean = clean_player_name(a_name)
    b_clean = clean_player_name(b_name)
    a_norm = normalize_name(a_clean) if a_clean else ""
    b_norm = normalize_name(b_clean) if b_clean else ""
    return bool(a_norm and b_norm and a_norm == b_norm)


def _elapsed_minute(minute, added=None):
    if minute is None:
        return None
    return int(minute) + int(added or 0)


def _supported_kwargs(fn, candidates):
    """The keyword arguments `fn` declares, out of `candidates` (all of them for **kwargs). Optional adapter arguments
    are chosen from the signature, never by retrying after a TypeError, which a callback bug could raise (PL-32)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(candidates)
    return {k: v for k, v in candidates.items() if k in params}


def _public_state(state):
    """Strict explicit allowlist for AppSync state broadcast payloads (PL-79/PL-80/PL-81; zero provider fields)."""
    return {
        "status": state.get("status"),
        "suspended": bool(state.get("suspended", False)),
        "status_reason": state.get("status_reason") if state.get("status") == "abandoned" else None,
        "minute": state.get("minute"),
        "minute_added": state.get("minute_added"),
        "period": state.get("period"),
        "home_score": state.get("home_score"),
        "away_score": state.get("away_score"),
        "home_penalty_score": state.get("home_penalty_score"),
        "away_penalty_score": state.get("away_penalty_score"),
        "home_red_cards": state.get("home_red_cards"),
        "away_red_cards": state.get("away_red_cards"),
        "finished_at": state.get("finished_at"),
    }


def _public_event(item):
    out = {k: item[k] for k in PUBLIC_EVENT_FIELDS if k in item and item[k] is not None}
    out["is_cancelled"] = bool(item.get("is_cancelled", False))
    return out


def _public_stat(item):
    return {k: item.get(k) for k in PUBLIC_STAT_FIELDS if k in item and item.get(k) is not None}


def _is_incomplete_rotation_dest(state):
    """True when a rotation destination `m_new` was created in staging=True before its first commit (Claude R4 P2-1 / R5 P1-2)."""
    return bool(
        state.get("staging") is True
        and state.get("rotation_source")
        and not state.get("staging_backup_key")
        and (state.get("rotation_pending") is True or int(state.get("revision", 0) or 0) == 0)
    )


def _pending_funnel_by_day(raw):
    """Normalize pending_handoff_funnel into {utc_day: payload} so cross-midnight retries stay isolated per day (PL-54)."""
    if not isinstance(raw, dict) or not raw:
        return {}
    if isinstance(raw.get("utc_day"), str):
        return {raw["utc_day"]: dict(raw)}
    return {
        str(day): dict(entry)
        for day, entry in raw.items()
        if isinstance(entry, dict) and isinstance(entry.get("utc_day"), str)
    }


def _merge_state_cache(loaded, cached):
    """Merge newest-wins freshness watermarks & fresher in-memory core metadata onto a store-loaded state (Claude R4 P2-3 / R5 P2-1)."""
    if not cached:
        return dict(loaded)
    merged = dict(loaded)
    loaded_rev = int(loaded.get("revision", 0) or 0)
    cached_rev = int(cached.get("revision", 0) or 0)
    for k in _META_CACHE_KEYS:
        if cached.get(k) is not None and (merged.get(k) is None or loaded_rev <= cached_rev):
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


_LIVE_ALERT_EMF_METRICS = frozenset({"MaxFreshnessAgeSeconds"})


def _emit_live_emf(metrics, now, log=safe_log, *, env=None):
    """Emit structured CloudWatch EMF metrics under Namespace Vega/Live when VEGA_EMF_METRICS=alerts|1 (PL-51, PL-60).

    In 'alerts' mode (production default), emit ONLY the alarmed metric MaxFreshnessAgeSeconds so
    total custom metrics stay inside the 10-metric CloudWatch Free Tier.
    """
    source = os.environ if env is None else env
    emf_mode = (source.get("VEGA_EMF_METRICS") or "").strip().lower()
    if emf_mode not in ("alerts", "1") or not metrics:
        return
    selected = (
        {k: v for k, v in metrics.items() if k in _LIVE_ALERT_EMF_METRICS}
        if emf_mode == "alerts"
        else metrics
    )
    if not selected:
        return
    metric_defs = [{"Name": name, "Unit": unit} for name, (_, unit) in selected.items()]
    payload = {
        "_aws": {
            "Timestamp": int(now.timestamp() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": "Vega/Live",
                    "Dimensions": [[]],
                    "Metrics": metric_defs,
                }
            ],
        },
        **{name: value for name, (value, _) in selected.items()},
    }
    emit = safe_log if log is print else log
    emit(json.dumps(payload, separators=(",", ":")))


def _emit_freshness_emf(age_seconds, now, log=safe_log, *, extra=None):
    metrics = {"MaxFreshnessAgeSeconds": (max(0, int(round(age_seconds))), "Seconds")}
    if extra:
        metrics.update(extra)
    _emit_live_emf(metrics, now, log=log)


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
        require_metadata=None,
        max_consecutive_errors=SCHEDULE_MAX_CONSECUTIVE_ERRORS,
        max_error_seconds=SCHEDULE_MAX_ERROR_SECONDS,
        exposed=False,
        log=safe_log,
    ):
        self.schedule_name = schedule_name
        self._client = client
        self._region = region
        self.interval = float(interval)
        self.max_consecutive_errors = int(max_consecutive_errors)
        self.max_error_seconds = float(max_error_seconds)
        self._exposed = bool(exposed)
        self._metadata_fn = metadata_fn if metadata_fn is not None else _ecs_task_definition_id
        in_ecs = bool(os.environ.get("ECS_CONTAINER_METADATA_URI_V4"))
        self._require_metadata = (in_ecs if require_metadata is None else bool(require_metadata)) and (initial_task_def_arn is None)
        self._metadata_errors = 0
        if initial_task_def_arn is not None:
            self._initial_td_id = _td_id(initial_task_def_arn)
        else:
            self._initial_td_id = _td_id(self._metadata_fn())
            if self._initial_td_id is None and self._require_metadata:
                self._metadata_errors = 1
        self._last_check = None
        self._last_check_fresh = False
        self.last_observed_td_id = None
        self._consecutive_errors = 0
        self._error_since = None
        self.log = safe_log if log is print else log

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
        self._last_check_fresh = False
        if not self.schedule_name:
            return None
        if self._last_check is not None and (now - self._last_check).total_seconds() < self.interval:
            return None
        self._last_check = now
        # Astra P1-09: in ECS, retry metadata V4 and fail closed if running task identity cannot be established
        # (NEVER adopt the schedule's target TaskDefinitionArn as our own running revision!).
        if self._initial_td_id is None and self._require_metadata:
            td = _td_id(self._metadata_fn())
            if td is not None:
                self._initial_td_id = td
                self._metadata_errors = 0
            else:
                self._metadata_errors += 1
                self.log(f"live schedule={self.schedule_name} outcome=schedule_metadata_error count={self._metadata_errors}")
                if self._metadata_errors >= self.max_consecutive_errors:
                    self.log(f"live schedule={self.schedule_name} outcome=schedule_metadata_failed")
                    return "schedule_metadata_failed"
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
        self._last_check_fresh = True
        if resp.get("State") == "DISABLED":
            self.log(f"live schedule={self.schedule_name} outcome=schedule_disabled")
            return "schedule_disabled"
        # R5-P2-6: switching LiveExposure public -> off must halt public broadcasts immediately (0 s grace)!
        desc = resp.get("Description")
        if self._exposed and isinstance(desc, str) and "exposure=off" in desc:
            self.log(f"live schedule={self.schedule_name} outcome=exposure_disabled")
            return "exposure_disabled"
        td_arn = ((resp.get("Target") or {}).get("EcsParameters") or {}).get("TaskDefinitionArn")
        td_id = _td_id(td_arn)
        self.last_observed_td_id = td_id
        if self._initial_td_id is None:
            if not self._require_metadata:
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
        rollover_grace_seconds=None,
    ):
        self.conn, self.adapter, self.store, self.publisher, self.clock = conn, adapter, store, publisher, clock
        self.log = safe_log if log is print else log
        self.owner = owner or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.schedule_guard = schedule_guard
        self._stop = stop
        self.state_refresh_interval = float(state_refresh_interval)
        self.track_interval = float(track_interval)
        if rollover_grace_seconds is None:
            rollover_grace_seconds = float(os.environ.get("V2_LIVE_ROLLOVER_GRACE_SECONDS", str(ROLLOVER_GRACE_DEFAULT)))
        self.rollover_grace_seconds = max(0.0, float(rollover_grace_seconds))
        self._rollover_detected_at = None
        self._rollover_last_poll_at = None
        self._player_cache = {}
        self._states_cache = {}
        self._events_cache = {}
        self._stats_cache = {}
        self._absence_frames = {}  # (match, seq) -> set of distinct fetched_at ISO strings
        self._handoff_next_check = {}  # match -> datetime for P2-13 settled-match throttling
        self._last_lease_at = None
        self._last_state_refresh = None
        self._last_views_refresh = None
        self._detail_views = {}  # match -> detail_viewed_at epoch seconds from view#* sentinels (PL-64 / PL-71)
        self._last_track_at = None
        self._has_ingestor_lease = False
        self._leased_matches = set()
        self._leased_match_until = {}  # match -> lease_until epoch seconds (PL-56)
        self._stream_lease_at = {}  # match -> last lease renewal made for its stream frames
        self._last_contact_persisted_at = {}  # match -> datetime of last durable last_contact_at write (PL-51)
        self._last_live_contact_persisted_at = {}  # match -> datetime of last durable last_live_contact_at write (R1-P1-4)
        self._stream_round_requested = False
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
        self._stream_lease_at.clear()
        self._last_contact_persisted_at.clear()
        self._last_live_contact_persisted_at.clear()
        self._last_state_refresh = None
        self._last_views_refresh = None
        self._detail_views.clear()
        self._last_track_at = None

    def _evict_match(self, match):
        self._states_cache.pop(match, None)
        self._events_cache.pop(match, None)
        self._stats_cache.pop(match, None)
        self._stream_lease_at.pop(match, None)
        self._last_contact_persisted_at.pop(match, None)
        self._last_live_contact_persisted_at.pop(match, None)

    def _unwind_conn(self):
        if self.conn is not None and not getattr(self.conn, "autocommit", True):
            try:
                self.conn.rollback()
            except Exception:
                pass

    def _successor_ready(self, ready, cur):
        if not isinstance(ready, dict):
            return False
        ready_owner = ready.get("ready_owner")
        valid_until = ready.get("valid_until")
        eff_valid = float(valid_until) if isinstance(valid_until, (int, float)) else float(ready.get("expires_at") or 0)
        ready_at = ready.get("ready_at") or 0
        if not ready_owner or ready_owner == self.owner:
            return False
        # R13-P2-2: when ScheduleGuard observed the replacement task definition, require ready_task_def to match!
        expected_td = getattr(self.schedule_guard, "last_observed_td_id", None) if self.schedule_guard is not None else None
        if expected_td and ready.get("ready_task_def") != expected_td:
            return False
        # R8-P1-5: allow our own claimed_by (idempotent retry after a lost claim ACK)!
        if ready.get("claimed_by") not in (None, self.owner):
            return False
        if eff_valid <= cur.timestamp():
            return False
        # R5-P2-2: require fresh short-lived heartbeat (<= 20 s old) so an OOM/SIGKILLed successor cannot leave a zombie marker!
        if (cur.timestamp() - ready_at) > ROLLOVER_READY_TTL_SECONDS:
            return False
        if self._rollover_detected_at is not None and ready_at < self._rollover_detected_at.timestamp() - ROLLOVER_READY_TTL_SECONDS:
            return False
        return True

    def _should_stop(self, now=None):
        # Astra P1-09: latch stop_reason once triggered so no subsequent dispatch, commit, or publish can proceed!
        if self.stop_reason:
            return True
        if self._stop and self._stop():
            self.stop_reason = "signal"
            return True
        cur = now or self.clock()
        if self.schedule_guard is not None:
            reason = self.schedule_guard.check(cur)
            if reason == "task_def_changed":
                if self._rollover_detected_at is None:
                    self._rollover_detected_at = cur
                if self.rollover_grace_seconds <= 0 or not hasattr(self.store, "get_rollover_ready"):
                    self.stop_reason = reason
                    return True
            elif reason:
                # schedule_disabled / exposure_disabled / schedule_check_failed always stop immediately (0 s grace)!
                self.stop_reason = reason
                return True
            elif self._rollover_detected_at is not None:
                # R5-P2-3: if a fresh get_schedule() shows CFN rolled back to our own task definition, cancel grace!
                obs_td = getattr(self.schedule_guard, "last_observed_td_id", None)
                init_td = getattr(self.schedule_guard, "_initial_td_id", None)
                if getattr(self.schedule_guard, "_last_check_fresh", False) and obs_td and init_td and obs_td == init_td:
                    self._rollover_detected_at = None
                    self._rollover_last_poll_at = None
                    self.log(f"live owner={self.owner} outcome=rollover_cancelled_rollback")
        # R4-P2-1: during bounded rollover grace after task_def_changed, keep streaming until EITHER a live
        # successor signals rollover#ready (polled <= 2 s) OR the bounded grace deadline expires!
        if self._rollover_detected_at is not None:
            elapsed = (cur - self._rollover_detected_at).total_seconds()
            if elapsed >= self.rollover_grace_seconds or not hasattr(self.store, "get_rollover_ready"):
                self.stop_reason = "task_def_changed"
                return True
            if self._rollover_last_poll_at is None or (cur - self._rollover_last_poll_at).total_seconds() >= ROLLOVER_READY_POLL_SECONDS:
                self._rollover_last_poll_at = cur
                try:
                    ready = self.store.get_rollover_ready()
                except Exception:
                    ready = None
                # R10-P2-2: resample clock() AFTER slow get_rollover_ready() and AFTER claim_rollover_handoff()
                # so an incumbent never validates or claims an already-expired successor marker with stale pre-read `cur`!
                post_read = max(cur, self.clock())
                if self._successor_ready(ready, post_read):
                    ready_owner = ready.get("ready_owner")
                    # R6-P1-4 / R13-P2-2: atomically claim successor sentinel (enforcing expected_task_def) before committing to stop!
                    expected_td = getattr(self.schedule_guard, "last_observed_td_id", None) if self.schedule_guard is not None else None
                    claimed = True
                    if hasattr(self.store, "claim_rollover_handoff"):
                        try:
                            if expected_td:
                                try:
                                    claimed = bool(
                                        self.store.claim_rollover_handoff(
                                            ready_owner,
                                            self.owner,
                                            now=post_read.timestamp(),
                                            expected_task_def=expected_td,
                                        )
                                    )
                                except TypeError:
                                    claimed = bool(self.store.claim_rollover_handoff(ready_owner, self.owner, now=post_read.timestamp()))
                            else:
                                claimed = bool(self.store.claim_rollover_handoff(ready_owner, self.owner, now=post_read.timestamp()))
                        except Exception:
                            claimed = False
                    post_claim = max(post_read, self.clock())
                    if claimed and self._successor_ready(ready, post_claim):
                        self.log(f"live owner={self.owner} outcome=rollover_handoff_ready successor={ready_owner}")
                        self.stop_reason = "task_def_changed"
                        return True
        return False

    def _mark_dispatched(self, state, dispatch_now):
        """Persist fenced `last_polled_at` right before HTTP dispatch so failed 503s/timeouts honor 10s floor across restarts (Astra P1-06)."""
        if self._should_stop(dispatch_now):
            return False
        ok = self._persist_watermarks(state, {"last_polled_at": _iso(dispatch_now)}, dispatch_now)
        return ok is not False

    def _mark_stream_dispatched(self, state, dispatch_now):
        """The fenced dispatch of a stream open (PL-33): `last_stream_open_at`, its own restart-safe 10 s floor."""
        if self._should_stop(dispatch_now):
            return False
        ok = self._persist_watermarks(state, {"last_stream_open_at": _iso(dispatch_now)}, dispatch_now)
        return ok is not False

    def _prepare_dispatch(self, state):
        """Take the match lease and reload its state before a dispatch (poll or stream open); None if another owner holds it."""
        match = state["match"]
        leased_at = self.clock()
        if not self._lease_match(match, leased_at):
            return None
        loaded = self.store.get_state(match) or dict(state)
        fresh_state = _merge_state_cache(loaded, state)
        self._states_cache[match] = fresh_state
        self._stream_lease_at[match] = leased_at
        return fresh_state

    def _fenced_kwargs(self, state=None, now=None, prev_revision=None):
        fenced = self._has_ingestor_lease or isinstance(self.store, DynamoStore) or (state is not None and state.get("lease_owner") is not None)
        if not fenced:
            return {}
        now_ts = (now or self.clock()).timestamp()
        out = {"owner": self.owner, "now": now_ts}
        if prev_revision is not None:
            out["prev_revision"] = prev_revision
        return out

    def _prune_expired_match_leases(self, now_ts=None):
        """Drop per-match lease entries already expired in DynamoDB so shutdown stays bounded (PL-56)."""
        cutoff = now_ts if now_ts is not None else self.clock().timestamp()
        expired = [m for m, until in self._leased_match_until.items() if until <= cutoff]
        for m in expired:
            self._leased_match_until.pop(m, None)
            self._leased_matches.discard(m)

    def _lease_match(self, match, now=None, *, retry_conflict=True):
        """Acquire or renew a per-match lease, retrying transient DynamoDB conflicts and tracking ownership for clean shutdown (Claude R4 P2-1 / P2-8 / PL-56)."""
        ts = now or self.clock()
        now_ts = ts.timestamp()
        self._prune_expired_match_leases(now_ts)
        lease_until = (ts + LEASE).timestamp()
        try:
            ok = self.store.lease(match, self.owner, lease_until, now_ts, retry_conflict=retry_conflict)
        except TypeError:
            ok = self.store.lease(match, self.owner, lease_until, now_ts)
        if ok:
            self._leased_matches.add(match)
            self._leased_match_until[match] = lease_until
        return ok

    def release_match_leases(self, *, max_wall_seconds=3.0, now=None):
        """Best-effort bounded release of active unexpired per-match leases on clean shutdown (Claude R4 P2-1 / PL-56)."""
        now_ts = (now or self.clock()).timestamp()
        self._prune_expired_match_leases(now_ts)
        deadline = time.monotonic() + max(0.0, float(max_wall_seconds))
        for match in list(self._leased_matches):
            if time.monotonic() >= deadline:
                break
            try:
                self.store.release_lease(match, self.owner)
            except Exception:
                pass
            self._leased_matches.discard(match)
            self._leased_match_until.pop(match, None)
        self._leased_matches.clear()
        self._leased_match_until.clear()

    def _renew_ingestor_lease(self, *, initial=False):
        fresh_now = self.clock()
        if not initial and self._last_lease_at is not None and (fresh_now - self._last_lease_at).total_seconds() < LEASE_RENEW_INTERVAL:
            return True
        try:
            ok = self.store.lease(
                INGESTOR,
                self.owner,
                (fresh_now + LEASE).timestamp(),
                fresh_now.timestamp(),
                retry_conflict=self._has_ingestor_lease or (not initial),
            )
        except TypeError:
            ok = self.store.lease(INGESTOR, self.owner, (fresh_now + LEASE).timestamp(), fresh_now.timestamp())
        was_held = self._has_ingestor_lease
        if not ok:
            self._has_ingestor_lease = False
            self._clear_caches()
            if initial and not was_held:
                self.log(f"live owner={self.owner} outcome=another-ingestor-runs")
                return False
            self.stop_reason = "lease_lost"
            raise LeaseLostError("ingestor lease lost during renewal")
        self._last_lease_at = fresh_now
        self._has_ingestor_lease = True
        return True

    def _apply_detail_views_to_cache(self):
        for m, st in self._states_cache.items():
            viewed = self._detail_views.get(m)
            if viewed is not None:
                cur = st.get("detail_viewed_at")
                if not isinstance(cur, (int, float)) or isinstance(cur, bool) or float(viewed) > float(cur):
                    st["detail_viewed_at"] = viewed

    def _refresh_detail_views(self, now):
        if not self._states_cache:
            return
        fn = getattr(self.store, "detail_views", None)
        if fn is None:
            return
        if self._last_views_refresh is not None and (now - self._last_views_refresh).total_seconds() < DETAIL_VIEWS_REFRESH_INTERVAL:
            self._apply_detail_views_to_cache()
            return
        now_ts = now.timestamp()
        active_matches = [
            m
            for m, st in self._states_cache.items()
            if (st.get("expires_at") or 0) > now_ts
            and not st.get("replaced_by")
            and not st.get("core_complete_at")
            and not st.get("out_of_scope")
            and not st.get("key_retired")
            and st.get("status") not in ("finished", "abandoned")
        ]
        try:
            kwargs = _supported_kwargs(fn, {"now": now_ts, "matches": active_matches})
            self._detail_views = dict(fn(**kwargs) or {})
            self._last_views_refresh = now
            self._apply_detail_views_to_cache()
        except Exception as err:
            self.log(f"live provider={self.adapter.name} outcome=detail_views_refresh_error error={type(err).__name__}")

    def _get_states(self, now, *, force=False):
        if force or self._last_state_refresh is None or (now - self._last_state_refresh).total_seconds() >= self.state_refresh_interval:
            both = getattr(self.store, "states_and_views", None)
            if both is not None:
                loaded, views = both(now=now.timestamp())
                loaded = list(loaded)
                self._detail_views = dict(views or {})
                self._last_views_refresh = now
            else:
                loaded = list(self.store.states())
            prev_cache = self._states_cache
            self._states_cache = {
                s["match"]: _merge_state_cache(s, prev_cache.get(s["match"]))
                for s in loaded
            }
            self._apply_detail_views_to_cache()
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

    def _guard_chunk(self):
        """Per-chunk guard callback for multi-tx store writes: checks 30s ScheduleGuard/SIGTERM & renews lease on fresh time (Astra P1-05)."""
        fresh = self.clock()
        if self._should_stop(fresh):
            raise _StopWriteError(self.stop_reason or "stopped")
        if self._has_ingestor_lease or isinstance(self.store, DynamoStore):
            self._renew_ingestor_lease()
        fresh = self.clock()
        if self._should_stop(fresh):
            raise _StopWriteError(self.stop_reason or "stopped")
        return fresh.timestamp()

    def _committed_children(self, state, now):
        """Return (committed_events, committed_stats) for state's last COMMITTED generation.

        When state is interrupted in staging=True with a staging_backup_key, reads the immutable
        backup partition (remapping match back to state['match']) so overwritten staged keys NEVER
        erase previously committed goals or stats (Astra P1-01, P1-02). When state is an incomplete
        rotation destination (`staging=True`, `rotation_source` set, no `staging_backup_key`), reads
        the rotation source's committed children at `rotation_source_gen` (Claude R4 P2-1).
        """
        match = state["match"]
        gen = int(state.get("generation", 0) or 0)
        now_ts = now.timestamp()
        if _is_incomplete_rotation_dest(state):
            src = state["rotation_source"]
            src_gen = int(state.get("rotation_source_gen", 0) or 0)
            src_state = self.store.get_state(src)
            src_key = (
                src_state.get("staging_backup_key")
                if (src_state is not None and src_state.get("staging") is True and src_state.get("staging_backup_key"))
                else src
            )
            raw_ev = self.store.events(src_key)
            raw_st = self.store.stats(src_key)
            ev = [
                {**e, "match": match}
                for e in raw_ev
                if int(e.get("generation", 0) or 0) == src_gen and not e.get("removed") and e.get("expires_at", 0) > now_ts
            ]
            st = [
                {**s, "match": match}
                for s in raw_st
                if int(s.get("generation", 0) or 0) == src_gen and not s.get("removed") and s.get("expires_at", 0) > now_ts
            ]
            return ev, st
        backup_key = state.get("staging_backup_key") if state.get("staging") is True else None
        if backup_key:
            raw_ev = self.store.events(backup_key)
            raw_st = self.store.stats(backup_key)
            ev = [
                {**e, "match": match}
                for e in raw_ev
                if int(e.get("generation", 0) or 0) == gen and not e.get("removed") and e.get("expires_at", 0) > now_ts
            ]
            st = [
                {**s, "match": match}
                for s in raw_st
                if int(s.get("generation", 0) or 0) == gen and not s.get("removed") and s.get("expires_at", 0) > now_ts
            ]
            return ev, st
        ev = [
            dict(e)
            for e in self._get_events(match)
            if int(e.get("generation", 0) or 0) == gen and not e.get("removed") and e.get("expires_at", 0) > now_ts
        ]
        st = [
            dict(s)
            for s in self._get_stats(match)
            if int(s.get("generation", 0) or 0) == gen and not s.get("removed") and s.get("expires_at", 0) > now_ts
        ]
        return ev, st

    def _persist_watermarks(self, state, updates, now, *, throttle_contact=False):
        """Fenced non-revision-bumping watermark write; never rewinds _states_cache or monotonic timestamps (PL-37, PL-51)."""
        match = state["match"]
        cached = self._states_cache.get(match)
        # PL-37 (P1-1): resolve the latest cached state so a queued REST dispatch NEVER rewinds _states_cache
        # back to an older revision/generation committed before an intervening SSE frame!
        if cached is not None:
            cached_rev = int(cached.get("revision", 0) or 0)
            state_rev = int(state.get("revision", 0) or 0)
            cached_gen = int(cached.get("generation", 0) or 0)
            state_gen = int(state.get("generation", 0) or 0)
            if cached_rev > state_rev or cached_gen > state_gen:
                state.clear()
                state.update(cached)
            else:
                for k in _WATERMARK_NEWEST_KEYS:
                    c_val = cached.get(k)
                    s_val = state.get(k)
                    if c_val is not None and (s_val is None or _when(c_val) > _when(s_val)):
                        state[k] = c_val
        dirty = {}
        for k, v in updates.items():
            if v is None:
                if k in state:
                    dirty[k] = None
            else:
                if k in _WATERMARK_NEWEST_KEYS and state.get(k) is not None and _when(v) <= _when(state.get(k)):
                    continue
                if state.get(k) != v:
                    dirty[k] = v
        # PL-51 / R1-P1-4 (Upgrade #5): skip redundant DynamoDB touch_watermarks() on contact-only SSE no-op frames
        # within 15 s ONLY when every dirty contact field is already durably fresh (<15 s), AND always update in-memory
        # state/_states_cache so weather-delayed live matches never lose their 4.5 h live span!
        if throttle_contact and dirty and set(dirty.keys()).issubset(_CONTACT_ONLY_WATERMARKS):
            can_throttle = True
            if "last_contact_at" in dirty:
                # R2-P2-2: require durable _last_contact_persisted_at anchor (never fall back to in-memory state.last_contact_at).
                last_c = self._last_contact_persisted_at.get(match)
                if last_c is None or not (0.0 <= (now - last_c).total_seconds() < CONTACT_WATERMARK_THROTTLE_SECONDS):
                    can_throttle = False
            if can_throttle and "last_live_contact_at" in dirty:
                last_lc = self._last_live_contact_persisted_at.get(match)
                cur_lc = _when(state.get("last_live_contact_at"))
                if (
                    last_lc is None
                    or cur_lc is None
                    or not (0.0 <= (now - last_lc).total_seconds() < CONTACT_WATERMARK_THROTTLE_SECONDS)
                    or not (0.0 <= (now - cur_lc).total_seconds() < CONTACT_WATERMARK_THROTTLE_SECONDS)
                ):
                    can_throttle = False
            if can_throttle:
                for k, v in dirty.items():
                    if v is None:
                        state.pop(k, None)
                    else:
                        state[k] = v
                self._states_cache[match] = dict(state)
                return True
        if dirty and hasattr(self.store, "touch_watermarks"):
            touch_kw = dict(self._fenced_kwargs(state=state, now=now))
            touch_kw["prev_revision"] = int(state.get("revision", 0) or 0)
            if "last_fetched_at" in dirty:
                touch_kw["prev_last_fetched_at"] = state.get("last_fetched_at")
            try:
                ok = self.store.touch_watermarks(match, dirty, **touch_kw)
            except TypeError:
                ok = self.store.touch_watermarks(match, dirty, **self._fenced_kwargs(state=state, now=now))
            if ok is False:
                self._evict_match(match)
                return False
            if dirty.get("last_contact_at") is not None:
                self._last_contact_persisted_at[match] = _when(dirty["last_contact_at"]) or now
            if dirty.get("last_live_contact_at") is not None:
                self._last_live_contact_persisted_at[match] = _when(dirty["last_live_contact_at"]) or now
        for k, v in dirty.items():
            if v is None:
                state.pop(k, None)
            else:
                state[k] = v
        self._states_cache[match] = dict(state)
        return True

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
        """Staged, resumable, generation-safe mid-game partition rotation `m_old -> m_new` (Astra P1-02, P1-03, P1-05, P2-08)."""
        if self._should_stop(now):
            return False
        old_match = state["match"]
        source_gen = int(state.get("generation", 0) or 0)
        prev_rev = int(state.get("revision", 0) or 0)
        now_ts = now.timestamp()
        # Copy ONLY children belonging to the committed source generation (reading immutable backup if source was staged!).
        src_events, src_stats = self._committed_children(state, now)
        carry_next_seq = max(
            int(state.get("next_seq", 1) or 1),
            max((e["seq"] for e in src_events), default=0) + 1,
        )
        aliases = [a for a in dict.fromkeys([*(state.get("rotation_aliases") or []), old_match]) if a and a != new_key]

        existing_new = self.store.get_state(new_key)
        dest_already_committed = False
        base_dest = None
        if existing_new is not None and existing_new.get("expires_at", 0) > now_ts:
            if existing_new.get("rotation_source") == old_match:
                if existing_new.get("staging") is True:
                    # Resume interrupted staged destination!
                    base_dest = existing_new
                else:
                    dest_already_committed = True
                    final_dest = dict(existing_new)
            elif existing_new.get("match_id") == state.get("match_id") and existing_new.get("staging") is not True and not existing_new.get("replaced_by"):
                dest_already_committed = True
                final_dest = dict(existing_new)
            else:
                return False

        if not dest_already_committed:
            if base_dest is None:
                init_gen = max(int((existing_new or {}).get("generation", 0)) + 1, int(now_ts))
                staged_dest = dict(state)
                staged_dest.update(
                    match=new_key,
                    provider_match=new_key,
                    key_retired=False,
                    generation=init_gen,
                    revision=0,
                    staging=True,
                    rotation_pending=True,
                    next_seq=carry_next_seq,
                    rotation_source=old_match,
                    rotation_source_gen=source_gen,
                    rotation_source_rev=prev_rev,
                    rotation_aliases=aliases,
                    updated_at=_iso(now),
                )
                for k in (
                    "replaced_by", "lease_owner", "lease_until",
                    "staging_generation", "staging_manifest", "staging_chunks", "staging_completed_chunks", "staging_backup_key",
                ):
                    staged_dest.pop(k, None)
                created = self.store.put_state(staged_dest, **self._fenced_kwargs(now=now))
                if not created:
                    return False
                base_dest = staged_dest

            if not self._lease_match(new_key, now):
                return False
            reloaded_dest = self.store.get_state(new_key)
            if reloaded_dest is None:
                return False
            if reloaded_dest.get("staging") is not True and reloaded_dest.get("rotation_source") == old_match:
                final_dest = dict(reloaded_dest)
            else:
                prev_dest_rev = int(reloaded_dest.get("revision", 0) or 0)
                target_gen = max(
                    int(reloaded_dest.get("generation", 0) or 0),
                    int(reloaded_dest.get("staging_generation", 0) or 0),
                ) + 1
                new_rev = max(prev_rev + 1, prev_dest_rev + 1)
                migrated_events = []
                for e in src_events:
                    ne = dict(e)
                    ne["match"] = new_key
                    ne["generation"] = target_gen
                    ne["revision"] = min(int(ne.get("revision", new_rev) or new_rev), new_rev)
                    migrated_events.append(ne)
                migrated_stats = []
                for s in src_stats:
                    ns = dict(s)
                    ns["match"] = new_key
                    ns["generation"] = target_gen
                    ns["revision"] = min(int(ns.get("revision", new_rev) or new_rev), new_rev)
                    migrated_stats.append(ns)
                final_dest = dict(state)
                final_dest.update(
                    match=new_key,
                    provider_match=new_key,
                    key_retired=False,
                    generation=target_gen,
                    revision=new_rev,
                    staging=False,
                    next_seq=carry_next_seq,
                    rotation_source=old_match,
                    rotation_source_gen=source_gen,
                    rotation_source_rev=prev_rev,
                    rotation_aliases=aliases,
                    lease_owner=self.owner,
                    lease_until=(now + LEASE).timestamp(),
                    updated_at=_iso(now),
                )
                for k in (
                    "replaced_by", "rotation_pending", "staging_generation", "staging_manifest", "staging_chunks", "staging_completed_chunks", "staging_backup_key",
                ):
                    final_dest.pop(k, None)
                if self._should_stop():
                    return False
                try:
                    self.store.write_round(
                        final_dest,
                        migrated_events,
                        migrated_stats,
                        prev_state=reloaded_dest,
                        allow_clear_staging=True,
                        staging_backup_key="",
                        before_chunk=self._guard_chunk,
                        **self._fenced_kwargs(state=final_dest, now=now, prev_revision=prev_dest_rev),
                    )
                except _StopWriteError:
                    self._evict_match(new_key)
                    return False
                self._events_cache[new_key] = migrated_events
                self._stats_cache[new_key] = migrated_stats

        # Only AFTER m_new is committed (`staging=False`), acquire match lease on m_old and retire it as a resolvable alias!
        if not self._lease_match(old_match, now):
            return False
        fresh_old = self.store.get_state(old_match) or dict(state)
        old_rev = int(fresh_old.get("revision", 0) or 0)
        dest_rev = int(final_dest.get("revision", old_rev + 1) or (old_rev + 1))
        retired_old = dict(fresh_old)
        retired_old["lease_owner"] = self.owner
        retired_old["lease_until"] = (now + LEASE).timestamp()
        retired_old["revision"] = max(old_rev + 1, dest_rev)
        # Astra P2-08: keep m_old unexpired as a non-polled resolvable alias until m_new expires!
        retired_old["expires_at"] = final_dest["expires_at"]
        retired_old["children_expires_at"] = final_dest["expires_at"]
        retired_old["live_finalized"] = True
        retired_old["key_retired"] = True
        retired_old["core_complete_at"] = retired_old.get("core_complete_at") or _iso(now)
        retired_old["replaced_by"] = new_key
        retired_old["updated_at"] = _iso(now)
        if fresh_old.get("staging") is True:
            retired_old["generation"] = max(
                int(fresh_old.get("generation", 0) or 0),
                int(fresh_old.get("staging_generation", 0) or 0),
            ) + 1
            retired_old["staging"] = False
            for k in ("rotation_pending", "staging_generation", "staging_manifest", "staging_chunks", "staging_completed_chunks", "staging_backup_key"):
                retired_old.pop(k, None)
        if self._should_stop():
            return False
        try:
            self.store.write_round(
                retired_old,
                [],
                [],
                prev_state=fresh_old,
                allow_clear_staging=True,
                before_chunk=self._guard_chunk,
                **self._fenced_kwargs(state=retired_old, now=now, prev_revision=old_rev),
            )
        except _StopWriteError:
            self._evict_match(old_match)
            return False
        self._states_cache[old_match] = dict(retired_old)
        self._states_cache[new_key] = dict(final_dest)
        # Claude R4 P2-5: flatten all prior aliases in `rotation_aliases` directly onto `new_key` (1-hop resolution even after 4+ rotations!).
        for prev_alias in aliases:
            if not prev_alias or prev_alias in (old_match, new_key) or self._should_stop():
                continue
            try:
                if not self._lease_match(prev_alias, now):
                    continue
                alias_state = self.store.get_state(prev_alias)
                if alias_state is None or alias_state.get("expires_at", 0) <= now_ts:
                    continue
                if alias_state.get("replaced_by") == new_key and alias_state.get("expires_at") == final_dest["expires_at"]:
                    continue
                alias_rev = int(alias_state.get("revision", 0) or 0)
                updated_alias = dict(alias_state)
                updated_alias["lease_owner"] = self.owner
                updated_alias["lease_until"] = (now + LEASE).timestamp()
                updated_alias["revision"] = max(alias_rev + 1, dest_rev)
                updated_alias["replaced_by"] = new_key
                updated_alias["expires_at"] = final_dest["expires_at"]
                updated_alias["children_expires_at"] = final_dest["expires_at"]
                updated_alias["updated_at"] = _iso(now)
                self.store.write_round(
                    updated_alias,
                    [],
                    [],
                    prev_state=alias_state,
                    allow_clear_staging=True,
                    before_chunk=self._guard_chunk,
                    **self._fenced_kwargs(state=updated_alias, now=now, prev_revision=alias_rev),
                )
                self._states_cache[prev_alias] = dict(updated_alias)
            except (MatchFenceError, _StopWriteError):
                self._evict_match(prev_alias)
        if states is not None:
            if state in states:
                states.remove(state)
            if not any(s.get("match") == new_key for s in states):
                states.append(final_dest)
        if not self._should_stop():
            for alias in aliases:
                self._publish_safe(alias, [{"match": alias, "revision": retired_old["revision"], "replaced_by": new_key}])
        self.log(f"live provider={self.adapter.name} match={old_match} new_match={new_key} outcome=key_rotated_migrated")
        return True

    def _refresh_tracked(self, now, states):
        refresh_fn = getattr(self.adapter, "refresh_tracked", None)
        if self.conn is None or not states or refresh_fn is None:
            return
        active = [
            s for s in states
            if s["expires_at"] > now.timestamp()
            and s.get("match_id") is not None
            and not s.get("replaced_by")
            and not _is_incomplete_rotation_dest(s)
        ]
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
            try:
                prev_state_copy = dict(state)
                # Hydrate non-core_status core metadata in memory; defer mutating state["core_status"]
                # until _persist_watermarks / write_round so touch_watermarks sees the transition (R5 P2-1)!
                for k in _META_CACHE_KEYS:
                    if k != "core_status" and row.get(k) is not None:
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
                        self._evict_match(match)
                        if state in states:
                            states.remove(state)
                        self.log(f"live provider={self.adapter.name} match={match} outcome=untracked_rescheduled")
                    continue

                # 1b. PL-82 (L2): Rescheduled fixture previously finalized as unplayed abandoned -> un-stick ONLY with
                # concrete evidence that core moved (kickoff changed, core left SETTLED_STATUSES, or core became in_play/suspended)
                # and zero unexpired events exist in the parent's committed generation (Fable #1, Astra #1, #4).
                rescheduled_evidence = (
                    state.get("core_status") in handoff.SETTLED_STATUSES
                    or core_status in ("in_play", "suspended")
                    or (new_kickoff is not None and new_kickoff != _when(state["kickoff_at"]))
                )
                state_gen = int(state.get("generation", 0) or 0)
                has_active_gen_events = any(
                    int(e.get("generation", 0) or 0) == state_gen
                    and not e.get("removed")
                    and e.get("expires_at", 0) > now.timestamp()
                    for e in self._get_events(match)
                )
                if (
                    state["status"] == "abandoned"
                    and state.get("live_finalized")
                    and state.get("home_score") is None
                    and state.get("away_score") is None
                    and core_status in ("not_started", "in_play", "suspended")
                    and rescheduled_evidence
                    and not state.get("staging")
                    and not has_active_gen_events
                ):
                    delete_abandoned = getattr(self.store, "delete_unplayed_abandoned_state", None)
                    if delete_abandoned is not None and delete_abandoned(
                        match,
                        revision=state.get("revision", 0),
                        **self._fenced_kwargs(state=state, now=now),
                    ):
                        self._evict_match(match)
                        if state in states:
                            states.remove(state)
                        self.log(f"live provider={self.adapter.name} match={match} outcome=untracked_rescheduled_abandoned")
                    continue

                # 2. Mid-game key rotation onto a new public id (m_old -> m_new): migrate live partition
                #    EVEN IF the source row was interrupted in staging=True (Astra P1-02)!
                if new_key is not None and new_key != match:
                    if core_status is not None:
                        state["core_status"] = core_status
                    self._migrate_rotated_partition(state, new_key, now, states)
                    continue

                # Compute proposed updates on a copy so a failed match lease NEVER mutates in-memory state (Fable P2-2)!
                candidate = dict(state)
                if core_status is not None:
                    candidate["core_status"] = core_status
                changed = False
                logs_to_emit = []

                # 3. Competition eligibility change (P2-07: moved to removed/archive/cup competition).
                new_oos = not bool(eligible)
                if bool(candidate.get("out_of_scope", False)) != new_oos:
                    candidate["out_of_scope"] = new_oos
                    changed = True
                    logs_to_emit.append(f"live provider={self.adapter.name} match={match} outcome={'out_of_scope' if new_oos else 'in_scope'}")

                # 4. Temporary key retirement vs restoration (P1-14: tracked separately from terminal live_finalized!).
                if new_key is None and not candidate.get("key_retired"):
                    candidate["key_retired"] = True
                    changed = True
                    logs_to_emit.append(f"live provider={self.adapter.name} match={match} outcome=key_retired")
                elif new_key is not None:
                    if candidate.get("key_retired"):
                        candidate["key_retired"] = False
                        changed = True
                        logs_to_emit.append(f"live provider={self.adapter.name} match={match} provider_match={new_key} outcome=key_restored")
                    if new_key != candidate.get("provider_match"):
                        candidate["provider_match"] = new_key
                        changed = True
                        logs_to_emit.append(f"live provider={self.adapter.name} match={match} provider_match={new_key} outcome=key_rotated")

                # 5. Core terminal transition (suspended is resumable and NOT in SETTLED_STATUSES — Astra P1-14 / Fable P2-1!).
                if core_status == "finished" or core_status in handoff.SETTLED_STATUSES:
                    target_status = "finished" if core_status == "finished" else "abandoned"
                    target_reason = core_status if target_status == "abandoned" else None
                    if (
                        candidate["status"] != target_status
                        or not candidate.get("live_finalized")
                        or (target_status == "abandoned" and candidate.get("status_reason") != target_reason)
                        or candidate.get("suspended")
                    ):
                        if candidate["status"] not in ("finished", "abandoned") and target_status == "finished":
                            candidate["forced_finish"] = True
                        candidate["status"] = target_status
                        candidate["live_finalized"] = True
                        candidate.pop("suspended", None)
                        if target_reason is not None:
                            candidate["status_reason"] = target_reason
                        else:
                            candidate.pop("status_reason", None)
                        if target_status == "finished" and not candidate.get("finished_at"):
                            candidate["finished_at"] = _iso(now)
                        changed = True
                elif candidate["status"] in ("in_play", "half_time") and core_status is not None:
                    # PL-79 (Fable #2, Astra #5): Fresh feed wins; when feed is silent (> 180 s or never fresh),
                    # set suspended when core reports suspended, and clear ONLY when core itself leaves suspended
                    # (never erasing a provider-reported suspension because core still says in_play!).
                    last_fresh = _when(candidate.get("last_fresh_at"))
                    if last_fresh is None or (now - last_fresh).total_seconds() > 180:
                        if core_status == "suspended" and not candidate.get("suspended"):
                            candidate["suspended"] = True
                            changed = True
                        elif (
                            core_status != "suspended"
                            and prev_state_copy.get("core_status") == "suspended"
                            and candidate.get("suspended")
                        ):
                            candidate.pop("suspended", None)
                            changed = True

                # 6. Rescheduled within <= AHEAD -> update kickoff_at and propagate expiry.
                old_kickoff = _when(candidate["kickoff_at"])
                new_expiry = None
                if new_kickoff is not None and new_kickoff != old_kickoff and candidate["status"] == "scheduled":
                    candidate["kickoff_at"] = _iso(new_kickoff)
                    new_expiry = int(handoff.expiry(new_kickoff).timestamp())
                    candidate["expires_at"] = new_expiry
                    clear_503 = getattr(self.adapter, "clear_503_backoff", None)
                    if clear_503 is not None and candidate.get("provider_match"):
                        clear_503(candidate["provider_match"])
                    changed = True

                if changed and not candidate.get("staging") and not self._should_stop(now):
                    if not self._lease_match(match, now):
                        continue
                    public_changed = (
                        candidate.get("status") != prev_state_copy.get("status")
                        or bool(candidate.get("suspended", False)) != bool(prev_state_copy.get("suspended", False))
                        or candidate.get("status_reason") != prev_state_copy.get("status_reason")
                    )
                    prev_rev = candidate.get("revision", 0)
                    candidate["lease_owner"] = self.owner
                    candidate["lease_until"] = (now + LEASE).timestamp()
                    candidate["revision"] = prev_rev + 1
                    candidate["updated_at"] = _iso(now)
                    self.store.write_round(
                        candidate,
                        [],
                        [],
                        prev_state=prev_state_copy,
                        **self._fenced_kwargs(state=candidate, now=now, prev_revision=prev_rev),
                    )
                    state.clear()
                    state.update(candidate)
                    self._states_cache[match] = dict(state)
                    for msg in logs_to_emit:
                        self.log(msg)
                    if public_changed and not self._should_stop(now):
                        refresh_msg = {
                            "match": match,
                            "revision": state["revision"],
                            "state": _public_state(state),
                            "updated_at": state.get("updated_at"),
                        }
                        if state.get("last_fresh_at"):
                            refresh_msg["fresh_at"] = state["last_fresh_at"]
                        self._publish_with_aliases(state, [refresh_msg])
                    if new_expiry is not None and new_expiry != state.get("children_expires_at"):
                        self._propagate_expiry(state, new_expiry, now)
                else:
                    # Claude R4 P2-3 / R5 P2-1: persist core_status transitions via touch_watermarks BEFORE mutating state!
                    if (
                        core_status is not None
                        and core_status != prev_state_copy.get("core_status")
                        and not state.get("staging")
                        and not self._should_stop(now)
                    ):
                        self._persist_watermarks(state, {"core_status": core_status}, now)
                    else:
                        if core_status is not None:
                            state["core_status"] = core_status
                        self._states_cache[match] = dict(state)
            except MatchFenceError:
                self._evict_match(match)
                self.log(f"live provider={self.adapter.name} match={match} outcome=match_fence_deferred scope=refresh")

    def _effective_span(self, state, now):
        if state.get("status") in ("in_play", "half_time"):
            last_live = _when(state.get("last_live_contact_at"))
            if last_live is not None and (now - last_live) <= WEATHER_CONTACT_WINDOW:
                return MAX_LIVE_SPAN
        return MATCH_SPAN

    def _needs_normal_polling(self, state, now):
        """True when a match would still be actively polled on its normal lifecycle (ignoring staging recovery)."""
        if state.get("live_finalized"):
            return False
        # Astra P1-08: unconfirmed non-explicit-cancellation abandoned rows remain pollable until fresh terminal or core settlement.
        if state["status"] == "abandoned" and self._explicit_cancellations():
            return False
        kickoff = _when(state["kickoff_at"])
        if state["status"] == "finished":
            if self._explicit_cancellations():
                return False
            prov_since = _when(state.get("provisional_finished_since") or state.get("finished_at"))
            return prov_since is not None and now < prov_since + PROVISIONAL_FINISH_WAIT
        return kickoff is None or now < kickoff + self._effective_span(state, now)

    def _needs_polling(self, state, now):
        if (
            state.get("core_complete_at")
            or state.get("key_retired")
            or state.get("out_of_scope")
            or state.get("replaced_by")
            or _is_incomplete_rotation_dest(state)
        ):
            return False
        # Interrupted multi-chunk staged write stays pollable up to MAX_LIVE_SPAN + HANDOFF_MAX_WAIT (Claude P2-1 / R4 P2-2).
        if state.get("staging") is True:
            kickoff = _when(state["kickoff_at"])
            return kickoff is None or now < kickoff + MAX_LIVE_SPAN + HANDOFF_MAX_WAIT
        return self._needs_normal_polling(state, now)

    def _self_heal_staging(self, state, now):
        """Commit previous committed state + immutable backup children into a fresh generation without waiting for a 200 frame (Claude R4 P2-2)."""
        if self._should_stop(now):
            return False
        match = state["match"]
        if not self._lease_match(match, now):
            return False
        loaded = self.store.get_state(match)
        if loaded is None:
            self._evict_match(match)
            return False
        fresh = _merge_state_cache(loaded, state)
        if fresh.get("staging") is not True:
            state.clear()
            state.update(fresh)
            self._states_cache[match] = dict(state)
            return True
        if _is_incomplete_rotation_dest(fresh):
            return False
        committed_events, committed_stats = self._committed_children(fresh, now)
        prev_rev = int(fresh.get("revision", 0) or 0)
        gen = int(fresh.get("generation", 0) or 0)
        prev_stg = int(fresh.get("staging_generation", 0) or 0)
        target_gen = max(gen, prev_stg) + 1
        new_rev = prev_rev + 1
        write_events = [
            {**e, "match": match, "generation": target_gen, "revision": min(int(e.get("revision", new_rev) or new_rev), new_rev)}
            for e in sorted(committed_events, key=lambda x: x["seq"])
        ]
        write_stats = [
            {**s, "match": match, "generation": target_gen, "revision": min(int(s.get("revision", new_rev) or new_rev), new_rev)}
            for s in sorted(committed_stats, key=lambda x: x["team_id"])
        ]
        candidate = dict(fresh)
        candidate.update(
            generation=target_gen,
            revision=new_rev,
            staging=False,
            lease_owner=self.owner,
            lease_until=(now + LEASE).timestamp(),
            updated_at=_iso(now),
        )
        for k in ("rotation_pending", "staging_generation", "staging_manifest", "staging_chunks", "staging_completed_chunks", "staging_backup_key"):
            candidate.pop(k, None)
        if self._should_stop():
            return False
        try:
            self.store.write_round(
                candidate,
                write_events,
                write_stats,
                prev_state=dict(fresh),
                allow_clear_staging=True,
                staging_backup_key=fresh.get("staging_backup_key") or "",
                before_chunk=self._guard_chunk,
                **self._fenced_kwargs(state=candidate, now=now, prev_revision=prev_rev),
            )
        except _StopWriteError:
            self._evict_match(match)
            return False
        candidate.pop("staging", None)
        prev_gen = fresh.get("generation")
        state.clear()
        state.update(candidate)
        self._states_cache[match] = dict(state)
        self._events_cache[match] = write_events
        self._stats_cache[match] = write_stats
        sync_gen_fn = getattr(self.adapter, "sync_slot_generation", None)
        if sync_gen_fn is not None and target_gen != prev_gen:
            sync_gen_fn(state.get("provider_match"), match, prev_gen, target_gen)
        self.log(f"live provider={self.adapter.name} match={match} generation={target_gen} outcome=staging_self_healed")
        return True

    def _compute_workload(self, active_states, now):
        """Return (active_in_play, probe_overhead, extra_kwargs, reserved_rpm) using adapter.workload_profile when available (Claude R4 P1-1)."""
        prof_fn = getattr(self.adapter, "workload_profile", None)
        if prof_fn is not None:
            prof = prof_fn(active_states, now, needs_polling_fn=self._needs_polling)
            extra = {"n_probes": prof["n_probes"], "reserved_rpm": prof["reserved_rpm"]}
            for k in ("hot_cadence", "warm_cadence", "cold_cadence"):
                if k in prof:
                    extra[k] = prof[k]
            return prof["active_in_play"], prof["probe_overhead"], extra, prof["reserved_rpm"]
        active_in_play = sum(
            1 for s in active_states
            if s["status"] == "in_play"
            and not s.get("core_complete_at")
            and not s.get("key_retired")
            and not s.get("out_of_scope")
            and not s.get("live_finalized")
            and not _is_incomplete_rotation_dest(s)
        )
        probe_overhead = sum(1 for s in active_states if s["status"] in ("scheduled", "half_time", "finished") and self._needs_polling(s, now))
        return active_in_play, probe_overhead, {}, 0

    def step(self):
        """One round. Returns False when another ingestor holds the lease, stop is requested,
        or nothing remains to follow/hand over (--until-idle)."""
        self._stream_round_requested = False
        now = self.clock()
        self._prune_expired_match_leases(now.timestamp())
        if self._should_stop(now):
            return False
        if not self._renew_ingestor_lease(initial=True):
            return False

        # Astra P1-05: always drain any completed prior-round futures so control signals are never delayed!
        if hasattr(self.adapter, "drain_inflight"):
            self.adapter.drain_inflight()
        # Frames that arrived since the last wake are applied before anything else of the round (PL-33).
        self._service_streams(now)

        states = self._get_states(now)
        tracked_this_round = False
        if self._last_track_at is None or (now - self._last_track_at).total_seconds() >= self.track_interval:
            try:
                self.track(now, states=states)
            except psycopg.errors.QueryCanceled:
                self._unwind_conn()
                if any(s["expires_at"] > now.timestamp() for s in states):
                    # Fable P2-4: bound track() timeout retries and continue polling cached active states!
                    self.log(f"live provider={self.adapter.name} outcome=db_query_timeout scope=track")
                    self._last_track_at = now
                else:
                    # No cached active matches yet: let main() retry on the open connection instead of exiting --until-idle!
                    raise
            else:
                self._last_track_at = now
                tracked_this_round = True

        # Refresh active view from cache (track() may have added, rotated, or deleted items).
        self._refresh_detail_views(self.clock())
        states = list(self._states_cache.values())
        busy = False
        # PL-44 (P1-8): refresh clock right before _sync_streams so RPM & UTC day are never evaluated on stale step() time.
        now = self.clock()
        active_states = [s for s in states if s["expires_at"] > now.timestamp() and not s.get("replaced_by")]
        # Streams first: a match whose stream opens this round is not polled by REST in it (PL-33, PL-38, R1-P1-5).
        _, _, _, pre_reserved_rpm = self._compute_workload(active_states, now)
        self._sync_streams(active_states, now, reserved_rpm=pre_reserved_rpm)
        active_in_play, probe_overhead, workload_extra, reserved_rpm = self._compute_workload(active_states, now)

        due_items = []
        for state in active_states:
            self._renew_ingestor_lease()
            if self._should_stop():
                return False
            match = state["match"]
            try:
                kickoff = _when(state["kickoff_at"])
                # Claude R4 P2-1: never poll or hand over an incomplete rotation destination (`m_new` created in staging
                # without backup before its lease); let `m_old` drive `_migrate_rotated_partition` to completion!
                if _is_incomplete_rotation_dest(state):
                    if kickoff is None or now < kickoff + MAX_LIVE_SPAN + HANDOFF_MAX_WAIT:
                        busy = True
                    continue

                # Claude R4 P2-2: if a staged row is already past its normal polling window, self-heal from its immutable
                # backup without wasting HTTP calls or waiting for a 200 frame!
                if state.get("staging") is True and not self._needs_normal_polling(state, now):
                    if not self._self_heal_staging(state, now) or state.get("staging") is True:
                        if kickoff is None or now < kickoff + MAX_LIVE_SPAN + HANDOFF_MAX_WAIT:
                            busy = True
                        continue

                # Retry any stranded child expiry propagation (e.g. crash after kickoff reschedule — P1-12 / Fable P1-1).
                if (
                    not state.get("staging")
                    and state.get("children_expires_at") is not None
                    and state["children_expires_at"] != state["expires_at"]
                ):
                    self._propagate_expiry(state, state["expires_at"], self.clock())

                if self._needs_polling(state, now):
                    busy = True
                    if self._adapter_poll_due(state, now, active_in_play=active_in_play, probe_overhead=probe_overhead, **workload_extra):
                        has_cap = getattr(self.adapter, "has_rest_capacity", None)
                        if has_cap is None or has_cap(now, state=state, reserved_rpm=reserved_rpm):
                            fresh_state = self._prepare_dispatch(state)
                            if fresh_state is not None:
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
                        (bool(state.get("core_complete_at")) and not state.get("pending_handoff_funnel"))
                        or bool(state.get("out_of_scope"))
                        or now >= kickoff + MAX_LIVE_SPAN + HANDOFF_MAX_WAIT
                    )
                    busy = busy or not settled
            except MatchFenceError:
                self._evict_match(match)
                self.log(f"live provider={self.adapter.name} match={match} outcome=match_fence_deferred")
                busy = True
            except psycopg.errors.QueryCanceled:
                self._unwind_conn()
                self.log(f"live provider={self.adapter.name} match={match} outcome=db_query_timeout scope=match")
                busy = True

        # Poll due matches (wave-by-wave concurrent 4-worker HTTP pool if adapter provides poll_batch, else sequential).
        if due_items:
            if hasattr(self.adapter, "poll_batch"):
                prio_fn = getattr(self.adapter, "poll_priority", None)
                ordered = sorted(
                    due_items,
                    key=(
                        (lambda s: prio_fn(s, now, active_in_play=active_in_play, probe_overhead=probe_overhead, **workload_extra))
                        if prio_fn is not None
                        else (lambda s: (self._adapter_next_poll_at(s, now, active_in_play=active_in_play, probe_overhead=probe_overhead, **workload_extra) or now, s["match"]))
                    ),
                )
                pairs = [(st, self._fixture_of(st)) for st in ordered]

                def _on_wave():
                    self._renew_ingestor_lease()
                    return not self._should_stop()

                # Optional arguments by signature, never by a TypeError retry: a callback bug must not re-run the
                # batch (duplicate dispatch, RPM debit and quota charge, PL-32). With on_result each completed poll
                # is applied at once (PL-31); results an older adapter returns are applied below as before.
                batch_kwargs = _supported_kwargs(
                    self.adapter.poll_batch,
                    {
                        "on_wave": _on_wave,
                        "on_dispatch": self._mark_dispatched,
                        "reserved_rpm": reserved_rpm,
                        "on_result": self._on_rest_result,
                        "on_input": self._poll_input,
                    },
                )
                batch_results = self.adapter.poll_batch(pairs, now, **batch_kwargs)
                for st, snap, err in batch_results:
                    self._renew_ingestor_lease()
                    if self._should_stop():
                        return False
                    if err is not None:
                        if isinstance(err, (LiveError, ValueError, TypeError, psycopg.errors.QueryCanceled)):
                            self.log(f"live provider={self.adapter.name} fixture={st['provider_match']} error={err}")
                            continue
                        raise err
                    if snap is not None:
                        try:
                            self._apply_snapshot(st, snap, self.clock())
                        except MatchFenceError:
                            self._evict_match(st["match"])
                            self.log(f"live provider={self.adapter.name} match={st['match']} outcome=match_fence_deferred scope=apply")
                        except psycopg.errors.QueryCanceled:
                            self._unwind_conn()
                            self.log(f"live provider={self.adapter.name} match={st['match']} outcome=db_query_timeout scope=apply")
            else:
                for st in due_items:
                    self._renew_ingestor_lease()
                    if self._should_stop():
                        return False
                    try:
                        self.follow(st, self.clock())
                    except MatchFenceError:
                        self._evict_match(st["match"])
                        self.log(f"live provider={self.adapter.name} match={st['match']} outcome=match_fence_deferred scope=follow")
                    except psycopg.errors.QueryCanceled:
                        self._unwind_conn()
                        self.log(f"live provider={self.adapter.name} match={st['match']} outcome=db_query_timeout scope=follow")

        # Emit freshness EMF metric for actively polled in_play matches AND eligible core-in-play matches
        # stuck scheduled on repeated 503 LIVE_UNAVAILABLE (excludes retired/out-of-scope/alias; idle stays quiet — Astra P2-04).
        in_play_ages = []
        in_play_keys = []
        fresh_now = self.clock()
        for s in self._states_cache.values():
            if (
                s["expires_at"] > fresh_now.timestamp()
                and not s.get("core_complete_at")
                and not s.get("key_retired")
                and not s.get("out_of_scope")
                and not s.get("live_finalized")
                and not s.get("replaced_by")
                and not _is_incomplete_rotation_dest(s)
            ):
                is_live_in_play = s["status"] == "in_play"
                kickoff_dt = _when(s.get("kickoff_at"))
                is_core_in_play_missing_live = (
                    s["status"] == "scheduled"
                    and s.get("core_status") in ("in_play", "suspended")
                    and (kickoff_dt is None or fresh_now >= kickoff_dt)
                )
                if is_live_in_play or is_core_in_play_missing_live:
                    ref = (
                        _when(s.get("last_fresh_at"))
                        or _when(s.get("unconfirmed_fresh_since"))
                        or (kickoff_dt if is_core_in_play_missing_live else None)
                        or _when(s.get("updated_at"))
                    )
                    if ref is not None:
                        in_play_ages.append(max(0.0, (fresh_now - ref).total_seconds()))
                        in_play_keys.append(s.get("provider_match"))
        if in_play_ages:
            extra_emf = {}
            health_fn = getattr(self.adapter, "stream_health_metrics", None)
            if health_fn is not None:
                hm = health_fn(fresh_now)
                active_streams = int(hm.get("active_streams", 0) or 0)
                streamed_keys = set(getattr(self.adapter, "_streams", ()))
                if streamed_keys or hasattr(self.adapter, "_streams"):
                    # R2-P2-7b: exclude both open and connecting stream slots so a connecting stream is never double-counted as REST overflow.
                    overflow_rest = sum(1 for k in in_play_keys if k not in streamed_keys)
                else:
                    overflow_rest = max(0, len(in_play_ages) - active_streams)
                extra_emf = {
                    "ActiveSseStreams": (active_streams, "Count"),
                    "OverflowRestMatches": (overflow_rest, "Count"),
                    "SseReconnectCount": (int(hm.get("reconnects_delta", 0) or 0), "Count"),
                    "SseFallbackActive": (int(hm.get("fallback_active", 0) or 0), "Count"),
                }
            _emit_freshness_emf(max(in_play_ages), fresh_now, log=self.log, extra=extra_emf)

        # Never exit --until-idle on a throttled track() skip: run one fresh check first!
        if not busy and not tracked_this_round and not self._should_stop():
            fresh_states = self._get_states(self.clock(), force=True)
            try:
                linked_any = self.track(self.clock(), states=fresh_states)
            except psycopg.errors.QueryCanceled:
                self._unwind_conn()
                self.log(f"live provider={self.adapter.name} outcome=db_query_timeout scope=track")
                linked_any = True
            self._last_track_at = self.clock()
            if linked_any:
                busy = True

        return busy

    # --- Immediate application and push streams (FAILURE_MODES.md PL-31..PL-46) ---------------------------------------

    def _sync_streams(self, active_states, now, *, reserved_rpm=0):
        fn = getattr(self.adapter, "sync_streams", None)
        if fn is None:
            return 0
        pairs = [
            (s, self._fixture_of(s))
            for s in active_states
            if s.get("staging") is not True and not _is_incomplete_rotation_dest(s) and self._needs_polling(s, now)
        ]
        kw = _supported_kwargs(
            fn,
            {
                "prepare": self._prepare_dispatch,
                "on_dispatch": self._mark_stream_dispatched,
                "reserved_rpm": reserved_rpm,
            },
        )
        return fn(pairs, now, **kw)

    def _service_streams(self, now=None):
        """Apply what the streams delivered (main thread). True when a stream ended or failed (run a round now)."""
        fn = getattr(self.adapter, "service_streams", None)
        if fn is None or self._should_stop():
            return False
        return bool(fn(now or self.clock(), on_snapshot=self._on_stream_snapshot, on_lease_check=self._on_stream_lease_check))

    def _poll_input(self):
        """poll_batch's wake hook: stream frames are applied while REST fetches are still running (PL-43)."""
        if self._service_streams():
            self._stream_round_requested = True
        return not self._should_stop()

    def _stream_target(self, match, key, now):
        """The latest state a frame of provider key `key` applies to, under this owner's match lease; None when the
        match no longer takes frames (rotated, retired, out of scope, handed over, finalized, expired, staging)."""
        def takes_frames(st):
            return not (
                st.get("provider_match") != key
                or st.get("replaced_by")
                or st.get("staging") is True
                or _is_incomplete_rotation_dest(st)
                or st.get("expires_at", 0) <= now.timestamp()
                or not self._needs_polling(st, now)
            )

        state = self._states_cache.get(match)
        if state is None:
            state = self.store.get_state(match)
            if state is None:
                return None
            self._states_cache[match] = state
        if not takes_frames(state):
            return None
        last = self._stream_lease_at.get(match)
        if last is None or last > now or (now - last).total_seconds() >= LEASE_RENEW_INTERVAL:
            if not self._lease_match(match, now):
                return None
            loaded = self.store.get_state(match)
            if loaded is None:
                self._evict_match(match)
                return None
            state = _merge_state_cache(loaded, state)
            self._states_cache[match] = state
            self._stream_lease_at[match] = now
            if not takes_frames(state):
                return None
        return state

    def _on_stream_snapshot(self, match, key, snap, err, meta):
        self._renew_ingestor_lease()
        now = self.clock()
        if self._should_stop(now):
            return False
        if err is not None:
            if isinstance(err, psycopg.errors.QueryCanceled) and isinstance(meta, dict):
                meta["query_canceled"] = True
            self.log(f"live provider={self.adapter.name} fixture={key} via=stream error={err}")
            return True
        try:
            state = self._stream_target(match, key, now)
            if state is None or (meta.get("generation") is not None and meta["generation"] != state.get("generation")):
                return "drop"
            prev_gen = state.get("generation")
            self._apply_timed(state, snap, now, meta, via_stream=True)
            if state.get("generation") is not None and state.get("generation") != prev_gen:
                if isinstance(meta, dict):
                    meta["new_generation"] = state.get("generation")
                sync_gen_fn = getattr(self.adapter, "sync_slot_generation", None)
                if sync_gen_fn is not None:
                    sync_gen_fn(key, match, prev_gen, state.get("generation"))
        except MatchFenceError:
            self._evict_match(match)
            if isinstance(meta, dict):
                meta["match_fence_deferred"] = True
            self.log(f"live provider={self.adapter.name} match={match} outcome=match_fence_deferred scope=stream")
        except psycopg.errors.QueryCanceled:
            self._unwind_conn()
            if isinstance(meta, dict):
                meta["query_canceled"] = True
            self.log(f"live provider={self.adapter.name} match={match} outcome=db_query_timeout scope=stream")
        return True

    def _on_stream_lease_check(self, match, key):
        """Keep the match lease current without treating socket traffic as provider data."""
        self._renew_ingestor_lease()
        now = self.clock()
        if self._should_stop(now):
            return False
        try:
            if self._stream_target(match, key, now) is None:
                return "drop"
        except MatchFenceError:
            self._evict_match(match)
            return "drop"
        return True

    def _on_rest_result(self, state, snap, err, meta):
        """One completed poll, applied as soon as it is processed instead of after the whole round (PL-31, PL-47)."""
        self._renew_ingestor_lease()
        if self._should_stop():
            return False
        if err is not None:
            if isinstance(err, (LiveError, ValueError, TypeError, psycopg.errors.QueryCanceled)):
                self.log(f"live provider={self.adapter.name} fixture={state['provider_match']} error={err}")
                return True
            raise err
        if snap is None:
            return True
        confirmation = (meta or {}).get("stream_confirmation")
        if confirmation is not None and not self._poll_input():
            return False
        # The latest cached state of the match (normally the dispatched one; newer if a stream frame landed meanwhile).
        target = self._states_cache.get(state["match"]) or self.store.get_state(state["match"])
        if target is None or target.get("provider_match") != state.get("provider_match"):
            return True
        if (target.get("generation") != state.get("generation") or target.get("replaced_by")
                or target.get("out_of_scope") or target.get("key_retired") or target.get("core_complete_at")
                or target.get("live_finalized")):
            return True
        if target.get("revision") != state.get("revision") and snap.fetched_at is None:
            return True
        try:
            revision = target.get("revision")
            prev_gen = target.get("generation")
            prev_status = target.get("status")
            rest_now = self.clock()
            elig_fn = getattr(self.adapter, "stream_eligible", None)
            was_eligible = bool(elig_fn(target, rest_now)) if elig_fn is not None else False
            self._apply_timed(target, snap, rest_now, meta, via_stream=False)
            after_now = self.clock()
            # R1-P1-1: sync open SSE slot.generation after staged REST confirmation bumps same-partition generation!
            if target.get("generation") is not None and target.get("generation") != prev_gen:
                sync_gen_fn = getattr(self.adapter, "sync_slot_generation", None)
                if sync_gen_fn is not None:
                    sync_gen_fn(target.get("provider_match"), target["match"], prev_gen, target.get("generation"))
            # PL-47 (P2-3 / Upgrade #2): promote REST scheduled->in_play (or newly eligible match) to SSE immediately!
            if (
                elig_fn is not None
                and elig_fn(target, after_now)
                and target["provider_match"] not in getattr(self.adapter, "_streams", ())
                and (not was_eligible or (prev_status == "scheduled" and target.get("status") in ("in_play", "half_time")))
            ):
                self._stream_round_requested = True
            if (confirmation is not None and target.get("revision") != revision
                    and snap.is_live and not snap.is_stale and snap.fetched_at is not None
                    and not target.get("live_finalized")):
                self.adapter.record_rest_change(state["provider_match"], confirmation, snap, after_now)
        except MatchFenceError:
            self._evict_match(state["match"])
            self.log(f"live provider={self.adapter.name} match={state['match']} outcome=match_fence_deferred scope=apply")
        except psycopg.errors.QueryCanceled:
            self._unwind_conn()
            self.log(f"live provider={self.adapter.name} match={state['match']} outcome=db_query_timeout scope=apply")
        return True

    def _apply_timed(self, state, snap, now, meta, *, via_stream):
        """_apply_snapshot, then one line per committed revision dating it three ways (PL-45) + latency EMF (PL-51)."""
        committed = self._apply_snapshot(state, snap, now, via_stream=via_stream, meta=meta)
        if committed is None:
            return
        received = (meta or {}).get("received_at")
        fetched = snap.fetched_at
        to_receipt = round((received - fetched).total_seconds() * 1000) if received and fetched else "-"
        to_commit = max(0, round((committed - received).total_seconds() * 1000)) if received else "-"
        self.log(
            f"live provider={self.adapter.name} match={state['match']} outcome=applied "
            f"via={'stream' if via_stream else 'rest'} revision={state.get('revision')} "
            f"fetched_at={_iso(fetched) if fetched is not None else '-'} received_at={_iso(received) if received else '-'} "
            f"committed_at={_iso(committed)} provider_to_receipt_ms={to_receipt} receipt_to_commit_ms={to_commit}"
        )
        latency_emf = {}
        if isinstance(to_receipt, (int, float)):
            latency_emf["ProviderToReceiptMs"] = (max(0, int(to_receipt)), "Milliseconds")
        if isinstance(to_commit, (int, float)):
            latency_emf["ReceiptToCommitMs"] = (max(0, int(to_commit)), "Milliseconds")
        if latency_emf:
            _emit_live_emf(latency_emf, now, log=self.log)

    def idle(self, seconds, stop=None):
        """Wait up to `seconds` between rounds, applying stream frames and completed fetches as they arrive (PL-43).
        Returns True when the next round should start now (a stream ended or failed), False otherwise."""
        if self._stream_round_requested:
            self._stream_round_requested = False
            return True
        deadline = time.monotonic() + max(0.0, float(seconds))
        wait = getattr(self.adapter, "wait_for_input", None)
        stream_due = getattr(self.adapter, "next_stream_deadline", None)
        while True:
            if (stop is not None and stop()) or self._should_stop():
                return False
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            if wait is None:
                time.sleep(min(0.5, left))
                continue
            if wait(min(0.5, left)):
                if hasattr(self.adapter, "drain_inflight"):
                    self.adapter.drain_inflight()
                if self._service_streams():
                    return True
            elif stream_due is not None:
                # No input, but a stream deadline (open, first frame, quiet-stream freshness) may have come due.
                now = self.clock()
                due = stream_due(now)
                if due is not None and due <= now and self._service_streams(now):
                    return True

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
            core_status=state.get("core_status"),
            competition_tier=state.get("competition_tier"),
            competition_kind=state.get("competition_kind"),
            competition_country=state.get("competition_country"),
            competition_key=state.get("competition_key"),
        )

    def _force_finish(self, state, now):
        match = state["match"]
        if not self._lease_match(match, now):
            return
        prev_state_copy = dict(state)
        prev_rev = state.get("revision", 0)
        candidate = dict(state)
        candidate["lease_owner"] = self.owner
        candidate["lease_until"] = (now + LEASE).timestamp()
        candidate.update(
            status="finished",
            live_finalized=True,
            forced_finish=True,
            finished_at=candidate.get("finished_at") or _iso(now),
            revision=prev_rev + 1,
            updated_at=_iso(now),
        )
        candidate.pop("suspended", None)
        try:
            self.store.write_round(
                candidate,
                [],
                [],
                prev_state=prev_state_copy,
                before_chunk=self._guard_chunk,
                **self._fenced_kwargs(state=candidate, now=now, prev_revision=prev_rev),
            )
        except _StopWriteError:
            self._evict_match(match)
            return
        state.clear()
        state.update(candidate)
        self._states_cache[match] = dict(state)
        self.log(f"live provider={self.adapter.name} match={match} outcome=forced_finish")

    def _finalize_provisional(self, state, now):
        match = state["match"]
        if not self._lease_match(match, now):
            return
        prev_state_copy = dict(state)
        prev_rev = state.get("revision", 0)
        candidate = dict(state)
        candidate["lease_owner"] = self.owner
        candidate["lease_until"] = (now + LEASE).timestamp()
        candidate.update(live_finalized=True, revision=prev_rev + 1, updated_at=_iso(now))
        try:
            self.store.write_round(
                candidate,
                [],
                [],
                prev_state=prev_state_copy,
                before_chunk=self._guard_chunk,
                **self._fenced_kwargs(state=candidate, now=now, prev_revision=prev_rev),
            )
        except _StopWriteError:
            self._evict_match(match)
            return
        state.clear()
        state.update(candidate)
        self._states_cache[match] = dict(state)

    def track(self, now, *, states=None):
        current_states = states if states is not None else self._get_states(now)
        self._refresh_tracked(now, current_states)
        # Exclude expired and rotated-alias rows from known so a replayed or rotated match tracks cleanly!
        active_states = [s for s in current_states if s["expires_at"] > now.timestamp() and not s.get("replaced_by")]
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
                          m.source::text, coalesce(m.is_neutral, false), m.status::text
                   FROM core.matches m
                   JOIN core.teams ht ON ht.id = m.home_team_id
                   JOIN core.teams awt ON awt.id = m.away_team_id
                   WHERE m.id = %s""",
                (match_id,),
            ).fetchone()
            if row is None:
                continue
            home, away, home_canon, away_canon, core_source, is_neutral = row[:6]
            row_core_status = row[6] if len(row) > 6 else None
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
                "core_status": fixture.core_status or row_core_status,
                "competition_tier": fixture.competition_tier,
                "competition_kind": fixture.competition_kind,
                "competition_country": fixture.competition_country,
                "competition_key": fixture.competition_key,
                "kickoff_at": _iso(fixture.kickoff_at),
                "status": "scheduled",
                "revision": 0,
                "generation": generation,
                "next_seq": 1,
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
            # By signature, not by a TypeError retry that would re-poll without the fence (PL-32).
            kwargs = _supported_kwargs(self.adapter.poll, {"on_dispatch": lambda ts: self._mark_dispatched(state, ts)})
            snap = self.adapter.poll(fixture, **kwargs)
        except LiveError as error:
            self.log(f"live provider={self.adapter.name} fixture={fixture.key} error={error}")
            return
        if snap is None:
            return
        self._apply_snapshot(state, snap, now)

    def _reconcile_explicit(self, state, snap, teams, resolved_players, revision, now, *, committed_events=None):
        match = state["match"]
        gen = state.get("generation", 0)
        all_stored = self._get_events(match)
        gen_stored = committed_events if committed_events is not None else [e for e in all_stored if e.get("generation", 0) == gen]
        stored = {e["provider_event_id"]: e for e in gen_stored}
        next_seq = max(
            int(state.get("next_seq", 1) or 1),
            max((e["seq"] for e in all_stored), default=0) + 1,
            max((e["seq"] for e in gen_stored), default=0) + 1,
        )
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
                "player_name": clean_player_name(event.player_name),
                "related_player_name": clean_player_name(getattr(event, "related_player_name", None)),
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
        return mutated, False, None, next_seq

    def _reconcile_durable(self, state, snap, teams, resolved_players, prev_fetched, new_home, new_away, now, *, committed_events=None):
        """Durable per-match seq ledger + 4-tier bidirectional matching + persisted score-drop VAR gate (§4.5)."""
        match = state["match"]
        gen = state.get("generation", 0)
        all_stored = self._get_events(match)
        gen_stored = committed_events if committed_events is not None else [e for e in all_stored if e.get("generation", 0) == gen]
        active_stored = [
            e for e in gen_stored
            if not e.get("removed") and e.get("expires_at", 0) > now.timestamp() and not e.get("is_cancelled")
        ]
        cancelled_goals = [
            e for e in gen_stored
            if not e.get("removed") and e.get("expires_at", 0) > now.timestamp() and e.get("is_cancelled") and e.get("event_type") in GOAL_TYPES
        ]
        # Astra P2-05: honor persisted StateTable next_seq high-water mark so TTL-deleted rows NEVER recycle seqs!
        next_seq = max(
            int(state.get("next_seq", 1) or 1),
            max((e["seq"] for e in all_stored), default=0) + 1,
            max((e["seq"] for e in gen_stored), default=0) + 1,
        )

        prev_scores = {"home": state.get("home_score"), "away": state.get("away_score")}
        new_scores = {"home": new_home, "away": new_away}

        # Track unresolved score drops across frames (P1-10, Track A Live P2: include fresh dated final live=False frames).
        raw_drops = state.get("unresolved_score_drop") if isinstance(state.get("unresolved_score_drop"), dict) else {}
        pending_drops = {"home": int(raw_drops.get("home", 0) or 0), "away": int(raw_drops.get("away", 0) or 0)}
        fresh_dated = (
            snap.is_stale is False
            and snap.fetched_at is not None
            and (prev_fetched is None or snap.fetched_at > prev_fetched)
        )
        if fresh_dated and (snap.is_live is True or snap.status == "finished"):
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
                    "player_name": clean_player_name(ev.player_name),
                    "related_player_name": clean_player_name(getattr(ev, "related_player_name", None)),
                    "is_cancelled": False,
                    "unclassified_penalty": bool(getattr(ev, "unclassified_penalty", False)),
                }
            )

        matched_inc = {}  # inc idx -> stored dict
        matched_seq = set()
        suppressed_inc = set()  # inc idx of stale/partial reappearances of already-cancelled goals (Astra P1-12)

        def pair(inc, st):
            matched_inc[inc["_idx"]] = st
            matched_seq.add(st["seq"])

        # Precompute per-side goal counts and unresolved scoreboard-vs-ledger goal deficit (Astra P1-11).
        active_side_goal_count = {}
        goal_deficit = {}
        inc_side_goal_count = {}
        for side in ("home", "away"):
            team_pub = teams.get(side)
            cnt_active = sum(
                1 for st in active_stored
                if st["event_type"] in GOAL_TYPES and st.get("period") != "penalties" and st.get("team_id") == team_pub
            )
            active_side_goal_count[side] = cnt_active
            ns = new_scores.get(side)
            goal_deficit[side] = max(0, ns - cnt_active) if ns is not None else 0
            inc_side_goal_count[side] = sum(
                1 for x in incoming
                if x["event_type"] in GOAL_TYPES and x.get("period") != "penalties" and x["side"] == side
            )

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

        # Tier 1b: Reappearance of a previously cancelled goal (Astra P1-12 + P1-07):
        # Reinstate on a genuine score increase (ns > ps) OR when a positive scoreboard-vs-ledger deficit
        # exists AND the frame carries complete goal evidence (inc_side_goal_count == ns), filling the
        # deficit at most once per side; at zero-deficit unchanged score suppress stale partial reappearances!
        reinstated_side_count = {"home": 0, "away": 0}
        for inc in incoming:
            if inc["_idx"] in matched_inc or inc["event_type"] not in GOAL_TYPES:
                continue
            side = inc["side"]
            if side not in ("home", "away"):
                continue
            ps, ns = prev_scores.get(side), new_scores.get(side)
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
                    score_increased = ps is not None and ns is not None and ns > ps
                    remaining_deficit = goal_deficit.get(side, 0) - reinstated_side_count[side]
                    can_reinstate_from_increase = score_increased and ns is not None and inc_side_goal_count[side] <= ns
                    can_reinstate_from_deficit = (
                        remaining_deficit > 0
                        and ns is not None
                        and inc_side_goal_count[side] == ns
                    )
                    if can_reinstate_from_increase or can_reinstate_from_deficit:
                        pair(inc, st)
                        reinstated_side_count[side] += 1
                    else:
                        suppressed_inc.add(inc["_idx"])
                        matched_seq.add(st["seq"])
                    break

        # Tier 2: Unambiguous 1-to-1 bidirectional enrichment (same subtype category, same team, identifiable actor).
        rem_inc = [inc for inc in incoming if inc["_idx"] not in matched_inc and inc["_idx"] not in suppressed_inc]
        rem_st = [st for st in active_stored if st["seq"] not in matched_seq]

        def _elapsed_diff(inc, st):
            e1 = _elapsed_minute(inc.get("minute"), inc.get("minute_added"))
            e2 = _elapsed_minute(st.get("minute"), st.get("minute_added"))
            if e1 is None or e2 is None:
                return None
            return abs(e1 - e2)

        def _within_5m(inc, st):
            d = _elapsed_diff(inc, st)
            return d is not None and d <= 5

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
            # Goals (Astra P1-11): when the scoreboard leads the stored ledger (positive goal deficit — whether
            # from this frame or an earlier lagging frame), a partial incoming frame (inc_side_goals < ns)
            # carrying a goal at a DIFFERENT minute MUST allocate a new seq instead of hijacking an established goal!
            if cat_i == "goal" and inc["side"] in ("home", "away"):
                side = inc["side"]
                ns = new_scores.get(side)
                if goal_deficit.get(side, 0) > 0:
                    if ns is not None and inc_side_goal_count.get(side, 0) < ns:
                        if inc.get("minute") != st.get("minute") or inc.get("minute_added") != st.get("minute_added"):
                            return False
                    elif not _within_5m(inc, st):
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
            # Multiple unmatched candidates: pair ONLY on unique strict nearest neighbor within <= 5m elapsed in BOTH directions!
            if inc["minute"] is not None:
                scored = sorted(
                    ((_elapsed_diff(inc, st), st) for st in cands if _within_5m(inc, st)),
                    key=lambda x: x[0],
                )
                if len(scored) == 1 or (len(scored) >= 2 and scored[0][0] < scored[1][0]):
                    best = scored[0][1]
                    rev_cands = [x for x in st_cands[best["seq"]] if x["_idx"] not in matched_inc and _within_5m(x, best)]
                    rev_scored = sorted(((_elapsed_diff(x, best), x) for x in rev_cands), key=lambda x: x[0])
                    if rev_scored and rev_scored[0][1]["_idx"] == inc["_idx"] and (len(rev_scored) == 1 or rev_scored[0][0] < rev_scored[1][0]):
                        if inc["event_type"] == "missed_penalty" and inc["unclassified_penalty"] and best["event_type"] == "penalty_goal":
                            inc["event_type"] = "penalty_goal"
                        pair(inc, best)

        # Tier 3: Unambiguous scorer / anonymous-attribution / own-goal side reassignment (goals only).
        # Uses elapsed (minute + added) so anonymous 48' -> attributed 45+3' preserves seq 1 (Astra P1-11),
        # and requires zero unresolved goal deficit + unchanged total score so distinct goals are never hijacked!
        prev_total = (prev_scores["home"] + prev_scores["away"]) if (prev_scores["home"] is not None and prev_scores["away"] is not None) else None
        new_total = (new_home + new_away) if (new_home is not None and new_away is not None) else None
        no_goal_deficit = (goal_deficit["home"] == 0 and goal_deficit["away"] == 0)
        if no_goal_deficit and (prev_total is None or new_total is None or new_total == prev_total):
            rem_goal_inc = [
                inc for inc in incoming
                if inc["_idx"] not in matched_inc and inc["_idx"] not in suppressed_inc
                and inc["event_type"] in GOAL_TYPES and inc["minute"] is not None
            ]
            rem_goal_st = [st for st in active_stored if st["seq"] not in matched_seq and st["event_type"] in GOAL_TYPES and st.get("minute") is not None]
            for inc in rem_goal_inc:
                if inc["_idx"] in matched_inc:
                    continue
                close_st = [
                    st for st in rem_goal_st
                    if st["seq"] not in matched_seq and (_elapsed_diff(inc, st) is not None and _elapsed_diff(inc, st) <= 2)
                ]
                if len(close_st) == 1:
                    st = close_st[0]
                    close_inc = [
                        x for x in rem_goal_inc
                        if x["_idx"] not in matched_inc and (_elapsed_diff(x, st) is not None and _elapsed_diff(x, st) <= 2)
                    ]
                    if len(close_inc) == 1:
                        pair(inc, st)

        # Build updates for matched & new events (skipping suppressed stale reappearances of cancelled goals!).
        mutated = []
        for inc in incoming:
            if inc["_idx"] in suppressed_inc:
                continue
            values = {k: inc[k] for k in EVENT_FIELDS}
            if inc["_idx"] in matched_inc:
                st = matched_inc[inc["_idx"]]
                self._absence_frames.pop((match, st["seq"]), None)
                # Astra P2-16 / R2-P2-14: preserve known player/assist identity & names when a partial replay omits them
                # (never preserve placeholder names such as "TBD").
                st_player_name = clean_player_name(st.get("player_name"))
                st_related_name = clean_player_name(st.get("related_player_name"))
                if values.get("player_name") is None and st_player_name is not None and values.get("player_id") == st.get("player_id"):
                    values["player_name"] = st_player_name
                if values.get("related_player_id") is None and values.get("related_player_name") is None and st.get("related_player_id") is not None:
                    values["related_player_id"] = st["related_player_id"]
                if values.get("related_player_name") is None and st_related_name is not None and values.get("related_player_id") == st.get("related_player_id"):
                    values["related_player_name"] = st_related_name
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
        can_check_goal_disappearance = (
            fresh_dated
            and (snap.is_live is True or (snap.status == "finished" and any(pending_drops.values())))
            and not (len(snap.events) == 0 and ((new_home or 0) + (new_away or 0)) > 0)
        )
        can_check_card_disappearance = (
            fresh_dated
            and snap.is_live is True
            and len(snap.events) > 0
        )
        if can_check_goal_disappearance or can_check_card_disappearance:
            unmatched_stored = [st for st in active_stored if st["seq"] not in matched_seq]
            cancelled_seqs = set()

            # 5a. Goals (VAR cancellation): ONLY when pending_drops[side] > 0 AND frame carries complete goal evidence!
            if can_check_goal_disappearance:
                for side in ("home", "away"):
                    team_pub = teams.get(side)
                    ns = new_scores.get(side)
                    if team_pub is None or ns is None:
                        continue
                    inc_side_goals = sum(
                        1 for inc in incoming
                        if inc["_idx"] not in suppressed_inc
                        and inc["event_type"] in GOAL_TYPES and inc.get("period") != "penalties" and inc.get("team_id") == team_pub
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

                    # 5a-ii. Authoritative phantom cleanup (Fable P2-1 + Astra P1-12): ONLY remove excess unmatched phantom
                    # stored goals when the stored ledger ITSELF already had more active goals than `ns` (NEVER let a
                    # partial frame delete a valid established scorer when `active_side_goal_count <= ns`!).
                    rem_unmatched_goals = [st for st in vanished_goals if st["seq"] not in cancelled_seqs]
                    if snap.is_live is True and pending_drops[side] == 0 and inc_side_goals == ns and rem_unmatched_goals and active_side_goal_count[side] > ns:
                        excess = active_side_goal_count[side] - ns
                        if excess > 0:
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
            if can_check_card_disappearance:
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
        return mutated, soft_removed, next_drops, next_seq

    def _apply_snapshot(self, state, snap, now, *, via_stream=False, meta=None):
        if self._should_stop(now):
            if isinstance(meta, dict):
                meta["fresh_accepted"] = False
            return
        match = state["match"]
        prev_state_copy = dict(state)
        prev_rev = state.get("revision", 0)
        prev_fetched = _when(state.get("last_fetched_at"))
        gen = int(state.get("generation", 0) or 0)

        # Always compute contact/poll watermarks (a pushed frame is contact, not a poll: last_polled_at is REST-only).
        wm_updates = {"last_contact_at": _iso(now)}
        if not via_stream:
            wm_updates["last_polled_at"] = _iso(now)
        if snap.is_live:
            wm_updates["last_live_contact_at"] = _iso(now)

        # 1. Strict older/repeated fetched_at rejection (zero overwrite, zero mutation, zero revision bump, durable contact watermark!).
        if prev_fetched is not None and snap.fetched_at is not None and snap.fetched_at <= prev_fetched:
            if isinstance(meta, dict):
                meta["fresh_accepted"] = False
            if not self._persist_watermarks(state, wm_updates, now, throttle_contact=via_stream):
                if isinstance(meta, dict):
                    meta["match_fence_deferred"] = True
            return

        # 2. Stale frame rules.
        if snap.is_stale:
            if prev_rev > 0 and (snap.fetched_at is None or (prev_fetched is not None and snap.fetched_at <= prev_fetched)):
                if isinstance(meta, dict):
                    meta["fresh_accepted"] = False
                if not self._persist_watermarks(state, wm_updates, now, throttle_contact=via_stream):
                    if isinstance(meta, dict):
                        meta["match_fence_deferred"] = True
                return

        # 3. Undated frame rules (non-explicit-cancellation feeds).
        undated_guarded = (not self._explicit_cancellations()) and (snap.fetched_at is None)
        if undated_guarded and prev_rev > 0 and (not snap.is_live or snap.is_stale):
            if isinstance(meta, dict):
                meta["fresh_accepted"] = False
            if not self._persist_watermarks(state, wm_updates, now, throttle_contact=via_stream):
                if isinstance(meta, dict):
                    meta["match_fence_deferred"] = True
            return

        # PL-40 (P1-4): mark whether this frame is a genuine fresh observation (never stale, never older/duplicate).
        is_fresh_obs = (
            not snap.is_stale
            and (not undated_guarded or prev_rev == 0)
            and (prev_fetched is None or (snap.fetched_at is not None and snap.fetched_at > prev_fetched))
        )
        if isinstance(meta, dict):
            meta["fresh_accepted"] = is_fresh_obs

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
            # Astra P1-08: guard BOTH finished AND abandoned from stale/undated terminal transitions!
            if eff_status in ("finished", "abandoned") and state.get("status") not in ("finished", "abandoned"):
                eff_status = state.get("status") if prev_rev > 0 else ("in_play" if eff_status == "finished" else state.get("status", "scheduled"))
            elif eff_status == "scheduled" and state.get("status") in ("in_play", "half_time"):
                eff_status = state["status"]
                if eff_minute is None:
                    eff_minute = state.get("minute")
                if eff_added is None:
                    eff_added = state.get("minute_added")
                if eff_period is None:
                    eff_period = state.get("period")
            if state.get("home_score") is not None and (eff_home is None or eff_home < state["home_score"]):
                eff_home = state["home_score"]
            if state.get("away_score") is not None and (eff_away is None or eff_away < state["away_score"]):
                eff_away = state["away_score"]

        if eff_status in ("finished", "abandoned"):
            eff_suspended = False
        elif snap.is_stale or undated_guarded:
            # Astra #5: never let a stale/undated scheduled frame clear an established suspension.
            eff_suspended = bool(state.get("suspended", False))
            if eff_suspended:
                eff_period = state.get("period")
        elif eff_status == "scheduled":
            eff_suspended = False
        else:
            eff_suspended = bool(snap.is_suspended)

        if eff_status == "abandoned":
            if snap.is_stale or undated_guarded:
                eff_status_reason = state.get("status_reason") or snap.status_reason or "abandoned"
            else:
                eff_status_reason = snap.status_reason or state.get("status_reason") or "abandoned"
        else:
            eff_status_reason = None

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
            elif eff_status == "abandoned" and not snap.is_stale and snap.fetched_at is not None:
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

        # If state was interrupted in staging=True, read immutable committed children from backup partition (Astra P1-01)!
        was_staging = bool(state.get("staging"))
        committed_events, committed_stats = self._committed_children(state, now)

        teams = {"home": state.get("home_team"), "away": state.get("away_team")}
        if self._explicit_cancellations():
            events, soft_removed, next_drops, next_seq = self._reconcile_explicit(
                state, snap, teams, resolved_players, prev_rev + 1, now,
                committed_events=committed_events if was_staging else None,
            )
        else:
            events, soft_removed, next_drops, next_seq = self._reconcile_durable(
                state, snap, teams, resolved_players, prev_fetched, eff_home, eff_away, now,
                committed_events=committed_events if was_staging else None,
            )
        wm_updates["unresolved_score_drop"] = next_drops

        # Non-destructive team stats merge (incoming keys merge onto existing committed stats!).
        current_stats = {s["team_id"]: s for s in committed_stats}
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

        # LP-01: Track active non-cancelled red cards per side on StateTable + AppSync WS so
        # score-only consumers (/live/scores) compute exact in-play win probabilities without N+1 detail calls.
        if eff_status == "scheduled":
            eff_home_reds = None
            eff_away_reds = None
        else:
            # Keep ALL generation events (including removed/cancelled tombstones from prior frames) so
            # disappearance reconciliation on PitchAPI (explicit_cancellations=False) knows a side's red
            # card was retracted even on subsequent frames and never re-inflates from stale stats.red_cards.
            raw_gen_events = (
                [e for e in self._get_events(match) if int(e.get("generation", 0) or 0) == gen]
                if not was_staging
                else []
            )
            all_gen_ev_map = {e["seq"]: e for e in raw_gen_events}
            for e in committed_events:
                all_gen_ev_map[e["seq"]] = e
            for e in events:
                all_gen_ev_map[e["seq"]] = e
            eff_st_map = {tid: dict(st) for tid, st in current_stats.items()}
            for st in stats:
                eff_st_map[st["team_id"]] = st

            def _side_reds(team_id):
                if not team_id:
                    return 0
                active_reds = 0
                retracted_reds = 0
                penalty_reds = 0
                for e in all_gen_ev_map.values():
                    if e.get("event_type") != "red_card" or e.get("team_id") != team_id:
                        continue
                    removed_or_cancelled = bool(e.get("removed") or e.get("is_cancelled"))
                    if e.get("period") == "penalties":
                        if not removed_or_cancelled:
                            penalty_reds += 1
                        continue
                    if removed_or_cancelled:
                        retracted_reds += 1
                    else:
                        active_reds += 1
                # If any non-penalty red card for this side was explicitly cancelled OR soft-removed
                # (VAR overturn via disappearance reconciliation), active events are strictly authoritative.
                if retracted_reds > 0:
                    return min(11, active_reds)
                stat_val = eff_st_map.get(team_id, {}).get("red_cards")
                if isinstance(stat_val, int) and not isinstance(stat_val, bool) and stat_val >= 0:
                    return min(11, max(active_reds, max(0, stat_val - penalty_reds)))
                return min(11, active_reds)

            eff_home_reds = _side_reds(teams.get("home"))
            eff_away_reds = _side_reds(teams.get("away"))

        # PL-80: Track oriented live shootout totals on StateTable + AppSync WS (explicit frame totals, else active shootout kicks).
        eff_pen_auth = False
        if eff_status == "scheduled":
            eff_pen_h = None
            eff_pen_a = None
        else:
            prev_h = state.get("home_penalty_score")
            prev_a = state.get("away_penalty_score")
            prev_pen_auth = bool(state.get("penalty_score_authoritative"))
            if snap.home_penalty_score is not None and snap.away_penalty_score is not None:
                eff_pen_h = snap.home_penalty_score
                eff_pen_a = snap.away_penalty_score
                eff_pen_auth = True
            else:
                shoot_kicks = [
                    e
                    for e in all_gen_ev_map.values()
                    if e.get("period") == "penalties"
                    and e.get("event_type") in ("penalty_goal", "missed_penalty")
                    and not e.get("removed")
                    and not e.get("is_cancelled")
                ]
                h_tid, a_tid = teams.get("home"), teams.get("away")
                # Astra #2 & #8: only derive from shoot_kicks when at least one kick exists AND every scored
                # kick is attributable to home/away; never zero-fill an omitted shootout pair when no kicks arrived!
                all_goals_attributed = all(
                    e.get("team_id") in (h_tid, a_tid)
                    for e in shoot_kicks
                    if e.get("event_type") == "penalty_goal"
                )
                if shoot_kicks and h_tid and a_tid and all_goals_attributed:
                    der_h = sum(1 for e in shoot_kicks if e.get("event_type") == "penalty_goal" and e.get("team_id") == h_tid)
                    der_a = sum(1 for e in shoot_kicks if e.get("event_type") == "penalty_goal" and e.get("team_id") == a_tid)
                    # Preserve established authoritative (explicit-provider) shootout totals when a frame omits
                    # penalty totals and the kick ledger is incomplete, while still allowing ledger-derived totals
                    # to decrease after confirmed kick cancellations/corrections.
                    if (
                        prev_pen_auth
                        and eff_status in ("in_play", "half_time", "finished")
                        and prev_h is not None
                        and prev_a is not None
                        and (der_h < prev_h or der_a < prev_a)
                    ):
                        eff_pen_h = prev_h
                        eff_pen_a = prev_a
                        eff_pen_auth = True
                    else:
                        eff_pen_h = der_h
                        eff_pen_a = der_a
                else:
                    eff_pen_h = None
                    eff_pen_a = None
            if eff_status in ("in_play", "half_time", "finished"):
                carried = False
                if eff_pen_h is None and prev_h is not None:
                    eff_pen_h = prev_h
                    carried = True
                if eff_pen_a is None and prev_a is not None:
                    eff_pen_a = prev_a
                    carried = True
                if carried and prev_pen_auth:
                    eff_pen_auth = True
            if snap.is_stale or undated_guarded:
                clamped = False
                if prev_h is not None and (eff_pen_h is None or eff_pen_h < prev_h):
                    eff_pen_h = prev_h
                    clamped = True
                if prev_a is not None and (eff_pen_a is None or eff_pen_a < prev_a):
                    eff_pen_a = prev_a
                    clamped = True
                if clamped and prev_pen_auth:
                    eff_pen_auth = True

        fresh["home_red_cards"] = eff_home_reds
        fresh["away_red_cards"] = eff_away_reds
        fresh["home_penalty_score"] = eff_pen_h
        fresh["away_penalty_score"] = eff_pen_a
        state_changed = (
            any(state.get(f) != v for f, v in fresh.items())
            or bool(state.get("suspended", False)) != eff_suspended
            or bool(state.get("penalty_score_authoritative", False)) != eff_pen_auth
            or (state.get("status_reason") if state.get("status") == "abandoned" else None) != eff_status_reason
        )

        # If state was previously interrupted in staging=True, ALWAYS rebuild cleanly in a brand-new generation > staging_generation!
        if not (state_changed or events or stats or finalized_changed or was_staging):
            # Fenced non-revision-bumping watermark write (Fable P1-2, Astra P1-07, PL-51, R1-P1-6)!
            if not self._persist_watermarks(state, wm_updates, now, throttle_contact=via_stream):
                if isinstance(meta, dict):
                    meta["fresh_accepted"] = False
                    meta["match_fence_deferred"] = True
            return

        # Advance revision (+2 on soft-removal so subscribed browsers trigger gap-refetch!).
        revision = prev_rev + (2 if soft_removed else 1)
        candidate = dict(state)
        candidate.update(
            fresh,
            revision=revision,
            updated_at=_iso(now),
            live_finalized=live_finalized,
            next_seq=max(int(state.get("next_seq", 1) or 1), int(next_seq)),
        )
        if eff_suspended:
            candidate["suspended"] = True
        else:
            candidate.pop("suspended", None)
        if eff_status_reason is not None:
            candidate["status_reason"] = eff_status_reason
        else:
            candidate.pop("status_reason", None)
        if eff_pen_auth:
            candidate["penalty_score_authoritative"] = True
        else:
            candidate.pop("penalty_score_authoritative", None)
        for pk in ("home_penalty_score", "away_penalty_score"):
            if candidate.get(pk) is None:
                candidate.pop(pk, None)
        for k, v in wm_updates.items():
            if v is None:
                candidate.pop(k, None)
            else:
                candidate[k] = v
        if provisional_since is not None:
            candidate["provisional_finished_since"] = provisional_since
        else:
            candidate.pop("provisional_finished_since", None)
        if clear_provisional:
            candidate.pop("finished_at", None)
        elif eff_status == "finished" and not candidate.get("finished_at"):
            candidate["finished_at"] = _iso(now)
        # PL-65 & PL-66 & R2-P2-9: persist half_time_since across rollovers, resetting on a distinct break (e.g. extra-time HT)!
        if eff_status == "half_time":
            prev_min = state.get("minute") or 0
            new_min = eff_minute or 0
            distinct_break = (
                state.get("status") != "half_time"
                or (snap.period and state.get("period") and snap.period != state.get("period"))
                or (new_min >= 95 and prev_min < 95)
            )
            candidate["half_time_since"] = _iso(now) if distinct_break else (state.get("half_time_since") or _iso(now))
        else:
            candidate.pop("half_time_since", None)
        prev_home = prev_state_copy.get("home_score")
        prev_away = prev_state_copy.get("away_score")
        prev_pen_h = prev_state_copy.get("home_penalty_score")
        prev_pen_a = prev_state_copy.get("away_penalty_score")
        score_changed = (
            (eff_home is not None and prev_home is not None and eff_home != prev_home)
            or (eff_away is not None and prev_away is not None and eff_away != prev_away)
            or (prev_home is None and eff_home is not None and eff_home > 0)
            or (prev_away is None and eff_away is not None and eff_away > 0)
            or (eff_pen_h is not None and eff_pen_h != prev_pen_h)
            or (eff_pen_a is not None and eff_pen_a != prev_pen_a)
        )
        existing_ev_by_seq = {e["seq"]: e for e in committed_events}
        major_event_delta = any(
            not e.get("removed")
            and e.get("event_type") in _MAJOR_EVENT_TYPES
            and (
                e["seq"] not in existing_ev_by_seq
                or bool(e.get("is_cancelled")) != bool(existing_ev_by_seq[e["seq"]].get("is_cancelled"))
            )
            for e in events
        )
        if score_changed or major_event_delta:
            candidate["last_major_event_at"] = _iso(now)
        # Keep viewer-demand sentinel in memory only (never write detail_viewed_at onto StateTable match rows).
        in_mem_detail_viewed = candidate.pop("detail_viewed_at", None)

        fenced = self._fenced_kwargs(state=candidate, now=now, prev_revision=prev_rev)
        # Astra P2-06: stamp revision onto the logical delta items FIRST so storage & AppSync broadcast agree 100%!
        delta_events = [dict(e, revision=revision) for e in events]
        delta_stats = [dict(s, revision=revision) for s in stats]
        write_events = list(delta_events)
        write_stats = list(delta_stats)
        staging_backup_key = state.get("staging_backup_key") if was_staging else ""

        # Astra P1-01 & P2-06: isolate multi-chunk staged writes AND recovery from crashed staged writes in a fresh generation
        # backed by an immutable backup of committed children, preserving unchanged child revisions!
        if was_staging or needs_staging(candidate, write_events, write_stats, has_fence=bool(fenced)):
            prev_stg_gen = state.get("staging_generation")
            prev_stg_int = int(prev_stg_gen) if isinstance(prev_stg_gen, int) else 0
            target_gen = max(gen, prev_stg_int) + 1
            committed_ev_map = {e["seq"]: dict(e) for e in committed_events}
            for e in delta_events:
                if e.get("removed"):
                    committed_ev_map.pop(e["seq"], None)
                else:
                    committed_ev_map[e["seq"]] = dict(e)
            write_events = [
                {**e, "generation": target_gen, "revision": int(e.get("revision", revision) or revision)}
                for e in sorted(committed_ev_map.values(), key=lambda x: x["seq"])
            ]
            committed_st_map = {s["team_id"]: dict(s) for s in committed_stats}
            for s in delta_stats:
                if s.get("removed"):
                    committed_st_map.pop(s["team_id"], None)
                else:
                    committed_st_map[s["team_id"]] = dict(s)
            write_stats = [
                {**s, "generation": target_gen, "revision": int(s.get("revision", revision) or revision)}
                for s in sorted(committed_st_map.values(), key=lambda x: x["team_id"])
            ]
            candidate["generation"] = target_gen
            # Before chunk 0 overwrites any (match, seq)/(match, team_id) key, persist an immutable backup copy of committed children!
            # Claude R4 P2-9: separate backup partition per staging attempt via `staging_gen=target_gen`!
            if not was_staging and (committed_events or committed_stats) and needs_staging(candidate, write_events, write_stats, has_fence=bool(fenced)):
                try:
                    backup_kwargs = {"owner": fenced["owner"], "now": fenced["now"]} if fenced else {}
                    staging_backup_key = self.store.backup_committed_children(
                        match,
                        gen,
                        committed_events,
                        committed_stats,
                        expires_at=state["expires_at"],
                        state_revision=prev_rev,
                        staging_gen=target_gen,
                        before_chunk=self._guard_chunk,
                        **backup_kwargs,
                    ) or ""
                except _StopWriteError:
                    self._evict_match(match)
                    return

        if self._should_stop():
            return

        try:
            self.store.write_round(
                candidate,
                write_events,
                write_stats,
                prev_state=prev_state_copy,
                allow_clear_staging=True,
                staging_backup_key=staging_backup_key,
                before_chunk=self._guard_chunk,
                **fenced,
            )
        except _StopWriteError:
            self._evict_match(match)
            return
        committed_at = datetime.now(timezone.utc)
        for k in ("staging", "rotation_pending", "staging_generation", "staging_manifest", "staging_chunks", "staging_completed_chunks", "staging_backup_key"):
            candidate.pop(k, None)
        state.clear()
        state.update(candidate)
        if in_mem_detail_viewed is not None:
            state["detail_viewed_at"] = in_mem_detail_viewed
        # Update in-memory caches immediately after commit.
        self._states_cache[match] = dict(state)
        self._last_contact_persisted_at[match] = now
        if state.get("last_live_contact_at") is not None:
            self._last_live_contact_persisted_at[match] = now
        if write_events:
            ev_map = {e["seq"]: e for e in self._get_events(match)}
            for e in write_events:
                ev_map[e["seq"]] = dict(e)
            self._events_cache[match] = sorted(ev_map.values(), key=lambda e: e["seq"])
        if write_stats:
            st_map = {s["team_id"]: s for s in self._get_stats(match)}
            for s in write_stats:
                st_map[s["team_id"]] = dict(s)
            self._stats_cache[match] = sorted(st_map.values(), key=lambda s: s["team_id"])

        # Service schedule guard / SIGTERM right before public broadcast (P1-03, P1-09).
        if self._should_stop():
            return committed_at

        # Public WebSocket broadcast using strict explicit allowlist with revision-stamped delta items (Astra P2-06, P2-08, R2-P2-12, PL-79..81).
        message = {"match": match, "revision": revision, "state": _public_state(state)}
        if state.get("last_fresh_at"):
            message["fresh_at"] = state["last_fresh_at"]
        broadcast_events = [_public_event(e) for e in delta_events if not e.get("removed") and e.get("expires_at", 0) > now.timestamp()]
        if broadcast_events:
            message["events"] = broadcast_events
        if delta_stats:
            message["stats"] = [_public_stat(s) for s in delta_stats]
        self._publish_with_aliases(state, [message], committed_at=committed_at)
        return committed_at

    def _publish_with_aliases(self, state, messages, *, committed_at=None):
        match = state["match"]
        self._publish_safe(match, messages, committed_at=committed_at)
        for alias in state.get("rotation_aliases") or []:
            if alias and alias != match:
                self._publish_safe(alias, [{**m, "match": alias} for m in messages], committed_at=None)

    def _publish_safe(self, match, messages, *, committed_at=None):
        if self._should_stop():
            return
        try:
            if getattr(self.publisher, "async_mode", False):
                self.publisher.publish(match, messages, committed_at=committed_at)
                return
            self.publisher.publish(match, messages)
            if committed_at is not None and not isinstance(self.publisher, NoopPublisher):
                b_ms = max(0, round((datetime.now(timezone.utc) - committed_at).total_seconds() * 1000))
                _emit_live_emf({"CommitToBroadcastMs": (b_ms, "Milliseconds")}, self.clock(), log=self.log)
        except Exception as err:
            self.log(f"live provider={self.adapter.name} match={match} outcome=broadcast_error error={type(err).__name__}")

    def _propagate_expiry(self, state, expires, now):
        if self._should_stop(now):
            return False
        match = state["match"]
        fenced = self._fenced_kwargs(state=state, now=now)
        if fenced:
            # Fable P1-1 / Astra P1-04: acquire the per-match lease and reload fresh generation/revision BEFORE fenced set_expiry!
            if not self._lease_match(match, now):
                return False
            loaded = self.store.get_state(match)
            if loaded is None:
                self._evict_match(match)
                return False
            fresh = _merge_state_cache(loaded, state)
            fresh["lease_owner"] = self.owner
            fresh["lease_until"] = (now + LEASE).timestamp()
            state.clear()
            state.update(fresh)
            self._states_cache[match] = dict(state)
            self._events_cache[match] = self.store.events(match)
            self._stats_cache[match] = self.store.stats(match)
            if state.get("staging") is True:
                return False
            if state.get("core_complete_at"):
                expires = int(handoff.expiry(_when(state["kickoff_at"]), _when(state["core_complete_at"])).timestamp())
            else:
                expires = state["expires_at"]
            if state.get("expires_at") == expires and state.get("children_expires_at") == expires:
                return True
        if self._should_stop():
            return False
        try:
            self.store.set_expiry(
                match,
                expires,
                events=self._get_events(match),
                stats=self._get_stats(match),
                state_revision=state.get("revision"),
                before_chunk=self._guard_chunk,
                **fenced,
            )
        except _StopWriteError:
            self._evict_match(match)
            return False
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
        return True

    def _verify_match_ownership(self, match, expected_rev, expected_gen, *, check_ingestor):
        if self._should_stop():
            raise _StopWriteError(self.stop_reason or "stopped")
        if check_ingestor:
            ing = self.store.get_state(INGESTOR)
            if not ing or ing.get("lease_owner") != self.owner or ing.get("lease_until", 0) < self.clock().timestamp():
                raise LeaseLostError("ingestor lease lost during handoff")
        fresh = self.store.get_state(match)
        if fresh is None:
            raise MatchFenceError("match state missing during handoff")
        if fresh.get("staging") is True:
            raise MatchFenceError("match entered staging during handoff")
        if fresh.get("lease_owner") is not None and fresh.get("lease_owner") != self.owner:
            raise MatchFenceError("match lease superseded during handoff")
        if int(fresh.get("revision", 0) or 0) != expected_rev or int(fresh.get("generation", 0) or 0) != expected_gen:
            raise MatchFenceError("match revision or generation superseded during handoff")

    def hand_over(self, state, now):
        # Never finalize or touch an interrupted staged snapshot or rotated alias row (P1-11, P2-08).
        if state.get("staging") is True or state.get("replaced_by") or self._should_stop(now):
            return
        match = state["match"]
        match_id = state["match_id"]

        # Always finish pending child expiry propagation even when core_view() is throttled!
        # PL-54: also bypass the core throttle whenever a failed handoff funnel update awaits retry.
        is_settled = bool(state.get("core_complete_at"))
        if is_settled:
            expires = int(handoff.expiry(_when(state["kickoff_at"]), _when(state["core_complete_at"])).timestamp())
            if expires < state["expires_at"] or expires != state.get("children_expires_at"):
                self._propagate_expiry(state, expires, now)

        # Throttle hand_over() for both settled and unsettled finished matches, while bypassing immediately on
        # first check, revision change, or pending handoff funnel retry. Settled matches (core_complete_at set)
        # use a 30-min cadence instead of 30 s; long-unsettled matches keep 30 s for the first ~5 min then back
        # off exponentially up to 10 min so idle finished matches do not burn DynamoDB WRU/RRU or Postgres locks.
        cur_rev = int(state.get("revision", 0) or 0)
        prev_entry = self._handoff_next_check.get(match)
        if isinstance(prev_entry, tuple):
            next_allowed = prev_entry[0]
            last_rev = prev_entry[1] if len(prev_entry) > 1 else None
            streak = prev_entry[2] if len(prev_entry) > 2 else 0
        else:
            next_allowed, last_rev, streak = prev_entry, None, 0
        rev_changed = last_rev is not None and cur_rev != last_rev
        if (
            not state.get("pending_handoff_funnel")
            and next_allowed is not None
            and now < next_allowed
            and not rev_changed
        ):
            return
        next_streak = 0 if (rev_changed or is_settled or state.get("pending_handoff_funnel")) else streak + 1
        if is_settled:
            has_open_mismatch = bool((state.get("handoff_audit") or {}).get("mismatched"))
            delay_s = HANDOFF_CHECK_INTERVAL if has_open_mismatch else SETTLED_HANDOFF_CHECK_INTERVAL
        elif next_streak < UNSETTLED_HANDOFF_FAST_CHECKS:
            delay_s = HANDOFF_CHECK_INTERVAL
        else:
            delay_s = min(
                UNSETTLED_HANDOFF_MAX_INTERVAL,
                HANDOFF_CHECK_INTERVAL * (2 ** min(next_streak - UNSETTLED_HANDOFF_FAST_CHECKS + 1, 6)),
            )
        self._handoff_next_check[match] = (now + timedelta(seconds=delay_s), cur_rev, next_streak)

        if self.conn is None:
            return

        # Astra P1-10: acquire match lease & reload fresh live state/events BEFORE reading core or mutating SQL!
        if not self._lease_match(match, now):
            return
        loaded = self.store.get_state(match)
        if loaded is None:
            self._evict_match(match)
            return
        fresh_state = _merge_state_cache(loaded, state)
        fresh_state["lease_owner"] = self.owner
        fresh_state["lease_until"] = (now + LEASE).timestamp()
        state.clear()
        state.update(fresh_state)
        self._states_cache[match] = dict(state)
        if state.get("staging") is True or state.get("replaced_by"):
            return
        reloaded_events = self.store.events(match)
        self._events_cache[match] = reloaded_events
        gen = int(state.get("generation", 0) or 0)
        prev_rev = int(state.get("revision", 0) or 0)
        cur_events = [e for e in reloaded_events if int(e.get("generation", 0) or 0) == gen and not e.get("removed")]
        check_ingestor = self._has_ingestor_lease or isinstance(self.store, DynamoStore)

        def _verify():
            self._verify_match_ownership(match, prev_rev, gen, check_ingestor=check_ingestor)

        def _resolve_public(conn, view):
            pub = {("team", t): public_id(conn, "team", t, "t") for t, _, _ in (view or {}).get("goals", []) if t}
            pub.update({("player", p): public_id(conn, "player", p, "p") for _, _, p in (view or {}).get("goals", []) if p})
            return pub

        # 1. Serialized, lock-protected & ownership-fenced Postgres reconciliation (Astra P1-10, Track A P1-4/F10)!
        try:
            view, families, settled, should_complete, check_key, need_discrepancy_check, audit_info = handoff.reconcile_locked(
                self.conn,
                match_id,
                state["provider"],
                state,
                cur_events,
                now,
                verify_owner=_verify,
                public_resolver=_resolve_public,
                log=self.log,
                return_audit=True,
            )
        except _StopWriteError:
            self._evict_match(match)
            return

        # 2. Checkpoint DynamoDB StateTable ONLY AFTER Postgres commit succeeds & match lease is held (Fable P2-2)!
        families_changed = families != state.get("core_families")
        core_settled_status = None
        if view is not None and view.get("status") in handoff.SETTLED_STATUSES and state.get("status") != "abandoned":
            core_settled_status = "abandoned"
        elif view is not None and view.get("status") == "finished" and state.get("status") != "finished":
            core_settled_status = "finished"

        new_audit = None
        audit_changed = False
        pending_funnel = None
        if audit_info.get("evaluated") and audit_info.get("comparison") is not None:
            comp = audit_info["comparison"]
            audit_check_key = audit_info.get("audit_check_key") if audit_info.get("audit_check_key") is not None else check_key
            new_audit = handoff.merge_audit_history(
                state.get("handoff_audit"),
                comp,
                check_key=audit_check_key,
                now_iso=_iso(now),
                resolved_rows=audit_info.get("resolved_rows") or (),
            )
            audit_changed = new_audit != state.get("handoff_audit")
            if hasattr(self.store, "record_handoff_funnel"):
                cur_day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
                by_day = _pending_funnel_by_day(state.get("pending_handoff_funnel"))
                prev_pf = by_day.get(cur_day) or {}
                check_seq = int(new_audit.get("checks_run", 0) or 0)
                resolved_now = len(audit_info.get("resolved_rows") or ())
                resolved_by_seq = {
                    str(k): int(v or 0)
                    for k, v in (prev_pf.get("resolved_by_seq") or {}).items()
                }
                if not resolved_by_seq and int(prev_pf.get("resolved_count", 0) or 0) > 0:
                    prev_seq_key = str(int(prev_pf.get("check_seq", max(1, check_seq - 1)) or max(1, check_seq - 1)))
                    resolved_by_seq[prev_seq_key] = int(prev_pf.get("resolved_count", 0) or 0)
                if resolved_now > 0 and check_seq > 0:
                    resolved_by_seq[str(check_seq)] = resolved_now
                by_day[cur_day] = {
                    "provider": state["provider"],
                    "utc_day": cur_day,
                    "eligible": bool(comp["eligible"]),
                    "compared": bool(comp["compared"]),
                    "matched": bool(comp["matched"]),
                    "mismatched": bool(comp["mismatched"]),
                    "skipped_reasons": list(comp["skipped_reasons"]),
                    "mismatch_count": len(comp["discrepancies"]),
                    "resolved_count": sum(resolved_by_seq.values()),
                    "check_seq": check_seq,
                    "resolved_by_seq": resolved_by_seq,
                    "now": int(now.timestamp()),
                }
                if len(by_day) > 7:
                    for stale_day in sorted(by_day.keys())[:-7]:
                        by_day.pop(stale_day, None)
                pending_funnel = by_day

        # Astra P1-2: when core owns score, persist core's authoritative score while preserving live score for discrepancy audit!
        core_score_corrected = False
        core_score = view.get("score") if "score" in families else None
        if core_score is not None and (
            state.get("home_score") != core_score[0] or state.get("away_score") != core_score[1]
        ):
            core_score_corrected = True

        # PL-80: propagate core's authoritative shootout pair when core owns score (without altering discrepancy check).
        core_penalty_corrected = False
        core_pen = view.get("penalty_score") if ("score" in families and view is not None) else None
        if (
            core_pen is not None
            and core_pen[0] is not None
            and core_pen[1] is not None
            and (state.get("home_penalty_score") != core_pen[0] or state.get("away_penalty_score") != core_pen[1])
        ):
            core_penalty_corrected = True

        core_reason = view.get("status") if (view is not None and view.get("status") in handoff.SETTLED_STATUSES) else None
        core_reason_changed = bool(core_reason and state.get("status_reason") != core_reason)

        if families_changed or should_complete or need_discrepancy_check or core_settled_status or core_score_corrected or core_penalty_corrected or core_reason_changed or audit_changed or pending_funnel is not None:
            if self._should_stop():
                return
            prev_state_copy = dict(state)
            revision = prev_rev + (1 if (families_changed or should_complete or core_settled_status or core_score_corrected or core_penalty_corrected or core_reason_changed) else 0)
            candidate = dict(state)
            candidate["lease_owner"] = self.owner
            candidate["lease_until"] = (now + LEASE).timestamp()
            candidate.update(core_families=families, revision=revision, updated_at=_iso(now))
            if core_score_corrected or ("score" in families and not candidate.get("live_score_captured")):
                # R2-P2-4: explicitly capture the nullable live score pair on first core handoff so (None, None) never falsely matches core!
                if not candidate.get("live_score_captured"):
                    candidate["live_score_captured"] = True
                    candidate["live_home_score"] = prev_state_copy.get("home_score")
                    candidate["live_away_score"] = prev_state_copy.get("away_score")
                if core_score_corrected:
                    candidate["home_score"] = core_score[0]
                    candidate["away_score"] = core_score[1]
            if core_penalty_corrected:
                candidate["home_penalty_score"] = core_pen[0]
                candidate["away_penalty_score"] = core_pen[1]
            if core_settled_status:
                candidate["status"] = core_settled_status
                candidate["live_finalized"] = True
                candidate.pop("suspended", None)
                if core_settled_status == "finished" and not candidate.get("finished_at"):
                    candidate["finished_at"] = _iso(now)
            if core_reason:
                candidate["status_reason"] = core_reason
                candidate.pop("suspended", None)
            elif candidate.get("status") != "abandoned":
                candidate.pop("status_reason", None)
            if should_complete:
                candidate["core_complete_at"] = _iso(now)
            if check_key is not None and not candidate.get("forced_finish"):
                candidate["discrepancy_checked_key"] = check_key
            if new_audit is not None:
                candidate["handoff_audit"] = new_audit
            if pending_funnel is not None:
                candidate["pending_handoff_funnel"] = pending_funnel
            try:
                self.store.write_round(
                    candidate,
                    [],
                    [],
                    prev_state=prev_state_copy,
                    before_chunk=self._guard_chunk,
                    **self._fenced_kwargs(state=candidate, now=now, prev_revision=prev_rev),
                )
            except _StopWriteError:
                self._evict_match(match)
                return
            state.clear()
            state.update(candidate)
            made_progress = bool(
                families_changed or should_complete or core_settled_status
                or core_score_corrected or core_penalty_corrected or core_reason_changed
            )
            if state.get("core_complete_at"):
                post_delay = (
                    HANDOFF_CHECK_INTERVAL
                    if (state.get("handoff_audit") or {}).get("mismatched")
                    else SETTLED_HANDOFF_CHECK_INTERVAL
                )
                post_streak = 0
            elif made_progress:
                post_delay, post_streak = HANDOFF_CHECK_INTERVAL, 0
            else:
                post_delay, post_streak = delay_s, next_streak
            self._handoff_next_check[match] = (now + timedelta(seconds=post_delay), revision, post_streak)
            self._states_cache[match] = dict(state)
            if (families_changed or should_complete or core_settled_status or core_score_corrected or core_penalty_corrected or core_reason_changed) and not self._should_stop():
                payload = {"match": match, "revision": revision, "families": families}
                if core_settled_status or core_penalty_corrected or core_reason_changed or (should_complete and state.get("status") == "abandoned"):
                    payload["state"] = _public_state(state)
                self._publish_with_aliases(state, [payload])

        # Persist idempotent daily discovery->comparison funnel aggregate per UTC day (Track A P1-4 / F10, PL-54 retry).
        pending_days = _pending_funnel_by_day(state.get("pending_handoff_funnel"))
        if pending_days and hasattr(self.store, "record_handoff_funnel") and not self._should_stop():
            remaining_days = dict(pending_days)
            flushed_any = False
            for day_key in sorted(pending_days.keys()):
                if self._should_stop():
                    break
                pf = pending_days[day_key]
                try:
                    self.store.record_handoff_funnel(
                        pf["provider"],
                        pf["utc_day"],
                        match,
                        eligible=pf["eligible"],
                        compared=pf["compared"],
                        matched=pf["matched"],
                        mismatched=pf["mismatched"],
                        skipped_reasons=pf["skipped_reasons"],
                        mismatch_count=pf["mismatch_count"],
                        resolved_count=pf["resolved_count"],
                        now=pf.get("now", int(now.timestamp())),
                        check_seq=pf.get("check_seq"),
                        resolved_by_seq=pf.get("resolved_by_seq"),
                    )
                except Exception as err:
                    self.log(f"live provider={state['provider']} match={match} utc_day={pf['utc_day']} outcome=handoff_funnel_write_error error={type(err).__name__}")
                else:
                    remaining_days.pop(day_key, None)
                    flushed_any = True
            if flushed_any and not self._should_stop():
                clear_prev = dict(state)
                clear_rev = int(state.get("revision", 0) or 0)
                cleared = dict(state)
                if remaining_days:
                    cleared["pending_handoff_funnel"] = remaining_days
                else:
                    cleared.pop("pending_handoff_funnel", None)
                cleared["lease_owner"] = self.owner
                cleared["lease_until"] = (now + LEASE).timestamp()
                cleared["updated_at"] = _iso(now)
                try:
                    self.store.write_round(
                        cleared,
                        [],
                        [],
                        prev_state=clear_prev,
                        before_chunk=self._guard_chunk,
                        **self._fenced_kwargs(state=cleared, now=now, prev_revision=clear_rev),
                    )
                except _StopWriteError:
                    self._evict_match(match)
                    return
                except Exception as err:
                    self.log(f"live provider={state['provider']} match={match} outcome=handoff_funnel_clear_error error={type(err).__name__}")
                else:
                    state.clear()
                    state.update(cleared)
                    self._states_cache[match] = dict(state)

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
        active = [s for s in self._states_cache.values() if s["expires_at"] > now.timestamp() and not s.get("replaced_by")]
        active_in_play, probe_overhead, workload_extra, reserved_rpm = self._compute_workload(active, now)
        token_due_fn = getattr(self.adapter, "next_token_ready_at", None)
        is_prio_fn = getattr(self.adapter, "_is_priority_state", None)
        prio_token_ready = token_due_fn(now) if token_due_fn is not None else None
        nonprio_token_ready = None
        if token_due_fn is not None:
            try:
                nonprio_token_ready = token_due_fn(now, priority=False, reserved_rpm=reserved_rpm)
            except TypeError:
                nonprio_token_ready = prio_token_ready
        for s in active:
            if self._needs_polling(s, now):
                due = self._adapter_next_poll_at(s, now, active_in_play=active_in_play, probe_overhead=probe_overhead, **workload_extra)
                if due is not None:
                    s_prio = True if is_prio_fn is None else is_prio_fn(s, s.get("provider_match"), now)
                    tok = prio_token_ready if s_prio else nonprio_token_ready
                    eff_due = max(due, tok) if tok is not None else due
                    candidates.append(max(0.5 if tok is not None else 1.0, (eff_due - now).total_seconds()))
        stream_due = getattr(self.adapter, "next_stream_deadline", None)
        if stream_due is not None:
            due = stream_due(now)
            if due is not None:
                candidates.append(max(1.0, (due - now).total_seconds()))
        if prio_token_ready is not None:
            candidates.append(max(0.5, (prio_token_ready - now).total_seconds()))
        if self._rollover_detected_at is not None:
            candidates.append(ROLLOVER_READY_POLL_SECONDS)
        return max(0.5, min(15.0, min(candidates)))


def _connect_live_db(url, connect_fn=None):
    if connect_fn is not None:
        return connect_fn(url)
    from ..store import connect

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
        safe_log("live provider=none: no live provider is configured (V2_LIVE_PROVIDER)")
        return 2
    if name not in ADAPTERS:
        safe_log(f"live provider={name} outcome=unknown")
        return 2

    # 1. Generate ONE owner token & acquire lease#ingestor BEFORE connecting to PostgreSQL (0 RDS on dup!).
    owner = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    table_names = {t: environ[f"V2_LIVE_{t.upper()}_TABLE"] for t in ("state", "events", "stats")}
    store = store_factory(table_names) if store_factory is not None else DynamoStore(table_names)

    stop_requested = [False]

    def _on_signal(signum, frame):
        stop_requested[0] = True

    try:
        signal.signal(signal.SIGTERM, _on_signal)
        signal.signal(signal.SIGINT, _on_signal)
    except ValueError:
        pass  # non-main thread in tests

    # PL-49 / R1-P1-7 / R4-P2-1 / R4-P2-5 / R13-P2-2 (Upgrade #4): rollover-launched tasks (V2_LIVE_WAIT_ROLLOVER=1)
    # instantiate ScheduleGuard once BEFORE waiting so stale revisions abort immediately without signaling readiness
    # or acquiring the lease, signal rollover#ready with own task_def so the incumbent only accepts the expected revision,
    # wait boundedly with 0 RDS connections, sample acquired_now AFTER lease() succeeds, and emit true RolloverGapSeconds!
    region = environ.get("AWS_REGION", "us-east-2")
    schedule_name = environ.get("V2_LIVE_SCHEDULE_NAME", "")
    exposed = environ.get("V2_LIVE_EXPOSURE", "off") == "public"
    guard = None
    guard_built = False

    def _build_guard():
        nonlocal guard, guard_built
        if not guard_built:
            guard = (
                schedule_guard_factory(schedule_name)
                if schedule_guard_factory is not None
                else (ScheduleGuard(schedule_name, region=region, exposed=exposed, log=safe_log) if schedule_name else None)
            )
            guard_built = True
        return guard

    wait_rollover = environ.get("V2_LIVE_WAIT_ROLLOVER") == "1"
    own_td = None
    if wait_rollover:
        _build_guard()
        if guard is not None and hasattr(guard, "_initial_td_id"):
            own_td = guard._initial_td_id
        else:
            own_td = _ecs_task_definition_id()

    def _reset_guard_transient(g):
        if hasattr(g, "_last_check"):
            g._last_check = None
        if hasattr(g, "_consecutive_errors"):
            g._consecutive_errors = 0
        if hasattr(g, "_error_since"):
            g._error_since = None
        if hasattr(g, "_metadata_errors"):
            g._metadata_errors = 0

    def _guard_needs_td_confirm(g):
        return g is not None and bool(getattr(g, "schedule_name", True)) and hasattr(g, "last_observed_td_id")

    rollover_wait_s = max(0.0, float(environ.get("V2_LIVE_ROLLOVER_WAIT_SECONDS", "90"))) if wait_rollover else 0.0
    rollover_poll_s = max(0.02, float(environ.get("V2_LIVE_ROLLOVER_POLL_SECONDS", "2.0")))
    rollover_grace_s = max(0.0, float(environ.get("V2_LIVE_ROLLOVER_GRACE_SECONDS", str(ROLLOVER_GRACE_DEFAULT))))
    rollover_claim_ext_s = max(0.0, float(environ.get("V2_LIVE_ROLLOVER_CLAIM_EXTENSION_SECONDS", str(ROLLOVER_CLAIM_EXTENSION_SECONDS))))
    rollover_started = time.monotonic()
    lease_deadline = rollover_started + rollover_wait_s
    extended_for_claim = False
    ambiguous_claim = False
    confirmed_claimant = None
    rollover_guard_stop = None
    last_lease_err = None
    start_now = _now()
    acquired_now = start_now
    granted_lease_until = None
    leased = False

    def _maybe_extend_for_claim():
        """At lease_deadline, conditionally clear unclaimed sentinel; extend deadline (+75 s) if claimed or ambiguous (R6-P1-4 / R7-P1-4 / R15-R2-P2-C)."""
        nonlocal extended_for_claim, ambiguous_claim, confirmed_claimant, lease_deadline
        if extended_for_claim or rollover_claim_ext_s <= 0 or not hasattr(store, "clear_rollover_ready"):
            return False
        cleared = None
        clear_err = None
        try:
            cleared = store.clear_rollover_ready(owner, force=False)
        except TypeError:
            try:
                cleared = store.clear_rollover_ready(owner)
            except Exception as err:
                clear_err = err
        except Exception as err:
            clear_err = err
        if clear_err is not None:
            extended_for_claim = True
            ambiguous_claim = True
            confirmed_claimant = None
            lease_deadline = time.monotonic() + rollover_claim_ext_s
            safe_log(
                f"live owner={owner} outcome=rollover_claim_wait_extended reason=ambiguous_clear error={type(clear_err).__name__} extend_s={int(round(rollover_claim_ext_s))}"
            )
            return True
        if cleared is False and hasattr(store, "get_rollover_ready"):
            read_err = None
            try:
                cur_ready = store.get_rollover_ready()
            except Exception as err:
                cur_ready = None
                read_err = err
            if read_err is not None or (
                isinstance(cur_ready, dict) and cur_ready.get("ready_owner") == owner and cur_ready.get("claimed_by")
            ):
                extended_for_claim = True
                ambiguous_claim = read_err is not None
                confirmed_claimant = None if ambiguous_claim else cur_ready.get("claimed_by")
                lease_deadline = time.monotonic() + rollover_claim_ext_s
                inc = confirmed_claimant or "unknown"
                safe_log(
                    f"live owner={owner} outcome=rollover_claim_wait_extended incumbent={inc} extend_s={int(round(rollover_claim_ext_s))}"
                )
                return True
        return False

    def _release_post_lease_abort():
        nonlocal leased, last_lease_err
        leased = False
        rel_err = None
        try:
            try:
                store.release_lease(INGESTOR, owner, now=_now().timestamp())
            except TypeError:
                store.release_lease(INGESTOR, owner)
        except Exception as err:
            rel_err = err
        if rel_err is not None:
            confirmed_free = False
            if hasattr(store, "get_state"):
                try:
                    cur_lease = store.get_state(INGESTOR)
                except Exception:
                    confirmed_free = False
                else:
                    confirmed_free = not (
                        isinstance(cur_lease, dict)
                        and cur_lease.get("lease_owner") == owner
                        and float(cur_lease.get("lease_until") or 0) > _now().timestamp()
                    )
            if not confirmed_free:
                last_lease_err = rel_err
                safe_log(f"live owner={owner} outcome=rollover_lease_unresolved error={type(rel_err).__name__}")

    try:
        while not stop_requested[0]:
            start_now = _now()
            # R13-P2-2 / R14-P2-1 / R15-P2-1 / R15-P2-2 / R15-R2-P2-C:
            # - Abort wait_rollover immediately ONLY on confirmed stop reasons (task_def_changed, schedule_disabled, exposure_disabled).
            # - Treat transient startup check/metadata errors (schedule_check_failed, schedule_metadata_failed) as retryable
            #   within lease_deadline (resetting transient counters + _last_check = None) without signaling or leasing,
            #   routing lease_deadline timeout through conditional-clear / claimed-handoff extension if already claimed.
            # - When guard has a configured schedule_name and last_observed_td_id, require BOTH confirmed own_td AND
            #   own_td == guard.last_observed_td_id before signaling readiness or calling store.lease()!
            if wait_rollover and guard is not None:
                guard_reason = guard.check(start_now)
                if hasattr(guard, "_initial_td_id") and guard._initial_td_id:
                    own_td = guard._initial_td_id
                if guard_reason in _CONFIRMED_ROLLOVER_STOP_REASONS:
                    rollover_guard_stop = guard_reason
                    safe_log(f"live owner={owner} outcome=rollover_aborted reason={guard_reason}")
                    break
                if guard_reason:
                    _reset_guard_transient(guard)
                    if time.monotonic() >= lease_deadline:
                        if _maybe_extend_for_claim():
                            time.sleep(min(rollover_poll_s, max(0.0, lease_deadline - time.monotonic())))
                            continue
                        break
                    time.sleep(min(rollover_poll_s, max(0.0, lease_deadline - time.monotonic())))
                    continue
                if _guard_needs_td_confirm(guard):
                    obs_td = guard.last_observed_td_id
                    if own_td and obs_td and own_td != obs_td:
                        rollover_guard_stop = "task_def_changed"
                        safe_log(f"live owner={owner} outcome=rollover_aborted reason=task_def_changed")
                        break
                    if not own_td or not obs_td:
                        if hasattr(guard, "_last_check"):
                            guard._last_check = None
                        if time.monotonic() >= lease_deadline:
                            if _maybe_extend_for_claim():
                                time.sleep(min(rollover_poll_s, max(0.0, lease_deadline - time.monotonic())))
                                continue
                            break
                        time.sleep(min(rollover_poll_s, max(0.0, lease_deadline - time.monotonic())))
                        continue
            # R5-P2-2 / R9-P1-3 / R10-P2-1 / R13-P2-2: cap logical valid_until to min(ROLLOVER_READY_TTL_SECONDS, rem_wait) in
            # BOTH initial and extended heartbeat phases (with integer TTL expires_at = ceil(valid_until)) and stamp ready_task_def!
            if wait_rollover:
                rem_wait = lease_deadline - time.monotonic()
                if rem_wait > 0:
                    valid_until = start_now.timestamp() + min(ROLLOVER_READY_TTL_SECONDS, rem_wait)
                    exp_at = int(math.ceil(valid_until))
                    if not extended_for_claim and hasattr(store, "signal_rollover_ready"):
                        try:
                            try:
                                store.signal_rollover_ready(
                                    owner,
                                    now=start_now.timestamp(),
                                    expires_at=exp_at,
                                    valid_until=valid_until,
                                    task_def=own_td,
                                )
                            except TypeError:
                                try:
                                    store.signal_rollover_ready(
                                        owner,
                                        now=start_now.timestamp(),
                                        expires_at=exp_at,
                                        valid_until=valid_until,
                                    )
                                except TypeError:
                                    store.signal_rollover_ready(
                                        owner,
                                        now=start_now.timestamp(),
                                        expires_at=valid_until,
                                    )
                        except Exception as err:
                            safe_log(f"live owner={owner} outcome=rollover_ready_signal_error error={type(err).__name__}")
                    elif extended_for_claim and not ambiguous_claim and confirmed_claimant and hasattr(store, "refresh_rollover_claim"):
                        try:
                            try:
                                store.refresh_rollover_claim(
                                    owner,
                                    confirmed_claimant,
                                    now=start_now.timestamp(),
                                    expires_at=exp_at,
                                    valid_until=valid_until,
                                )
                            except TypeError:
                                store.refresh_rollover_claim(
                                    owner,
                                    confirmed_claimant,
                                    now=start_now.timestamp(),
                                    expires_at=exp_at,
                                )
                        except Exception as err:
                            safe_log(f"live owner={owner} outcome=rollover_claim_refresh_error error={type(err).__name__}")
            lease_until_req = (start_now + LEASE).timestamp()
            if wait_rollover:
                # R7-P1-4(c) / R8-P1-6 / R10-P1-5: transient store error on lease() records last_lease_err; an ordinary
                # wait-loop False (e.g. TransactionConflictException) MUST NOT erase last_lease_err!
                try:
                    got_lease = bool(store.lease(INGESTOR, owner, lease_until_req, start_now.timestamp()))
                except Exception as err:
                    last_lease_err = err
                    safe_log(f"live owner={owner} outcome=rollover_lease_error error={type(err).__name__}")
                    got_lease = False
            else:
                got_lease = bool(store.lease(INGESTOR, owner, lease_until_req, start_now.timestamp()))
            if got_lease:
                acquired_now = _now()
                granted_lease_until = lease_until_req
                leased = True
                ambiguous_claim = False
                last_lease_err = None
                break
            if not wait_rollover:
                break
            if time.monotonic() >= lease_deadline:
                if _maybe_extend_for_claim():
                    time.sleep(min(rollover_poll_s, max(0.0, lease_deadline - time.monotonic())))
                    continue
                break
            time.sleep(min(rollover_poll_s, max(0.0, lease_deadline - time.monotonic())))
        # R8-P1-6 / R9-P1-4: if rollover wait ended after a store.lease() error (e.g. lost ACK on final attempt),
        # confirm ownership via retry_conflict=True lease() AND consistent get_state(INGESTOR) on BOTH False and error
        # (so TransactionConflictException returning False never silently exits 0 while owning lease#ingestor!),
        # and on SIGTERM clear last_lease_err ONLY when release_lease() succeeds or get_state() confirms non-ownership!
        if wait_rollover and not leased and last_lease_err is not None:
            abort_wait = stop_requested[0] or bool(rollover_guard_stop)
            if not abort_wait:
                confirm_now = _now()
                confirm_until = (confirm_now + LEASE).timestamp()
                confirm_err = None
                confirm_ok = False
                try:
                    try:
                        confirm_ok = bool(
                            store.lease(INGESTOR, owner, confirm_until, confirm_now.timestamp(), retry_conflict=True)
                        )
                    except TypeError:
                        confirm_ok = bool(store.lease(INGESTOR, owner, confirm_until, confirm_now.timestamp()))
                except Exception as err:
                    confirm_err = err
                    confirm_ok = False
                if confirm_ok:
                    acquired_now = _now()
                    granted_lease_until = confirm_until
                    leased = True
                    ambiguous_claim = False
                    last_lease_err = None
                else:
                    if hasattr(store, "get_state"):
                        try:
                            cur_lease = store.get_state(INGESTOR)
                        except Exception as err:
                            confirm_err = confirm_err or err
                        else:
                            if (
                                isinstance(cur_lease, dict)
                                and cur_lease.get("lease_owner") == owner
                                and float(cur_lease.get("lease_until") or 0) > _now().timestamp()
                            ):
                                acquired_now = _now()
                                granted_lease_until = float(cur_lease.get("lease_until") or 0)
                                leased = True
                                ambiguous_claim = False
                                last_lease_err = None
                            else:
                                last_lease_err = None
                    elif confirm_err is None:
                        last_lease_err = None
            if not leased and last_lease_err is not None:
                released_cleanly = False
                try:
                    try:
                        store.release_lease(INGESTOR, owner, now=_now().timestamp())
                    except TypeError:
                        store.release_lease(INGESTOR, owner)
                    released_cleanly = True
                except Exception:
                    released_cleanly = False
                if abort_wait:
                    if released_cleanly:
                        last_lease_err = None
                    elif hasattr(store, "get_state"):
                        try:
                            cur_lease = store.get_state(INGESTOR)
                        except Exception:
                            pass
                        else:
                            if not (
                                isinstance(cur_lease, dict)
                                and cur_lease.get("lease_owner") == owner
                                and float(cur_lease.get("lease_until") or 0) > _now().timestamp()
                            ):
                                last_lease_err = None
                if not leased and last_lease_err is not None:
                    safe_log(
                        f"live owner={owner} outcome=rollover_lease_unresolved error={type(last_lease_err).__name__}"
                    )
        # R15-P2-1 / R15-R2-P2-B: immediately AFTER store.lease() succeeds in wait_rollover, force a fresh guard recheck
        # (guarded by ownership cleanup in finally if guard.check() raises, resampling stop_requested[0] immediately after
        # guard.check(), and verifying actual granted_lease_until > _now()) before clearing readiness or starting DB init!
        if wait_rollover and leased and guard is not None and getattr(guard, "schedule_name", True):
            # PL-59: Compute post_lease_deadline fresh from the newly granted lease lifetime rather than clipping
            # against the already-elapsed pre-lease wait deadline (monotonically preserving a 5 s pre-expiry margin).
            if granted_lease_until is not None:
                rem_lease_s = max(0.0, granted_lease_until - _now().timestamp())
                post_budget_s = min(LEASE_RENEW_INTERVAL, max(0.0, rem_lease_s - 5.0))
            else:
                post_budget_s = LEASE_RENEW_INTERVAL
            post_lease_deadline = time.monotonic() + max(0.0, post_budget_s)
            post_lease_confirmed = False
            try:
                while True:
                    if stop_requested[0]:
                        rollover_guard_stop = "signal"
                        break
                    if granted_lease_until is not None and _now().timestamp() >= granted_lease_until:
                        rollover_guard_stop = "rollover_post_lease_expired"
                        safe_log(f"live owner={owner} outcome=rollover_aborted_post_lease reason={rollover_guard_stop}")
                        break
                    if hasattr(guard, "_last_check"):
                        guard._last_check = None
                    post_reason = guard.check(_now())
                    if stop_requested[0]:
                        rollover_guard_stop = "signal"
                        break
                    if granted_lease_until is not None and _now().timestamp() >= granted_lease_until:
                        rollover_guard_stop = "rollover_post_lease_expired"
                        safe_log(f"live owner={owner} outcome=rollover_aborted_post_lease reason={rollover_guard_stop}")
                        break
                    if hasattr(guard, "_initial_td_id") and guard._initial_td_id:
                        own_td = guard._initial_td_id
                    if post_reason in _CONFIRMED_ROLLOVER_STOP_REASONS:
                        rollover_guard_stop = post_reason
                        safe_log(f"live owner={owner} outcome=rollover_aborted_post_lease reason={post_reason}")
                        break
                    fresh_ok = getattr(guard, "_last_check_fresh", True)
                    if not post_reason and fresh_ok:
                        if _guard_needs_td_confirm(guard):
                            obs_td = guard.last_observed_td_id
                            if own_td and obs_td and own_td == obs_td:
                                post_lease_confirmed = True
                                break
                            if own_td and obs_td and own_td != obs_td:
                                rollover_guard_stop = "task_def_changed"
                                safe_log(f"live owner={owner} outcome=rollover_aborted_post_lease reason=task_def_changed")
                                break
                        else:
                            post_lease_confirmed = True
                            break
                    if post_reason:
                        _reset_guard_transient(guard)
                    if time.monotonic() >= post_lease_deadline:
                        rollover_guard_stop = post_reason or "rollover_post_lease_unconfirmed"
                        safe_log(f"live owner={owner} outcome=rollover_aborted_post_lease reason={rollover_guard_stop}")
                        break
                    time.sleep(min(rollover_poll_s, max(0.0, post_lease_deadline - time.monotonic())))
            finally:
                if leased and not post_lease_confirmed:
                    _release_post_lease_abort()
    finally:
        # R7-P1-4(c) / R13-P2-2: only run force=True cleanup when leased, stop_requested, guard-aborted, or cleanly resolved!
        if wait_rollover and hasattr(store, "clear_rollover_ready") and (leased or stop_requested[0] or rollover_guard_stop or not ambiguous_claim):
            try:
                store.clear_rollover_ready(owner, force=True)
            except TypeError:
                try:
                    store.clear_rollover_ready(owner)
                except Exception:
                    pass
            except Exception:
                pass
    if not leased:
        if wait_rollover and last_lease_err is not None:
            return 1
        if wait_rollover and rollover_guard_stop:
            return 0
        if wait_rollover and not stop_requested[0]:
            safe_log(f"live owner={owner} outcome=rollover_wait_timeout waited_s={int(time.monotonic() - rollover_started)}")
        safe_log(f"live owner={owner} outcome=another-ingestor-runs")
        return 0
    if wait_rollover:
        # R3-P2-5b / R4-P2-5: inspect atomic prior lease returned by lease() (ReturnValues="ALL_OLD"),
        # require explicit prior.get("lease_until") == 0 (no default), and use post-acquire acquired_now!
        prior = getattr(store, "last_prior_lease", None)
        prev_released_at = None
        if isinstance(prior, dict) and prior.get("lease_until") == 0:
            rel = prior.get("released_at")
            if isinstance(rel, (int, float)) and rel > 0:
                prev_released_at = float(rel)
        if prev_released_at is not None and acquired_now.timestamp() >= prev_released_at:
            gap_s = max(0.0, acquired_now.timestamp() - prev_released_at)
            safe_log(f"live owner={owner} outcome=rollover_acquired gap_s={gap_s:.2f}")
            _emit_live_emf(
                {"RolloverGapSeconds": (round(gap_s, 3), "Seconds")},
                acquired_now,
                log=safe_log,
                env=environ,
            )
        else:
            safe_log(f"live owner={owner} outcome=rollover_acquired gap_s=unknown")

    adapter = None
    conn = None
    ingestor = None
    publisher = None
    exit_code = 0
    disconnect_since = None
    store_err_since = None
    lease_needs_reconfirm = False
    try:
        from botocore.exceptions import BotoCoreError, ClientError

        _BOTO_ERRORS = (ClientError, BotoCoreError)
    except ImportError:
        _BOTO_ERRORS = ()

    try:
        # Place ALL initialization (guard, publisher, adapter env parsing, initial DB connect) inside
        # try/finally so lease#ingestor is ALWAYS released on startup failure (P2-01, P2-09)!
        # R13-P2-2: reuse guard instantiated before wait_rollover when wait_rollover=True (zero duplicate factory calls).
        guard = _build_guard()

        def _on_broadcast_published(match, committed_at, broadcast_at):
            if committed_at is not None and broadcast_at is not None:
                b_ms = max(0, round((broadcast_at - committed_at).total_seconds() * 1000))
                _emit_live_emf({"CommitToBroadcastMs": (b_ms, "Milliseconds")}, broadcast_at, log=safe_log, env=environ)

        if publisher_factory is not None:
            publisher = publisher_factory()
        elif exposed and environ.get("V2_LIVE_EVENTS_HTTP"):
            publisher = AppSyncPublisher(
                environ["V2_LIVE_EVENTS_HTTP"],
                region,
                log=safe_log,
                async_mode=True,
                on_published=_on_broadcast_published,
                should_stop=lambda: stop_requested[0] or (ingestor is not None and bool(ingestor.stop_reason)),
            )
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
                ("V2_LIVE_STREAM", "stream_mode"),
            ):
                if env_key in environ and environ[env_key] != "":
                    adapter_env_kwargs[kw_name] = environ[env_key]
        adapter = ReplayAdapter(args.replay) if args.replay else ADAPTERS[name](stop=lambda: stop_requested[0], **adapter_env_kwargs)
        if args.once and not args.replay and name == "pitchapi" and hasattr(adapter, "stream_mode"):
            adapter.stream_mode = "off"  # one round must receive its snapshot before it exits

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
                            log=safe_log,
                            owner=owner,
                            schedule_guard=guard,
                            stop=lambda: stop_requested[0],
                            rollover_grace_seconds=rollover_grace_s,
                        )
                        ingestor._has_ingestor_lease = True
                        ingestor._last_lease_at = None if lease_needs_reconfirm else acquired_now
                    else:
                        ingestor.set_conn(conn)
                busy = ingestor.step()
                disconnect_since = None
                store_err_since = None
                lease_needs_reconfirm = False
                if not ingestor.stop_reason and not args.once and not (args.until_idle and not busy):
                    # Between rounds, stream frames and completed fetches are applied as they arrive (PL-43);
                    # a stream that ends or fails starts the next round at once.
                    ingestor.idle(ingestor.next_sleep_seconds(args.interval), stop=lambda: stop_requested[0])
            except AuthFailedError as err:
                safe_log(f"live owner={owner} outcome=auth_failed code={err.code}")
                exit_code = 3
                break
            except LeaseLostError:
                stop_requested[0] = True
                if ingestor is not None:
                    ingestor.stop_reason = "lease_lost"
                safe_log(f"live owner={owner} outcome=lease_lost")
                exit_code = 0
                break
            except psycopg.errors.QueryCanceled as err:
                # 5s statement_timeout cancels only the slow query; preserve healthy DB connection (Fable P0-1)!
                safe_log(f"live owner={owner} outcome=db_query_timeout error={type(err).__name__}")
                if conn is not None and getattr(conn, "closed", False):
                    conn = None
                time.sleep(min(2.0, args.interval))
                continue
            except _BOTO_ERRORS as err:
                # Claude P2-2 + PL-48 (P2-4): pause open SSE streams & clear caches before backing off on transient DynamoDB errors!
                now_mono = time.monotonic()
                if store_err_since is None:
                    store_err_since = now_mono
                elapsed = now_mono - store_err_since
                err_code = getattr(err, "response", {}).get("Error", {}).get("Code") if hasattr(err, "response") else type(err).__name__
                safe_log(f"live owner={owner} outcome=store_transient_error code={err_code} elapsed_s={int(elapsed)}")
                if adapter is not None and hasattr(adapter, "pause_streams"):
                    adapter.pause_streams(reason="store_unavailable")
                    if getattr(adapter, "auth_failed", False):
                        exit_code = 3
                        break
                if ingestor is not None:
                    ingestor._clear_caches()
                if elapsed >= DB_RECONNECT_MAX_SECONDS:
                    safe_log(f"live owner={owner} outcome=ddb_unavailable_exhausted code={err_code} elapsed_s={int(elapsed)}")
                    exit_code = 1
                    break
                rn_store = _now()
                if ingestor is not None:
                    if ingestor._should_stop(rn_store):
                        stop_requested[0] = True
                        safe_log(f"live owner={owner} outcome=stopped reason={ingestor.stop_reason}")
                        exit_code = 0
                        break
                elif guard is not None and guard.check(rn_store):
                    stop_requested[0] = True
                    safe_log(f"live owner={owner} outcome=stopped reason=schedule_guard")
                    exit_code = 0
                    break
                time.sleep(min(5.0, max(1.0, args.interval)))
                continue
            except (psycopg.OperationalError, psycopg.InterfaceError) as err:
                now_mono = time.monotonic()
                if disconnect_since is None:
                    disconnect_since = now_mono
                elapsed = now_mono - disconnect_since
                if elapsed >= DB_RECONNECT_MAX_SECONDS:
                    safe_log(f"live owner={owner} outcome=db_reconnect_exhausted error={type(err).__name__}")
                    exit_code = 1
                    break
                safe_log(f"live owner={owner} outcome=db_reconnecting elapsed_s={int(elapsed)}")
                if adapter is not None and hasattr(adapter, "pause_streams"):
                    adapter.pause_streams(reason="db_unavailable")
                    if getattr(adapter, "auth_failed", False):
                        exit_code = 3
                        break
                try:
                    if conn is not None:
                        conn.close()
                except Exception:
                    pass
                conn = None
                # Keep lease alive during transient DB outage!
                # R6-P2-3: bound simultaneous DynamoDB blip inside PG reconnect instead of crashing at elapsed=0!
                rn = _now()
                try:
                    try:
                        renewed = store.lease(INGESTOR, owner, (rn + LEASE).timestamp(), rn.timestamp(), retry_conflict=True)
                    except TypeError:
                        renewed = store.lease(INGESTOR, owner, (rn + LEASE).timestamp(), rn.timestamp())
                except _BOTO_ERRORS as store_err:
                    if store_err_since is None:
                        store_err_since = now_mono
                    store_elapsed = now_mono - store_err_since
                    err_code = getattr(store_err, "response", {}).get("Error", {}).get("Code") if hasattr(store_err, "response") else type(store_err).__name__
                    safe_log(f"live owner={owner} outcome=store_transient_error code={err_code} elapsed_s={int(store_elapsed)}")
                    lease_needs_reconfirm = True
                    if ingestor is not None:
                        ingestor._clear_caches()
                        ingestor._last_lease_at = None
                    if store_elapsed >= DB_RECONNECT_MAX_SECONDS:
                        safe_log(f"live owner={owner} outcome=ddb_unavailable_exhausted code={err_code} elapsed_s={int(store_elapsed)}")
                        exit_code = 1
                        break
                else:
                    store_err_since = None
                    lease_needs_reconfirm = False
                    if not renewed:
                        stop_requested[0] = True
                        if ingestor is not None:
                            ingestor.stop_reason = "lease_lost"
                        safe_log(f"live owner={owner} outcome=lease_lost")
                        exit_code = 0
                        break
                    if ingestor is not None:
                        ingestor._last_lease_at = rn
                if ingestor is not None:
                    if ingestor._should_stop(rn):
                        stop_requested[0] = True
                        safe_log(f"live owner={owner} outcome=stopped reason={ingestor.stop_reason}")
                        exit_code = 0
                        break
                elif guard is not None and guard.check(rn):
                    stop_requested[0] = True
                    safe_log(f"live owner={owner} outcome=stopped reason=schedule_guard")
                    exit_code = 0
                    break
                time.sleep(min(10.0, max(2.0, elapsed / 4.0)))
                continue

            if ingestor.stop_reason:
                safe_log(f"live owner={owner} outcome=stopped reason={ingestor.stop_reason}")
                break
            if args.once or (args.until_idle and not busy):
                safe_log(f"live owner={owner} outcome=stopped")
                break
    finally:
        if publisher is not None and hasattr(publisher, "close"):
            try:
                publisher.close(timeout=1.5)
            except Exception:
                pass
        if adapter is not None:
            try:
                adapter.close()
            except Exception:
                pass
        # PL-48 (P2-4): if a 401/auth refusal was observed while draining during close(), propagate exit code 3!
        if exit_code == 0 and getattr(adapter, "auth_failed", False):
            exit_code = 3
        # Astra P1-03: hold lease#ingestor (up to 60s TTL) if an account quota embargo could NOT be persisted to DynamoDB!
        if getattr(adapter, "has_unpersisted_embargo", False):
            safe_log(f"live owner={owner} outcome=quota_embargo_unpersisted")
        else:
            if ingestor is not None:
                ingestor.release_match_leases()
            release_err = None
            try:
                try:
                    store.release_lease(INGESTOR, owner, now=_now().timestamp())
                except TypeError:
                    store.release_lease(INGESTOR, owner)
            except Exception as err:
                release_err = err
            if release_err is not None:
                # R10-P1-6: never silently exit 0 while still owning lease#ingestor if final release_lease() failed!
                confirmed_free = False
                if hasattr(store, "get_state"):
                    try:
                        cur_lease = store.get_state(INGESTOR)
                    except Exception:
                        confirmed_free = False
                    else:
                        confirmed_free = not (
                            isinstance(cur_lease, dict)
                            and cur_lease.get("lease_owner") == owner
                            and float(cur_lease.get("lease_until") or 0) > _now().timestamp()
                        )
                if not confirmed_free:
                    safe_log(
                        f"live owner={owner} outcome=lease_release_unresolved error={type(release_err).__name__}"
                    )
                    if exit_code == 0:
                        exit_code = 1
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
