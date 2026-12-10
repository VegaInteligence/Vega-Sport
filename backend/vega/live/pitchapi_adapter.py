"""PitchAPI Live Data adapter (GET /v1/matches/{id}/live, GH #348 / VI-191).

Implements:
- Zero-HTTP 3-branch PostgreSQL discovery (upcoming PitchAPI + watched in_play + unwatched Opta in_play)
  and tracked-match refresh by internal match_id (including competition eligibility & current-season flag);
- Strict Draft-2020-12-tolerant LiveSnapshot normalizer (nullable $refs, neutral-venue/Opta reversal &
  unverifiable-orientation guard, score-backed penalty classification with unclassified hint, two-tier
  own-goal polarity guard, event-only period inference, identifiable-player dismissal dedup, per-field
  team stats parsing with key type check, strict boolean live/stale checks, zero ratings);
- Non-blocking wave-by-wave RPM scheduler, restart-safe 10s per-match floor, bounded 4-worker HTTP pool,
  durable DynamoDB Free-tier UTC-day counter + account-wide monotonic embargo (`quota#account`), and
  windowed current-season circuit breakers;
- Each completed REST result handed to the ingestor at once (`on_result`), not at the end of the round (PL-31);
- The push stream GET /v1/matches/{id}/live/stream (Pro plan, GH #360 / VI-192) as the preferred upstream of
  eligible matches, with REST as the fallback (FAILURE_MODES.md PL-31..PL-46): `sync_streams` opens and closes
  streams on the main thread through the same admission as polls; `service_streams` turns what the reader threads
  delivered into snapshots in arrival order. V2_LIVE_STREAM=off keeps the REST-only behaviour.
"""

from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait as wait_futures
from datetime import datetime, timedelta, timezone
import hashlib
import inspect
import math
import os
import re
import threading
import time

import psycopg

from .. import normalize as vega_normalize
from .. import power as _power_mod
from .. import scope
from ..normalize import NormalizationError
from ..pitchapi import STREAM_READ_TIMEOUT, PitchClient, PitchError
from ..sources import normalize as normalize_name
from . import link
from .model import Event, Fixture, LiveAdapter, LiveError, Snapshot, TeamStats
from .store import safe_log
from .stream import StreamMailbox, StreamSlot, run_stream

_UNSET = object()

MIN_POLL_FLOOR_SECONDS = 10.0
DEFAULT_POLL_INTERVAL = 10.0
DEFAULT_MAX_RPM = 50
DEFAULT_DAILY_BUDGET = 4000
DEFAULT_QUOTA_RESERVE = 3000
MAX_POOL_WORKERS = 4
ROUND_FETCH_BUDGET_SECONDS = 20.0
RECOVER_AFTER_429 = timedelta(minutes=10)
SKIP_MATCH_TTL = timedelta(minutes=60)
PLAN_BREAKER_WINDOW = timedelta(minutes=15)
PLAN_BREAKER_TTL = timedelta(minutes=15)
PLAN_HEALTHY_SUPPRESS_WINDOW = timedelta(seconds=60)
ERROR_BREAKER_TTL = timedelta(seconds=60)
PROVISIONAL_FINISH_WAIT = timedelta(minutes=3)
MAX_STAGING_POLL_SPAN = timedelta(hours=10, minutes=30)
DETAIL_HOT_TTL_SECONDS = 90.0
SCORE_WARM_CADENCE = 35.0
SCORE_COLD_CADENCE = 75.0
SCORE_WARM_STRETCH_CAP = 90.0
SCORE_COLD_STRETCH_CAP = 180.0
EVENT_BURST_SECONDS = 180.0
EVENT_BURST_CADENCE = 15.0
HT_DEADZONE_SECONDS = 720.0
HT_RECLAIM_WINDOW_END = 1080.0
OVERLOAD_TARGET_RATIO = 0.92

# Push stream (FAILURE_MODES.md PL-31..PL-46).
STREAM_MODES = ("auto", "off")
MAX_STREAMS = 8  # an account holds eight streams at once; a ninth is refused with 429
# Real-time (monotonic) network deadlines: an open answering, then its first frame.
STREAM_OPEN_SECONDS = 12.0
STREAM_FIRST_FRAME_SECONDS = 10.0
STREAM_LEASE_CHECK_INTERVAL = timedelta(seconds=30)
STREAM_QUIET_CONFIRMATION = timedelta(seconds=120)
STREAM_OPEN_RECOVERY = timedelta(minutes=1)
MAX_STREAM_OPEN_RECOVERY = timedelta(minutes=30)
STREAM_HEALTHY_AFTER = timedelta(seconds=60)
STREAM_BACKOFF_BASE = 10.0
STREAM_BACKOFF_CAP = 120.0
STREAM_RATE_LIMIT_DEFAULT = 30.0
STREAM_UNSUPPORTED_TTL = timedelta(hours=6)
STREAM_MATCH_BAN = timedelta(minutes=60)
STREAM_INCOMPLETE_BAN = timedelta(minutes=10)
STREAM_LOST_GRACE = 5.0  # seconds past the client's read timeout before the main thread closes a silent stream
STREAM_JOIN_SECONDS = 2.0
STREAM_PREWARM_SECONDS = 45.0
STREAM_PREWARM_POST_KICKOFF_SECONDS = 180.0
STREAM_PREEMPT_HOLD_SECONDS = 120.0
STREAM_PREEMPT_COOLDOWN_SECONDS = 60.0
STREAM_MAX_RETRY_AFTER = 86400.0
STREAM_BREAKER_WINDOW = timedelta(minutes=5)
STREAM_BREAKER_TTL = timedelta(minutes=5)
STREAM_FAST_DROP_THRESHOLD = 10
STREAM_FAST_DROP_LIFETIME = timedelta(seconds=30)
STREAM_CONSEC_ERROR_THRESHOLD = 5
_ELITE_COMPETITION_KEYS = frozenset(("l_0bfbkO", "l_38d9HA", "l_2WZ2tt"))
_BIG_FIVE_COUNTRIES = frozenset(("ENG", "ESP", "ITA", "GER", "DEU", "FRA"))
_POWER_TIERS = getattr(_power_mod, "TIERS", {})
_WOMEN_COMPETITION_KEYS = getattr(_power_mod, "WOMEN", frozenset())
STREAM_REQUIRED_KEYS = (
    "match_id", "status", "live", "score_home", "score_away", "home_team", "away_team",
    "events", "stats", "fetched_at", "age_seconds", "stale",
)


def _same_match_content(first, second):
    """Compare normalized match data independently of freshness timestamps and ledger bookkeeping."""
    fields = (
        "status",
        "is_suspended",
        "status_reason",
        "minute",
        "minute_added",
        "period",
        "home_score",
        "away_score",
        "home_penalty_score",
        "away_penalty_score",
        "events",
        "stats",
    )
    return first is not None and all(getattr(first, name) == getattr(second, name) for name in fields)


def _is_incomplete_rotation_dest(state):
    return bool(
        state.get("staging") is True
        and state.get("rotation_source")
        and not state.get("staging_backup_key")
        and (state.get("rotation_pending") is True or int(state.get("revision", 0) or 0) == 0)
    )

DISCOVERY_SQL = """
WITH candidates AS (
  SELECT m.id, m.competition_season_id, m.kickoff_at, m.home_team_id, m.away_team_id, m.source, m.is_neutral, m.status::text AS core_status
  FROM core.matches m
  WHERE m.status = 'not_started'
    AND m.kickoff_at BETWEEN %(start)s AND %(end)s
    AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL
  UNION
  SELECT m.id, m.competition_season_id, coalesce(m.kickoff_at, w.kickoff_at) AS kickoff_at,
         m.home_team_id, m.away_team_id, m.source, m.is_neutral, m.status::text AS core_status
  FROM ops.match_watch w
  JOIN core.matches m ON m.id = w.match_id
  WHERE w.kickoff_at BETWEEN %(start)s AND %(end)s
    AND w.state IN ('scheduled', 'waiting_final')
    AND m.status IN ('in_play', 'suspended')
    AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL
  UNION
  SELECT m.id, m.competition_season_id, m.kickoff_at, m.home_team_id, m.away_team_id, m.source, m.is_neutral, m.status::text AS core_status
  FROM core.competition_seasons cs
  JOIN core.matches m
    ON m.competition_season_id = cs.id
   AND m.kickoff_at BETWEEN %(start)s AND %(end)s
  WHERE cs.is_current = true
    AND cs.archive_key IS NULL AND cs.cup_key IS NULL
    AND m.status IN ('in_play', 'suspended')
    AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL
)
SELECT c.id, pm.provider_key, c.kickoff_at,
       ht.name, awt.name,
       coalesce(ht.merged_into, c.home_team_id) AS home_canon_id,
       coalesce(awt.merged_into, c.away_team_id) AS away_canon_id,
       hk.provider_key, ak.provider_key,
       c.source::text, coalesce(c.is_neutral, false),
       coalesce(cs.is_current, false) AS is_current_season,
       c.core_status,
       comp.tier, comp.kind::text, comp.country_code, pc.provider_key
FROM candidates c
JOIN core.competition_seasons cs
  ON cs.id = c.competition_season_id
 AND cs.archive_key IS NULL AND cs.cup_key IS NULL
JOIN core.competitions comp
  ON comp.id = cs.competition_id
JOIN core.provider_ids pm
  ON pm.entity_type = 'match' AND pm.provider = 'pitchapi'
 AND pm.entity_id = c.id AND pm.is_current
JOIN core.provider_ids pc
  ON pc.entity_type = 'competition' AND pc.provider = 'pitchapi'
 AND pc.entity_id = cs.competition_id AND pc.is_current
JOIN core.teams ht ON ht.id = c.home_team_id
JOIN core.teams awt ON awt.id = c.away_team_id
LEFT JOIN core.provider_ids hk
  ON hk.entity_type = 'team' AND hk.provider = 'pitchapi'
 AND hk.entity_id = coalesce(ht.merged_into, c.home_team_id) AND hk.is_current
LEFT JOIN core.provider_ids ak
  ON ak.entity_type = 'team' AND ak.provider = 'pitchapi'
 AND ak.entity_id = coalesce(awt.merged_into, c.away_team_id) AND ak.is_current
WHERE NOT (pc.provider_key = ANY(%(removed)s::text[]))
  AND c.kickoff_at IS NOT NULL
ORDER BY c.kickoff_at, c.id
"""

REFRESH_TRACKED_SQL = """
SELECT m.id,
       pm.provider_key,
       m.status::text,
       m.kickoff_at,
       coalesce(ht.merged_into, m.home_team_id) AS home_canon_id,
       coalesce(awt.merged_into, m.away_team_id) AS away_canon_id,
       m.source::text,
       coalesce(m.is_neutral, false),
       coalesce(cs.is_current, false) AS is_current_season,
       (cs.archive_key IS NULL
        AND cs.cup_key IS NULL
        AND pc.provider_key IS NOT NULL
        AND NOT (pc.provider_key = ANY(%(removed)s::text[]))) AS eligible,
       comp.tier,
       comp.kind::text,
       comp.country_code,
       pc.provider_key
FROM core.matches m
LEFT JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
LEFT JOIN core.competitions comp ON comp.id = cs.competition_id
LEFT JOIN core.provider_ids pc
  ON pc.entity_type = 'competition' AND pc.provider = 'pitchapi'
 AND pc.entity_id = cs.competition_id AND pc.is_current
LEFT JOIN core.provider_ids pm
  ON pm.entity_type = 'match' AND pm.provider = 'pitchapi'
 AND pm.entity_id = m.id AND pm.is_current
LEFT JOIN core.teams ht ON ht.id = m.home_team_id
LEFT JOIN core.teams awt ON awt.id = m.away_team_id
WHERE m.id = ANY(%(ids)s::int[])
"""

_HALF_TIME_MARKERS = frozenset(("HT", "HALF_TIME", "BREAK", "BT"))
_ET_HALF_TIME_MARKERS = frozenset(("ET_HT", "HT_ET", "EXTRA_TIME_HT", "ET_BREAK"))
_IN_PLAY_PERIODS = {
    "1H": "first_half",
    "FIRST_HALF": "first_half",
    "1ST_HALF": "first_half",
    "2H": "second_half",
    "SECOND_HALF": "second_half",
    "2ND_HALF": "second_half",
    "ET": "extra_time",
    "ET1": "extra_time",
    "ET2": "extra_time",
    "1ET": "extra_time",
    "2ET": "extra_time",
    "EXTRA_TIME": "extra_time",
    "AET": "extra_time",
    "PEN": "penalties",
    "PENALTIES": "penalties",
    "SHOOTOUT": "penalties",
    "PK": "penalties",
}
_FINISHED_PERIODS = {
    "FT": "second_half",
    "FULL_TIME": "second_half",
    "AET": "extra_time",
    "ET": "extra_time",
    "EXTRA_TIME": "extra_time",
    "PEN": "penalties",
    "PENALTIES": "penalties",
    "SHOOTOUT": "penalties",
    "PK": "penalties",
}
# Note: "suspended" is intentionally non-terminal (mapped to in_play with period=None so resumed matches keep polling).
_ABANDONED_STATUSES = frozenset(("abandoned", "postponed", "canceled", "cancelled", "awarded"))
_STAT_ALLOWLIST = {
    "BallPossesion": "possession_pct",
    "BallPossession": "possession_pct",
    "possession_pct": "possession_pct",
    "expected_goals": "xg",
    "xg": "xg",
    "total_shots": "total_shots",
    "ShotsOnTarget": "shots_on_target",
    "shots_on_target": "shots_on_target",
    "ShotsOffTarget": "shots_off_target",
    "shots_off_target": "shots_off_target",
    "blocked_shots": "blocked_shots",
    "shots_inside_box": "shots_inside_box",
    "big_chance": "big_chances",
    "big_chances": "big_chances",
    "keeper_saves": "keeper_saves",
    "saves": "keeper_saves",
    "Offsides": "offsides",
    "offsides": "offsides",
    "passes": "passes",
    "accurate_passes": "accurate_passes",
    "corners": "corners",
    "fouls": "fouls",
    "yellow_cards": "yellow_cards",
    "red_cards": "red_cards",
}
_PASS_COUNT_STATS = frozenset(("passes", "accurate_passes"))
_MISS_PENALTY_RE = re.compile(r"\b(missed|saved|penalty_missed|blocked)\b", re.IGNORECASE)
_SHOOTOUT_DETAIL_RE = re.compile(r"\b(shootout|shoot-out|penalty_shootout|penalties)\b", re.IGNORECASE)


class AuthFailedError(RuntimeError):
    """Raised on 401 UNAUTHORIZED or 401/403 SUBSCRIPTION_SUSPENDED so the ingestor releases lease and exits non-zero."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _now_utc():
    return datetime.now(timezone.utc)


def _strict_int(value, name, *, lo=0):
    if isinstance(value, bool):
        raise ValueError(f"invalid {name}: {value!r}")
    if isinstance(value, int):
        num = value
    elif isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"\d+", text):
            raise ValueError(f"invalid integer {name}: {value!r}")
        num = int(text)
    else:
        raise ValueError(f"invalid integer {name}: {value!r}")
    if num < lo:
        raise ValueError(f"{name} must be >= {lo}, got {num}")
    return num


def _strict_poll_interval(value):
    if isinstance(value, bool):
        raise ValueError(f"invalid poll_interval: {value!r}")
    if isinstance(value, (int, float)):
        num = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"\d+", text):
            raise ValueError(f"invalid integer poll_interval: {value!r}")
        num = float(int(text))
    else:
        raise ValueError(f"invalid poll_interval: {value!r}")
    if not math.isfinite(num) or num <= 0:
        raise ValueError(f"invalid poll_interval: {value!r}")
    return num


def _strict_stream_mode(value):
    text = value.strip().lower() if isinstance(value, str) else None
    if text == "":
        return "auto"
    if text not in STREAM_MODES:
        raise ValueError(f"invalid V2_LIVE_STREAM: {value!r} (auto or off)")
    return text


def _when(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _opt_int(value, lo=0, hi=300):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if lo <= value <= hi else None
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"\d+", text):
            num = int(text)
            return num if lo <= num <= hi else None
    return None


def _next_utc_midnight(now):
    utc_now = now.astimezone(timezone.utc)
    return datetime(utc_now.year, utc_now.month, utc_now.day, tzinfo=timezone.utc) + timedelta(days=1)


def _seconds_until_utc_midnight(now):
    # R5-P2-4: exact time until 00:00:00Z (never spills 59 s past midnight via max(60.0, ...)!).
    return max(0.0, (_next_utc_midnight(now) - now.astimezone(timezone.utc)).total_seconds())


def _clamp_nonneg_seconds(value, *, cap=86400.0):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        if value < 0:
            return None
        return float(min(int(cap), value))
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0:
            return None
        return min(cap, float(value))
    return None


def _flip_side(side):
    if side == "home":
        return "away"
    if side == "away":
        return "home"
    return side


def _same_actor(a_key, a_name, b_key, b_name):
    if a_key and b_key:
        return a_key == b_key
    a_norm = normalize_name(a_name) if a_name else ""
    b_norm = normalize_name(b_name) if b_name else ""
    return bool(a_norm and b_norm and a_norm == b_norm)


_ASSIST_PREFIX_RE = re.compile(r"^\s*assist\s+by(?:\s+|$)", re.IGNORECASE)
_PLACEHOLDER_PLAYER_RE = re.compile(
    r"^(?:t\.?b\.?[dca]\.?|to\s+be\s+(?:decided|confirmed|announced)|unknown(?:\s+player)?|(?:player|scorer)\s+t\.?b\.?[dca]\.?|inconnu|joueur\s+inconnu|n/a|none|null|[-–—?.\s]+)$",
    re.IGNORECASE,
)


def clean_player_name(value):
    """Drop provider placeholder strings (e.g. 'TBD', 'TBC', 'Unknown') so anonymous goals stay unnamed until confirmed."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or _PLACEHOLDER_PLAYER_RE.match(text):
        return None
    return text


def _extract_player_ref(obj, *, strip_assist_prefix=False):
    if strip_assist_prefix and isinstance(obj, str):
        name = _ASSIST_PREFIX_RE.sub("", obj.strip()).strip()
        return None, clean_player_name(name)
    if not isinstance(obj, dict):
        return None, None
    raw_key = obj.get("player_id") or obj.get("id")
    key = clean_player_name(raw_key)
    raw_name = obj.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
    if strip_assist_prefix and name:
        name = _ASSIST_PREFIX_RE.sub("", name).strip() or None
    name = clean_player_name(name)
    return key, name


def _extract_squad(lineups, side):
    if not isinstance(lineups, dict):
        return set(), set()
    block = lineups.get(side)
    if not isinstance(block, dict):
        return set(), set()
    ids, names = set(), set()
    for group in ("starters", "subs", "substitutes", "players"):
        entries = block.get(group)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            key, name = _extract_player_ref(entry)
            if key:
                ids.add(key)
            if name:
                norm = normalize_name(name)
                if norm:
                    names.add(norm)
    return ids, names


def _parse_stat_value(target, raw, fmt):
    val, _, pct = vega_normalize._display(raw, fmt)
    chosen = pct if (target == "possession_pct" and pct is not None) else val
    if chosen is None:
        return None
    num = float(chosen)
    if not math.isfinite(num):
        raise ValueError("non-finite stat")
    if target == "possession_pct":
        if not 0.0 <= num <= 100.0:
            raise ValueError("possession out of bounds")
        return int(num) if num.is_integer() else round(num, 2)
    if target == "xg":
        if not 0.0 <= num <= 20.0:
            raise ValueError("xg out of bounds")
        return round(num, 2)
    hi = 2000 if target in _PASS_COUNT_STATS else 500
    if not num.is_integer() or not 0 <= int(num) <= hi:
        raise ValueError("count stat out of bounds")
    return int(num)


def _event_period(minute, detail, raw_period=None, added=None):
    if isinstance(detail, str) and _SHOOTOUT_DETAIL_RE.search(detail):
        return "penalties"
    if isinstance(raw_period, str) and raw_period.strip():
        token = re.sub(r"[\s-]+", "_", raw_period.strip().upper())
        mapped = _IN_PLAY_PERIODS.get(token) or _FINISHED_PERIODS.get(token)
        if mapped:
            return mapped
    if minute is None:
        return None
    if added is not None:
        if minute > 90:
            return "extra_time"
        if minute <= 45:
            return "first_half"
        return "second_half"
    # Plain integer minute without explicit `period` or `added`: preserve None in ambiguous stoppage ranges
    # (46..55 could be 45+N first-half stoppage; 91..105 could be 90+N second-half stoppage — Astra P2-11).
    if minute <= 45:
        return "first_half"
    if 46 <= minute <= 55:
        return None
    if minute <= 90:
        return "second_half"
    if 91 <= minute <= 105:
        return None
    return "extra_time"


