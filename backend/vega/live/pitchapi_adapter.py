"""PitchAPI Live Data adapter (GET /v1/matches/{id}/live, GH #348 / VI-191).

Implements:
- Zero-HTTP 3-branch PostgreSQL discovery (upcoming PitchAPI + watched in_play + unwatched Opta in_play)
  and tracked-match refresh by internal match_id;
- Strict Draft-2020-12-tolerant LiveSnapshot normalizer (nullable $refs, neutral-venue/Opta reversal,
  score-backed penalty classification, two-tier own-goal polarity guard, event-only period inference,
  identifiable-player dismissal dedup, per-field team stats parsing, zero ratings);
- Non-blocking in-process RPM scheduler, restart-safe 10s per-match floor, bounded 4-worker HTTP pool,
  durable DynamoDB Free-tier UTC-day quota counter + X-Quota-* header sync, and scoped circuit breakers.
"""

from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import math
import os
import re
import time

from .. import normalize as vega_normalize
from .. import scope
from ..normalize import NormalizationError
from ..pitchapi import PitchClient, PitchError
from ..sources import normalize as normalize_name
from . import link
from .model import Event, Fixture, LiveAdapter, LiveError, Snapshot, TeamStats

MIN_POLL_FLOOR_SECONDS = 10.0
DEFAULT_POLL_INTERVAL = 15.0
DEFAULT_MAX_RPM = 50
DEFAULT_DAILY_BUDGET = 4000
DEFAULT_QUOTA_RESERVE = 3000
MAX_POOL_WORKERS = 4
ROUND_FETCH_BUDGET_SECONDS = 20.0
RECOVER_AFTER_429 = timedelta(minutes=10)
SKIP_MATCH_TTL = timedelta(minutes=60)
PLAN_BREAKER_TTL = timedelta(minutes=15)
ERROR_BREAKER_TTL = timedelta(seconds=60)
PROVISIONAL_FINISH_WAIT = timedelta(minutes=3)

DISCOVERY_SQL = """
WITH candidates AS (
  SELECT m.id, m.competition_season_id, m.kickoff_at, m.home_team_id, m.away_team_id, m.source, m.is_neutral
  FROM core.matches m
  WHERE m.status = 'not_started'
    AND m.kickoff_at BETWEEN %(start)s AND %(end)s
    AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL
  UNION
  SELECT m.id, m.competition_season_id, m.kickoff_at, m.home_team_id, m.away_team_id, m.source, m.is_neutral
  FROM ops.match_watch w
  JOIN core.matches m ON m.id = w.match_id
  WHERE w.kickoff_at BETWEEN %(start)s AND %(end)s
    AND w.state IN ('scheduled', 'waiting_final')
    AND m.status = 'in_play'
    AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL
  UNION
  SELECT m.id, m.competition_season_id, m.kickoff_at, m.home_team_id, m.away_team_id, m.source, m.is_neutral
  FROM core.competition_seasons cs
  JOIN core.matches m
    ON m.competition_season_id = cs.id
   AND m.kickoff_at BETWEEN %(start)s AND %(end)s
  WHERE cs.is_current = true
    AND cs.archive_key IS NULL AND cs.cup_key IS NULL
    AND m.status = 'in_play'
    AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL
)
SELECT c.id, pm.provider_key, c.kickoff_at,
       ht.name, awt.name,
       coalesce(ht.merged_into, c.home_team_id) AS home_canon_id,
       coalesce(awt.merged_into, c.away_team_id) AS away_canon_id,
       hk.provider_key, ak.provider_key,
       c.source::text, coalesce(c.is_neutral, false)
FROM candidates c
JOIN core.competition_seasons cs
  ON cs.id = c.competition_season_id
 AND cs.archive_key IS NULL AND cs.cup_key IS NULL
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
       coalesce(m.is_neutral, false)
FROM core.matches m
LEFT JOIN core.provider_ids pm
  ON pm.entity_type = 'match' AND pm.provider = 'pitchapi'
 AND pm.entity_id = m.id AND pm.is_current
LEFT JOIN core.teams ht ON ht.id = m.home_team_id
LEFT JOIN core.teams awt ON awt.id = m.away_team_id
WHERE m.id = ANY(%s::int[])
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
_ABANDONED_STATUSES = frozenset(("abandoned", "postponed", "canceled", "cancelled", "awarded", "suspended"))
_STAT_ALLOWLIST = {
    "BallPossesion": "possession_pct",
    "BallPossession": "possession_pct",
    "possession_pct": "possession_pct",
    "total_shots": "total_shots",
    "ShotsOnTarget": "shots_on_target",
    "shots_on_target": "shots_on_target",
    "corners": "corners",
    "fouls": "fouls",
}
_MISS_PENALTY_RE = re.compile(r"\b(missed|saved|penalty_missed|blocked)\b", re.IGNORECASE)
_SHOOTOUT_DETAIL_RE = re.compile(r"\b(shootout|shoot-out|penalty_shootout|penalties)\b", re.IGNORECASE)


class AuthFailedError(RuntimeError):
    """Raised on 401 UNAUTHORIZED or 403 SUBSCRIPTION_SUSPENDED so the ingestor releases lease and exits non-zero."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _now_utc():
    return datetime.now(timezone.utc)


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


def _seconds_until_utc_midnight(now):
    utc_now = now.astimezone(timezone.utc)
    next_midnight = datetime(utc_now.year, utc_now.month, utc_now.day, tzinfo=timezone.utc) + timedelta(days=1)
    return max(60.0, (next_midnight - utc_now).total_seconds())


def _flip_side(side):
    if side == "home":
        return "away"
    if side == "away":
        return "home"
    return side


def _extract_player_ref(obj):
    if not isinstance(obj, dict):
        return None, None
    key = obj.get("player_id") or obj.get("id")
    key = key.strip() if isinstance(key, str) and key.strip() else None
    name = obj.get("name")
    name = name.strip() if isinstance(name, str) and name.strip() else None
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
    if not num.is_integer() or not 0 <= int(num) <= 500:
        raise ValueError("count stat out of bounds")
    return int(num)


def _event_period(minute, detail):
    if isinstance(detail, str) and _SHOOTOUT_DETAIL_RE.search(detail):
        return "penalties"
    if minute is None:
        return None
    if minute > 90:
        return "extra_time"
    if minute <= 45:
        return "first_half"
    return "second_half"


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

    if status_key == "not_started":
        status, period = "scheduled", None
    elif status_key == "started":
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
    else:
        raise LiveError("INVALID_STATUS")

    # 3. Score (flipped coherently on neutral/Opta reversal).
    home_score = _opt_int(data.get("score_home"), 0, 300)
    away_score = _opt_int(data.get("score_away"), 0, 300)
    if flipped:
        home_score, away_score = away_score, home_score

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
            ev_added = _opt_int(item.get("added"), 1, 300)
            detail = item.get("detail") if isinstance(item.get("detail"), str) else ""
            ev_side = resolve_event_side(item.get("team_id"))
            ev_period = _event_period(ev_min, detail)

            if etype == "substitution":
                p_key, p_name = _extract_player_ref(item.get("player_in"))
                rel_key, _ = _extract_player_ref(item.get("player_out"))
                mapped_type = "substitution"
            else:
                p_key, p_name = _extract_player_ref(item.get("player"))
                rel_key, _ = _extract_player_ref(item.get("assist"))
                if etype in ("goal", "own_goal", "missed_penalty", "yellow_card", "red_card", "var"):
                    mapped_type = etype
                elif etype == "second_yellow":
                    mapped_type = "red_card"
                elif etype == "penalty":
                    has_score = item.get("score_home") is not None and item.get("score_away") is not None
                    if has_score:
                        mapped_type = "penalty_goal"
                    elif _MISS_PENALTY_RE.search(detail):
                        mapped_type = "missed_penalty"
                    else:
                        mapped_type = "missed_penalty"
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
            actor = rec["player_key"] or (normalize_name(rec["player_name"]) if rec["player_name"] else None)
            if actor:
                dup = False
                for prev in deduped:
                    if prev["event_type"] != "red_card" or prev["side"] != rec["side"]:
                        continue
                    prev_actor = prev["player_key"] or (normalize_name(prev["player_name"]) if prev["player_name"] else None)
                    if prev_actor == actor:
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
            is_cancelled=False,
        )
        for i, r in enumerate(deduped, 1)
    )

    # 6. Team stats (allowlisted, per-field fault boundary, flipped coherently, zero ratings).
    raw_stats = data.get("stats")
    if not isinstance(raw_stats, list):
        raw_stats = []
    home_stats, away_stats = {}, {}
    for stat in raw_stats:
        if not isinstance(stat, dict):
            continue
        raw_key = stat.get("key") or stat.get("name")
        target = _STAT_ALLOWLIST.get(raw_key)
        if not target:
            continue
        fmt = stat.get("format") or stat.get("type")
        if fmt not in (None, "", "integer", "integerWithPercentage", "double", "distance"):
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

    is_live = bool(data.get("live", False))
    is_stale = bool(data.get("stale", False))
    fetched_at = _when(data.get("fetched_at"))
    age_seconds = _opt_int(data.get("age_seconds"), 0, 10_000_000)

    return Snapshot(
        status=status,
        minute=minute,
        minute_added=minute_added,
        period=period,
        home_score=home_score,
        away_score=away_score,
        events=events_tuple,
        stats=tuple(stats_list),
        is_live=is_live,
        is_stale=is_stale,
        fetched_at=fetched_at,
        age_seconds=age_seconds,
    )