def normalize_live_snapshot(data, fixture, *, team_resolver=None, log=None, seen_unknown_periods=None):
    """Validate and normalize one PitchAPI LiveSnapshot dict into a Vega model.Snapshot."""
    if not isinstance(data, dict):
        raise LiveError("INVALID_SNAPSHOT_ROOT")
    if data.get("match_id") != fixture.key:
        raise LiveError("MATCH_ID_MISMATCH")

    # 1. Team-side validation & neutral-venue / Opta orientation check.
    home_obj = data.get("home_team") if isinstance(data.get("home_team"), dict) else {}
    away_obj = data.get("away_team") if isinstance(data.get("away_team"), dict) else {}
    snap_home_key = home_obj.get("id") if isinstance(home_obj.get("id"), str) and home_obj.get("id").strip() else None
    snap_away_key = away_obj.get("id") if isinstance(away_obj.get("id"), str) and away_obj.get("id").strip() else None

    flipped = False
    core_h, core_a = fixture.home_canon_id, fixture.away_canon_id
    if team_resolver is not None and core_h is not None and core_a is not None:
        snap_h = team_resolver(snap_home_key) if snap_home_key else None
        snap_a = team_resolver(snap_away_key) if snap_away_key else None
        if snap_h is None and snap_a is None and (fixture.is_neutral or fixture.core_source == "opta"):
            raise LiveError("UNVERIFIABLE_NEUTRAL_ORIENTATION")
        if snap_h is not None and snap_a is not None and snap_h == snap_a:
            raise LiveError("TEAM_IDENTITY_MISMATCH")
        if snap_h is not None and snap_h not in (core_h, core_a):
            raise LiveError("TEAM_IDENTITY_MISMATCH")
        if snap_a is not None and snap_a not in (core_h, core_a):
            raise LiveError("TEAM_IDENTITY_MISMATCH")
        if snap_h is not None and snap_a is not None:
            if (snap_h, snap_a) == (core_a, core_h) and core_h != core_a:
                if fixture.is_neutral or fixture.core_source == "opta":
                    flipped = True
                else:
                    raise LiveError("TEAM_SIDES_SWAPPED")
        elif snap_h == core_a or snap_a == core_h:
            raise LiveError("TEAM_IDENTITY_MISMATCH")

    # 2. Status & clock mapping.
    raw_status = data.get("status")
    if not isinstance(raw_status, str):
        raise LiveError("INVALID_STATUS")
    status_key = raw_status.strip().lower()
    clock = data.get("clock") if isinstance(data.get("clock"), dict) else {}
    minute = _opt_int(clock.get("minute"), 0, 300)
    minute_added = _opt_int(clock.get("added"), 1, 300)
    raw_period = clock.get("period")
    period_token = (
        re.sub(r"[\s-]+", "_", raw_period.strip().upper())
        if isinstance(raw_period, str) and raw_period.strip()
        else ""
    )

    is_suspended = False
    status_reason = None
    if status_key == "not_started":
        status, period = "scheduled", None
    elif status_key == "suspended":
        status, period, is_suspended = "in_play", None, True
    elif status_key in ("started", "in_play"):
        if period_token in _HALF_TIME_MARKERS:
            status = "half_time"
            period = "extra_time" if (minute is not None and minute >= 90) else "first_half"
        elif period_token in _ET_HALF_TIME_MARKERS:
            status, period = "half_time", "extra_time"
        else:
            status = "in_play"
            period = _IN_PLAY_PERIODS.get(period_token)
            if period_token and period is None:
                if seen_unknown_periods is None or period_token not in seen_unknown_periods:
                    if seen_unknown_periods is not None:
                        seen_unknown_periods.add(period_token)
                    if log:
                        log(f"live provider=pitchapi fixture={fixture.key} outcome=unknown_clock_period period={period_token}")
    elif status_key == "finished":
        status = "finished"
        period = _FINISHED_PERIODS.get(period_token, _IN_PLAY_PERIODS.get(period_token))
    elif status_key in _ABANDONED_STATUSES:
        status, period = "abandoned", None
        status_reason = "canceled" if status_key == "cancelled" else status_key
    else:
        raise LiveError("INVALID_STATUS")

    # 3. Score & optional penalty shootout totals (flipped coherently on neutral/Opta reversal; never required in STREAM_REQUIRED_KEYS).
    home_score = _opt_int(data.get("score_home"), 0, 300)
    away_score = _opt_int(data.get("score_away"), 0, 300)
    raw_pens = data.get("penalties") if isinstance(data.get("penalties"), dict) else {}
    raw_pen_h = data.get("score_penalty_home")
    if raw_pen_h is None:
        raw_pen_h = raw_pens.get("home")
    raw_pen_a = data.get("score_penalty_away")
    if raw_pen_a is None:
        raw_pen_a = raw_pens.get("away")
    home_penalty_score = _opt_int(raw_pen_h, 0, 300)
    away_penalty_score = _opt_int(raw_pen_a, 0, 300)
    if flipped:
        home_score, away_score = away_score, home_score
        home_penalty_score, away_penalty_score = away_penalty_score, home_penalty_score

    # 4. Lineup squads (for own_goal Tier 1 beneficiary side guard).
    raw_lineups = data.get("lineups") if isinstance(data.get("lineups"), dict) else None
    if raw_lineups is not None and flipped:
        lineups = {"home": raw_lineups.get("away"), "away": raw_lineups.get("home")}
    else:
        lineups = raw_lineups
    home_squad_ids, home_squad_names = _extract_squad(lineups, "home")
    away_squad_ids, away_squad_names = _extract_squad(lineups, "away")

    def resolve_event_side(team_id_val):
        if not isinstance(team_id_val, str) or not team_id_val.strip():
            return None
        tid = team_id_val.strip()
        side = None
        if snap_home_key and tid == snap_home_key:
            side = "home"
        elif snap_away_key and tid == snap_away_key:
            side = "away"
        elif team_resolver is not None and core_h is not None and core_a is not None:
            resolved = team_resolver(tid)
            if resolved == core_h:
                return "home"
            if resolved == core_a:
                return "away"
        elif fixture.home_key and tid == fixture.home_key:
            return "home"
        elif fixture.away_key and tid == fixture.away_key:
            return "away"
        return _flip_side(side) if flipped else side

    # 5. Events (per-event fault boundary; zero ratings; penalty/own_goal/dismissal rules).
    raw_events = data.get("events")
    if not isinstance(raw_events, list):
        raw_events = []
    parsed_events = []
    ambiguous_own_goals = []
    for idx, item in enumerate(raw_events):
        try:
            if not isinstance(item, dict):
                raise LiveError("INVALID_EVENT_OBJECT")
            raw_type = item.get("type")
            if not isinstance(raw_type, str):
                raise LiveError("INVALID_EVENT_TYPE")
            etype = raw_type.strip().lower()
            ev_min = _opt_int(item.get("minute"), 0, 300)
            raw_added = item.get("added") if item.get("added") is not None else item.get("added_time")
            ev_added = _opt_int(raw_added, 1, 300)
            detail = item.get("detail") if isinstance(item.get("detail"), str) else ""
            ev_side = resolve_event_side(item.get("team_id"))
            ev_period = _event_period(ev_min, detail, raw_period=item.get("period"), added=ev_added)
            unclassified_penalty = False

            if etype == "substitution":
                p_key, p_name = _extract_player_ref(item.get("player_in"))
                rel_key, rel_name = _extract_player_ref(item.get("player_out"))
                mapped_type = "substitution"
            else:
                p_key, p_name = _extract_player_ref(item.get("player"))
                rel_key, rel_name = _extract_player_ref(item.get("assist"), strip_assist_prefix=True)
                if etype in ("goal", "own_goal", "missed_penalty", "yellow_card", "red_card", "var"):
                    mapped_type = etype
                elif etype == "second_yellow":
                    mapped_type = "red_card"
                elif etype == "penalty":
                    has_score = item.get("score_home") is not None and item.get("score_away") is not None
                    if _MISS_PENALTY_RE.search(detail):
                        mapped_type = "missed_penalty"
                    elif has_score:
                        mapped_type = "penalty_goal"
                    else:
                        mapped_type = "missed_penalty"
                        unclassified_penalty = True
                        if log:
                            log(f"live provider=pitchapi fixture={fixture.key} outcome=penalty_unclassified minute={ev_min}")
                else:
                    raise LiveError(f"UNKNOWN_EVENT_TYPE:{etype}")

            # Own-goal Tier 1 beneficiary side check using lineups.
            og_resolved = False
            if mapped_type == "own_goal":
                in_home = (p_key is not None and p_key in home_squad_ids) or (
                    p_name is not None and normalize_name(p_name) in home_squad_names and normalize_name(p_name) not in away_squad_names
                )
                in_away = (p_key is not None and p_key in away_squad_ids) or (
                    p_name is not None and normalize_name(p_name) in away_squad_names and normalize_name(p_name) not in home_squad_names
                )
                if in_home and not in_away:
                    ev_side = "away"
                    og_resolved = True
                elif in_away and not in_home:
                    ev_side = "home"
                    og_resolved = True

            record = {
                "idx": idx,
                "event_type": mapped_type,
                "minute": ev_min,
                "minute_added": ev_added,
                "period": ev_period,
                "side": ev_side,
                "player_key": p_key,
                "related_player_key": rel_key,
                "player_name": p_name,
                "related_player_name": rel_name,
                "unclassified_penalty": unclassified_penalty,
            }
            if mapped_type == "own_goal" and not og_resolved:
                ambiguous_own_goals.append(record)
            parsed_events.append(record)
        except (LiveError, ValueError, TypeError) as err:
            if log:
                log(f"live provider=pitchapi fixture={fixture.key} outcome=event_skipped idx={idx} reason={err}")

    # Own-goal Tier 2: only when strictly 1 ambiguous own goal exists and flipping uniquely satisfies (home_score, away_score).
    if len(ambiguous_own_goals) == 1 and home_score is not None and away_score is not None:
        og = ambiguous_own_goals[0]
        if og["side"] in ("home", "away") and og["period"] != "penalties":
            other_h = sum(1 for e in parsed_events if e is not og and e["event_type"] in ("goal", "own_goal", "penalty_goal") and e["period"] != "penalties" and e["side"] == "home")
            other_a = sum(1 for e in parsed_events if e is not og and e["event_type"] in ("goal", "own_goal", "penalty_goal") and e["period"] != "penalties" and e["side"] == "away")
            cur_pair = (other_h + (1 if og["side"] == "home" else 0), other_a + (1 if og["side"] == "away" else 0))
            flip_side = _flip_side(og["side"])
            flip_pair = (other_h + (1 if flip_side == "home" else 0), other_a + (1 if flip_side == "away" else 0))
            target_pair = (home_score, away_score)
            if flip_pair == target_pair and cur_pair != target_pair:
                og["side"] = flip_side

    # Identifiable-player dismissal dedup within snapshot (NEVER dedup two anonymous red cards!).
    deduped = []
    for rec in parsed_events:
        if rec["event_type"] == "red_card":
            has_actor = bool(rec["player_key"] or (rec["player_name"] and normalize_name(rec["player_name"])))
            if has_actor:
                dup = False
                for prev in deduped:
                    if prev["event_type"] != "red_card" or prev["side"] != rec["side"]:
                        continue
                    if _same_actor(prev["player_key"], prev["player_name"], rec["player_key"], rec["player_name"]):
                        m1, m2 = prev["minute"], rec["minute"]
                        if m1 is None or m2 is None or abs(m1 - m2) <= 5:
                            dup = True
                            break
                if dup:
                    continue
        deduped.append(rec)

    events_tuple = tuple(
        Event(
            provider_event_id=f"raw:{i}",
            event_type=r["event_type"],
            minute=r["minute"],
            minute_added=r["minute_added"],
            period=r["period"],
            side=r["side"],
            player_key=r["player_key"],
            related_player_key=r["related_player_key"],
            player_name=r["player_name"],
            related_player_name=r["related_player_name"],
            is_cancelled=False,
            unclassified_penalty=r["unclassified_penalty"],
        )
        for i, r in enumerate(deduped, 1)
    )

    # 6. Team stats (allowlisted, per-field fault boundary, strict string key guard, flipped coherently, zero ratings).
    raw_stats = data.get("stats")
    if not isinstance(raw_stats, list):
        raw_stats = []
    home_stats, away_stats = {}, {}
    for stat in raw_stats:
        if not isinstance(stat, dict):
            continue
        raw_key = stat.get("key") or stat.get("name")
        if not isinstance(raw_key, str):
            if log:
                log(f"live provider=pitchapi fixture={fixture.key} outcome=stat_skipped reason=non_string_key")
            continue
        target = _STAT_ALLOWLIST.get(raw_key)
        if not target:
            continue
        fmt = stat.get("format_type") or stat.get("format") or stat.get("type")
        if not isinstance(fmt, str) or fmt not in ("", "integer", "integerWithPercentage", "double", "distance"):
            fmt = None
        for side_key, bucket in (("home", away_stats if flipped else home_stats), ("away", home_stats if flipped else away_stats)):
            if side_key not in stat or stat[side_key] is None:
                continue
            try:
                parsed_val = _parse_stat_value(target, stat[side_key], fmt)
                if parsed_val is not None:
                    bucket[target] = parsed_val
            except (NormalizationError, ValueError, TypeError) as err:
                if log:
                    log(f"live provider=pitchapi fixture={fixture.key} outcome=stat_skipped key={raw_key} side={side_key} reason={err}")

    stats_list = []
    if home_stats:
        stats_list.append(TeamStats(side="home", values=home_stats))
    if away_stats:
        stats_list.append(TeamStats(side="away", values=away_stats))

    if "live" not in data or not isinstance(data.get("live"), bool):
        raise LiveError("INVALID_LIVE_FLAG")
    raw_stale = data.get("stale")
    if raw_stale is not None and not isinstance(raw_stale, bool):
        raise LiveError("INVALID_STALE_FLAG")
    is_live = data["live"]
    is_stale = raw_stale if raw_stale is not None else False
    fetched_at = _when(data.get("fetched_at"))
    age_seconds = _opt_int(data.get("age_seconds"), 0, 10_000_000)

    return Snapshot(
        status=status,
        minute=minute,
        minute_added=minute_added,
        period=period,
        home_score=home_score,
        away_score=away_score,
        home_penalty_score=home_penalty_score,
        away_penalty_score=away_penalty_score,
        is_suspended=is_suspended,
        status_reason=status_reason,
        events=events_tuple,
        stats=tuple(stats_list),
        is_live=is_live,
        is_stale=is_stale,
        fetched_at=fetched_at,
        age_seconds=age_seconds,
    )


class PitchApiLiveAdapter(LiveAdapter):
    """PitchAPI adapter: push stream GET /v1/matches/{id}/live/stream when available, polls of GET /v1/matches/{id}/live otherwise."""

    name = "pitchapi"
    provider = "pitchapi"
    explicit_cancellations = False

    def __init__(
        self,
        *,
        client=None,
        conn=None,
        store=None,
        clock=_now_utc,
        log=print,
        poll_interval=None,
        max_rpm=None,
        daily_budget=None,
        quota_reserve=None,
        stop=None,
        max_workers=MAX_POOL_WORKERS,
        stream_mode=None,
        max_streams=MAX_STREAMS,
    ):
        self.conn = conn
        self.store = store
        self.clock = clock
        self.log = safe_log if log is print else log
        self._stop = stop
        raw_poll = poll_interval if poll_interval is not None else os.environ.get("V2_LIVE_POLL_INTERVAL", DEFAULT_POLL_INTERVAL)
        raw_rpm = max_rpm if max_rpm is not None else os.environ.get("V2_LIVE_MAX_RPM", DEFAULT_MAX_RPM)
        raw_budget = daily_budget if daily_budget is not None else os.environ.get("V2_LIVE_DAILY_BUDGET", DEFAULT_DAILY_BUDGET)
        raw_reserve = quota_reserve if quota_reserve is not None else os.environ.get("V2_LIVE_QUOTA_RESERVE", DEFAULT_QUOTA_RESERVE)
        self.base_poll_interval = _strict_poll_interval(raw_poll)
        self.max_rpm = _strict_int(raw_rpm, "V2_LIVE_MAX_RPM", lo=1)
        self.daily_budget = _strict_int(raw_budget, "V2_LIVE_DAILY_BUDGET", lo=0)
        self.quota_reserve = _strict_int(raw_reserve, "V2_LIVE_QUOTA_RESERVE", lo=0)
        self._max_workers = _strict_int(max_workers, "max_workers", lo=1)
        self._client = client
        self._owns_client = client is None
        self._pool = ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix="pitchapi-live")
        self._inflight = {}  # future -> (state, fixture, round_id)
        self._round_seq = 0

        # Scheduler, rate-limit, quota & circuit breaker state (main thread owned).
        self._dispatch_times = deque()
        self._non_priority_dispatch_times = deque()
        self._rest_tokens = float(self._burst_cap())
        self._rest_tokens_at = None
        self._match_half_time_since = {}
        self._embargo_until = None
        self._adaptive_mult = 1.0
        self._last_429_at = None
        self._daily_paused_until = None
        self._plan_breaker_until = None
        self._plan_403_window = {}  # stable match id -> timestamp of 403
        self._last_current_season_ok_at = None
        self._error_breaker_until = None
        self._consecutive_global_errors = 0
        self._match_next_poll = {}
        self._match_503_next_poll = {}
        self._match_503_kickoff = {}
        self._match_last_poll = {}
        self._match_first_due = {}
        self._match_503_backoff = {}
        self._match_err_backoff = {}
        self._match_skip_until = {}
        self._team_cache = {}
        self._seen_unknown_periods = set()
        self._closing = False
        self._pending_embargoes = []
        self.auth_failed = False

        # Immediate application & wake-up (PL-31, PL-43): one Event set by every completed fetch and stream post.
        self._wake = threading.Event()
        self._fetch_meta = {}  # future -> receipt time and optional confirmation identity
        self._round_aborted = False

        # Push streams (PL-33..PL-46), all main-thread state but the reader-owned fields of each StreamSlot.
        raw_mode = stream_mode if stream_mode is not None else os.environ.get("V2_LIVE_STREAM", "auto")
        self.stream_mode = _strict_stream_mode(raw_mode)
        self.max_streams = min(MAX_STREAMS, _strict_int(max_streams, "max_streams", lo=0))
        self._mailbox = StreamMailbox(self._wake)
        self._streams = {}  # provider key -> StreamSlot (connecting or open)
        self._stream_threads = []
        self._stream_sid = 0
        self._stream_supported = None  # None: unknown; True: a stream opened in this run
        self._stream_off_until = None
        self._stream_404 = set()
        self._stream_embargo_until = None
        self._stream_recovery_delay = timedelta(0)
        self._stream_cap_limit = None
        self._stream_retry_at = {}
        self._stream_needs_rest = set()
        self._stream_failures = {}
        self._stream_ban_until = {}
        self._stream_ended = set()
        self._stream_last_open = {}
        self._stream_breaker_until = None
        self._stream_fast_drops = deque()
        self._stream_consec_errors = deque()  # error timestamps windowed inside STREAM_BREAKER_WINDOW (R1-P2-7)
        self._unacked_stream_opens = {}  # sid -> thread until opened/failed or thread exit (R1-P2-3)
        self._prewarm_kickoff_retry = set()  # keys allowed one kickoff retry after pre-kickoff 503 (R1-P1-5)
        self._last_stream_preempt_at = None
        self._stream_ever_opened = set()
        self._stream_reconnect_total = 0
        self._stream_reconnect_emitted = 0

    @property
    def _pending_embargo(self):
        return self._pending_embargoes[-1] if self._pending_embargoes else None

    @_pending_embargo.setter
    def _pending_embargo(self, value):
        if value is None:
            self._pending_embargoes.clear()
        elif isinstance(value, dict):
            self._pending_embargoes = [value]
        elif isinstance(value, list):
            self._pending_embargoes = list(value)

    @property
    def has_unpersisted_embargo(self):
        return bool(self._pending_embargoes)

    def _queue_pending_embargo(
        self,
        paused_until,
        *,
        remaining=None,
        limit=None,
        reset_at=None,
        now,
        observed_at=None,
        remaining_until=None,
        prev_daily_paused=_UNSET,
        receipt_day=None,
        day_row_written=False,
        daily_target=None,
    ):
        """Queue per-observation account-wide embargoes in order (merging only identical observed_at) so transient DynamoDB failures never stamp a newer observed_at onto an older midnight pause (Astra P1-03 / R14-P1-4 / R15-P1-4 / R15-R2-P1-8)."""
        eff_paused = float(paused_until)
        eff_reset = float(reset_at) if reset_at is not None else None
        obs_f = float(observed_at) if observed_at is not None else None
        ru_f = float(remaining_until) if remaining_until is not None else None
        now_f = float(now)

        # Clamp incoming older observation against any strictly newer queued cap, and vice versa!
        if obs_f is not None:
            for existing in self._pending_embargoes:
                ex_obs = existing.get("observed_at")
                ex_ru = existing.get("remaining_until")
                if isinstance(ex_obs, (int, float)) and not isinstance(ex_obs, bool):
                    if float(ex_obs) > obs_f and isinstance(ex_ru, (int, float)) and not isinstance(ex_ru, bool):
                        eff_paused = min(eff_paused, float(ex_ru))
                        if eff_reset is not None:
                            eff_reset = min(eff_reset, float(ex_ru))
                    elif obs_f > float(ex_obs) and ru_f is not None:
                        existing["paused_until"] = min(existing["paused_until"], ru_f)
                        if existing.get("reset_at") is not None:
                            existing["reset_at"] = min(existing["reset_at"], ru_f)

        # Merge ONLY into an entry with identical observed_at (including None == None).
        for cur in self._pending_embargoes:
            if cur.get("observed_at") == obs_f:
                cur["paused_until"] = max(cur["paused_until"], eff_paused)
                if remaining is not None:
                    cur["remaining"] = remaining if cur["remaining"] is None else min(cur["remaining"], remaining)
                if limit is not None:
                    cur["limit"] = limit
                if eff_reset is not None:
                    cur["reset_at"] = eff_reset if cur["reset_at"] is None else max(cur["reset_at"], eff_reset)
                cur["now"] = max(cur["now"], now_f)
                if ru_f is not None:
                    cur_ru = cur.get("remaining_until")
                    cur["remaining_until"] = ru_f if cur_ru is None else min(float(cur_ru), ru_f)
                if cur.get("_prev_daily_paused", _UNSET) is _UNSET and prev_daily_paused is not _UNSET:
                    cur["_prev_daily_paused"] = prev_daily_paused
                if receipt_day and not cur.get("_receipt_day"):
                    cur["_receipt_day"] = receipt_day
                if day_row_written:
                    cur["_day_row_written"] = True
                if daily_target is not None:
                    prev_dt = cur.get("_daily_target")
                    cur["_daily_target"] = daily_target if prev_dt is None else max(prev_dt, daily_target)
                return

        entry = {
            "paused_until": eff_paused,
            "remaining": remaining,
            "limit": limit,
            "reset_at": eff_reset,
            "now": now_f,
            "observed_at": obs_f,
            "remaining_until": ru_f,
            "_prev_daily_paused": prev_daily_paused,
            "_receipt_day": receipt_day,
            "_day_row_written": bool(day_row_written),
            "_daily_target": daily_target,
        }
        # Drop strictly dominated older entries (same-or-smaller paused_until, older observed_at, no pending day-row reconciliation).
        if obs_f is not None:
            self._pending_embargoes = [
                ex
                for ex in self._pending_embargoes
                if not (
                    isinstance(ex.get("observed_at"), (int, float))
                    and obs_f > float(ex["observed_at"])
                    and eff_paused >= ex["paused_until"]
                    and (ex.get("reset_at") is None or (eff_reset is not None and eff_reset >= ex["reset_at"]))
                    and not ex.get("_day_row_written")
                    and ex.get("_prev_daily_paused", _UNSET) is _UNSET
                )
            ]
        self._pending_embargoes.append(entry)
        if len(self._pending_embargoes) > 32:
            self._pending_embargoes = self._pending_embargoes[-32:]

    def _reconcile_day_row_cap(self, receipt_day, s_obs_f, s_ru_f):
        """Reconcile an exhausted UTC day row with a strictly newer tighter account cap discovered on embargo flush (R15-R2-P1-3/4)."""
        if not receipt_day or self.store is None or not hasattr(self.store, "record_provider_quota"):
            return
        day_cur = None
        if hasattr(self.store, "get_state"):
            try:
                day_cur = self.store.get_state(f"quota#utc#{receipt_day}")
            except Exception:
                day_cur = None
        if not isinstance(day_cur, dict):
            return
        if self._superseded_by_floor(day_cur, s_obs_f):
            return
        cur_rem = day_cur.get("provider_remaining")
        if not isinstance(cur_rem, (int, float)) or isinstance(cur_rem, bool) or cur_rem > self.quota_reserve:
            return
        cur_rst = day_cur.get("provider_reset_at")
        has_cur_rst = isinstance(cur_rst, (int, float)) and not isinstance(cur_rst, bool)
        if has_cur_rst and float(cur_rst) <= s_obs_f:
            return
        try:
            day_midnight = datetime.strptime(receipt_day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() + 86400.0
        except ValueError:
            day_midnight = None
        day_bound = float(cur_rst) if has_cur_rst else day_midnight
        cur_ru = day_cur.get("provider_remaining_until")
        if isinstance(cur_ru, (int, float)) and not isinstance(cur_ru, bool):
            day_bound = float(cur_ru) if day_bound is None else min(day_bound, float(cur_ru))
        if day_bound is not None and s_ru_f >= day_bound:
            return
        try:
            self.store.record_provider_quota(
                receipt_day,
                remaining=int(cur_rem),
                reset_at=None,
                limit=day_cur.get("provider_limit"),
                now=s_obs_f,
                paused_until=None,
                remaining_until=s_ru_f,
            )
        except Exception:
            pass

    def _flush_pending_embargo(self, *, max_attempts=3, retry_sleep=0.05, max_wall_seconds=4.0):
        """Replay queued account-wide quota embargoes in order onto DynamoDB quota#account within a bounded wall-clock cap (Claude R4 P2-7 / R15-P1-4 / R15-R2-P1-4/8)."""
        if not self._pending_embargoes:
            return None
        if self.store is None or not hasattr(self.store, "record_provider_embargo"):
            self._pending_embargoes.clear()
            return None
        wall_deadline = (time.monotonic() + float(max_wall_seconds)) if max_wall_seconds is not None else None
        last_stored = None
        processed_any = False
        while self._pending_embargoes:
            if wall_deadline is not None and time.monotonic() >= wall_deadline:
                if processed_any or float(max_wall_seconds) <= 0.0:
                    break
            pending = self._pending_embargoes[0]
            stored = _UNSET
            for attempt in range(max_attempts):
                if attempt > 0 and wall_deadline is not None and time.monotonic() >= wall_deadline:
                    break
                try:
                    try:
                        stored = self.store.record_provider_embargo(
                            pending["paused_until"],
                            remaining=pending["remaining"],
                            limit=pending["limit"],
                            reset_at=pending["reset_at"],
                            now=pending["now"],
                            observed_at=pending.get("observed_at"),
                            remaining_until=pending.get("remaining_until"),
                        )
                    except TypeError:
                        stored = self.store.record_provider_embargo(
                            pending["paused_until"],
                            remaining=pending["remaining"],
                            limit=pending["limit"],
                            reset_at=pending["reset_at"],
                            now=pending["now"],
                        )
                    break
                except Exception as err:
                    self.log(f"live provider=pitchapi outcome=quota_embargo_write_error attempt={attempt + 1} error={type(err).__name__}")
                    if attempt + 1 < max_attempts and retry_sleep > 0:
                        delay = retry_sleep * (2 ** attempt)
                        if wall_deadline is not None:
                            rem = wall_deadline - time.monotonic()
                            if rem <= 0:
                                break
                            delay = min(delay, rem)
                        time.sleep(delay)
            if stored is _UNSET:
                break
            processed_any = True
            self._pending_embargoes.pop(0)
            if isinstance(stored, dict):
                last_stored = stored
                p_obs = pending.get("observed_at")
                prev_dp = pending.get("_prev_daily_paused", _UNSET)
                s_obs = stored.get("provider_observed_at")
                s_ru = stored.get("provider_remaining_until")
                newer_capped = (
                    p_obs is not None
                    and isinstance(s_obs, (int, float))
                    and not isinstance(s_obs, bool)
                    and float(s_obs) > float(p_obs)
                    and isinstance(s_ru, (int, float))
                    and not isinstance(s_ru, bool)
                )
                if newer_capped:
                    s_obs_f = float(s_obs)
                    s_ru_f = float(s_ru)
                    # R15-P1-4(iii): clamp any newly widened local _daily_paused_until against strictly newer returned cap!
                    if prev_dp is not _UNSET:
                        cap_dt = datetime.fromtimestamp(s_ru_f, tz=timezone.utc)
                        if self._daily_paused_until is not None and self._daily_paused_until > cap_dt:
                            if prev_dp is None:
                                self._daily_paused_until = None if s_ru_f <= float(pending["now"]) else cap_dt
                            elif prev_dp < self._daily_paused_until:
                                self._daily_paused_until = prev_dp if prev_dp > cap_dt else cap_dt
                    # R15-R2-P1-4: reconcile any exhausted day row written for this receipt_day!
                    if pending.get("_day_row_written") and pending.get("_receipt_day"):
                        self._reconcile_day_row_cap(pending["_receipt_day"], s_obs_f, s_ru_f)
                elif pending.get("_daily_target") is not None:
                    dt_target = pending["_daily_target"]
                    if dt_target.timestamp() > float(pending["now"]) and (
                        self._daily_paused_until is None or dt_target > self._daily_paused_until
                    ):
                        self._daily_paused_until = dt_target
        return last_stored

    def set_context(self, *, conn=None, store=None, clock=None, log=None):
        if conn is not None:
            self.conn = conn
        if store is not None:
            self.store = store
        if clock is not None:
            self.clock = clock
        if log is not None:
            self.log = safe_log if log is print else log

    def close(self, drain_timeout=3.0):
        """Stop new admissions, boundedly drain started in-flight futures for quota/auth outcomes, and ALWAYS flush pending embargoes (Astra P1-03 / Claude R4 P2-7)."""
        self._closing = True
        # 0. Streams first (PL-41): abort every reader, join them boundedly; an open still pending is an unfinished request.
        pending_opens = self._stop_streams()
        # 1. Cancel unstarted queued futures first; keep already-started futures to drain control responses.
        for fut in list(self._inflight):
            if fut.cancel():
                self._inflight.pop(fut, None)
        try:
            # 2. Boundedly drain already-started futures up to drain_timeout so late DAILY_QUOTA_EXCEEDED / 401 are captured.
            deadline = time.monotonic() + max(0.0, float(drain_timeout))
            while self._inflight:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                try:
                    self._drain_completed(active_round_id=None, results=None, wait_timeout=min(0.25, rem))
                except AuthFailedError:
                    self.auth_failed = True
                except Exception as err:
                    self.log(f"live provider=pitchapi outcome=close_drain_error error={type(err).__name__}")
                    break
        finally:
            unfinished = len(self._inflight) + pending_opens
            for fut in list(self._inflight):
                fut.cancel()
            self._inflight.clear()
            self._fetch_meta.clear()
            # 3. If started HTTP requests remained unfinished at shutdown deadline, record a conservative short reservation
            #    so an immediate rollover cannot bypass an unobserved late quota refusal.
            if unfinished > 0 and self.store is not None and hasattr(self.store, "record_provider_embargo"):
                now_dt = self.clock()
                self._queue_pending_embargo(now_dt.timestamp() + 10.0, now=now_dt.timestamp())
            # 4. ALWAYS flush any pending account-wide embargo with bounded retries & wall-clock cap before returning.
            self._flush_pending_embargo(max_attempts=3, max_wall_seconds=4.0)
            self._pool.shutdown(wait=False, cancel_futures=True)
            if self._owns_client and self._client is not None:
                self._client.close()

    def _unwind_conn(self):
        if self.conn is not None and not getattr(self.conn, "autocommit", True):
            try:
                self.conn.rollback()
            except Exception:
                pass

    def _get_client(self):
        if self._client is None:
            key = os.environ.get("PITCHAPI_API_KEY", "")
            self._client = PitchClient(
                key,
                interval=0.0,
                retries=0,
                timeout=8,
                pacer=None,
                stop=self._stop,
                pool_maxsize=max(8, self._max_workers * 2),
            )
            self._owns_client = True
        return self._client

    def _resolve_team(self, team_key):
        if not team_key or self.conn is None:
            return None
        if team_key in self._team_cache:
            return self._team_cache[team_key]
        try:
            resolved = link._by_key(self.conn, "pitchapi", team_key, "team")
        except psycopg.errors.QueryCanceled:
            self._unwind_conn()
            raise
        if resolved is not None:
            self._team_cache[team_key] = resolved
        return resolved

    def fixtures(self, start, end, conn=None):
        db = conn or self.conn
        if db is None:
            return []
        rows = db.execute(
            DISCOVERY_SQL,
            {"start": start, "end": end, "removed": list(scope.REMOVED)},
        ).fetchall()
        out = []
        for row in rows:
            (
                match_id,
                provider_key,
                kickoff_at,
                home_name,
                away_name,
                home_canon_id,
                away_canon_id,
                home_key,
                away_key,
                core_source,
                is_neutral,
                is_current_season,
            ) = row[:12]
            core_status = row[12] if len(row) > 12 else None
            comp_tier = row[13] if len(row) > 13 else None
            comp_kind = row[14] if len(row) > 14 else None
            comp_country = row[15] if len(row) > 15 else None
            comp_key = row[16] if len(row) > 16 else None
            eff_kickoff = _when(kickoff_at)
            if eff_kickoff is None:
                self.log(f"live provider=pitchapi fixture={provider_key} match_id={match_id} outcome=skipped_null_kickoff")
                continue
            if home_key and home_canon_id is not None:
                self._team_cache[home_key] = home_canon_id
            if away_key and away_canon_id is not None:
                self._team_cache[away_key] = away_canon_id
            out.append(
                Fixture(
                    key=provider_key,
                    kickoff_at=eff_kickoff,
                    home=home_name or "",
                    away=away_name or "",
                    home_key=home_key,
                    away_key=away_key,
                    match_id=match_id,
                    home_canon_id=home_canon_id,
                    away_canon_id=away_canon_id,
                    core_source=core_source,
                    is_neutral=bool(is_neutral),
                    is_current_season=bool(is_current_season),
                    core_status=core_status,
                    competition_tier=comp_tier,
                    competition_kind=comp_kind,
                    competition_country=comp_country,
                    competition_key=comp_key,
                )
            )
        return out

    def refresh_tracked(self, conn, match_ids):
        if conn is None or not match_ids:
            return {}
        rows = conn.execute(
            REFRESH_TRACKED_SQL,
            {"ids": list(match_ids), "removed": list(scope.REMOVED)},
        ).fetchall()
        out = {}
        for row in rows:
            mid, pkey, status, kickoff_at, h_canon, a_canon, source, is_neutral, is_current_season, eligible = row[:10]
            comp_tier = row[10] if len(row) > 10 else None
            comp_kind = row[11] if len(row) > 11 else None
            comp_country = row[12] if len(row) > 12 else None
            comp_key = row[13] if len(row) > 13 else None
            out[mid] = {
                "provider_key": pkey,
                "status": status,
                "kickoff_at": _when(kickoff_at),
                "home_canon_id": h_canon,
                "away_canon_id": a_canon,
                "core_source": source,
                "is_neutral": bool(is_neutral),
                "is_current_season": bool(is_current_season),
                "eligible": bool(eligible),
                "competition_tier": comp_tier,
                "competition_kind": comp_kind,
                "competition_country": comp_country,
                "competition_key": comp_key,
            }
        return out

    def _burst_cap(self):
        return max(8, min(self.max_rpm, math.ceil(self.max_rpm / 6.0)))

    def _refill_rest_tokens(self, now):
        cap = float(self._burst_cap())
        ts = now.timestamp()
        if self._rest_tokens_at is None:
            self._rest_tokens_at = ts
            self._rest_tokens = min(cap, self._rest_tokens)
            return
        if ts < self._rest_tokens_at:
            self._rest_tokens_at = ts
            return
        elapsed = ts - self._rest_tokens_at
        if elapsed > 0.0:
            self._rest_tokens = min(cap, self._rest_tokens + elapsed * (float(self.max_rpm) / 60.0))
            self._rest_tokens_at = ts

    def has_rest_capacity(self, now, *, state=None, reserved_rpm=0):
        priority = True
        if state is not None:
            priority = self._is_priority_state(state, state.get("provider_match"), now)
        if not self._can_admit_call(now, check_durable=False, for_stream=False, priority=priority):
            return False
        if not priority and reserved_rpm > 0:
            non_priority_cap = max(0, self.max_rpm - int(reserved_rpm))
            if len(self._non_priority_dispatch_times) >= non_priority_cap:
                return False
        return True

    def clear_503_backoff(self, key):
        if not key:
            return
        self._match_503_backoff.pop(key, None)
        self._match_503_next_poll.pop(key, None)
        self._match_503_kickoff.pop(key, None)

    def next_token_ready_at(self, now, *, priority=True, reserved_rpm=0):
        self._prune_dispatch_window(now)
        ready = None
        min_tokens = 1.0
        if not priority and self._streams:
            min_tokens += min(max(1.0, float(self._burst_cap() // 3)), float(len(self._streams)))
        if self._rest_tokens < min_tokens:
            need = min_tokens - self._rest_tokens
            rate = max(1e-6, float(self.max_rpm) / 60.0)
            ready = now + timedelta(seconds=need / rate)
        if len(self._dispatch_times) >= self.max_rpm:
            rpm_ready = datetime.fromtimestamp(self._dispatch_times[0] + 60.0, tz=timezone.utc)
            if ready is None or rpm_ready > ready:
                ready = rpm_ready
        if not priority and reserved_rpm > 0:
            non_priority_cap = max(0, self.max_rpm - int(reserved_rpm))
            if len(self._non_priority_dispatch_times) >= non_priority_cap and self._non_priority_dispatch_times:
                np_ready = datetime.fromtimestamp(self._non_priority_dispatch_times[0] + 60.0, tz=timezone.utc)
                if ready is None or np_ready > ready:
                    ready = np_ready
        return ready

    def _is_detail_hot(self, state, now):
        raw = state.get("detail_viewed_at")
        if raw is None or isinstance(raw, bool):
            return False
        if isinstance(raw, (int, float)):
            age = now.timestamp() - float(raw)
            return -60.0 <= age <= DETAIL_HOT_TTL_SECONDS
        dt = _when(raw)
        if dt is None:
            return False
        age = (now - dt).total_seconds()
        return -60.0 <= age <= DETAIL_HOT_TTL_SECONDS

    def _in_play_lane(self, state, now):
        if self._is_detail_hot(state, now):
            return "hot"
        tier = self._stream_comp_tier(state)
        return "warm" if tier in (0, 1, 2) else "cold"

    def _is_event_burst(self, state, now):
        ts = _when(state.get("last_major_event_at"))
        if ts is None:
            return False
        age = (now - ts).total_seconds()
        return 0.0 <= age <= EVENT_BURST_SECONDS

    @staticmethod
    def _is_stoppage_window(state):
        minute = state.get("minute")
        if not isinstance(minute, int) or isinstance(minute, bool):
            return False
        added = state.get("minute_added")
        if isinstance(added, int) and not isinstance(added, bool) and added > 0:
            return True
        period = state.get("period")
        if period in (None, "first_half") and 44 <= minute <= 45:
            return True
        if period in (None, "second_half") and 88 <= minute <= 90:
            return True
        if period == "extra_time" and (104 <= minute <= 105 or 118 <= minute <= 120):
            return True
        return False

    def _half_time_since(self, state, now):
        key = state.get("provider_match") or state.get("match")
        persisted = _when(state.get("half_time_since"))
        slot = self._streams.get(key) if key else None
        slot_ht = slot.half_time_since if slot is not None else None
        cached = self._match_half_time_since.get(key) if key else None
        anchor = persisted or slot_ht or cached
        if state.get("status") == "half_time":
            if anchor is None:
                anchor = now
            if key:
                self._match_half_time_since[key] = anchor
            return anchor
        if key:
            self._match_half_time_since.pop(key, None)
        return None

    def _kickoff_stagger_seconds(self, state, key, now):
        if not key:
            return 0.0
        if (
            self._is_detail_hot(state, now)
            or self._stream_comp_tier(state) == 0
            or key in self._match_503_backoff
            or state.get("core_status") in ("in_play", "suspended")
        ):
            return 0.0
        digest = hashlib.sha256(key.encode("utf-8")).digest()[0]
        tier = self._stream_comp_tier(state)
        if tier in (1, 2):
            return float(10 + (digest % 15))  # [10..24 s]
        return float(10 + (digest % 30))  # [10..39 s]

    def _prune_dispatch_window(self, now):
        cutoff = now.timestamp() - 60.0
        while self._dispatch_times and self._dispatch_times[0] <= cutoff:
            self._dispatch_times.popleft()
        while self._non_priority_dispatch_times and self._non_priority_dispatch_times[0] <= cutoff:
            self._non_priority_dispatch_times.popleft()
        self._refill_rest_tokens(now)
        if self._last_429_at is not None and (now - self._last_429_at) >= RECOVER_AFTER_429:
            self._adaptive_mult = 1.0
            self._last_429_at = None

    def _is_priority_state(self, state, key, now=None):
        """True for Tier <= 1 (staging, active in_play/half_time, non-503 core in_play/suspended, or due quiet stream confirmation)."""
        if state.get("staging") is True:
            return True
        if key in self._match_503_backoff:
            return False
        if state.get("status") in ("in_play", "half_time") or state.get("core_status") in ("in_play", "suspended"):
            return True
        # R5-P2-5: due quiet REST confirmation on an open stream is budgeted in tier1_non_inplay_rpm, so classify as priority!
        slot = self._streams.get(key)
        if slot is not None and slot.state == "open":
            conf = self._quiet_confirmation_at(slot, state)
            check_now = self.clock() if now is None else now
            if conf is not None and conf <= check_now:
                return True
        return False

    def _global_pause_until(self, now):
        global_wait = None
        for until in (self._embargo_until, self._daily_paused_until, self._plan_breaker_until, self._error_breaker_until):
            if until is not None and until > now:
                global_wait = until if (global_wait is None or until > global_wait) else global_wait
        return global_wait

    def _lane_rpm(self, n_norm, n_stop, n_burst, base_lane, cad):
        if (n_norm + n_stop + n_burst) == 0:
            return 0.0
        scale = max(1.0, float(cad) / float(base_lane))
        burst_base = min(base_lane, max(EVENT_BURST_CADENCE, self.base_poll_interval * self._adaptive_mult))
        stop_base = max(EVENT_BURST_CADENCE, round(base_lane / 2.0, 1))
        c_norm = max(MIN_POLL_FLOOR_SECONDS, float(cad))
        c_stop = min(c_norm, max(MIN_POLL_FLOOR_SECONDS, round(stop_base * scale, 1)))
        c_burst = min(c_norm, max(MIN_POLL_FLOOR_SECONDS, round(burst_base * scale, 1)))
        return n_norm * (60.0 / c_norm) + n_stop * (60.0 / c_stop) + n_burst * (60.0 / c_burst)

    def _stretch_lane_cadence(self, n_norm, n_stop, n_burst, base_lane, cur_cad, rem_rpm, *, cap=None):
        max_bound = float(cap) if cap is not None else max(float(cur_cad), 600.0)
        cur_rpm = self._lane_rpm(n_norm, n_stop, n_burst, base_lane, cur_cad)
        if cur_rpm <= rem_rpm or (n_norm + n_stop + n_burst) == 0:
            return cur_cad, cur_rpm
        # R2-P1-1: guard IEEE-754 tiny positive remainders (e.g. 3.55e-15) and ALWAYS bound cadence <= max_bound!
        if rem_rpm <= 1e-6:
            return max_bound, self._lane_rpm(n_norm, n_stop, n_burst, base_lane, max_bound)
        ratio = cur_rpm / rem_rpm
        if not math.isfinite(ratio) or cur_cad * ratio >= max_bound:
            return max_bound, self._lane_rpm(n_norm, n_stop, n_burst, base_lane, max_bound)
        est = min(max_bound, max(cur_cad, float(math.ceil(cur_cad * ratio))))
        est_rpm = self._lane_rpm(n_norm, n_stop, n_burst, base_lane, est)
        while est_rpm > rem_rpm and est < max_bound:
            est = min(max_bound, est + 1.0)
            est_rpm = self._lane_rpm(n_norm, n_stop, n_burst, base_lane, est)
        return est, est_rpm

    def workload_profile(self, states, now, *, needs_polling_fn=None):
        """Compute two-lane REST demand (including burst/stoppage modifiers), elastic overload stretch, Tier <= 1 reserved RPM, and 503 probe count (PL-64, PL-68, P1-3)."""
        now_ts = now.timestamp()
        horizon = now + timedelta(seconds=60)
        hot_in_play = 0
        warm_norm = warm_stop = warm_burst = 0
        cold_norm = cold_stop = cold_burst = 0
        core_in_play_pending = 0
        active_streams = 0
        probe_overhead_rpm = 0.0
        tier1_non_inplay_rpm = 0.0
        n_probes = 0
        has_tier2_due = False
        for s in states:
            exp = s.get("expires_at")
            if exp is not None and exp <= now_ts:
                continue
            if (
                s.get("core_complete_at")
                or s.get("key_retired")
                or s.get("out_of_scope")
                or s.get("replaced_by")
                or _is_incomplete_rotation_dest(s)
            ):
                continue
            if needs_polling_fn is not None and not needs_polling_fn(s, now):
                continue
            key = s.get("provider_match")
            slot = self._streams.get(key)
            if slot is not None:
                active_streams += 1
                confirmation = self._quiet_confirmation_at(slot, s)
                if confirmation is not None and confirmation <= horizon:
                    rate = 60.0 / STREAM_QUIET_CONFIRMATION.total_seconds()
                    probe_overhead_rpm += rate
                    tier1_non_inplay_rpm += rate
                continue
            status = s.get("status")
            kickoff = _when(s.get("kickoff_at"))
            is_staging = s.get("staging") is True
            if is_staging:
                if kickoff is not None and now >= kickoff + MAX_STAGING_POLL_SPAN:
                    continue
            else:
                if s.get("live_finalized"):
                    continue
                if status == "abandoned" and self.explicit_cancellations:
                    continue
                if status == "finished":
                    prov_since = _when(s.get("provisional_finished_since") or s.get("finished_at"))
                    if prov_since is not None and now >= prov_since + PROVISIONAL_FINISH_WAIT:
                        continue
            skip_until = self._match_skip_until.get(key)
            if skip_until is not None and skip_until > horizon:
                continue
            last_poll = self._seed_last_poll(s)
            kickoff_probe_reset = (
                status == "scheduled"
                and kickoff is not None
                and now >= kickoff
                and (last_poll is None or last_poll < kickoff)
            )
            is_503 = (key in self._match_503_backoff) and not is_staging and not kickoff_probe_reset
            if is_503:
                n_probes += 1
                continue
            core_in_play = s.get("core_status") in ("in_play", "suspended")
            if is_staging:
                stg_cad = max(MIN_POLL_FLOOR_SECONDS, min(30.0, self.base_poll_interval * self._adaptive_mult))
                rate = 60.0 / stg_cad
                probe_overhead_rpm += rate
                tier1_non_inplay_rpm += rate
            elif status == "in_play":
                lane = self._in_play_lane(s, now)
                if lane == "hot":
                    hot_in_play += 1
                elif lane == "warm":
                    if self._is_event_burst(s, now):
                        warm_burst += 1
                    elif self._is_stoppage_window(s):
                        warm_stop += 1
                    else:
                        warm_norm += 1
                else:
                    if self._is_event_burst(s, now):
                        cold_burst += 1
                    elif self._is_stoppage_window(s):
                        cold_stop += 1
                    else:
                        cold_norm += 1
            else:
                cad = self._cadence_seconds(s, now, active_in_play=1, probe_overhead=0)
                if cad is None:
                    stagger = self._kickoff_stagger_seconds(s, key, now)
                    due = (kickoff + timedelta(seconds=stagger)) if kickoff is not None else None
                    if due is None or due > horizon:
                        continue
                    eff_cad = 60.0
                else:
                    due = (last_poll + timedelta(seconds=cad)) if last_poll is not None else now
                    explicit_next = self._match_next_poll.get(key)
                    if explicit_next is not None and explicit_next > due:
                        due = explicit_next
                    if due > horizon:
                        continue
                    eff_cad = max(MIN_POLL_FLOOR_SECONDS, float(cad))
                rate = 60.0 / eff_cad
                probe_overhead_rpm += rate
                if status == "half_time" or core_in_play:
                    tier1_non_inplay_rpm += rate
                else:
                    has_tier2_due = True
        warm_in_play = warm_norm + warm_stop + warm_burst
        cold_in_play = cold_norm + cold_stop + cold_burst
        hot_eff = hot_in_play + core_in_play_pending
        eff_in_play = hot_eff + warm_in_play + cold_in_play
        if n_probes > 0 and self.max_rpm > 1:
            probe_overhead_rpm = max(probe_overhead_rpm, 1.0)
        hot_cad = max(MIN_POLL_FLOOR_SECONDS, self.base_poll_interval * self._adaptive_mult)
        warm_base = max(MIN_POLL_FLOOR_SECONDS, SCORE_WARM_CADENCE * self._adaptive_mult)
        cold_base = max(MIN_POLL_FLOOR_SECONDS, SCORE_COLD_CADENCE * self._adaptive_mult)
        warm_cad = warm_base
        cold_cad = cold_base
        bounded_overhead = min(float(max(0.0, probe_overhead_rpm)), self.max_rpm * 0.5)
        target_rpm = max(1.0, float(self.max_rpm) * OVERLOAD_TARGET_RATIO - bounded_overhead)
        if eff_in_play > 0:
            hot_rpm = hot_eff * (60.0 / hot_cad)
            warm_rpm = self._lane_rpm(warm_norm, warm_stop, warm_burst, warm_base, warm_cad)
            cold_rpm = self._lane_rpm(cold_norm, cold_stop, cold_burst, cold_base, cold_cad)
            if hot_rpm + warm_rpm + cold_rpm > target_rpm:
                # PL-68 / P1-3: elastic overload cascade within target_rpm (92% of max_rpm):
                # 1. Soft-stretch COLD up to SCORE_COLD_STRETCH_CAP
                if cold_in_play > 0:
                    cold_cad, cold_rpm = self._stretch_lane_cadence(
                        cold_norm, cold_stop, cold_burst, cold_base, cold_cad,
                        max(0.0, target_rpm - hot_rpm - warm_rpm), cap=SCORE_COLD_STRETCH_CAP,
                    )
                # 2. Soft-stretch WARM up to SCORE_WARM_STRETCH_CAP
                if hot_rpm + warm_rpm + cold_rpm > target_rpm and warm_in_play > 0:
                    warm_cad, warm_rpm = self._stretch_lane_cadence(
                        warm_norm, warm_stop, warm_burst, warm_base, warm_cad,
                        max(0.0, target_rpm - hot_rpm - cold_rpm), cap=SCORE_WARM_STRETCH_CAP,
                    )
                # 3. Stretch HOT: pure-HOT keeps max_rpm headroom (R5 P1-1A), mixed slates stay within target_rpm (R2-P2-1)
                if hot_rpm + warm_rpm + cold_rpm > target_rpm and hot_eff > 0:
                    hot_ceiling = (
                        float(self.max_rpm) - bounded_overhead
                        if (warm_in_play == 0 and cold_in_play == 0)
                        else target_rpm
                    )
                    rem_for_hot = max(1.0, hot_ceiling - warm_rpm - cold_rpm)
                    hot_cad = min(600.0, max(hot_cad, float(math.ceil(hot_eff * 60.0 / rem_for_hot))))
                    hot_rpm = hot_eff * (60.0 / hot_cad)
                # 4. Hard-stretch COLD then WARM (capped at 600s, never OverflowError) if STILL above target_rpm
                if hot_rpm + warm_rpm + cold_rpm > target_rpm and cold_in_play > 0:
                    cold_cad, cold_rpm = self._stretch_lane_cadence(
                        cold_norm, cold_stop, cold_burst, cold_base, cold_cad,
                        max(0.0, target_rpm - hot_rpm - warm_rpm), cap=None,
                    )
                if hot_rpm + warm_rpm + cold_rpm > target_rpm and warm_in_play > 0:
                    warm_cad, warm_rpm = self._stretch_lane_cadence(
                        warm_norm, warm_stop, warm_burst, warm_base, warm_cad,
                        max(0.0, target_rpm - hot_rpm - cold_rpm), cap=None,
                    )
            in_play_rpm = hot_rpm + warm_rpm + cold_rpm
        else:
            in_play_rpm = 0.0
        # PL-42 (P1-6) / R4-P2-4: reserve Tier-1 SSE headroom whenever active streams exist, while keeping
        # >= 1 RPM unreserved whenever ANY Tier-2 due probe (503 or newly kicked-off scheduled match) needs a slot!
        stream_headroom_rpm = (
            min(MAX_STREAMS, max(2, active_streams), max(1, self.max_rpm // 2))
            if active_streams > 0
            else 0
        )
        has_tier2_due = has_tier2_due or (n_probes > 0)
        # R4-P2-4 / R5-P2-5: leave >= 1 RPM for Tier-2 due probes; at max_rpm==1 with no REST in-play work, don't pin reserved_rpm=1!
        if has_tier2_due and self.max_rpm > 1:
            reserved_cap = self.max_rpm - 1
        elif has_tier2_due and self.max_rpm == 1 and eff_in_play == 0:
            reserved_cap = 0
        else:
            reserved_cap = self.max_rpm
        reserved_rpm = min(reserved_cap, math.ceil(in_play_rpm + tier1_non_inplay_rpm + stream_headroom_rpm))
        return {
            "active_in_play": eff_in_play,
            "hot_in_play": hot_in_play,
            "warm_in_play": warm_in_play,
            "cold_in_play": cold_in_play,
            "hot_cadence": hot_cad,
            "warm_cadence": warm_cad,
            "cold_cadence": cold_cad,
            "projected_rpm": round(in_play_rpm + probe_overhead_rpm, 2),
            "probe_overhead": probe_overhead_rpm,
            "reserved_rpm": reserved_rpm,
            "n_probes": n_probes,
        }

    def _cadence_seconds(
        self,
        state,
        now,
        active_in_play=1,
        probe_overhead=0,
        *,
        hot_cadence=None,
        warm_cadence=None,
        cold_cadence=None,
    ):
        status = state.get("status")
        kickoff = _when(state.get("kickoff_at"))
        if state.get("staging") is True:
            return max(MIN_POLL_FLOOR_SECONDS, min(30.0, self.base_poll_interval * self._adaptive_mult))
        if status in ("finished", "abandoned"):
            return 30.0
        if status == "half_time":
            ht_since = self._half_time_since(state, now)
            elapsed = max(0.0, (now - ht_since).total_seconds()) if ht_since is not None else 0.0
            if elapsed < HT_DEADZONE_SECONDS:
                return 90.0 if self._is_detail_hot(state, now) else 120.0
            if elapsed <= HT_RECLAIM_WINDOW_END:
                return 20.0
            return 60.0
        if status == "scheduled":
            if kickoff is None:
                return 60.0
            delta = (now - kickoff).total_seconds()
            if delta < 0:
                return None  # PL-67: 0 automatic REST calls before kickoff
            if 0 <= delta <= 180:
                if self._is_detail_hot(state, now) or self._stream_comp_tier(state) <= 1:
                    return 15.0  # PL-47 / PL-67: fast kickoff detection for HOT / Big-5 / UCL
                return 30.0
            if delta <= 900:
                return 60.0
            if delta <= 2700:
                return 120.0
            return 180.0
        # in_play: two-lane cadence (DETAIL-HOT / SCORE-WARM / SCORE-COLD) + football-physics modifiers (PL-64, PL-66, PL-68).
        lane = self._in_play_lane(state, now)
        if lane == "hot":
            if hot_cadence is not None:
                return max(MIN_POLL_FLOOR_SECONDS, float(hot_cadence))
            bounded_overhead = min(float(max(0.0, probe_overhead)), self.max_rpm * 0.5)
            avail_rpm = max(1.0, float(self.max_rpm) - bounded_overhead)
            rpm_interval = math.ceil(max(1, active_in_play) * 60.0 / avail_rpm)
            return max(MIN_POLL_FLOOR_SECONDS, self.base_poll_interval * self._adaptive_mult, float(rpm_interval))
        if lane == "warm":
            base_lane = max(MIN_POLL_FLOOR_SECONDS, SCORE_WARM_CADENCE * self._adaptive_mult)
            cad = float(warm_cadence) if warm_cadence is not None else base_lane
        else:
            base_lane = max(MIN_POLL_FLOOR_SECONDS, SCORE_COLD_CADENCE * self._adaptive_mult)
            cad = float(cold_cadence) if cold_cadence is not None else base_lane
        scale = max(1.0, cad / base_lane)
        c_norm = max(MIN_POLL_FLOOR_SECONDS, cad)
        if self._is_event_burst(state, now):
            burst_base = min(base_lane, max(EVENT_BURST_CADENCE, self.base_poll_interval * self._adaptive_mult))
            return min(c_norm, max(MIN_POLL_FLOOR_SECONDS, round(burst_base * scale, 1)))
        if self._is_stoppage_window(state):
            stop_base = max(EVENT_BURST_CADENCE, round(base_lane / 2.0, 1))
            return min(c_norm, max(MIN_POLL_FLOOR_SECONDS, round(stop_base * scale, 1)))
        return c_norm

    def _seed_last_poll(self, state):
        key = state.get("provider_match")
        if not key:
            return None
        persisted = _when(state.get("last_polled_at"))
        cached = self._match_last_poll.get(key)
        if persisted is not None and (cached is None or persisted > cached):
            self._match_last_poll[key] = persisted
            return persisted
        return cached

    def _quiet_confirmation_at(self, slot, state):
        """Date of the next REST confirmation while an established stream sends only heartbeats (PL-41: anchored to opened_at)."""
        if slot.state != "open":
            return None
        stream_anchor = slot.last_snapshot_at or slot.opened_at
        if stream_anchor is None:
            return None
        last_poll = self._seed_last_poll(state)
        anchor = max(last_poll, stream_anchor) if last_poll is not None else stream_anchor
        return anchor + STREAM_QUIET_CONFIRMATION

    def next_poll_at(
        self,
        state,
        now,
        *,
        active_in_play=1,
        probe_overhead=0,
        n_probes=0,
        reserved_rpm=0,
        hot_cadence=None,
        warm_cadence=None,
        cold_cadence=None,
    ):
        key = state.get("provider_match")
        status = state.get("status")
        kickoff = _when(state.get("kickoff_at"))
        if (
            state.get("core_complete_at")
            or state.get("key_retired")
            or state.get("out_of_scope")
            or state.get("replaced_by")
            or _is_incomplete_rotation_dest(state)
        ):
            return None
        confirmation = None
        slot = self._streams.get(key)
        if slot is not None:
            confirmation = self._quiet_confirmation_at(slot, state)
            if confirmation is None:
                return None
        # Claude P2-1 / R4 P2-2: interrupted staging=True stays pollable up to MAX_STAGING_POLL_SPAN.
        if state.get("staging") is True:
            if kickoff is not None and now >= kickoff + MAX_STAGING_POLL_SPAN:
                return None
        else:
            if state.get("live_finalized"):
                return None
            if status == "abandoned" and self.explicit_cancellations:
                return None
            if status == "finished":
                prov_since = _when(state.get("provisional_finished_since") or state.get("finished_at"))
                if prov_since is not None and now >= prov_since + PROVISIONAL_FINISH_WAIT:
                    return None

        global_wait = self._global_pause_until(now)

        # Per-match skip (403/404).
        skip_until = self._match_skip_until.get(key)
        if skip_until is not None and skip_until > now:
            return max(skip_until, global_wait) if global_wait else skip_until

        # R2-P2-8: discard any 503 backoff recorded against a prior kickoff timestamp once the fixture rescheduled!
        if key in self._match_503_kickoff and kickoff is not None and self._match_503_kickoff[key] != kickoff:
            self.clear_503_backoff(key)

        last_poll = self._seed_last_poll(state)
        cadence = self._cadence_seconds(
            state,
            now,
            active_in_play=active_in_play,
            probe_overhead=probe_overhead,
            hot_cadence=hot_cadence,
            warm_cadence=warm_cadence,
            cold_cadence=cold_cadence,
        )
        if cadence is None:
            # Explicit pre-kickoff 503 poll within <= 5 min of kickoff (P2-06) still honors its scheduled retry;
            # if kickoff moved > 5 min into the future (rescheduled, P2-6), clear stale 503 backoff and wait until kickoff!
            if key in self._match_503_next_poll:
                if kickoff is not None and (kickoff - now).total_seconds() > 300.0:
                    self.clear_503_backoff(key)
                else:
                    due = self._match_503_next_poll[key]
                    if last_poll is not None:
                        floor_at = last_poll + timedelta(seconds=MIN_POLL_FLOOR_SECONDS)
                        if due < floor_at:
                            due = floor_at
                    return max(due, global_wait) if global_wait else due
            stagger = self._kickoff_stagger_seconds(state, key, now)
            return (kickoff + timedelta(seconds=stagger)) if kickoff is not None else None

        # Immediate (or deterministically staggered) probe at kickoff if last poll (or 503 backoff) was before kickoff!
        if status == "scheduled" and kickoff is not None and now >= kickoff and (last_poll is None or last_poll < kickoff):
            stagger = self._kickoff_stagger_seconds(state, key, now)
            self._match_503_backoff.pop(key, None)
            self._match_503_next_poll.pop(key, None)
            if self._match_next_poll.get(key) is not None and self._match_next_poll[key] > now:
                self._match_next_poll.pop(key, None)
            ko_due = kickoff + timedelta(seconds=stagger)
            due = self._match_first_due.setdefault(key, now) if now >= ko_due else ko_due
        elif key in self._match_503_next_poll:
            # Claude R4 P1-1: pace combined 503 probes within leftover RPM `(max_rpm - reserved_rpm)` while keeping PL-20 15..30s floor!
            due = self._match_503_next_poll[key]
            if n_probes > 0:
                probe_budget_rpm = max(1, self.max_rpm - max(0, int(reserved_rpm)))
                paced_503 = max(self._match_503_backoff.get(key, 15.0), float(n_probes) * 60.0 / float(probe_budget_rpm))
                if last_poll is not None:
                    paced_due = last_poll + timedelta(seconds=paced_503)
                    if paced_due > due:
                        due = paced_due
        elif last_poll is None:
            # Astra P1-09: preserve persistent first-due timestamp across rounds so newly discovered matches age fairly!
            due = self._match_first_due.setdefault(key, now)
        else:
            due = last_poll + timedelta(seconds=min(float(cadence), 600.0))

        # Restart-safe 10s floor ALWAYS applies.
        if last_poll is not None:
            floor_at = last_poll + timedelta(seconds=MIN_POLL_FLOOR_SECONDS)
            if due < floor_at:
                due = floor_at

        if confirmation is not None and confirmation > due:
            due = confirmation
        explicit_next = self._match_next_poll.get(key)
        if explicit_next is not None and explicit_next > due:
            due = explicit_next
        if global_wait is not None and global_wait > due:
            due = global_wait
        return due

    def poll_due(
        self,
        state,
        now,
        *,
        active_in_play=1,
        probe_overhead=0,
        n_probes=0,
        reserved_rpm=0,
        hot_cadence=None,
        warm_cadence=None,
        cold_cadence=None,
    ):
        due = self.next_poll_at(
            state,
            now,
            active_in_play=active_in_play,
            probe_overhead=probe_overhead,
            n_probes=n_probes,
            reserved_rpm=reserved_rpm,
            hot_cadence=hot_cadence,
            warm_cadence=warm_cadence,
            cold_cadence=cold_cadence,
        )
        return due is not None and now >= due

    def poll_priority(
        self,
        state,
        now,
        *,
        active_in_play=1,
        probe_overhead=0,
        n_probes=0,
        reserved_rpm=0,
        hot_cadence=None,
        warm_cadence=None,
        cold_cadence=None,
    ):
        """Fair tiered priority key preventing unavailable 503 probes from starving healthy/core-in-play matches (Astra P1-09)."""
        key = state.get("provider_match")
        is_503 = key in self._match_503_backoff
        last_poll = self._seed_last_poll(state)
        kickoff = _when(state.get("kickoff_at"))
        core_in_play = state.get("core_status") in ("in_play", "suspended")
        live_in_play = state.get("status") in ("in_play", "half_time")
        # R6-P2-1: classify due quiet REST confirmations on open streams as Tier 1 (matching _is_priority_state()).
        due_quiet_confirm = False
        slot = self._streams.get(key)
        if slot is not None and slot.state == "open":
            conf = self._quiet_confirmation_at(slot, state)
            if conf is not None and conf <= now:
                due_quiet_confirm = True
        due = self.next_poll_at(
            state,
            now,
            active_in_play=active_in_play,
            probe_overhead=probe_overhead,
            n_probes=n_probes,
            reserved_rpm=reserved_rpm,
            hot_cadence=hot_cadence,
            warm_cadence=warm_cadence,
            cold_cadence=cold_cadence,
        ) or now
        first_due = self._match_first_due.get(key) or kickoff or due
        if state.get("staging") is True or (
            last_poll is None
            and not is_503
            and (core_in_play or live_in_play or (kickoff is not None and now >= kickoff))
        ):
            tier = 0
        elif (live_in_play or core_in_play or due_quiet_confirm) and not is_503:
            tier = 1
        elif not is_503:
            tier = 2
        else:
            tier = 3
        # Rotate fairly within EVERY tier by oldest last_poll (or persistent first_due for unpolled matches)!
        age_key = last_poll if last_poll is not None else first_due
        return (tier, age_key, due, state["match"])

    def _apply_quota_refusal(self, utc_day, quota_item, now):
        item = quota_item or {}
        paused_ts = item.get("provider_paused_until")
        if not paused_ts:
            raw_rst = item.get("provider_reset_at")
            raw_rem_until = item.get("provider_remaining_until")
            if isinstance(raw_rst, (int, float)) and isinstance(raw_rem_until, (int, float)):
                paused_ts = min(float(raw_rst), float(raw_rem_until))
            elif isinstance(raw_rem_until, (int, float)):
                paused_ts = float(raw_rem_until)
            else:
                paused_ts = raw_rst
        if paused_ts and paused_ts > now.timestamp():
            target = datetime.fromtimestamp(paused_ts, tz=timezone.utc)
        else:
            # R5-P2-4: exact next UTC midnight 00:00:00Z (never spill past midnight via max(60, ...))!
            target = _next_utc_midnight(now)
        if self._daily_paused_until is None or target > self._daily_paused_until:
            self._daily_paused_until = target
        self.log(f"live provider=pitchapi outcome=quota_budget_paused day={utc_day} calls={item.get('live_calls')}")

    def _inflight_unacked_calls(self):
        """Count started HTTP polls & unacknowledged SSE opens (including retired handshakes & unread mailbox notices — PL-46, R1-P2-3, R2-P2-4a, R3-P2-2)."""
        dead = [sid for sid, th in self._unacked_stream_opens.items() if th is not None and not th.is_alive()]
        if dead and not self._mailbox.has_input():
            for sid in dead:
                self._unacked_stream_opens.pop(sid, None)
        active_connecting = {s.sid for s in self._streams.values() if s.state == "connecting"}
        return len(self._inflight) + len(set(self._unacked_stream_opens) | active_connecting)

    def _can_admit_call(self, now, *, check_durable=False, for_stream=False, priority=True):
        """Read-only pre-admission check (zero quota/RPM side effects) run BEFORE on_dispatch (Astra P1-04 / PL-46 / PL-68)."""
        if self._closing:
            return False
        if self._pending_embargo is not None:
            self._flush_pending_embargo(max_attempts=1, retry_sleep=0.0)
            return False
        self._prune_dispatch_window(now)
        if self._global_pause_until(now) is not None:
            return False
        if len(self._dispatch_times) >= self.max_rpm:
            return False
        if not for_stream:
            # PL-68: smooth REST token bucket (never blocks free SSE opens via for_stream=True);
            # keep small priority/SSE reserve when active streams exist so non-priority REST bursts never starve reopens!
            min_tokens = 1.0
            if not priority and self._streams:
                min_tokens += min(max(1.0, float(self._burst_cap() // 3)), float(len(self._streams)))
            if self._rest_tokens < min_tokens:
                return False
        if check_durable and self.store is not None and hasattr(self.store, "can_consume_daily_quota"):
            utc_day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
            inflight = self._inflight_unacked_calls()
            try:
                allowed, quota_item = self.store.can_consume_daily_quota(
                    utc_day,
                    self.daily_budget,
                    now=now.timestamp(),
                    reserve=self.quota_reserve,
                    inflight=inflight,
                )
            except TypeError:
                allowed, quota_item = self.store.can_consume_daily_quota(
                    utc_day,
                    self.daily_budget,
                    now=now.timestamp(),
                    reserve=self.quota_reserve,
                )
            item = quota_item or {}
            rem = item.get("provider_remaining")
            raw_reset = item.get("provider_reset_at")
            # R4-P2-3 / R10-P1-1: when remaining-only headers omitted reset_at (None), default to UTC day boundary;
            # cap block deadline with provider_remaining_until when present!
            reset_at = (
                (datetime.strptime(utc_day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() + 86400.0)
                if raw_reset is None
                else float(raw_reset)
            )
            raw_rem_until = item.get("provider_remaining_until")
            block_until = (
                min(reset_at, float(raw_rem_until))
                if isinstance(raw_rem_until, (int, float)) and not isinstance(raw_rem_until, bool)
                else reset_at
            )
            paused_until = item.get("provider_paused_until") or 0
            budget_hit = self.daily_budget > 0 and item.get("live_calls", 0) >= self.daily_budget
            if not allowed:
                # If refused strictly because in-flight calls reach quota_reserve (while provider_remaining > reserve),
                # block this burst WITHOUT latching _daily_paused_until until midnight!
                inflight_only = (
                    inflight > 0
                    and paused_until <= now.timestamp()
                    and not budget_hit
                    and rem is not None
                    and rem > self.quota_reserve
                    and (rem - inflight) <= self.quota_reserve
                )
                if not inflight_only:
                    self._apply_quota_refusal(utc_day, quota_item, now)
                return False
            if inflight > 0 and rem is not None and block_until > now.timestamp() and (rem - inflight) <= self.quota_reserve:
                return False
        return True

    def _admit_call(self, key, now, *, skip_reads=False, priority=True, poll=True):
        """Main-thread admission debit: global breakers, RPM bucket, durable DynamoDB quota & account embargo.

        poll=False (a stream open, PL-33/PL-44/PL-68) debits the same RPM slot and durable call but bypasses REST token
        pacing and leaves the REST cadence anchor alone, so a failed open never delays the REST poll it replaced."""
        if not self._can_admit_call(now, check_durable=False, for_stream=not poll, priority=priority):
            return False
        if self.store is not None and hasattr(self.store, "consume_daily_quota"):
            utc_day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
            try:
                allowed, quota_item = self.store.consume_daily_quota(
                    utc_day,
                    self.daily_budget,
                    now=now.timestamp(),
                    reserve=self.quota_reserve,
                    skip_reads=skip_reads,
                )
            except TypeError:
                allowed, quota_item = self.store.consume_daily_quota(
                    utc_day,
                    self.daily_budget,
                    now=now.timestamp(),
                    reserve=self.quota_reserve,
                )
            if not allowed:
                self._apply_quota_refusal(utc_day, quota_item, now)
                return False
        ts = now.timestamp()
        self._dispatch_times.append(ts)
        if not priority:
            self._non_priority_dispatch_times.append(ts)
        if poll:
            self._rest_tokens = max(0.0, self._rest_tokens - 1.0)
            self._match_last_poll[key] = now
            self._match_first_due.pop(key, None)
        return True

    @staticmethod
    def _superseded_by_floor(rec, receipt_ts, reset_at=None):
        """True when a durable row's provider_window_floor strictly supersedes (receipt_ts, reset_at) (R13-P1-4/5)."""
        if not isinstance(rec, dict):
            return False
        floor = rec.get("provider_window_floor")
        if not isinstance(floor, (int, float)) or isinstance(floor, bool):
            return False
        floor_f = float(floor)
        if receipt_ts < floor_f:
            return True
        if reset_at is not None and float(reset_at) <= floor_f:
            return True
        return False

    def _account_cap_with_status(self, receipt_ts):
        """Return (cap_ts_or_None, read_ok) from queued pending embargoes and quota#account (R14-P1-4 / R15-P1-4 / R15-R2-P1-4)."""
        cap = None
        for pending in self._pending_embargoes:
            p_obs = pending.get("observed_at")
            p_ru = pending.get("remaining_until")
            if (
                isinstance(p_obs, (int, float))
                and not isinstance(p_obs, bool)
                and float(p_obs) > receipt_ts
                and isinstance(p_ru, (int, float))
                and not isinstance(p_ru, bool)
            ):
                p_ru_f = float(p_ru)
                cap = p_ru_f if cap is None else min(cap, p_ru_f)
        read_ok = True
        if self.store is not None:
            has_gqa = hasattr(self.store, "get_quota_account")
            has_gs = hasattr(self.store, "get_state")
            acct = None
            if has_gqa or has_gs:
                read_ok = False
                for attempt in range(2):
                    try:
                        acct = self.store.get_quota_account() if has_gqa else self.store.get_state("quota#account")
                        read_ok = True
                        break
                    except Exception:
                        acct = None
                        if attempt == 0:
                            time.sleep(0.02)
            if isinstance(acct, dict):
                acct_obs = acct.get("provider_observed_at")
                acct_ru = acct.get("provider_remaining_until")
                if (
                    isinstance(acct_obs, (int, float))
                    and not isinstance(acct_obs, bool)
                    and float(acct_obs) > receipt_ts
                    and isinstance(acct_ru, (int, float))
                    and not isinstance(acct_ru, bool)
                ):
                    acct_ru_f = float(acct_ru)
                    cap = acct_ru_f if cap is None else min(cap, acct_ru_f)
        return cap, read_ok

    def _account_cap_for(self, receipt_ts):
        """Return strictly newer quota#account / pending-embargo remaining_until cap (R14-P1-4 / R15-P1-4) if present."""
        cap, _ = self._account_cap_with_status(receipt_ts)
        return cap

    def _sync_quota_headers(self, quota, now, *, received_at=None, persist_embargo=True, remaining_until=None):
        if not isinstance(quota, dict):
            return None
        remaining = quota.get("remaining")
        reset_seconds = quota.get("reset_seconds")
        limit = quota.get("limit")
        # R5-P1-3: anchor reset_at & utc_day to response-receipt timestamp (not late drain time)!
        receipt = received_at if received_at is not None else now
        # R3-P2-3 / R5-P1-4: clamp oversized int reset_seconds BEFORE float() and accept >= 0 so explicit
        # X-Quota-Reset: 0 is preserved as an expired deadline (receipt.timestamp()) rather than midnight fallback!
        clamped_reset = _clamp_nonneg_seconds(reset_seconds, cap=86400.0)
        reset_at = (receipt.timestamp() + clamped_reset) if clamped_reset is not None else None
        receipt_day = receipt.astimezone(timezone.utc).strftime("%Y-%m-%d")
        now_day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
        # R15-P1-2 / R15-R2-P1-3 / R15-R2-P1-4:
        # 1. Compute observation's own deadline obs_bound first so a later account cap NEVER widens it;
        # 2. Resolve (acct_cap, acct_read_ok) BEFORE calling record_provider_quota();
        # 3. Return early without writing if acct_cap <= now; clamp eff_remaining_until ONLY when acct_cap < obs_bound;
        # 4. If acct_read_ok is False and remaining <= reserve without a bounded eff_remaining_until, skip writing
        #    an uncapped exhausted zero to the day row (local/account embargo still fail closed & flush clamps)!
        acct_cap = None
        acct_cap_checked = False
        acct_read_ok = True
        eff_remaining_until = remaining_until
        skip_day_row_write = False
        if isinstance(remaining, (int, float)) and not isinstance(remaining, bool) and remaining <= self.quota_reserve:
            obs_bound = float(reset_at) if reset_at is not None else _next_utc_midnight(receipt).timestamp()
            if isinstance(eff_remaining_until, (int, float)) and not isinstance(eff_remaining_until, bool):
                obs_bound = min(obs_bound, float(eff_remaining_until))
            acct_cap, acct_read_ok = self._account_cap_with_status(receipt.timestamp())
            acct_cap_checked = True
            if acct_cap is not None:
                if acct_cap <= now.timestamp():
                    return None
                if acct_cap < obs_bound:
                    eff_remaining_until = acct_cap
            has_bounded_ru = isinstance(eff_remaining_until, (int, float)) and not isinstance(eff_remaining_until, bool)
            if not acct_read_ok and not has_bounded_ru:
                skip_day_row_write = True
        recorded = None
        if not skip_day_row_write and self.store is not None and hasattr(self.store, "record_provider_quota"):
            try:
                try:
                    recorded = self.store.record_provider_quota(
                        receipt_day,
                        remaining=remaining,
                        reset_at=reset_at,
                        limit=limit,
                        now=receipt.timestamp(),
                        paused_until=None,
                        remaining_until=eff_remaining_until,
                    )
                except TypeError:
                    recorded = self.store.record_provider_quota(
                        receipt_day,
                        remaining=remaining,
                        reset_at=reset_at,
                        limit=limit,
                        now=receipt.timestamp(),
                        paused_until=None,
                    )
            except Exception as err:
                self.log(f"live provider=pitchapi outcome=quota_telemetry_write_error error={type(err).__name__}")
        # R4-P1-1 / R6-P1-2: never trigger or extend an embargo on a reset-only (remaining is None) response,
        # or when DAILY_QUOTA_EXCEEDED handles its own embargo with Retry-After / superseded-window precedence!
        if remaining is None or not persist_embargo:
            return recorded
        external_cap = None
        existing_rec_rst = None
        existing_rec_rem_until = None
        if isinstance(recorded, dict):
            # R13-P1-4 / R13-P1-5: reject observations strictly older than provider_window_floor (or reset_at <= floor)!
            if self._superseded_by_floor(recorded, receipt.timestamp(), reset_at):
                return recorded
            rec_rst = recorded.get("provider_reset_at")
            # R4-P1-1 / R12-P1-4: if durable store held a strictly newer reset window (float > 60.0 s),
            # return immediately without latching any pause or embargo!
            if reset_at is not None and isinstance(rec_rst, (int, float)) and float(rec_rst) > float(reset_at) + 60.0:
                return recorded
            # R4-P1-1: when durable store returned a dict, trust ONLY recorded.get("provider_remaining")
            # (never fall back to incoming `remaining` when provider_remaining is absent on a newer reset-only row!).
            effective_remaining = recorded.get("provider_remaining")
        else:
            # R14-P1-5 / R15-P1-3 / R15-R2-P1-6: when record_provider_quota failed/skipped (recorded is None), STILL inspect
            # durable receipt-day row for provider_window_floor / newer window / newer healthy count / known same-window reset & remaining_until!
            if self.store is not None and hasattr(self.store, "get_state"):
                try:
                    existing = self.store.get_state(f"quota#utc#{receipt_day}")
                except Exception:
                    existing = None
                if isinstance(existing, dict):
                    if self._superseded_by_floor(existing, receipt.timestamp(), reset_at):
                        return None
                    ex_rst = existing.get("provider_reset_at")
                    if reset_at is not None and isinstance(ex_rst, (int, float)) and float(ex_rst) > float(reset_at) + 60.0:
                        return None
                    ex_rem = existing.get("provider_remaining")
                    ex_obs = existing.get("provider_observed_at")
                    ex_newer_obs = isinstance(ex_obs, (int, float)) and not isinstance(ex_obs, bool) and float(ex_obs) > receipt.timestamp()
                    if reset_at is None and ex_newer_obs and isinstance(ex_rem, (int, float)) and not isinstance(ex_rem, bool) and ex_rem > self.quota_reserve:
                        return None
                    ex_ru = existing.get("provider_remaining_until")
                    if ex_newer_obs and isinstance(ex_ru, (int, float)) and not isinstance(ex_ru, bool):
                        ex_cap = min(float(ex_rst), float(ex_ru)) if isinstance(ex_rst, (int, float)) else float(ex_ru)
                        external_cap = ex_cap if external_cap is None else min(external_cap, ex_cap)
                    if (
                        reset_at is None
                        and isinstance(ex_rst, (int, float))
                        and not isinstance(ex_rst, bool)
                        and float(ex_rst) > receipt.timestamp()
                    ):
                        existing_rec_rst = float(ex_rst)
                    # R15-R2-P1-6: carry forward same-window active provider_remaining_until whenever an equivalent
                    # same-window merge would preserve it (e.g. ex_newer_obs or ex_rem <= remaining with ex_ru > receipt)!
                    same_win_ex = not (
                        (isinstance(ex_rst, (int, float)) and float(ex_rst) <= receipt.timestamp())
                        or (reset_at is not None and isinstance(ex_rst, (int, float)) and float(reset_at) > float(ex_rst) + 60.0)
                    )
                    if (
                        same_win_ex
                        and isinstance(ex_ru, (int, float))
                        and not isinstance(ex_ru, bool)
                        and (
                            ex_newer_obs
                            or (
                                float(ex_ru) > receipt.timestamp()
                                and isinstance(ex_rem, (int, float))
                                and not isinstance(ex_rem, bool)
                                and int(ex_rem) <= int(remaining)
                            )
                        )
                    ):
                        existing_rec_rem_until = float(ex_ru)
            # No store or transient write error -> fail closed on incoming remaining!
            effective_remaining = remaining
        if effective_remaining is not None and effective_remaining <= self.quota_reserve:
            # R4-P1-1 / R5-P1-4 / R5-P2-4 / R11-P1-1 / R13-P1-2 / R15-P1-3 / R15-R2-P1-6: cap stored deadline with
            # min(provider_reset_at, provider_remaining_until), honoring known existing same-window reset & remaining_until when recorded is None!
            rec_rst = recorded.get("provider_reset_at") if isinstance(recorded, dict) else existing_rec_rst
            rec_rem_until = recorded.get("provider_remaining_until") if isinstance(recorded, dict) else existing_rec_rem_until
            has_rem_until = isinstance(rec_rem_until, (int, float)) and not isinstance(rec_rem_until, bool)
            has_rec_rst = isinstance(rec_rst, (int, float)) and not isinstance(rec_rst, bool)
            # R13-P1-6 / R14-P1-6 / R15-R2-P1-7: a previous-day response draining after UTC midnight MUST NOT embargo quota#account
            # when today's UTC row already holds a superseding healthy window / floor, and MUST respect any newer
            # today provider_remaining_until cap!
            if receipt_day < now_day and self.store is not None and hasattr(self.store, "get_state"):
                try:
                    today_rec = self.store.get_state(f"quota#utc#{now_day}")
                except Exception:
                    today_rec = None
                if isinstance(today_rec, dict):
                    eff_reset_chk = float(reset_at) if reset_at is not None else (float(rec_rst) if has_rec_rst else None)
                    if self._superseded_by_floor(today_rec, receipt.timestamp(), eff_reset_chk):
                        return recorded
                    t_rem = today_rec.get("provider_remaining")
                    t_rst = today_rec.get("provider_reset_at")
                    if eff_reset_chk is not None and isinstance(t_rst, (int, float)) and float(t_rst) > eff_reset_chk + 60.0:
                        return recorded
                    # R15-R2-P1-7: check incoming response's own `reset_at is None` (NOT recovered existing_rec_rst) for healthy later-day supersession!
                    if reset_at is None and isinstance(t_rem, (int, float)) and not isinstance(t_rem, bool) and t_rem > self.quota_reserve:
                        return recorded
                    t_rem_until = today_rec.get("provider_remaining_until")
                    t_obs = today_rec.get("provider_observed_at")
                    if (
                        isinstance(t_rem_until, (int, float))
                        and not isinstance(t_rem_until, bool)
                        and isinstance(t_obs, (int, float))
                        and not isinstance(t_obs, bool)
                        and float(t_obs) > receipt.timestamp()
                    ):
                        t_cap = min(float(t_rst), float(t_rem_until)) if isinstance(t_rst, (int, float)) else float(t_rem_until)
                        external_cap = t_cap if external_cap is None else min(external_cap, t_cap)
            # R14-P1-4 / R15-P1-2: also consult quota#account for any strictly newer capped embargo (if not already fetched)!
            if not acct_cap_checked:
                acct_cap = self._account_cap_for(receipt.timestamp())
            if acct_cap is not None:
                external_cap = acct_cap if external_cap is None else min(external_cap, acct_cap)
            if has_rec_rst and has_rem_until:
                eff_rec_deadline = min(float(rec_rst), float(rec_rem_until))
            elif has_rem_until:
                eff_rec_deadline = float(rec_rem_until)
            elif has_rec_rst:
                eff_rec_deadline = float(rec_rst)
            else:
                eff_rec_deadline = None
            has_arg_rem_until = isinstance(eff_remaining_until, (int, float)) and not isinstance(eff_remaining_until, bool)
            if recorded is None and has_arg_rem_until and eff_rec_deadline is not None:
                eff_rec_deadline = min(eff_rec_deadline, float(eff_remaining_until))
                has_rem_until = True
            if eff_rec_deadline is not None:
                if eff_rec_deadline > now.timestamp():
                    target = datetime.fromtimestamp(eff_rec_deadline, tz=timezone.utc)
                    embargo_reset_at = eff_rec_deadline
                elif not has_rem_until and reset_at is not None and reset_at > now.timestamp():
                    target = datetime.fromtimestamp(reset_at, tz=timezone.utc)
                    embargo_reset_at = reset_at
                else:
                    return recorded
            elif has_arg_rem_until:
                arg_deadline = min(float(reset_at), float(eff_remaining_until)) if reset_at is not None else float(eff_remaining_until)
                if arg_deadline <= now.timestamp():
                    return recorded
                target = datetime.fromtimestamp(arg_deadline, tz=timezone.utc)
                embargo_reset_at = arg_deadline
            elif reset_at is not None:
                if reset_at <= now.timestamp():
                    return recorded
                target = datetime.fromtimestamp(reset_at, tz=timezone.utc)
                embargo_reset_at = reset_at
            else:
                target = _next_utc_midnight(receipt)
                if target <= now:
                    return recorded
                embargo_reset_at = None
            if external_cap is not None:
                if external_cap <= now.timestamp():
                    return recorded
                cap_dt = datetime.fromtimestamp(external_cap, tz=timezone.utc)
                if cap_dt < target:
                    target = cap_dt
                    embargo_reset_at = external_cap
            wait = max(0.0, (target - now).total_seconds())
            paused_until_ts = target.timestamp()
            prev_dp = self._daily_paused_until
            widened = prev_dp is None or target > prev_dp
            if widened:
                self._daily_paused_until = target
            self.log(f"live provider=pitchapi outcome=quota_budget_paused remaining={effective_remaining} reserve={self.quota_reserve} reset_s={int(round(wait))}")
            # Astra P1-03 / R14-P1-4 / R15-P1-4 / R15-R2-P1-3/4/8: queue & flush ordered per-observation embargo!
            embargo_rem_until = None
            if isinstance(rec_rem_until, (int, float)) and not isinstance(rec_rem_until, bool):
                embargo_rem_until = float(rec_rem_until)
            elif has_arg_rem_until:
                embargo_rem_until = float(eff_remaining_until)
            if external_cap is not None and external_cap <= paused_until_ts and (embargo_rem_until is None or external_cap < embargo_rem_until):
                embargo_rem_until = external_cap
            self._queue_pending_embargo(
                paused_until_ts,
                remaining=effective_remaining,
                limit=limit,
                reset_at=embargo_reset_at,
                now=now.timestamp(),
                observed_at=receipt.timestamp(),
                remaining_until=embargo_rem_until,
                prev_daily_paused=prev_dp if widened else _UNSET,
                receipt_day=receipt_day,
                day_row_written=(recorded is not None),
                daily_target=target,
            )
            self._flush_pending_embargo(max_attempts=2, retry_sleep=0.02)
        return recorded

    def _plan_healthy_recently(self, now):
        return (
            self._last_current_season_ok_at is not None
            and (now - self._last_current_season_ok_at) <= PLAN_HEALTHY_SUPPRESS_WINDOW
        )

    def _evaluate_plan_breaker(self, key, now):
        cutoff = now - PLAN_BREAKER_WINDOW
        self._plan_403_window = {mid: ts for mid, ts in self._plan_403_window.items() if ts > cutoff}
        if len(self._plan_403_window) >= 3 and not self._plan_healthy_recently(now):
            self._plan_breaker_until = now + PLAN_BREAKER_TTL
            self.log(f"live provider=pitchapi fixture={key} outcome=plan_upgrade_required scope=global matches={len(self._plan_403_window)}")
        else:
            self.log(f"live provider=pitchapi fixture={key} outcome=plan_upgrade_required scope=match")

    def _handle_fetch_error(self, fixture, error, now, *, defer_plan_breaker=False, received_at=None):
        key = fixture.key
        code = error.code
        status = getattr(error, "status", None)
        receipt = received_at if received_at is not None else now
        quota = getattr(error, "quota", None)
        is_daily_quota = code == "DAILY_QUOTA_EXCEEDED"
        is_rate_limit = code == "RATE_LIMIT_EXCEEDED"
        if not is_daily_quota and not is_rate_limit:
            self._sync_quota_headers(quota, now, received_at=receipt, persist_embargo=True)

        if code in ("UNAUTHORIZED", "SUBSCRIPTION_SUSPENDED") or status == 401:
            auth_code = code if code in ("UNAUTHORIZED", "SUBSCRIPTION_SUSPENDED") else "UNAUTHORIZED"
            self.auth_failed = True
            self.log(f"live provider=pitchapi fixture={key} outcome=auth_failed code={auth_code}")
            raise AuthFailedError(auth_code)

        if is_daily_quota:
            # R5-P1-5 / R6-P1-2 / R7-P1-2 / R8-P1-1 / R8-P1-2 / R9-P1-1 / R10-P1-1 / R10-P1-2 / R10-P1-4 / R12-P1-1 / R12-P1-4:
            # 1. Resolve refusal target first (preserving exact absolute HTTP-date retry_after_at!).
            # 2. Drop already-expired refusals (target <= now) BEFORE writing any stale remaining=0 telemetry!
            # 3. Check pre-existing durable rows for supersession / newer noon remaining_until cap BEFORE writing telemetry:
            #    - Explicit X-Quota-Reset compares float reset windows (60.0 s);
            #    - Reset-less 429s NEVER guess cand_rst_ts from Retry-After or midnight: a healthy row supersedes
            #      iff strictly newer UTC day OR strictly newer monotonic provider_observed_at;
            #    - Any strictly newer exhausted row (rec_obs > receipt) carrying provider_remaining_until in the same
            #      or newer window caps target = min(target, rem_until) so an older explicit-reset 429 never widens to midnight!
            retry_s = _clamp_nonneg_seconds(getattr(error, "retry_after", None), cap=86400.0)
            retry_after_at = getattr(error, "retry_after_at", None)
            q_reset_s = _clamp_nonneg_seconds(quota.get("reset_seconds") if isinstance(quota, dict) else None, cap=86400.0)
            if isinstance(retry_after_at, datetime):
                target = retry_after_at
                has_explicit_retry = True
            elif retry_s is not None and retry_s > 0:
                target = receipt + timedelta(seconds=retry_s)
                has_explicit_retry = True
            elif q_reset_s is not None:
                target = receipt + timedelta(seconds=q_reset_s)
                has_explicit_retry = False
            else:
                target = _next_utc_midnight(receipt)
                has_explicit_retry = False

            if target <= now:
                self.log(f"live provider=pitchapi fixture={key} outcome=daily_quota_expired")
                return None

            receipt_day = receipt.astimezone(timezone.utc).strftime("%Y-%m-%d")
            now_day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
            candidates = []
            if self.store is not None and hasattr(self.store, "get_state"):
                for day_key in (receipt_day,) if receipt_day == now_day else (receipt_day, now_day):
                    try:
                        rec = self.store.get_state(f"quota#utc#{day_key}")
                    except Exception:
                        rec = None
                    if isinstance(rec, dict):
                        candidates.append((day_key, rec))

            def _check_row(day_key, rec):
                rec_rst = rec.get("provider_reset_at")
                rec_rem = rec.get("provider_remaining")
                rec_obs = rec.get("provider_observed_at")
                rec_rem_until = rec.get("provider_remaining_until")
                cand_rst_ts = (receipt.timestamp() + q_reset_s) if q_reset_s is not None else None
                # R13-P1-4 / R13-P1-5: any durable provider_window_floor strictly past receipt (or >= cand_rst_ts)
                # supersedes this old-window 429 before any telemetry or account embargo can be written!
                if self._superseded_by_floor(rec, receipt.timestamp(), cand_rst_ts):
                    return "superseded", rec_rem, None
                has_rem_until = isinstance(rec_rem_until, (int, float)) and not isinstance(rec_rem_until, bool)
                newer_obs = isinstance(rec_obs, (int, float)) and float(rec_obs) > receipt.timestamp()
                if q_reset_s is not None:
                    if isinstance(rec_rst, (int, float)) and float(rec_rst) > cand_rst_ts + 60.0:
                        if isinstance(rec_rem, (int, float)) and rec_rem > self.quota_reserve:
                            return "superseded", rec_rem, None
                        if isinstance(rec_rem, (int, float)) and rec_rem <= self.quota_reserve:
                            if has_rem_until:
                                eff_cap = min(float(rec_rst), float(rec_rem_until))
                                if newer_obs:
                                    return "capped_exhausted", rec_rem, eff_cap
                                if eff_cap > now.timestamp():
                                    return "exhausted", rec_rem, eff_cap
                            else:
                                return "exhausted", rec_rem, float(rec_rst)
                    # R12-P1-1: same-or-newer window with strictly newer exhausted provider_remaining_until caps older explicit-reset 429!
                    if (
                        isinstance(rec_rem, (int, float))
                        and rec_rem <= self.quota_reserve
                        and has_rem_until
                        and newer_obs
                        and (rec_rst is None or float(rec_rst) >= cand_rst_ts - 60.0)
                    ):
                        eff_cap = min(float(rec_rst), float(rec_rem_until)) if isinstance(rec_rst, (int, float)) else float(rec_rem_until)
                        return "capped_exhausted", rec_rem, eff_cap
                    return None, None, None
                if isinstance(rec_rem, (int, float)) and rec_rem > self.quota_reserve:
                    if day_key > receipt_day:
                        return "superseded", rec_rem, None
                    if newer_obs:
                        return "superseded", rec_rem, None
                if (
                    isinstance(rec_rem, (int, float))
                    and rec_rem <= self.quota_reserve
                    and has_rem_until
                    and newer_obs
                    and day_key >= receipt_day
                ):
                    eff_cap = min(float(rec_rst), float(rec_rem_until)) if isinstance(rec_rst, (int, float)) else float(rec_rem_until)
                    return "capped_exhausted", rec_rem, eff_cap
                return None, None, None

            newer_exhausted_rst = None
            newer_capped_until = self._account_cap_for(receipt.timestamp())
            for day_key, rec in candidates:
                verdict, rec_rem, val_ts = _check_row(day_key, rec)
                if verdict == "superseded":
                    self.log(f"live provider=pitchapi fixture={key} outcome=daily_quota_superseded remaining={rec_rem}")
                    return None
                if verdict == "exhausted" and val_ts is not None:
                    if newer_exhausted_rst is None or val_ts > newer_exhausted_rst:
                        newer_exhausted_rst = val_ts
                elif verdict == "capped_exhausted" and val_ts is not None:
                    if newer_capped_until is None or val_ts < newer_capped_until:
                        newer_capped_until = val_ts

            if newer_capped_until is not None:
                target = min(target, datetime.fromtimestamp(newer_capped_until, tz=timezone.utc))
                if target <= now:
                    self.log(f"live provider=pitchapi fixture={key} outcome=daily_quota_expired")
                    return None

            # R13-P1-1 / PL-58: Record telemetry ONLY when active & NOT superseded; NEVER synthesize fake
            # provider_reset_at or provider_remaining_until from a fallback UTC midnight target when both
            # X-Quota-Reset and Retry-After are absent (preserves _sync_quota_headers acct_read_ok fail-closed guard).
            q_rem = quota.get("remaining") if isinstance(quota, dict) else None
            q_rem_exhausted = (
                isinstance(q_rem, (int, float))
                and not isinstance(q_rem, bool)
                and q_rem <= self.quota_reserve
            )
            rem_until_ts = target.timestamp() if (q_reset_s is None and has_explicit_retry and q_rem_exhausted) else None
            if newer_capped_until is not None and newer_capped_until <= target.timestamp() and (rem_until_ts is None or newer_capped_until < rem_until_ts):
                rem_until_ts = newer_capped_until
            recorded = self._sync_quota_headers(
                quota,
                now,
                received_at=receipt,
                persist_embargo=False,
                remaining_until=rem_until_ts,
            )
            if isinstance(recorded, dict):
                verdict, rec_rem, val_ts = _check_row(receipt_day, recorded)
                if verdict == "superseded":
                    self.log(f"live provider=pitchapi fixture={key} outcome=daily_quota_superseded remaining={rec_rem}")
                    return None
                if verdict == "exhausted" and val_ts is not None:
                    if newer_exhausted_rst is None or val_ts > newer_exhausted_rst:
                        newer_exhausted_rst = val_ts
                elif verdict == "capped_exhausted" and val_ts is not None:
                    if newer_capped_until is None or val_ts < newer_capped_until:
                        newer_capped_until = val_ts
            if newer_capped_until is not None:
                target = min(target, datetime.fromtimestamp(newer_capped_until, tz=timezone.utc))
            # R8-P1-2: preserve max(target, newer_exhausted_rst) so an exhausted durable row never shortens Retry-After!
            if newer_exhausted_rst is not None:
                target = max(target, datetime.fromtimestamp(newer_exhausted_rst, tz=timezone.utc))
            if target <= now:
                self.log(f"live provider=pitchapi fixture={key} outcome=daily_quota_expired")
                return None
            reset_s = max(0.0, (target - now).total_seconds())
            prev_dp = self._daily_paused_until
            widened = prev_dp is None or target > prev_dp
            if widened:
                self._daily_paused_until = target
            dq_rem_until = rem_until_ts if rem_until_ts is not None else (target.timestamp() if (q_reset_s is None and has_explicit_retry) else None)
            self._queue_pending_embargo(
                target.timestamp(),
                remaining=0,
                reset_at=target.timestamp(),
                now=now.timestamp(),
                observed_at=receipt.timestamp(),
                remaining_until=dq_rem_until,
                prev_daily_paused=prev_dp if widened else _UNSET,
                receipt_day=receipt_day,
                day_row_written=(recorded is not None),
                daily_target=target,
            )
            self._flush_pending_embargo(max_attempts=2, retry_sleep=0.02)
            self.log(f"live provider=pitchapi fixture={key} outcome=daily_quota_exceeded reset_s={int(round(reset_s))}")
            return None

        if is_rate_limit:
            # R6-P1-1 / R10-P1-4 / R12-P1-2: resolve RATE_LIMIT_EXCEEDED Retry-After FIRST (dropping expired 429s
            # before syncing stale headers) and pass remaining_until=new_embargo when reset_seconds is absent!
            retry_after_at = getattr(error, "retry_after_at", None)
            if isinstance(retry_after_at, datetime):
                new_embargo = retry_after_at
                embargo = max(0.0, (new_embargo - receipt).total_seconds())
            else:
                raw_retry = getattr(error, "retry_after", None)
                retry_s = _clamp_nonneg_seconds(raw_retry, cap=86400.0)
                embargo = max(5.0, retry_s if retry_s is not None else 15.0)
                new_embargo = receipt + timedelta(seconds=embargo)
            if new_embargo <= now:
                self.log(f"live provider=pitchapi fixture={key} outcome=rate_limited_expired embargo_s={int(round(embargo))}")
                return None
            rl_rem_until = None
            if isinstance(quota, dict) and quota.get("reset_seconds") is None:
                q_rem = quota.get("remaining")
                if isinstance(q_rem, (int, float)) and not isinstance(q_rem, bool) and q_rem <= self.quota_reserve:
                    rl_rem_until = new_embargo.timestamp()
            self._sync_quota_headers(
                quota,
                now,
                received_at=receipt,
                persist_embargo=True,
                remaining_until=rl_rem_until,
            )
            # Widen adaptive_mult at most ONCE per active embargo window (Fable P2-4)!
            if self._embargo_until is None or now >= self._embargo_until:
                self._adaptive_mult = min(4.0, self._adaptive_mult * 1.5)
            if self._embargo_until is None or new_embargo > self._embargo_until:
                self._embargo_until = new_embargo
            self._last_429_at = now
            self._queue_pending_embargo(
                math.ceil(self._embargo_until.timestamp()),
                now=now.timestamp(),
                observed_at=receipt.timestamp() if rl_rem_until is not None else None,
                remaining_until=rl_rem_until,
            )
            self._flush_pending_embargo(max_attempts=2, retry_sleep=0.02)
            self.log(f"live provider=pitchapi fixture={key} outcome=rate_limited embargo_s={int(round(embargo))}")
            return None

        if code == "PLAN_UPGRADE_REQUIRED":
            self._match_skip_until[key] = now + SKIP_MATCH_TTL
            cutoff = now - PLAN_BREAKER_WINDOW
            self._plan_403_window = {mid: ts for mid, ts in self._plan_403_window.items() if ts > cutoff}
            if fixture.is_current_season:
                stable_id = fixture.match_id if fixture.match_id is not None else key
                self._plan_403_window[stable_id] = now
            if not defer_plan_breaker:
                self._evaluate_plan_breaker(key, now)
            return None

        if code == "RESOURCE_NOT_FOUND":
            self._match_skip_until[key] = now + SKIP_MATCH_TTL
            self.log(f"live provider=pitchapi fixture={key} outcome=not_found")
            return None

        if code == "LIVE_UNAVAILABLE":
            # NEVER increments global error breaker; fast 15..30s before KO+10m (PL-20), then exponential 30->60->120->240->300s (PL-67)!
            ko = fixture.kickoff_at if fixture is not None else None
            if ko is not None and now >= ko + timedelta(minutes=10):
                prev = self._match_503_backoff.get(key)
                delay = 30.0 if (prev is None or prev < 30.0) else min(300.0, prev * 2.0)
            else:
                prev = self._match_503_backoff.get(key, 10.0)
                delay = min(30.0, prev * 1.5 if key in self._match_503_backoff else 15.0)
            self._match_503_backoff[key] = delay
            self._match_503_next_poll[key] = now + timedelta(seconds=delay)
            if ko is not None:
                self._match_503_kickoff[key] = ko
            self.log(f"live provider=pitchapi fixture={key} outcome=live_unavailable backoff_s={int(round(delay))}")
            return None

        # Generic 5xx / transport / envelope errors: 30s -> 60s -> 120s + global breaker after 5 consecutive errors.
        prev = self._match_err_backoff.get(key)
        delay = 30.0 if prev is None else min(120.0, prev * 2.0)
        self._match_err_backoff[key] = delay
        self._match_next_poll[key] = now + timedelta(seconds=delay)
        self._consecutive_global_errors += 1
        if self._consecutive_global_errors >= 5:
            self._error_breaker_until = now + ERROR_BREAKER_TTL
            self._consecutive_global_errors = 0
            self.log(f"live provider=pitchapi fixture={key} outcome=error_breaker_opened code={code}")
        else:
            self.log(f"live provider=pitchapi fixture={key} outcome=poll_error code={code} backoff_s={int(round(delay))}")
        return None

    def _backoff_fixture_error(self, key, now):
        prev = self._match_err_backoff.get(key)
        delay = 30.0 if prev is None else min(120.0, prev * 2.0)
        self._match_err_backoff[key] = delay
        self._match_next_poll[key] = now + timedelta(seconds=delay)
        return delay

    def _process_fetch_result(self, fixture, result, now, *, normalize=True, received_at=None):
        self._sync_quota_headers(result.quota, now, received_at=received_at)
        # Astra P2-01: ALWAYS validate full snapshot schema before clearing plan breaker or error state
        # (even on stale-round drain where normalize=False, a malformed 200 MUST NOT clear an open breaker!).
        snap = normalize_live_snapshot(
            result.data,
            fixture,
            team_resolver=self._resolve_team,
            log=self.log,
            seen_unknown_periods=self._seen_unknown_periods,
        )
        self._mark_match_healthy(fixture, now)
        if normalize:
            self._stream_needs_rest.discard(fixture.key)
        if snap.status in ("in_play", "half_time") and not snap.is_stale and snap.fetched_at is not None:
            self._stream_ended.discard(fixture.key)  # back in play after an `end`: it may stream again (PL-35)
        return snap if normalize else None

    def _mark_match_healthy(self, fixture, now):
        """A valid normalized snapshot (poll or stream frame) clears that match's backoffs and the global error count."""
        self._consecutive_global_errors = 0
        self._match_503_backoff.pop(fixture.key, None)
        self._match_503_next_poll.pop(fixture.key, None)
        self._match_503_kickoff.pop(fixture.key, None)
        self._match_err_backoff.pop(fixture.key, None)
        self._match_next_poll.pop(fixture.key, None)
        stable_id = fixture.match_id if fixture.match_id is not None else fixture.key
        self._plan_403_window.pop(stable_id, None)
        # Astra P1-08 / P2-01: valid normalized current-season 200 clears any wave-ordered plan breaker
        # while preserving independent quota and auth pauses!
        if fixture.is_current_season:
            self._last_current_season_ok_at = now
            self._plan_breaker_until = None

    def _future_done(self, fut):
        """Wake the main thread after the worker records receipt and completes its response."""
        self._wake.set()

    def _drain_completed(self, *, active_round_id=None, results=None, wait_timeout=0.0, deferred_plan_403=None, on_result=None):
        """Drain completed futures from persistent `_inflight` (including timed-out prior-round futures).

        ALWAYS processes quota headers, DAILY_QUOTA_EXCEEDED, RATE_LIMIT_EXCEEDED, AuthFailedError,
        and wave-deferred PLAN_UPGRADE_REQUIRED evaluations even when the match snapshot has expired (Astra P1-05, P1-08).
        With `on_result`, current-round results go to it, in submission order, once every completed future of this
        drain has had its control handling (PL-31); a False return stops later deliveries of the round (PL-32).
        """
        if not self._inflight:
            return 0
        done, _ = wait_futures(list(self._inflight.keys()), timeout=wait_timeout, return_when=FIRST_COMPLETED)
        if not done:
            return 0
        # Also include any other futures that are already done at this instant so a wave's 403+200 reconcile together!
        for fut in list(self._inflight.keys()):
            if fut.done():
                done.add(fut)
        local_plan_403 = [] if deferred_plan_403 is None else deferred_plan_403
        auth_err = None
        processed = 0
        deliveries = [] if on_result is not None else None

        def collect(item, fut):
            if deliveries is not None:
                deliveries.append((*item, self._fetch_meta.get(fut, {"via": "rest", "received_at": None})))
            elif results is not None:
                results.append(item)

        for fut in [f for f in list(self._inflight.keys()) if f in done]:
            entry = self._inflight.pop(fut, None)
            if entry is None:
                continue
            processed += 1
            state, fixture, rid = entry
            done_now = self.clock()
            quota_now = (self._fetch_meta.get(fut) or {}).get("quota_received_at") or done_now
            is_current_round = active_round_id is not None and rid == active_round_id
            try:
                res = fut.result()
            except PitchError as err:
                try:
                    err_rcpt = getattr(err, "received_at", None) or quota_now
                    self._handle_fetch_error(fixture, err, done_now, defer_plan_breaker=True, received_at=err_rcpt)
                    if err.code == "PLAN_UPGRADE_REQUIRED":
                        local_plan_403.append((fixture.key, done_now))
                except AuthFailedError as aerr:
                    auth_err = auth_err or aerr
                if is_current_round:
                    collect((state, None, None), fut)
            except Exception as err:
                if is_current_round:
                    collect((state, None, err), fut)
            else:
                try:
                    res_rcpt = getattr(res, "received_at", None) or quota_now
                    snap = self._process_fetch_result(fixture, res, done_now, normalize=is_current_round, received_at=res_rcpt)
                    if is_current_round:
                        collect((state, snap, None), fut)
                except psycopg.errors.QueryCanceled as err:
                    # Astra P1-15: isolate per-fixture statement timeout so healthy siblings STILL commit!
                    self._unwind_conn()
                    delay = self._backoff_fixture_error(fixture.key, done_now)
                    self.log(f"live provider=pitchapi fixture={fixture.key} outcome=db_query_timeout scope=normalize backoff_s={int(round(delay))}")
                    if is_current_round:
                        collect((state, None, err), fut)
                except (LiveError, ValueError, TypeError) as err:
                    if is_current_round:
                        collect((state, None, err), fut)
            self._fetch_meta.pop(fut, None)
        # When draining standalone (no wave-level collector), evaluate deferred 403s right after all done 200s!
        if deferred_plan_403 is None:
            for key_403, ts_403 in local_plan_403:
                self._evaluate_plan_breaker(key_403, ts_403)
        if auth_err is not None:
            raise auth_err
        for state, snap, err, meta in deliveries or ():
            if self._round_aborted:
                break
            if on_result(state, snap, err, meta) is False:
                self._round_aborted = True
        return processed

    def drain_inflight(self):
        """Non-blocking drain of any completed prior-round futures (processes control outcomes safely)."""
        self._flush_pending_embargo(max_attempts=1, retry_sleep=0.0)
        return self._drain_completed(active_round_id=None, results=None, wait_timeout=0.0)

    def _client_fetch_with_clock(self, client, endpoint, *, timeout=None):
        """Invoke client.fetch(..., wall_clock=self.clock) when supported so header arrival is stamped before body read (R10-P1-3)."""
        try:
            params = inspect.signature(client.fetch).parameters
            accepts_wall = "wall_clock" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            accepts_wall = False
        kwargs = {}
        if timeout is not None:
            kwargs["timeout"] = timeout
        if accepts_wall:
            kwargs["wall_clock"] = self.clock
        return client.fetch(endpoint, **kwargs)

    def poll(self, fixture, *, on_dispatch=None):
        now = self.clock()
        self.drain_inflight()
        if not self._can_admit_call(now, check_durable=True):
            return None
        pre_day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
        if on_dispatch is not None:
            if on_dispatch(now) is False:
                return None
        # R3-P2-5c: refresh admit_now after on_dispatch() and re-check durable quota if UTC midnight crossed!
        admit_now = self.clock()
        admit_day = admit_now.astimezone(timezone.utc).strftime("%Y-%m-%d")
        if admit_day != pre_day and not self._can_admit_call(admit_now, check_durable=True):
            return None
        skip_reads = self.store is not None and hasattr(self.store, "can_consume_daily_quota")
        if not self._admit_call(fixture.key, admit_now, skip_reads=skip_reads, priority=True):
            return None
        client = self._get_client()
        try:
            result = self._client_fetch_with_clock(client, f"/matches/{fixture.key}/live")
        except PitchError as error:
            done_now = self.clock()
            rcpt = getattr(error, "received_at", None) or done_now
            return self._handle_fetch_error(fixture, error, done_now, received_at=rcpt)
        done_now = self.clock()
        rcpt = getattr(result, "received_at", None) or done_now
        return self._process_fetch_result(fixture, result, done_now, received_at=rcpt)

    def poll_batch(self, items, now=None, *, on_wave=None, on_dispatch=None, reserved_rpm=0, on_result=None, on_input=None):
        """Poll due fixtures using the bounded 4-worker HTTP pool with cross-round `_inflight` tracking.

        - With `on_result(state, snap, err, meta)`, each current-round result is handed over as soon as it is
          processed instead of being returned after the whole round (PL-31); returning False stops the round's later
          deliveries and admissions (PL-32). `on_input()` runs whenever the wait wakes (completed fetch or stream
          input, PL-43); returning False ends the round.

        - Submits ONLY into genuinely free worker slots (`max_workers - len(_inflight)`), checking read-only
          durable quota/RPM admission & dedicated non-priority (Tier >= 2) RPM cap (R5 P1-1 / R4 P2-6) BEFORE
          `on_dispatch`, and checking fenced `on_dispatch(state, wave_now)` BEFORE debiting RPM/durable quota.
        - Evaluates deferred current-season `PLAN_UPGRADE_REQUIRED` refusals at each wave boundary once 3+ distinct
          refusals accumulate (Astra P2-01), stopping all-refusal waves after 1 bounded wave while keeping mixed waves closed.
        - Keeps timed-out futures in `_inflight` so control responses (DAILY_QUOTA_EXCEEDED, 429, 401,
          X-Quota-*) are NEVER lost across round deadlines.
        """
        self._round_seq += 1
        round_id = self._round_seq
        results = []
        round_plan_403 = []
        self._round_aborted = False
        non_priority_cap = max(0, self.max_rpm - max(0, int(reserved_rpm)))
        skip_reads = self.store is not None and hasattr(self.store, "can_consume_daily_quota")
        self._flush_pending_embargo(max_attempts=1, retry_sleep=0.0)
        # Always drain any completed prior-round futures FIRST, even if items is empty!
        self._drain_completed(active_round_id=round_id, results=results, wait_timeout=0.0, deferred_plan_403=round_plan_403, on_result=on_result)

        pending = deque(items)
        if not pending:
            for key_403, ts_403 in round_plan_403:
                self._evaluate_plan_breaker(key_403, ts_403)
            return results
        client = self._get_client()
        started = time.monotonic()

        def _fetch_one(key, req_timeout, meta):
            try:
                return self._client_fetch_with_clock(client, f"/matches/{key}/live", timeout=req_timeout)
            finally:
                meta["received_at"] = datetime.now(timezone.utc)
                meta["quota_received_at"] = self.clock()

        def _has_current_round_inflight():
            return any(rid == round_id for _, _, rid in self._inflight.values())

        try:
            while pending or _has_current_round_inflight():
                if self._closing or (self._stop and self._stop()) or self._round_aborted:
                    break
                rem_budget = ROUND_FETCH_BUDGET_SECONDS - (time.monotonic() - started)
                if rem_budget <= 0:
                    if self._inflight:
                        self.log(f"live provider=pitchapi outcome=round_fetch_budget_exceeded elapsed_s={int(time.monotonic() - started)}")
                    break

                # Drain anything that finished since last check (cleared first: a completion after this point wakes the wait).
                self._wake.clear()
                self._drain_completed(active_round_id=round_id, results=results, wait_timeout=0.0, deferred_plan_403=round_plan_403, on_result=on_result)
                if on_input is not None and on_input() is False:
                    self._round_aborted = True
                if self._round_aborted:
                    break

                # Astra P2-01: at every wave boundary (all in-flight futures resolved), evaluate deferred 403s
                # BEFORE admitting the next wave! And if 3+ distinct current-season refusals accumulated mid-wave,
                # wait for the remaining active wave futures to finish before admitting any next wave!
                if not self._inflight and round_plan_403:
                    for key_403, ts_403 in round_plan_403:
                        self._evaluate_plan_breaker(key_403, ts_403)
                    round_plan_403.clear()

                wave_now = self.clock()
                hold_for_plan_wave = (
                    bool(round_plan_403)
                    and len(self._plan_403_window) >= 3
                    and not self._plan_healthy_recently(wave_now)
                    and bool(self._inflight)
                )

                # Submit new work ONLY into genuinely free worker slots when not holding a plan-breaker wave!
                if pending and not hold_for_plan_wave:
                    if on_wave is not None and on_wave() is False:
                        break
                    wave_now = self.clock()
                    if self._can_admit_call(wave_now, check_durable=False):
                        inflight_keys = {fx.key for _, fx, _ in self._inflight.values()}
                        free_slots = self._max_workers - len(self._inflight)
                        req_timeout = min(8.0, max(1.0, rem_budget))
                        while pending and free_slots > 0:
                            if self._closing or (self._stop and self._stop()):
                                break
                            state, fixture = pending[0]
                            if fixture.key in inflight_keys:
                                pending.popleft()
                                continue
                            # R5 P1-1: enforce dedicated non-priority (Tier >= 2) rolling 60s budget against
                            # `max_rpm - reserved_rpm` so Tier <= 1 keeps its full reserve against T-5m bursts
                            # AND Tier >= 2 uses all remaining spare capacity with zero starvation!
                            is_priority = self._is_priority_state(state, fixture.key, wave_now)
                            self._prune_dispatch_window(wave_now)
                            if not is_priority and reserved_rpm > 0 and len(self._non_priority_dispatch_times) >= non_priority_cap:
                                pending.popleft()
                                continue
                            if not self._can_admit_call(wave_now, check_durable=True, for_stream=False, priority=is_priority):
                                if is_priority:
                                    pending.clear()
                                    break
                                pending.popleft()
                                continue
                            pending.popleft()
                            # Astra P1-04 / Claude P2-3 / R4 P2-6: durable quota already pre-checked; verify match dispatch fence BEFORE debiting RPM / durable quota!
                            if on_dispatch is not None:
                                if on_dispatch(state, wave_now) is False:
                                    if (self._stop and self._stop()) or (on_wave is not None and on_wave() is False):
                                        pending.clear()
                                        break
                                    continue
                            # R1-P2-2 / R2-P2-4b: refresh clock right after on_dispatch(); if UTC day crossed midnight, re-check durable quota for the new day!
                            admit_now = self.clock()
                            crossed_day = admit_now.astimezone(timezone.utc).strftime("%Y-%m-%d") != wave_now.astimezone(timezone.utc).strftime("%Y-%m-%d")
                            if crossed_day and not self._can_admit_call(admit_now, check_durable=True):
                                pending.clear()
                                break
                            if not self._admit_call(fixture.key, admit_now, skip_reads=(skip_reads and not crossed_day), priority=is_priority):
                                # Durable quota / account embargo tripped: stop admitting new calls this round.
                                pending.clear()
                                break
                            meta = {"via": "rest", "received_at": None}
                            slot = self._streams.get(fixture.key)
                            dispatched = state
                            if slot is not None:
                                # Keep the source identity and fresh-frame count at dispatch. A push can beat this GET (R1-P2-1).
                                dispatched = dict(state)
                                meta["stream_confirmation"] = (slot.sid, slot.fresh_frames)
                            fut = self._pool.submit(_fetch_one, fixture.key, req_timeout, meta)
                            self._fetch_meta[fut] = meta
                            self._inflight[fut] = (dispatched, fixture, round_id)
                            fut.add_done_callback(self._future_done)
                            inflight_keys.add(fixture.key)
                            free_slots -= 1
                    else:
                        pending.clear()

                if not self._inflight:
                    break
                if not pending and not _has_current_round_inflight():
                    break

                wait_left = ROUND_FETCH_BUDGET_SECONDS - (time.monotonic() - started)
                if wait_left <= 0:
                    self.log(f"live provider=pitchapi outcome=round_fetch_budget_exceeded elapsed_s={int(time.monotonic() - started)}")
                    break
                # Wake on the first completed fetch OR stream input (PL-43); the short tick only bounds a missed wake.
                self._wake.wait(min(wait_left, 0.5))
        finally:
            # Astra P1-08: evaluate any remaining deferred 403s at end of round!
            for key_403, ts_403 in round_plan_403:
                self._evaluate_plan_breaker(key_403, ts_403)
        return results

    # --- Push stream (GET /v1/matches/{id}/live/stream, FAILURE_MODES.md PL-33..PL-46) ---------------------------------

    def wait_for_input(self, timeout):
        """Block up to `timeout` s until a fetch completes or a stream posts (keepalives never wake). True if woken."""
        if self._mailbox_has_input():
            self._wake.clear()
            return True
        woke = self._wake.wait(max(0.0, float(timeout)))
        if woke:
            self._wake.clear()
        return woke

    def _mailbox_has_input(self):
        return self._mailbox.has_input()

    def stream_eligible(self, state, now):
        """Matches eligible for SSE: active in_play/half_time, core in_play, or T-45s pre-warm (PL-47, PL-50)."""
        key = state.get("provider_match")
        if not key or state.get("staging") is True or _is_incomplete_rotation_dest(state):
            return False
        if (
            state.get("core_complete_at")
            or state.get("key_retired")
            or state.get("out_of_scope")
            or state.get("replaced_by")
            or state.get("live_finalized")
        ):
            return False
        if state.get("core_status") == "suspended" or state.get("suspended") is True:
            return False  # PL-50 / PL-79 (Astra #6): suspended matches stay on REST, never squat on 8-stream cap
        status = state.get("status")
        if status in ("finished", "abandoned") or key in self._stream_ended:
            return False
        for until in (self._stream_ban_until.get(key), self._match_skip_until.get(key)):
            if until is not None and until > now:
                return False
        if key in self._match_503_backoff:
            return False  # the provider has no live data for it yet: REST probes own that (PL-20)
        if status in ("in_play", "half_time"):
            return True
        kickoff = _when(state.get("kickoff_at"))
        if state.get("core_status") == "in_play" and (kickoff is None or now >= kickoff):
            return True
        # PL-47 / R1-P1-5 (Upgrade #2): Tier-2 kickoff pre-warming within [kickoff - 45 s, kickoff);
        # once established (or retrying once after a pre-kickoff 503), keep eligible across [kickoff, kickoff + 180 s]
        # so delayed referee whistles never kill healthy pre-warmed streams at T=0!
        if status == "scheduled" and kickoff is not None and self._stream_supported is True:
            if (kickoff - timedelta(seconds=STREAM_PREWARM_SECONDS)) <= now < kickoff:
                return True
            if (
                kickoff <= now <= kickoff + timedelta(seconds=STREAM_PREWARM_POST_KICKOFF_SECONDS)
                and (key in self._streams or key in self._prewarm_kickoff_retry)
            ):
                return True
        return False

    def sync_slot_generation(self, key, match, prev_gen, new_gen):
        """Sync open SSE slot.generation after any same-partition staged commit (R1-P1-1); ignores cross-rotation matches."""
        if not key or not match or new_gen is None or prev_gen == new_gen:
            return False
        slot = self._streams.get(key)
        if slot is not None and slot.match == match and slot.generation == prev_gen:
            slot.generation = new_gen
            return True
        return False

    def open_stream_keys(self):
        """Return provider keys currently holding an open SSE stream (R1-P2-8)."""
        return {k for k, slot in self._streams.items() if slot.state == "open"}

    def _stream_activity_bucket(self, state, now):
        """0 = live in_play, 1 = core in_play (at/after kickoff), 2 = pre-warm [T-45s..T+0), 3 = half_time (PL-50, R2-P2-1b)."""
        status = state.get("status")
        if status == "in_play":
            return 0
        if status == "half_time":
            return 3
        kickoff = _when(state.get("kickoff_at"))
        if state.get("core_status") == "in_play" and (kickoff is None or now >= kickoff):
            return 1
        return 2

    def _stream_comp_tier(self, state):
        """0 = UCL/UEL/UECL/International, 1 = Big-5 top flights, 2 = other tier-1 & Big-5 cups, 3 = lower/unknown (PL-50, PL-55)."""
        comp_key = state.get("competition_key")
        comp_kind = state.get("competition_kind")
        comp_country = (state.get("competition_country") or "").upper()
        comp_tier = state.get("competition_tier")
        if comp_key in _ELITE_COMPETITION_KEYS or comp_kind == "international":
            return 0
        # PL-55: domestic PitchAPI leagues store core.competitions.tier = NULL (and vega_collect has no agg.* access);
        # resolve effective tier from the authoritative power.TIERS / power.WOMEN catalog when tier is NULL.
        if comp_tier is None and comp_key and comp_kind in (None, "league"):
            if comp_key in _WOMEN_COMPETITION_KEYS:
                comp_tier = 2
            else:
                comp_tier = _POWER_TIERS.get(comp_key, 1)
        if comp_country in _BIG_FIVE_COUNTRIES and comp_tier == 1 and comp_kind in (None, "league"):
            return 1
        if comp_tier == 1 or (comp_country in _BIG_FIVE_COUNTRIES and comp_kind == "cup"):
            return 2
        return 3

    def _is_ht_reclaim_ready(self, state, now):
        if state.get("status") != "half_time":
            return False
        ht_since = self._half_time_since(state, now)
        return ht_since is not None and (now - ht_since).total_seconds() >= HT_DEADZONE_SECONDS

    def _stream_rank(self, state, now):
        act = self._stream_activity_bucket(state, now)
        if act == 3 and self._is_ht_reclaim_ready(state, now):
            act = 1  # PL-65: HT+12m match enters 2H-reclaim priority ahead of pre-warms & fresh HT
        comp_tier = self._stream_comp_tier(state)
        hot_rank = 0 if self._is_detail_hot(state, now) else 1
        hs, as_ = state.get("home_score"), state.get("away_score")
        close_score = 0 if (hs is not None and as_ is not None and abs(int(hs) - int(as_)) <= 1) else 1
        minute = state.get("minute")
        minute_urgency = -int(minute) if (act == 0 and isinstance(minute, int)) else 0
        return (act, comp_tier, hot_rank, close_score, minute_urgency, _when(state.get("kickoff_at")) or now, state.get("match") or "")

    def _stream_capable(self):
        if self.stream_mode != "auto" or self.max_streams <= 0 or self._closing:
            return False
        try:
            return bool(getattr(self._get_client(), "supports_streams", False))
        except PitchError:
            return False

    def _stream_floor_ok(self, key, state, now):
        last = self._stream_last_open.get(key)
        persisted = _when(state.get("last_stream_open_at"))
        if persisted is not None and (last is None or persisted > last):
            last = persisted
        return last is None or now >= last + timedelta(seconds=MIN_POLL_FLOOR_SECONDS)

    def _select_preemption_victim(self, cand_state, wanted, now):
        """Return (StreamSlot, victim_activity_bucket) eligible for eviction (PL-50, PL-65, R1-P1-5)."""
        cand_act = self._stream_activity_bucket(cand_state, now)
        ht_reclaim = cand_act == 3 and self._is_ht_reclaim_ready(cand_state, now)
        if cand_act not in (0, 1) and not ht_reclaim:
            return None, None  # pre-warm & dead-zone half_time never preempt active streams
        cooldown_active = (
            self._last_stream_preempt_at is not None
            and (now - self._last_stream_preempt_at).total_seconds() < STREAM_PREEMPT_COOLDOWN_SECONDS
        )
        cand_tier = self._stream_comp_tier(cand_state)
        cand_hot = self._is_detail_hot(cand_state, now)
        best = None
        best_vact = None
        best_key = None
        for vkey, vslot in self._streams.items():
            if vslot.state != "open" or vslot.opened_at is None:
                continue
            vpair = wanted.get(vkey)
            if vpair is None:
                continue
            vstate = vpair[0]
            vact = self._stream_activity_bucket(vstate, now)
            vtier = self._stream_comp_tier(vstate)
            vhot = self._is_detail_hot(vstate, now)
            if vact == 2:
                # R1-P1-5: active in_play / core_in_play may preempt scheduled pre-warms immediately (0 s hold, no cooldown block).
                if ht_reclaim and cooldown_active:
                    continue
                held_s = max(0.0, (now - vslot.opened_at).total_seconds())
            else:
                if cooldown_active:
                    continue
                if vact == 3:
                    if self._is_ht_reclaim_ready(vstate, now) and not (vtier > cand_tier):
                        continue
                    ht_anchor = self._half_time_since(vstate, now) or vslot.opened_at
                    if (now - ht_anchor).total_seconds() < STREAM_PREEMPT_HOLD_SECONDS:
                        continue
                    held_s = (now - ht_anchor).total_seconds()
                else:
                    if ht_reclaim:
                        # PL-65: HT+12m higher-tier match reclaims a slot from lower-tier active stream held >= 120 s.
                        if not (vtier > cand_tier):
                            continue
                    else:
                        better_activity = vact > cand_act
                        better_tier = vact == cand_act and vtier > cand_tier
                        hot_over_unwatched = vact == cand_act and cand_hot and not vhot and vtier >= cand_tier and vtier > 0
                        if not (better_activity or better_tier or hot_over_unwatched):
                            continue
                    held_s = (now - vslot.opened_at).total_seconds()
                    if held_s < STREAM_PREEMPT_HOLD_SECONDS:
                        continue
            # Prefer evicting pre-warms / half_time first, then lowest competition tier, then longest held.
            evict_prio = 4 if vact == 2 else vact
            score = (evict_prio, vtier, 1 if not vhot else 0, held_s, vkey)
            if best is None or score > best_key:
                best = vslot
                best_vact = vact
                best_key = score
        return best, best_vact

    def _is_expiring_prewarm(self, state, key, now):
        """True ONLY when a scheduled pre-warm lost eligibility solely due to kickoff+180s expiry (R4-P2-2)."""
        if state.get("status") != "scheduled":
            return False
        if state.get("staging") is True or _is_incomplete_rotation_dest(state):
            return False
        if (
            state.get("core_complete_at")
            or state.get("key_retired")
            or state.get("out_of_scope")
            or state.get("replaced_by")
            or state.get("live_finalized")
            or state.get("core_status") == "suspended"
        ):
            return False
        if key in self._stream_ended or key in self._match_503_backoff:
            return False
        for until in (self._stream_ban_until.get(key), self._match_skip_until.get(key)):
            if until is not None and until > now:
                return False
        kickoff = _when(state.get("kickoff_at"))
        return kickoff is not None and now > kickoff + timedelta(seconds=STREAM_PREWARM_POST_KICKOFF_SECONDS)

    def sync_streams(self, pairs, now=None, *, prepare=None, on_dispatch=None, reserved_rpm=0):
        """Main thread, once per round: close the streams no longer wanted, then open wanted ones within the caps.

        `pairs` are the (state, fixture) the ingestor follows; `prepare(state)` takes the match lease and returns the
        fresh state (or None); `on_dispatch(state, now)` is the fenced dispatch (False vetoes the open). Admission is
        the polls' own: read-only durable precheck, fence, then RPM + durable debit (PL-33, PL-44, PL-47, PL-50)."""
        if self.stream_mode != "auto" or self.max_streams <= 0:
            return 0
        # PL-44 (P1-8): always read fresh clock() inside sync_streams() rather than relying on stale step() timestamps.
        cur_now = self.clock()
        wanted = {}
        for state, fixture in pairs:
            if fixture.key and self.stream_eligible(state, cur_now):
                wanted[fixture.key] = (state, fixture)
        self._stream_needs_rest.intersection_update(wanted)
        tracked_by_key = {fx.key: (st, fx) for st, fx in pairs if fx.key}
        just_ended = []
        for key, slot in list(self._streams.items()):
            pair = wanted.get(key)
            if pair is None or pair[0]["match"] != slot.match or pair[0].get("generation") != slot.generation:
                # R3-P2-1 / R4-P2-2: arbitrate unread mailbox frames strictly for expiring scheduled pre-warms
                # (never for suspended, finished, banned, retired, staging, or other explicit exclusions)!
                tracked = tracked_by_key.get(key)
                if (
                    pair is None
                    and tracked is not None
                    and tracked[0]["match"] == slot.match
                    and tracked[0].get("generation") == slot.generation
                    and self._is_expiring_prewarm(tracked[0], key, cur_now)
                    and not self._mailbox.stop_if_no_frame_since(slot, slot.frames)
                ):
                    self._wake.set()
                    continue
                th = slot.thread
                if self._end_stream(key, "not_eligible", cur_now, retry=False) and th is not None:
                    just_ended.append(th)
            else:
                slot.fixture = pair[1]
                if pair[0].get("status") == "half_time":
                    if slot.half_time_since is None:
                        slot.half_time_since = self._half_time_since(pair[0], cur_now) or cur_now
                else:
                    slot.half_time_since = None
                    self._match_half_time_since.pop(key, None)
        # PL-47 (P2-3): briefly join freshly aborted not_eligible threads so freed slots hand off in the SAME round.
        if just_ended:
            join_deadline = time.monotonic() + 0.2
            for th in just_ended:
                rem = join_deadline - time.monotonic()
                if rem <= 0:
                    break
                th.join(min(0.05, rem))
            self._stream_threads = [t for t in self._stream_threads if t.is_alive()]
        if self._closing or not wanted:
            return 0
        if self._stream_off_until is not None:
            if self._stream_off_until > cur_now:
                return 0
            self._stream_off_until = None
            self._stream_404.clear()
        if self._stream_breaker_until is not None:
            if self._stream_breaker_until > cur_now:
                return 0
            self._stream_breaker_until = None
        if self._stream_embargo_until is not None:
            if self._stream_embargo_until > cur_now:
                return 0
            self._stream_embargo_until = None
            self._stream_cap_limit = None
        if not self._stream_capable():
            return 0
        cap = self.max_streams if self._stream_cap_limit is None else min(self.max_streams, self._stream_cap_limit)
        if self._stream_supported is not True:
            cap = min(cap, 1)  # one probe at a time until a stream has opened in this run (PL-36)
        inflight_keys = {fx.key for _, fx, _ in self._inflight.values()}
        skip_reads = self.store is not None and hasattr(self.store, "can_consume_daily_quota")
        non_priority_cap = max(0, self.max_rpm - max(0, int(reserved_rpm)))
        active_threads = {slot.thread for slot in self._streams.values()}
        retiring = sum(thread.is_alive() and thread not in active_threads for thread in self._stream_threads)
        opened = 0
        for key, (state, fixture) in sorted(wanted.items(), key=lambda kv: self._stream_rank(kv[1][0], cur_now)):
            if key in self._streams or key in self._stream_needs_rest:
                continue
            open_now = self.clock()
            retry_at = self._stream_retry_at.get(key)
            if retry_at is not None and retry_at > open_now:
                continue
            if key in inflight_keys or not self._stream_floor_ok(key, state, open_now):
                continue  # a REST poll of it is in flight, or it was opened less than 10 s ago
            is_prewarm = self._stream_activity_bucket(state, open_now) == 2
            if is_prewarm and reserved_rpm > 0:
                self._prune_dispatch_window(open_now)
                if len(self._non_priority_dispatch_times) >= non_priority_cap or len(self._dispatch_times) >= non_priority_cap:
                    continue  # R1-P1-5 / R2-P2-1a: scheduled pre-warm never steals reserved Tier-1 RPM!
            # R2-P2-4d: check preemption eligibility BEFORE durable quota read so equal-tier contenders at cap do 0 DynamoDB reads!
            victim = None
            victim_bucket = None
            if len(self._streams) + retiring >= cap:
                victim, victim_bucket = self._select_preemption_victim(state, wanted, open_now)
                if victim is None:
                    continue
            if not self._can_admit_call(open_now, check_durable=True, for_stream=True):
                break
            # R1-P2-4 / R2-P1-1: arbitrate victim mailbox (never discard queued live goal!), then abort & join BEFORE prepare/admit!
            if victim is not None:
                if not self._mailbox.stop_if_no_frame_since(victim, victim.frames):
                    self._wake.set()
                    continue
                vth = victim.thread
                self._end_stream(victim.key, "preempted", open_now, sid=victim.sid, retry=False)
                if vth is not None:
                    vth.join(0.25)
                if victim_bucket != 2:
                    self._last_stream_preempt_at = open_now
                self._stream_threads = [t for t in self._stream_threads if t.is_alive()]
                active_threads = {s.thread for s in self._streams.values()}
                retiring = sum(thread.is_alive() and thread not in active_threads for thread in self._stream_threads)
                if len(self._streams) + retiring >= cap:
                    continue
            fresh = prepare(state) if prepare is not None else state
            # R1-P2-2: refresh clock right after prepare() (may block on DB/lease across UTC midnight!).
            pre_dispatch_now = self.clock()
            if (fresh is None or fresh.get("provider_match") != key or not self.stream_eligible(fresh, pre_dispatch_now)
                    or not self._stream_floor_ok(key, fresh, pre_dispatch_now)):
                continue
            if not self._can_admit_call(pre_dispatch_now, check_durable=True, for_stream=True):
                break
            if on_dispatch is not None and on_dispatch(fresh, pre_dispatch_now) is False:
                continue
            admit_now = self.clock()
            crossed_day = admit_now.astimezone(timezone.utc).strftime("%Y-%m-%d") != pre_dispatch_now.astimezone(timezone.utc).strftime("%Y-%m-%d")
            if crossed_day and not self._can_admit_call(admit_now, check_durable=True, for_stream=True):
                break
            is_prewarm = self._stream_activity_bucket(fresh, admit_now) == 2
            if is_prewarm and reserved_rpm > 0:
                self._prune_dispatch_window(admit_now)
                if len(self._non_priority_dispatch_times) >= non_priority_cap or len(self._dispatch_times) >= non_priority_cap:
                    continue
            if not self._admit_call(key, admit_now, skip_reads=(skip_reads and not crossed_day), priority=not is_prewarm, poll=False):
                break
            self._prewarm_kickoff_retry.discard(key)
            self._start_stream(key, fresh, fixture, admit_now)
            opened += 1
        return opened

    def _start_stream(self, key, state, fixture, now):
        self._stream_sid += 1
        slot = StreamSlot(self._stream_sid, key, state["match"], fixture, now, generation=state.get("generation"))
        if state.get("status") == "half_time":
            slot.half_time_since = self._half_time_since(state, now) or now
        self._streams[key] = slot
        self._stream_last_open[key] = now
        if key in self._stream_ever_opened:
            self._stream_reconnect_total += 1
        else:
            self._stream_ever_opened.add(key)
        client = self._get_client()
        endpoint = f"/matches/{key}/live/stream"
        try:
            open_params = inspect.signature(client.open_stream).parameters
            accepts_wall = "wall_clock" in open_params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in open_params.values()
            )
        except (TypeError, ValueError):
            accepts_wall = False
        open_fn = (
            (lambda: client.open_stream(endpoint, wall_clock=self.clock))
            if accepts_wall
            else (lambda: client.open_stream(endpoint))
        )
        thread = threading.Thread(
            target=run_stream,
            args=(slot, open_fn, self._mailbox),
            kwargs={"clock": self.clock},
            name=f"pitchapi-stream-{slot.sid}",
            daemon=True,
        )
        slot.thread = thread
        self._unacked_stream_opens[slot.sid] = thread
        self._stream_threads.append(thread)
        thread.start()
        self.log(f"live provider=pitchapi fixture={key} outcome=stream_opening")

    def service_streams(self, now, *, on_snapshot, on_lease_check=None):
        """Main thread: hand over what the streams delivered, in arrival order, then check every stream's deadlines.

        on_snapshot(match, key, snap, err, meta) applies one frame (False: stop; "drop": the match no longer takes
        frames, close its stream); on_lease_check(match, key) renews ownership of a quiet stream
        (PL-46). Returns True when a stream ended or failed, so the next round should run now (REST fallback/reopen)."""
        changed = False
        for entry in self._mailbox.take_batch():
            if entry[0] == "control":
                _, slot, kind, info = entry
                # R8-P1-3: advance control evaluation time from self.clock() while keeping receipt separate!
                cur_now = max(now, self.clock())
                changed = self._stream_control(slot, kind, info, cur_now) or changed
                continue
            _, slot, doc, received_at, received_mono = entry
            if self._streams.get(slot.key) is not slot:
                continue
            slot.frames += 1
            meta = {"via": "stream", "generation": slot.generation, "received_at": received_at, "received_mono": received_mono}
            snap, err = self._stream_frame(slot, doc, now)
            if err is not None:
                if not isinstance(err, psycopg.errors.QueryCanceled):
                    changed = self._end_stream(slot.key, "invalid_frame", now, sid=slot.sid, ban=STREAM_INCOMPLETE_BAN, detail=str(err)) or changed
                verdict = on_snapshot(slot.match, slot.key, None, err, meta)
            else:
                # PL-38 (P1-2) & PL-40 (P1-4): apply FIRST, then sync generation, increment slot.applied ONLY on acceptance,
                # and advance last_snapshot_at / last_document ONLY on fresh, non-stale newer observations!
                verdict = on_snapshot(slot.match, slot.key, snap, None, meta)
                if verdict is False:
                    return changed
                if verdict == "drop":
                    changed = self._end_stream(slot.key, "not_applicable", now, sid=slot.sid, retry=False) or changed
                    continue
                if not meta.get("match_fence_deferred") and not meta.get("query_canceled"):
                    if meta.get("new_generation") is not None:
                        slot.generation = meta["new_generation"]
                    slot.applied += 1
                    self._stream_consec_errors.clear()
                    if "fresh_accepted" in meta:
                        fresh_accepted = bool(meta["fresh_accepted"])
                    else:
                        fresh_accepted = (not snap.is_stale) and (
                            snap.fetched_at is None
                            or slot.last_fresh_fetched_at is None
                            or snap.fetched_at > slot.last_fresh_fetched_at
                        )
                    if fresh_accepted:
                        slot.fresh_frames += 1
                        slot.last_snapshot_at = now
                        slot.last_document = snap
                        if snap.fetched_at is not None:
                            slot.last_fresh_fetched_at = snap.fetched_at
                    if slot.pending_confirmation is not None and not snap.is_stale and snap.fetched_at is not None:
                        _, expected = slot.pending_confirmation
                        # Equal data confirms delivery. The ingestor independently fences older capture times (PL-52).
                        if snap.fetched_at > expected.fetched_at or _same_match_content(snap, expected):
                            slot.pending_confirmation = None
                    if slot.last_lease_check_at is None:
                        slot.last_lease_check_at = now
                    if snap.status == "half_time":
                        if slot.half_time_since is None:
                            slot.half_time_since = self._match_half_time_since.setdefault(slot.key, now)
                    else:
                        slot.half_time_since = None
                        self._match_half_time_since.pop(slot.key, None)
                continue
            if verdict is False:
                return changed
            if verdict == "drop":
                changed = self._end_stream(slot.key, "not_applicable", now, sid=slot.sid, retry=False) or changed
        changed = self._check_stream_health(now, on_lease_check) or changed
        self._stream_threads = [t for t in self._stream_threads if t.is_alive()]
        return changed

    def record_rest_change(self, key, confirmation, snapshot, now):
        """Apply REST immediately in the caller, but keep listening until the next ordinary poll can run (R1-P2-1)."""
        slot = self._streams.get(key)
        if slot is None or not confirmation or slot.sid != confirmation[0]:
            return
        if _same_match_content(slot.last_document, snapshot):
            return
        if (
            slot.fresh_frames != confirmation[1]
            and slot.last_fresh_fetched_at is not None
            and snapshot.fetched_at is not None
            and slot.last_fresh_fetched_at > snapshot.fetched_at
        ):
            return  # a newer fresh push already overtook the REST snapshot
        delay = timedelta(seconds=max(MIN_POLL_FLOOR_SECONDS, self.base_poll_interval))
        slot.pending_confirmation = (now + delay, snapshot)

    def _stream_frame(self, slot, doc, now):
        """(snapshot, None) for a complete documented frame of this match, else (None, error) (PL-39)."""
        try:
            data = doc.get("data") if isinstance(doc, dict) else None
            if not isinstance(data, dict):
                raise LiveError("STREAM_FRAME_ENVELOPE")
            missing = [k for k in STREAM_REQUIRED_KEYS if k not in data]
            if missing:
                raise LiveError(f"STREAM_FRAME_INCOMPLETE:{missing[0]}")
            snap = normalize_live_snapshot(
                data,
                slot.fixture,
                team_resolver=self._resolve_team,
                log=self.log,
                seen_unknown_periods=self._seen_unknown_periods,
            )
        except psycopg.errors.QueryCanceled as err:
            self._unwind_conn()
            return None, err
        except (LiveError, ValueError, TypeError) as err:
            return None, err
        self._mark_match_healthy(slot.fixture, now)
        return snap, None

    def _apply_stream_capacity_refusal(self, slot, error, now, *, received_at=None):
        """Apply global stream-capacity embargo anchored to receipt (or exact HTTP-date retry_after_at) (PL-45, R1-P2-6, R7-P2-1, R10-P1-4)."""
        key = slot.key
        receipt = received_at if received_at is not None else now
        retry_after_at = getattr(error, "retry_after_at", None)
        if isinstance(retry_after_at, datetime):
            until = retry_after_at
            wait_s = max(0.0, (until - receipt).total_seconds())
        else:
            raw = getattr(error, "retry_after", None)
            clamped = _clamp_nonneg_seconds(raw, cap=STREAM_MAX_RETRY_AFTER)
            if clamped is not None and clamped > 0:
                wait_s = max(5.0, clamped)
            else:
                wait_s = STREAM_RATE_LIMIT_DEFAULT
            until = receipt + timedelta(seconds=wait_s)
        if until <= now:
            self.log(f"live provider=pitchapi fixture={key} outcome=stream_rate_limited_expired open_streams={len(self._streams)} retry_s={int(round(wait_s))}")
            return
        if self._stream_embargo_until is None or until > self._stream_embargo_until:
            self._stream_embargo_until = until
        self._stream_cap_limit = len(self._streams)
        self._stream_retry_at[key] = self._stream_embargo_until
        self.log(f"live provider=pitchapi fixture={key} outcome=stream_rate_limited open_streams={len(self._streams)} retry_s={int(round(wait_s))}")

    def _record_stream_storm_event(self, now, *, is_error=False):
        """Global SSE disconnect-storm circuit breaker: pause SSE opens 5 min on rapid drops or 5xx storms (PL-51, R1-P2-7)."""
        cutoff = now - STREAM_BREAKER_WINDOW
        while self._stream_fast_drops and self._stream_fast_drops[0] <= cutoff:
            self._stream_fast_drops.popleft()
        while self._stream_consec_errors and self._stream_consec_errors[0] <= cutoff:
            self._stream_consec_errors.popleft()
        self._stream_fast_drops.append(now)
        if is_error:
            self._stream_consec_errors.append(now)
        if len(self._stream_fast_drops) >= STREAM_FAST_DROP_THRESHOLD or len(self._stream_consec_errors) >= STREAM_CONSEC_ERROR_THRESHOLD:
            until = now + STREAM_BREAKER_TTL
            if self._stream_breaker_until is None or until > self._stream_breaker_until:
                self._stream_breaker_until = until
            self._stream_fast_drops.clear()
            self._stream_consec_errors.clear()
            self.log(f"live provider=pitchapi outcome=stream_breaker_opened pause_s={int(STREAM_BREAKER_TTL.total_seconds())}")

    def _stream_control(self, slot, kind, info, now):
        if kind in ("opened", "failed"):
            self._unacked_stream_opens.pop(slot.sid, None)
        current = self._streams.get(slot.key) is slot
        # R8-P1-3: sample fresh clock() (monotonic with caller `now`) while keeping `receipt` anchored to `received_at`!
        cur_now = max(now, self.clock())
        receipt = info.get("received_at") or cur_now
        now = cur_now
        if kind == "opened":
            self._sync_quota_headers(info.get("quota"), now, received_at=receipt)
            if not current:
                return False
            slot.state, slot.opened_at, slot.opened_mono = "open", now, time.monotonic()
            # PL-41 (P1-5): initialize lease check anchor at open so lease renews even if Frame #1 hits QueryCanceled.
            if slot.last_lease_check_at is None:
                slot.last_lease_check_at = now
            if self._stream_embargo_until is None:
                self._stream_recovery_delay = timedelta(0)
            confirmed = self._stream_supported is not True
            if confirmed:
                self.log("live provider=pitchapi outcome=stream_supported")
            self._stream_supported = True
            self._stream_404.clear()
            self.log(f"live provider=pitchapi fixture={slot.key} outcome=stream_opened")
            return confirmed  # the probe succeeded: run a round now so the other eligible matches stream at once
        if not current:
            error = info.get("error")
            if error is not None:
                if not self._stream_account_refusal(slot, error, now, received_at=receipt):
                    self._sync_quota_headers(error.quota, now, received_at=receipt)
                    if error.code in ("STREAM_CAPACITY_EXCEEDED", "STREAM_LIMIT_EXCEEDED"):
                        self._apply_stream_capacity_refusal(slot, error, now, received_at=receipt)
            return False
        del self._streams[slot.key]
        if kind == "failed":
            error = info.get("error") or PitchError("TRANSPORT_ERROR")
            self._log_stream_closed(slot, "refused", now, code=error.code)
            self._stream_refused(slot, error, now, received_at=receipt)
            return True
        reason = info.get("reason") or "eof"
        error = info.get("error")
        self._log_stream_closed(slot, reason, now, code=getattr(error, "code", None))
        self._after_stream(slot, now)
        if reason == "end":
            self._stream_ended.add(slot.key)
            self._stream_failures.pop(slot.key, None)
            self._stream_retry_at.pop(slot.key, None)
            self._stream_consec_errors.clear()
        elif reason == "error" and error is not None:
            self._stream_refused(slot, error, now, received_at=receipt)
        elif reason in ("invalid_frame", "oversized"):
            self._stream_ban_until[slot.key] = now + STREAM_INCOMPLETE_BAN
        elif reason != "stopped":
            lifetime = (now - slot.opened_at) if slot.opened_at is not None else timedelta(0)
            healthy = slot.applied > 0 and slot.opened_at is not None and lifetime >= STREAM_HEALTHY_AFTER
            if lifetime < STREAM_FAST_DROP_LIFETIME:
                self._record_stream_storm_event(now, is_error=(reason == "transport_error"))
            else:
                self._stream_consec_errors.clear()
            self._stream_backoff(slot.key, now, immediate=healthy, retry_ms=info.get("retry"))
        return True

    def _stream_account_refusal(self, slot, error, now, *, received_at=None):
        if error.code not in ("UNAUTHORIZED", "SUBSCRIPTION_SUSPENDED", "DAILY_QUOTA_EXCEEDED", "RATE_LIMIT_EXCEEDED"):
            return False
        self._handle_fetch_error(slot.fixture, error, now, received_at=received_at)
        if error.code == "RATE_LIMIT_EXCEEDED":
            # A ninth socket may have the same generic 429 as the shared request-rate limit.
            # When the embargo expires, give REST the first requests before probing capacity again.
            # Guard against expired 429 where _handle_fetch_error intentionally left _embargo_until unset/expired!
            if self._embargo_until is not None and self._embargo_until > now:
                if self._stream_embargo_until is None or now >= self._stream_embargo_until:
                    self._stream_recovery_delay = min(MAX_STREAM_OPEN_RECOVERY,
                                                      max(STREAM_OPEN_RECOVERY, 2 * self._stream_recovery_delay))
                resume = self._embargo_until + max(STREAM_OPEN_RECOVERY, self._stream_recovery_delay,
                                                   timedelta(seconds=self.base_poll_interval))
                if self._stream_embargo_until is None or resume > self._stream_embargo_until:
                    self._stream_embargo_until = resume
            self._stream_needs_rest.add(slot.key)
        return True

    def _stream_refused(self, slot, error, now, *, received_at=None):
        """An open refused (or an `error` event): the REST rules for auth and quota, stream-only rules otherwise."""
        key, code = slot.key, error.code
        if self._stream_account_refusal(slot, error, now, received_at=received_at):
            return
        self._sync_quota_headers(error.quota, now, received_at=received_at)
        if code in ("STREAM_CAPACITY_EXCEEDED", "STREAM_LIMIT_EXCEEDED"):
            self._apply_stream_capacity_refusal(slot, error, now, received_at=received_at)
            return
        if code in ("PLAN_UPGRADE_REQUIRED", "HTTP_ACCESS_DENIED"):
            if self._stream_supported is True:
                self._stream_ban_until[key] = now + STREAM_MATCH_BAN
            else:
                self._streams_unsupported(now, code)
            return
        if code in ("RESOURCE_NOT_FOUND", "STREAM_UNSUPPORTED", "INVALID_PARAMETER", "INVALID_ENDPOINT"):
            self._stream_ban_until[key] = now + STREAM_MATCH_BAN
            if self._stream_supported is not True and code in ("RESOURCE_NOT_FOUND", "STREAM_UNSUPPORTED"):
                self._stream_404.add(key)
                if len(self._stream_404) >= 2:
                    self._streams_unsupported(now, code)
            return
        if code == "STOPPED":
            return
        if code == "LIVE_UNAVAILABLE":
            # PL-47 / R1-P1-5 / R2-P2-1c (Upgrade #2): pre-kickoff pre-warm 503 backs off strictly until kickoff
            # (preserving kickoff retry even if a pre-kickoff attempt finishes slightly after ko; 0 error breaker!).
            ko = slot.fixture.kickoff_at if slot.fixture is not None else None
            was_prekickoff = ko is not None and (now < ko or (slot.dispatched_at is not None and slot.dispatched_at < ko))
            if was_prekickoff and now <= ko + timedelta(seconds=STREAM_PREWARM_POST_KICKOFF_SECONDS):
                self._stream_retry_at[key] = max(ko, now)
                self._prewarm_kickoff_retry.add(key)
                return
            self._prewarm_kickoff_retry.discard(key)
            self._stream_backoff(key, now)
            return
        if code in ("HTTP_SERVER_ERROR", "TRANSPORT_ERROR", "PROVIDER_ERROR"):
            self._record_stream_storm_event(now, is_error=True)
        self._stream_backoff(key, now)

    def _streams_unsupported(self, now, code):
        until = now + STREAM_UNSUPPORTED_TTL
        if self._stream_off_until is None or until > self._stream_off_until:
            self._stream_off_until = until
        self.log(
            f"live provider=pitchapi outcome=stream_unsupported reason={code.lower()} "
            f"retry_after_s={int(STREAM_UNSUPPORTED_TTL.total_seconds())}"
        )

    def _stream_backoff(self, key, now, *, immediate=False, retry_ms=None):
        if immediate:
            self._stream_failures[key] = 0
            delay = 0.0
        else:
            n = self._stream_failures.get(key, 0) + 1
            self._stream_failures[key] = n
            delay = min(STREAM_BACKOFF_CAP, STREAM_BACKOFF_BASE * (2 ** (n - 1)))
        if isinstance(retry_ms, int) and not isinstance(retry_ms, bool) and retry_ms > 0:
            cap_ms = int(STREAM_BACKOFF_CAP * 1000)
            delay = max(delay, min(cap_ms, retry_ms) / 1000.0)
        self._stream_retry_at[key] = now + timedelta(seconds=delay)

    def _after_stream(self, slot, now):
        """A stream that applied live frames leaves the match as fresh as a poll at its close: REST resumes one cadence later.
        Closing an unstarted/duplicate-only scheduled pre-warm stream never sets _match_last_poll so kickoff REST probes run immediately (R1-P1-5, R2-P2-1d)."""
        if slot.applied > 0 and slot.last_document is not None and slot.last_document.status != "scheduled":
            cached = self._match_last_poll.get(slot.key)
            if cached is None or now > cached:
                self._match_last_poll[slot.key] = now
            self._match_first_due.pop(slot.key, None)

    def _end_stream(self, key, reason, now, *, sid=None, retry=True, ban=None, detail=None):
        """Main-thread close of the current stream of `key` (the reader's own `closed` notice is then ignored)."""
        slot = self._streams.get(key)
        if slot is None or (sid is not None and slot.sid != sid):
            return False
        del self._streams[key]
        slot.abort()
        self._log_stream_closed(slot, reason, now, detail=detail)
        if reason != "rest_ahead":  # a real confirmation GET already set the REST cadence
            self._after_stream(slot, now)
        if ban is not None:
            self._stream_ban_until[key] = now + ban
        elif retry:
            self._stream_backoff(key, now)
        return True

    def _log_stream_closed(self, slot, reason, now, *, code=None, detail=None):
        lifetime = int((now - slot.opened_at).total_seconds()) if slot.opened_at is not None else 0
        extra = f" code={code}" if code else ""
        if detail:
            extra += " detail=" + re.sub(r"[^A-Za-z0-9_:.-]", "_", detail)[:80]
        self.log(
            f"live provider=pitchapi fixture={slot.key} outcome=stream_closed reason={reason}{extra} "
            f"lifetime_s={lifetime} frames={slot.frames} keepalives={slot.keepalives}"
        )

    def _check_stream_health(self, now, on_lease_check):
        changed = False
        idle_limit = float(getattr(self._client, "stream_read_timeout", STREAM_READ_TIMEOUT) or STREAM_READ_TIMEOUT) + STREAM_LOST_GRACE
        now_mono = time.monotonic()
        for key, slot in list(self._streams.items()):
            if slot.state == "connecting":
                if now_mono - slot.dispatched_mono >= STREAM_OPEN_SECONDS:
                    # PL-39 (P1-3): arbitrate under mailbox lock so a queued `opened` notice is never discarded.
                    if self._mailbox.stop_if_not_opened(slot):
                        self._record_stream_storm_event(now, is_error=False)
                        changed = self._end_stream(key, "open_timeout", now, sid=slot.sid) or changed
                    else:
                        self._wake.set()
                continue
            if slot.frames == 0:
                if slot.opened_mono is not None and now_mono - slot.opened_mono >= STREAM_FIRST_FRAME_SECONDS:
                    # PL-39 (P1-3) + R1-P2-7: arbitrate under mailbox lock so a queued first goal is never discarded/banned;
                    # genuine no_first_frame timeouts feed the global SSE storm breaker.
                    if self._mailbox.stop_if_no_frame_received(slot):
                        self._record_stream_storm_event(now, is_error=False)
                        changed = self._end_stream(key, "no_first_frame", now, sid=slot.sid, ban=STREAM_INCOMPLETE_BAN) or changed
                    else:
                        self._wake.set()
                continue
            if slot.pending_confirmation is not None and now >= slot.pending_confirmation[0]:
                if self._mailbox.stop_if_no_frame_since(slot, slot.frames):
                    changed = self._end_stream(key, "rest_ahead", now, sid=slot.sid, ban=STREAM_INCOMPLETE_BAN) or changed
                    continue
                self._wake.set()
            if now_mono - slot.last_byte > idle_limit:
                # R1-P1-2: arbitrate heartbeat_lost under mailbox lock so an already-queued goal is never discarded!
                if not self._mailbox.stop_if_no_frame_since(slot, slot.frames):
                    self._wake.set()
                    continue
                lifetime = (now - slot.opened_at) if slot.opened_at is not None else timedelta(0)
                if lifetime < STREAM_FAST_DROP_LIFETIME:
                    self._record_stream_storm_event(now, is_error=False)
                changed = self._end_stream(key, "heartbeat_lost", now, sid=slot.sid) or changed
                continue
            # PL-41 (P1-5): renew match lease every 30 s for any open stream regardless of slot.applied > 0.
            if (
                on_lease_check is not None
                and slot.last_lease_check_at is not None
                and now - slot.last_lease_check_at >= STREAM_LEASE_CHECK_INTERVAL
            ):
                slot.last_lease_check_at = now
                if on_lease_check(slot.match, key) == "drop":
                    changed = self._end_stream(key, "not_applicable", now, sid=slot.sid, retry=False) or changed
        return changed

    def next_stream_deadline(self, now):
        """The earliest time a stream needs the main thread without input (open/first-frame deadline, freshness, retry)."""
        times = []
        now_mono = time.monotonic()

        def after(mono_deadline):
            return now + timedelta(seconds=max(0.0, mono_deadline - now_mono))

        for slot in self._streams.values():
            if slot.pending_confirmation is not None:
                times.append(slot.pending_confirmation[0])
            if slot.state == "connecting":
                times.append(after(slot.dispatched_mono + STREAM_OPEN_SECONDS))
            elif slot.frames == 0:
                if slot.opened_mono is not None:
                    times.append(after(slot.opened_mono + STREAM_FIRST_FRAME_SECONDS))
            elif slot.last_lease_check_at is not None:
                times.append(slot.last_lease_check_at + STREAM_LEASE_CHECK_INTERVAL)
        for key, at in list(self._stream_retry_at.items()):
            if at > now:
                times.append(at)
            elif now - at > timedelta(minutes=10):
                del self._stream_retry_at[key]
        for until in (self._stream_embargo_until, self._stream_breaker_until):
            if until is not None and until > now:
                times.append(until)
        return min(times) if times else None

    def pause_streams(self, reason="store_unavailable"):
        """Abort and join all open/connecting streams during DB/DynamoDB reconnect loops without closing the adapter (PL-48)."""
        slots = list(self._streams.values())
        if not slots and not self._stream_threads:
            return 0
        now = self.clock()
        self._streams.clear()
        for slot in slots:
            slot.abort()
            self._log_stream_closed(slot, reason, now)
        deadline = time.monotonic() + STREAM_JOIN_SECONDS
        for thread in self._stream_threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        self._stream_threads = [t for t in self._stream_threads if t.is_alive()]
        for entry in self._mailbox.take_batch():
            if entry[0] == "control":
                _, slot, kind, info = entry
                try:
                    self._stream_control(slot, kind, info, self.clock())
                except AuthFailedError:
                    self.auth_failed = True
        return len(slots)

    def stream_health_metrics(self, now):
        """Return EMF snapshot of SSE health: active streams, reconnect delta, and fallback state (PL-51)."""
        reconnects_delta = max(0, self._stream_reconnect_total - self._stream_reconnect_emitted)
        self._stream_reconnect_emitted = self._stream_reconnect_total
        fallback_active = (
            self.stream_mode == "off"
            or (self._stream_off_until is not None and self._stream_off_until > now)
            or (self._stream_breaker_until is not None and self._stream_breaker_until > now)
            or (self._stream_embargo_until is not None and self._stream_embargo_until > now)
        )
        return {
            "active_streams": len(self.open_stream_keys()),
            "reconnects_delta": reconnects_delta,
            "fallback_active": 1 if fallback_active else 0,
        }

    def _stop_streams(self):
        """Abort every stream and join the readers within STREAM_JOIN_SECONDS. Returns unresolved opens after join (PL-43, PL-61)."""
        connecting_sids = {slot.sid for slot in self._streams.values() if slot.state == "connecting"}
        open_threads = {
            slot.thread for slot in self._streams.values()
            if slot.state != "connecting" and getattr(slot, "thread", None) is not None
        }
        slots = list(self._streams.values())
        self._streams.clear()
        for slot in slots:
            slot.abort()
        deadline = time.monotonic() + STREAM_JOIN_SECONDS
        for thread in self._stream_threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        self._stream_threads = [t for t in self._stream_threads if t.is_alive()]
        resolved_sids = set()
        for entry in self._mailbox.take_batch():
            if entry[0] == "control":
                _, slot, kind, info = entry
                if kind in ("opened", "failed"):
                    resolved_sids.add(slot.sid)
                try:
                    self._stream_control(slot, kind, info, self.clock())
                except AuthFailedError:
                    self.auth_failed = True
        for sid in resolved_sids:
            self._unacked_stream_opens.pop(sid, None)
        alive_threads = set(self._stream_threads)
        # PL-61: Only count alive threads whose HTTP open handshake is still unresolved (connecting / unacked);
        # never penalize an already-open stream thread with a false 10 s global embargo.
        unacked_alive = {
            sid for sid, th in list(self._unacked_stream_opens.items())
            if th is not None and th in alive_threads and sid not in resolved_sids
        }
        for sid, th in list(self._unacked_stream_opens.items()):
            if th is None or not th.is_alive():
                self._unacked_stream_opens.pop(sid, None)
        unresolved_connecting = {
            sid for sid in connecting_sids
            if sid not in resolved_sids and any(t in alive_threads for t in (getattr(s, "thread", None) for s in slots if s.sid == sid) if t is not None)
        }
        untracked_alive = [
            t for t in self._stream_threads
            if t not in open_threads and t not in self._unacked_stream_opens.values()
        ]
        if connecting_sids and not unresolved_connecting and untracked_alive:
            unresolved_connecting = {sid for sid in connecting_sids if sid not in resolved_sids}
        return len(unacked_alive | unresolved_connecting)