class PitchApiLiveAdapter(LiveAdapter):
    """PitchAPI HTTP polling adapter for GET /v1/matches/{id}/live."""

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
    ):
        self.conn = conn
        self.store = store
        self.clock = clock
        self.log = log
        self._stop = stop
        self.base_poll_interval = float(
            poll_interval if poll_interval is not None else os.environ.get("V2_LIVE_POLL_INTERVAL", DEFAULT_POLL_INTERVAL)
        )
        self.max_rpm = max(1, int(max_rpm if max_rpm is not None else os.environ.get("V2_LIVE_MAX_RPM", DEFAULT_MAX_RPM)))
        self.daily_budget = max(0, int(daily_budget if daily_budget is not None else os.environ.get("V2_LIVE_DAILY_BUDGET", DEFAULT_DAILY_BUDGET)))
        self.quota_reserve = max(0, int(quota_reserve if quota_reserve is not None else os.environ.get("V2_LIVE_QUOTA_RESERVE", DEFAULT_QUOTA_RESERVE)))
        self._max_workers = max(1, int(max_workers))
        self._client = client
        self._owns_client = client is None
        self._pool = ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix="pitchapi-live")

        # Scheduler, rate-limit, quota & circuit breaker state (main thread owned).
        self._dispatch_times = deque()
        self._embargo_until = None
        self._adaptive_mult = 1.0
        self._last_429_at = None
        self._daily_paused_until = None
        self._plan_breaker_until = None
        self._plan_403_matches = set()
        self._error_breaker_until = None
        self._consecutive_global_errors = 0
        self._match_next_poll = {}
        self._match_last_poll = {}
        self._match_503_backoff = {}
        self._match_err_backoff = {}
        self._match_skip_until = {}
        self._team_cache = {}
        self._seen_unknown_periods = set()
        self.auth_failed = False

    def set_context(self, *, conn=None, store=None, clock=None, log=None):
        if conn is not None:
            self.conn = conn
        if store is not None:
            self.store = store
        if clock is not None:
            self.clock = clock
        if log is not None:
            self.log = log

    def close(self):
        self._pool.shutdown(wait=False)
        if self._owns_client and self._client is not None:
            self._client.close()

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
        resolved = link._by_key(self.conn, "pitchapi", team_key, "team")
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
        for (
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
        ) in rows:
            if home_key and home_canon_id is not None:
                self._team_cache[home_key] = home_canon_id
            if away_key and away_canon_id is not None:
                self._team_cache[away_key] = away_canon_id
            out.append(
                Fixture(
                    key=provider_key,
                    kickoff_at=_when(kickoff_at),
                    home=home_name or "",
                    away=away_name or "",
                    home_key=home_key,
                    away_key=away_key,
                    match_id=match_id,
                    home_canon_id=home_canon_id,
                    away_canon_id=away_canon_id,
                    core_source=core_source,
                    is_neutral=bool(is_neutral),
                )
            )
        return out

    def refresh_tracked(self, conn, match_ids):
        if conn is None or not match_ids:
            return {}
        rows = conn.execute(REFRESH_TRACKED_SQL, (list(match_ids),)).fetchall()
        out = {}
        for mid, pkey, status, kickoff_at, h_canon, a_canon, source, is_neutral in rows:
            out[mid] = {
                "provider_key": pkey,
                "status": status,
                "kickoff_at": _when(kickoff_at),
                "home_canon_id": h_canon,
                "away_canon_id": a_canon,
                "core_source": source,
                "is_neutral": bool(is_neutral),
            }
        return out

    def _prune_dispatch_window(self, now):
        cutoff = now.timestamp() - 60.0
        while self._dispatch_times and self._dispatch_times[0] <= cutoff:
            self._dispatch_times.popleft()
        if self._last_429_at is not None and (now - self._last_429_at) >= RECOVER_AFTER_429:
            self._adaptive_mult = 1.0
            self._last_429_at = None

    def _cadence_seconds(self, state, now, active_in_play=1, probe_overhead=0):
        status = state.get("status")
        kickoff = _when(state.get("kickoff_at"))
        if status == "finished":
            return 30.0
        if status == "half_time":
            return 30.0
        if status == "scheduled":
            if kickoff is None:
                return 60.0
            delta = (now - kickoff).total_seconds()
            if delta < -300:
                return None  # 0 calls before kickoff - 5m
            if delta <= 900:
                return 60.0
            if delta <= 2700:
                return 120.0
            return 180.0
        # in_play: adaptive RPM-safe interval respecting 10s floor and probe overhead.
        total_rate = max(1, active_in_play) + max(0, probe_overhead)
        rpm_interval = math.ceil(total_rate * 60.0 / self.max_rpm)
        return max(MIN_POLL_FLOOR_SECONDS, self.base_poll_interval * self._adaptive_mult, float(rpm_interval))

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

    def next_poll_at(self, state, now, *, active_in_play=1, probe_overhead=0):
        key = state.get("provider_match")
        status = state.get("status")
        kickoff = _when(state.get("kickoff_at"))
        if status == "abandoned" or state.get("core_complete_at") or state.get("live_finalized"):
            return None
        if status == "finished":
            prov_since = _when(state.get("provisional_finished_since") or state.get("finished_at"))
            if prov_since is not None and now >= prov_since + PROVISIONAL_FINISH_WAIT:
                return None

        # Global pauses.
        global_wait = None
        for until in (self._embargo_until, self._daily_paused_until, self._plan_breaker_until, self._error_breaker_until):
            if until is not None and until > now:
                global_wait = until if (global_wait is None or until > global_wait) else global_wait

        # Per-match skip (403/404).
        skip_until = self._match_skip_until.get(key)
        if skip_until is not None and skip_until > now:
            return max(skip_until, global_wait) if global_wait else skip_until

        last_poll = self._seed_last_poll(state)
        cadence = self._cadence_seconds(state, now, active_in_play=active_in_play, probe_overhead=probe_overhead)
        if cadence is None:
            # Scheduled before T-5m: next due is kickoff - 5m.
            return kickoff - timedelta(minutes=5) if kickoff is not None else None

        # Immediate probe at kickoff if last poll (or 503 backoff) was before kickoff!
        if status == "scheduled" and kickoff is not None and now >= kickoff and (last_poll is None or last_poll < kickoff):
            self._match_503_backoff.pop(key, None)
            if self._match_next_poll.get(key) is not None and self._match_next_poll[key] > now:
                self._match_next_poll.pop(key, None)
            due = now
        else:
            due = (last_poll + timedelta(seconds=cadence)) if last_poll is not None else now

        # Restart-safe 10s floor ALWAYS applies.
        if last_poll is not None:
            floor_at = last_poll + timedelta(seconds=MIN_POLL_FLOOR_SECONDS)
            if due < floor_at:
                due = floor_at

        explicit_next = self._match_next_poll.get(key)
        if explicit_next is not None and explicit_next > due:
            due = explicit_next
        if global_wait is not None and global_wait > due:
            due = global_wait
        return due

    def poll_due(self, state, now, *, active_in_play=1, probe_overhead=0):
        due = self.next_poll_at(state, now, active_in_play=active_in_play, probe_overhead=probe_overhead)
        return due is not None and now >= due

    def _admit_call(self, key, now):
        """Main-thread admission check: global breakers, RPM bucket, durable DynamoDB UTC-day quota."""
        self._prune_dispatch_window(now)
        for until in (self._embargo_until, self._daily_paused_until, self._plan_breaker_until, self._error_breaker_until):
            if until is not None and until > now:
                return False
        if len(self._dispatch_times) >= self.max_rpm:
            return False
        if self.store is not None and hasattr(self.store, "consume_daily_quota"):
            utc_day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
            allowed, quota_item = self.store.consume_daily_quota(
                utc_day,
                self.daily_budget,
                now=now.timestamp(),
                reserve=self.quota_reserve,
            )
            if not allowed:
                reset_at = (quota_item or {}).get("provider_reset_at")
                if reset_at and reset_at > now.timestamp():
                    self._daily_paused_until = datetime.fromtimestamp(reset_at, tz=timezone.utc)
                else:
                    self._daily_paused_until = now + timedelta(seconds=_seconds_until_utc_midnight(now))
                self.log(f"live provider=pitchapi outcome=quota_budget_paused day={utc_day} calls={(quota_item or {}).get('live_calls')}")
                return False
        self._dispatch_times.append(now.timestamp())
        self._match_last_poll[key] = now
        return True

    def _sync_quota_headers(self, quota, now):
        if not isinstance(quota, dict):
            return
        remaining = quota.get("remaining")
        reset_seconds = quota.get("reset_seconds")
        limit = quota.get("limit")
        reset_at = (now.timestamp() + reset_seconds) if reset_seconds is not None else None
        if self.store is not None and hasattr(self.store, "record_provider_quota"):
            utc_day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
            self.store.record_provider_quota(
                utc_day,
                remaining=remaining,
                reset_at=reset_at,
                limit=limit,
                now=now.timestamp(),
            )
        if remaining is not None and remaining <= self.quota_reserve:
            wait = float(reset_seconds) if (reset_seconds is not None and reset_seconds > 0) else _seconds_until_utc_midnight(now)
            self._daily_paused_until = now + timedelta(seconds=wait)
            self.log(f"live provider=pitchapi outcome=quota_budget_paused remaining={remaining} reserve={self.quota_reserve} reset_s={int(round(wait))}")

    def _handle_fetch_error(self, fixture, error, now):
        key = fixture.key
        code = error.code
        self._sync_quota_headers(getattr(error, "quota", None), now)

        if code in ("UNAUTHORIZED", "SUBSCRIPTION_SUSPENDED"):
            self.auth_failed = True
            self.log(f"live provider=pitchapi fixture={key} outcome=auth_failed code={code}")
            raise AuthFailedError(code)

        if code == "DAILY_QUOTA_EXCEEDED":
            retry_after = getattr(error, "retry_after", None)
            reset_s = retry_after if (retry_after is not None and retry_after > 0) else _seconds_until_utc_midnight(now)
            self._daily_paused_until = now + timedelta(seconds=reset_s)
            self.log(f"live provider=pitchapi fixture={key} outcome=daily_quota_exceeded reset_s={int(round(reset_s))}")
            return None

        if code == "RATE_LIMIT_EXCEEDED":
            raw_retry = getattr(error, "retry_after", None)
            embargo = max(5.0, min(120.0, float(raw_retry) if raw_retry is not None else 15.0))
            self._embargo_until = now + timedelta(seconds=embargo)
            self._adaptive_mult = min(4.0, self._adaptive_mult * 1.5)
            self._last_429_at = now
            self.log(f"live provider=pitchapi fixture={key} outcome=rate_limited embargo_s={int(round(embargo))}")
            return None

        if code == "PLAN_UPGRADE_REQUIRED":
            self._match_skip_until[key] = now + SKIP_MATCH_TTL
            self._plan_403_matches.add(key)
            if len(self._plan_403_matches) >= 3:
                self._plan_breaker_until = now + PLAN_BREAKER_TTL
                self.log(f"live provider=pitchapi fixture={key} outcome=plan_upgrade_required scope=global matches={len(self._plan_403_matches)}")
            else:
                self.log(f"live provider=pitchapi fixture={key} outcome=plan_upgrade_required scope=match")
            return None

        if code == "RESOURCE_NOT_FOUND":
            self._match_skip_until[key] = now + SKIP_MATCH_TTL
            self.log(f"live provider=pitchapi fixture={key} outcome=not_found")
            return None

        if code == "LIVE_UNAVAILABLE":
            # NEVER increments global error breaker; per-match backoff capped at 30s and resets at kickoff!
            prev = self._match_503_backoff.get(key, 10.0)
            delay = min(30.0, prev * 1.5 if key in self._match_503_backoff else 15.0)
            self._match_503_backoff[key] = delay
            self._match_next_poll[key] = now + timedelta(seconds=delay)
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

    def _process_fetch_result(self, fixture, result, now):
        self._consecutive_global_errors = 0
        self._match_503_backoff.pop(fixture.key, None)
        self._match_err_backoff.pop(fixture.key, None)
        self._match_next_poll.pop(fixture.key, None)
        self._sync_quota_headers(result.quota, now)
        return normalize_live_snapshot(
            result.data,
            fixture,
            team_resolver=self._resolve_team,
            log=self.log,
            seen_unknown_periods=self._seen_unknown_periods,
        )

    def poll(self, fixture):
        now = self.clock()
        if not self._admit_call(fixture.key, now):
            return None
        client = self._get_client()
        try:
            result = client.fetch(f"/matches/{fixture.key}/live")
        except PitchError as error:
            return self._handle_fetch_error(fixture, error, now)
        return self._process_fetch_result(fixture, result, now)

    def poll_batch(self, items, now):
        """Poll due fixtures concurrently using the bounded 4-worker HTTP pool.

        `items` is a list of `(state, fixture)` pairs ordered fairly by `next_poll_at`.
        ONLY read-only HTTP `client.fetch()` runs inside worker threads; all admission,
        quota updates, normalization, and caller storage happen on the main thread.
        """
        admitted = []
        for state, fixture in items:
            if self._stop and self._stop():
                break
            if not self._admit_call(fixture.key, now):
                continue
            admitted.append((state, fixture))
        if not admitted:
            return []

        client = self._get_client()
        started = time.monotonic()
        results = []

        def _fetch_one(key):
            return client.fetch(f"/matches/{key}/live")

        # Dispatch in bounded waves of max_workers so we can honor ROUND_FETCH_BUDGET_SECONDS (<=20s).
        for i in range(0, len(admitted), self._max_workers):
            if (time.monotonic() - started) >= ROUND_FETCH_BUDGET_SECONDS:
                break
            wave = admitted[i:i + self._max_workers]
            future_map = {
                self._pool.submit(_fetch_one, fixture.key): (state, fixture)
                for state, fixture in wave
            }
            for future in as_completed(future_map):
                state, fixture = future_map[future]
                try:
                    res = future.result()
                except PitchError as err:
                    self._handle_fetch_error(fixture, err, self.clock())
                    results.append((state, None, None))
                except Exception as err:
                    results.append((state, None, err))
                else:
                    try:
                        snap = self._process_fetch_result(fixture, res, self.clock())
                        results.append((state, snap, None))
                    except LiveError as err:
                        results.append((state, None, err))
        return results
