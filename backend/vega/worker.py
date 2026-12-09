"""Worker loop: planner + collector + calculator in one long-running task.

Each loop: plan (every minute), claim one job (lanes in priority order: score, then
details, then reference; backfill runs in its own task), call PitchAPI, write core in
one transaction with the job acknowledgement, and drain ops.dirty_scopes with the
calculator when the queues are idle or every 30 s. Components only meet in PostgreSQL.

The side work (the daily pass: statistics, sources, Elo and season models; the image
copies) runs in the loop by default, and in a process of its own in the deployed worker
(--side-work process, SideProcess): the collection then never waits for it.
"""

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import gc
import json
import os
import signal
import subprocess
import sys
import time
import traceback

import psycopg

from . import calculator, media, models, planner, profiles, schedule, scope, webhooks
from .jobs import LeaseLost, ack, claim, fail, release
from .normalize import NormalizedFamily, NormalizationError, normalize_family
from .pilot import DETAILS, safe_code
from .pitchapi import DbPacer, PitchClient, PitchError
from .store import CONNECTION, Store, StoreError, connect, connect_local, migrate

DEFAULT_LANES = ("score", "details", "reference")
LANE_ORDER = ("score", "details", "reference", "backfill")
DETAIL_ENDPOINTS = {family: (suffix, parser) for family, suffix, parser in DETAILS}
TRANSIENT = frozenset(
    (
        "HTTP_SERVER_ERROR",
        "TRANSPORT_ERROR",
        "RATE_LIMIT_EXCEEDED",
        "PROVIDER_ERROR",
        "INTERNAL_SERVER_ERROR",
        "INVALID_JSON",
        "INVALID_ENVELOPE",
    )
)
MAX_ATTEMPTS = 5
SUMMARY_FIELDS = ("status", "home_score", "away_score", "home_penalty_score", "away_penalty_score")
LEASE_SECONDS = 300
# A lost database (worker.keep_running): first and longest wait between two
# reconnections, how long a session must hold to count as healthy, and how long the task
# keeps trying. A resize takes about 4 minutes, a memory recovery about 3.
RECONNECT_WAIT = (5, 60)
HEALTHY_AFTER = 300
RECONNECT_FOR = 1800


def _now():
    return datetime.now(timezone.utc)


def _seconds_until_utc_midnight(now):
    utc_now = now.astimezone(timezone.utc)
    next_midnight = datetime(utc_now.year, utc_now.month, utc_now.day, tzinfo=timezone.utc) + timedelta(days=1)
    return max(60.0, (next_midnight - utc_now).total_seconds())


# A season whose matches changed after its last daily models waits this long before the
# models run again (a backfill writes a season's matches for hours; raised to 6h in GH #340
# PERF-WRK-1 to eliminate hourly full-history recomputes on db.t4g.medium).
RECOMPUTE_AFTER = timedelta(hours=6)
# The same for a season without a match in the last 30 days. A backfill writes a few hundred
# matches an hour into such a season for days, and each pass is its whole player ranking
# again: at 1h, two seasons being backfilled were each computed every hour (13 November 2026).
RECOMPUTE_PAST_AFTER = timedelta(hours=12)
# A step of the daily pass that failed waits this long before it is tried again. Without
# the wait a season whose models fail stays due, and every planning round runs the Elo of
# every match again before failing at the same place.
RETRY_DAILY_AFTER = timedelta(hours=1)


# The side work on its own rhythm (side_loop): a daily pass every 5 minutes (spaced up
# to 10 minutes while ops.version_total() and UTC date are unchanged, #165), image copies every 5.
SIDE_DAILY_EVERY = 300
SIDE_IDLE_MAX = 600
CALC_EVERY = 15
# Seasons ranked again a pass because their ranking is of an older method or their level is to compute (Worker.daily).
STALE_RANKINGS = 20
SIDE_MEDIA_EVERY = 300
# On-demand heavy daily pass (GH #167 / VI-107, W11): PostgreSQL session advisory lock preventing overlapping
# DailyTask runs, exponential backoff for ECS dispatch errors, and once-per-UTC-day housekeeping step names.
DAILY_LOCK_NAME = "vega_v2_daily_pass"
DAILY_DISPATCH_BACKOFF = (60, 3600)
DAILY_ONCE_STEPS = ("scope", "archive twins", "analyze", "fetch log purge", "archives", "lineups")


def emit_metric(step, ms, *, outcome="ok", lane=None, lag_seconds=None, jobs_done=None):
    """Log step duration and, when VEGA_EMF_METRICS=alerts|1, emit CloudWatch EMF (#168).

    In 'alerts' mode (production default), emit ONLY the alarmed metric Vega/Worker:JobLagSeconds
    (Dimension Lane=score) so total custom metrics stay inside the 10-metric CloudWatch Free Tier.
    In '1' mode, emit the full diagnostic EMF set (StepDuration, JobLagSeconds, JobsDone).
    """
    ms_int = max(0, int(round(ms)))
    parts = [f"step={step}", f"ms={ms_int}", f"outcome={outcome}"]
    if lane:
        parts.append(f"lane={lane}")
    if lag_seconds is not None:
        parts.append(f"lag_s={lag_seconds:.1f}")
    print(" ".join(parts), flush=True)
    emf_mode = (os.environ.get("VEGA_EMF_METRICS") or "").strip().lower()
    if emf_mode == "alerts":
        if str(lane or "") != "score" or lag_seconds is None:
            return
        payload = {
            "Lane": "score",
            "JobLagSeconds": round(max(0.0, float(lag_seconds)), 3),
            "_aws": {
                "Timestamp": int(time.time() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": "Vega/Worker",
                        "Dimensions": [["Lane"]],
                        "Metrics": [{"Name": "JobLagSeconds", "Unit": "Seconds"}],
                    }
                ],
            },
        }
        print(json.dumps(payload, separators=(",", ":")), flush=True)
        return
    if emf_mode != "1":
        return
    step_dim = str(step).split()[0].replace(" ", "_")[:40]
    metrics = [{"Name": "StepDuration", "Unit": "Milliseconds"}]
    dims = [["Step"]]
    payload = {"Step": step_dim, "StepDuration": ms_int, "Outcome": outcome}
    if lane:
        dims.append(["Lane"])
        payload["Lane"] = str(lane)
        if lag_seconds is not None:
            metrics.append({"Name": "JobLagSeconds", "Unit": "Seconds"})
            payload["JobLagSeconds"] = round(max(0.0, float(lag_seconds)), 3)
        if jobs_done is not None:
            metrics.append({"Name": "JobsDone", "Unit": "Count"})
            payload["JobsDone"] = int(jobs_done)
    payload["_aws"] = {
        "Timestamp": int(time.time() * 1000),
        "CloudWatchMetrics": [{"Namespace": "Vega/Worker", "Dimensions": dims, "Metrics": metrics}],
    }
    print(json.dumps(payload, separators=(",", ":")), flush=True)


def _held(data, field):
    """A PitchAPI payload without the items (matches, leagues) of a league Vega does not
    hold (scope.REMOVED): they are neither written nor their teams read."""
    if isinstance(data, dict) and isinstance(data.get(field), list):
        return dict(data, **{field: scope.kept(data[field])})
    return data


def error_code(error):
    """The log code of any error. A database or provider error keeps its own code; any
    other one (a bug of ours) gives its class and where it was raised, never its text."""
    if isinstance(error, (psycopg.Error, PitchError, NormalizationError, StoreError)):
        return safe_code(error)
    frames = traceback.extract_tb(error.__traceback__)
    where = f"@{os.path.basename(frames[-1].filename)}:{frames[-1].lineno}" if frames else ""
    return "WORKER_" + type(error).__name__.upper()[:50] + where


def due_seasons(conn, now):
    """The seasons whose daily models are due:
    - a season played in the last 30 days, once a UTC day;
    - a season with finished matches never computed (a backfilled one);
    - a season whose matches changed after its last computation (a backfill that went on,
      a correction), once RECOMPUTE_AFTER has passed since that computation, or
      RECOMPUTE_PAST_AFTER when the season has no match in the last 30 days;
    - a season played in the last 400 days (the season in progress and the award year
      before it) whose player ranking was computed by another version of the method
      (power.METHOD_VERSION), or read another common scale of the leagues than the
      present one (a league joined it since), after the same wait: neither waits for the
      next day, nor for a match of the season to change.
    - a season with matches still to play and no forecast of them (forecast.py: the
      forecasts are new to it, or its last pass stopped before them), after the same wait.
    - a season played in the last 400 days whose shots have no Vega expected goals (xg.py:
      the values are new to it), after the same wait, when a model exists or the base
      holds enough shots to fit one.
    - a season played in the last 400 days without the players' profile vectors of the
      present definition (embedding.MODEL_VERSION), after the same wait, when it has enough
      players to learn the axes.
    - a season played in the last 30 days while no in-play model exists (inplay.py), after
      the same wait, when there is a forecast model and enough goal events to fit one.
    - a season played in the last 400 days with a published player ranking and no breakout
      run of the present rule (breakout.MODEL_VERSION), after the same wait. For a season
      that is over this is a whole pass, once per rule: its player ranking filled the 2 GB
      the task had until 13 November 2026 (infra/aws/worker.yaml), which is why the season
      in progress runs first.
    - a season played in the last 30 days while no return curve exists (returns.py), after
      the same wait, in a base with enough appearances to learn one.
    Only PitchAPI editions count: the models read nothing of the archives and cups (whose
    seasons would otherwise all fall due when they are imported)."""
    from .power import METHOD_VERSION
    from .embedding import MIN_MINUTES as PROFILE_MIN_MINUTES, MIN_PLAYERS as PROFILE_MIN_PLAYERS, MODEL_VERSION as PROFILE_VERSION
    from .breakout import MODEL_VERSION as BREAKOUT_VERSION
    from .inplay import MIN_FIT as INPLAY_MIN_FIT
    from .xg import MIN_FIT as XG_MIN_FIT

    return [
        s
        for (s,) in conn.execute(
            """WITH last AS (
                 SELECT DISTINCT ON (cohort_definition) cohort_definition, started_at FROM agg.calc_runs
                 WHERE kind = 'levels' AND status = 'published' ORDER BY cohort_definition, started_at DESC)
               SELECT m.season_id FROM core.matches m
               JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
               LEFT JOIN last l ON l.cohort_definition = 'season:' || m.season_id
               GROUP BY m.season_id, l.started_at
               HAVING (l.started_at IS NULL AND bool_or(m.status = 'finished'))
                   OR (bool_or(m.kickoff_at > %(now)s - interval '30 days' AND m.kickoff_at <= %(now)s)
                       AND (l.started_at IS NULL OR l.started_at < date_trunc('day', %(now)s)))
                   OR (max(m.updated_at) FILTER (WHERE m.status = 'finished') > l.started_at
                       AND l.started_at < %(now)s - CASE WHEN bool_or(m.kickoff_at > %(now)s - interval '30 days' AND m.kickoff_at <= %(now)s)
                                                        THEN %(after)s::interval ELSE %(past)s::interval END)
                   OR (l.started_at < %(now)s - %(after)s
                       AND bool_or(m.kickoff_at > %(now)s - interval '400 days' AND m.kickoff_at <= %(now)s)
                       AND EXISTS (SELECT 1 FROM agg.power_runs r
                                   WHERE r.kind = 'players' AND r.season_id = m.season_id AND r.status = 'published'
                                     AND (r.method_version <> %(method)s
                                          OR r.linked_leagues IS DISTINCT FROM (SELECT count(*) FROM agg.league_levels WHERE linked))))
                   OR (l.started_at < %(now)s - %(after)s
                       AND bool_or(m.status = 'not_started' AND m.kickoff_at > %(now)s)
                       AND NOT EXISTS (SELECT 1 FROM agg.match_forecasts f WHERE f.season_id = m.season_id))
                   OR (l.started_at < %(now)s - %(after)s
                       AND bool_or(m.kickoff_at > %(now)s - interval '400 days' AND m.kickoff_at <= %(now)s)
                       AND EXISTS (SELECT 1 FROM core.shots sh WHERE sh.season_id = m.season_id)
                       AND NOT EXISTS (SELECT 1 FROM agg.shot_xg v WHERE v.season_id = m.season_id)
                       AND (EXISTS (SELECT 1 FROM agg.xg_models)
                            OR EXISTS (SELECT 1 FROM core.shots OFFSET %(shots)s LIMIT 1)))
                   OR (l.started_at < %(now)s - %(after)s
                       AND bool_or(m.kickoff_at > %(now)s - interval '400 days' AND m.kickoff_at <= %(now)s)
                       AND NOT EXISTS (SELECT 1 FROM agg.embedding_models e WHERE e.season_id = m.season_id AND e.version = %(profile_version)s)
                       AND (SELECT count(*) FROM (SELECT 1 FROM agg.player_season_stats s WHERE s.season_id = m.season_id
                                                  GROUP BY s.player_id HAVING sum(s.minutes) >= %(profile_minutes)s
                                                  LIMIT %(profiles)s) q) >= %(profiles)s)
                   OR (l.started_at < %(now)s - %(after)s
                       AND bool_or(m.kickoff_at > %(now)s - interval '30 days' AND m.kickoff_at <= %(now)s)
                       AND NOT EXISTS (SELECT 1 FROM agg.inplay_models)
                       AND EXISTS (SELECT 1 FROM agg.forecast_models)
                       AND EXISTS (SELECT 1 FROM core.match_events g WHERE g.event_type = 'goal' OFFSET %(goals)s LIMIT 1))
                   OR (l.started_at < %(now)s - %(after)s
                       AND bool_or(m.kickoff_at > %(now)s - interval '400 days' AND m.kickoff_at <= %(now)s)
                       AND NOT EXISTS (SELECT 1 FROM agg.breakout_runs b WHERE b.season_id = m.season_id AND b.version = %(breakout)s)
                       AND EXISTS (SELECT 1 FROM agg.power_runs r
                                   WHERE r.kind = 'players' AND r.season_id = m.season_id AND r.status = 'published'))
                   OR (l.started_at < %(now)s - %(after)s
                       AND bool_or(m.kickoff_at > %(now)s - interval '30 days' AND m.kickoff_at <= %(now)s)
                       AND NOT EXISTS (SELECT 1 FROM agg.return_curves)
                       AND EXISTS (SELECT 1 FROM core.player_match_stats a WHERE a.minutes_played > 0 OFFSET %(appearances)s LIMIT 1))
               ORDER BY 1""",
            {"now": now, "after": RECOMPUTE_AFTER, "past": RECOMPUTE_PAST_AFTER, "method": METHOD_VERSION, "shots": XG_MIN_FIT, "goals": INPLAY_MIN_FIT, "appearances": RETURNS_MIN_APPEARANCES, "breakout": BREAKOUT_VERSION,
             "profiles": PROFILE_MIN_PLAYERS, "profile_minutes": PROFILE_MIN_MINUTES, "profile_version": PROFILE_VERSION},
        ).fetchall()
    ]


def _run_award_upgrades(worker, now, stop):
    """Run fast award-only upgrades (e.g. v2.1 -> v2.2) before stale_rankings(); returns the set of
    seasons that failed or are waiting on retry backoff so they do not fall through to a full
    Score Vega recompute when their only stale component is the compatible award."""
    from . import award

    _, upg = worker._daily_step(("award upgrade",), now, lambda: award.upgradeable(worker.calc_conn), persist_success=False)
    deferred = set()
    for season in sorted(upg or []):
        if stop():
            return deferred
        ok, players = worker._daily_step(("award upgrade", season), now, lambda: award.reread(worker.calc_conn, season))
        gc.collect()
        if ok:
            print(f"award upgrade season={season} version={award.AWARD_VERSION} players={players}", flush=True)
        else:
            deferred.add(season)
    return deferred


def _filter_deferred_award_stale(worker, now, stale, deferred):
    """Remove seasons from `stale` whose award-only upgrade is in retry backoff unless they are
    also stale for a non-award reason (Score Vega power, level, or national Elo)."""
    if not deferred or not stale:
        return stale
    from . import power

    def _non_award():
        try:
            return set(power.stale_rankings(worker.calc_conn, include_award=False))
        except TypeError:
            return set()

    ok, non_award_stale = worker._daily_step(("stale non-award rankings",), now, _non_award, persist_success=False)
    keep = non_award_stale if ok else set()
    return [s for s in stale if s not in deferred or s in keep]


# The complementary matches the Elo reads (power.ELO_MATCHES): a finished, scored match of a cup-source edition, the
# season's other internationals included since §51 (23 Nov 2026; ELO_MATCHES' side rule then keeps the national pairs).
_COMPLEMENTARY = """FROM core.matches m JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                      AND cs.cup_key IS NOT NULL AND cs.archive_key IS NULL
                    WHERE m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
                      AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL AND m.match_date IS NOT NULL"""


# Process-local cache of the last verified clean Elo orphan anti-join watermark, keyed by (dbname, run_id) (PERF-WRK-2).
_ELO_CLEAN_WATERMARK = {}


def elo_due(conn):
    """Whether the Elo is older than the population it would read now, apart from the native seasons (due_seasons,
    with their own waits): a complementary match (Open Matchday, the cup sources) written or changed after the last
    published Elo run started (a new result, a corrected score, a restored match), or a side that run wrote whose match
    is gone, no longer finished with its score, or now archived (a withdrawn match), or a side of another run (sides
    restored from a copy), or a run of another national method (power.NATION_ELO_VERSION against the run's row of
    agg.nation_elo_runs, a run from before 168 having none; §51, §53: once after a change), or a run that read
    other national teams (power.NATION_SET against the run's count and md5, a run from before 170 having none; §55: a
    team flagged, unflagged or merged).
    Without a run, any complementary match. FAILURE_MODES.md §37 (E04k); PERF-WRK-2 skips the full anti-join when
    ops.elo_input_watermark() has not moved since the last clean check for the same published run."""
    from . import elo_v2, power

    row = conn.execute(
        f"""WITH run AS (SELECT id, started_at FROM agg.power_runs WHERE kind = 'elo' AND status = 'published'
                         ORDER BY id DESC LIMIT 1)
            SELECT (SELECT id FROM run),
                   CASE WHEN NOT EXISTS (SELECT 1 FROM run) THEN EXISTS (SELECT 1 {_COMPLEMENTARY})
                     ELSE EXISTS (SELECT 1 {_COMPLEMENTARY} AND m.updated_at > (SELECT started_at FROM run))
                       OR (SELECT n.version FROM agg.nation_elo_runs n WHERE n.run_id = (SELECT id FROM run)) IS DISTINCT FROM %s
                       OR NOT EXISTS (
                           SELECT 1 FROM agg.club_elo_runs c
                           WHERE c.run_id = (SELECT id FROM run)
                             AND c.version = %s
                             AND c.margin_lam = %s::real
                             AND c.margin_a = %s::real
                             AND c.margin_b = %s::real
                             AND c.pooled_home_prior = %s::real
                       )
                       OR (SELECT ROW(n.national_teams, n.national_teams_md5) FROM agg.nation_elo_runs n WHERE n.run_id = (SELECT id FROM run))
                          IS DISTINCT FROM (SELECT ROW(p.count, p.md5) FROM ({power.NATION_SET}) p(count, md5))
                       OR EXISTS (SELECT 1 FROM agg.team_elo e WHERE e.run_id <> (SELECT id FROM run) OR e.run_id IS NULL)
                   END""",
        (
            power.NATION_ELO_VERSION,
            power.CLUB_ELO_VERSION,
            elo_v2.CLUB_MARGIN_LAM,
            elo_v2.CLUB_MARGIN_A,
            elo_v2.CLUB_MARGIN_B,
            elo_v2.POOLED_HOME_PRIOR,
        ),
    ).fetchone()
    run_id, fast_due = row[0], row[1]
    if run_id is None or fast_due:
        return bool(fast_due)
    watermark = None
    try:
        wm_row = conn.execute("SELECT ops.elo_input_watermark()").fetchone()
        watermark = wm_row[0] if wm_row else None
    except psycopg.errors.UndefinedFunction:
        watermark = None
    cache_key = (getattr(getattr(conn, "info", None), "dbname", None), run_id)
    if watermark is not None and _ELO_CLEAN_WATERMARK.get(cache_key) == watermark:
        return False
    orphan = conn.execute(
        """SELECT EXISTS (SELECT 1 FROM agg.team_elo e WHERE NOT EXISTS (
             SELECT 1 FROM core.matches m JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.archive_key IS NULL
             WHERE m.id = e.match_id AND m.season_id = e.season_id AND m.status = 'finished'
               AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL))"""
    ).fetchone()[0]
    if not orphan and watermark is not None:
        if len(_ELO_CLEAN_WATERMARK) >= 64:
            _ELO_CLEAN_WATERMARK.clear()
        _ELO_CLEAN_WATERMARK[cache_key] = watermark
    return bool(orphan)


# Appearances a base must hold before a return curve is looked for (returns.py): below, no
# length of absence would gather the returns a point of the curve needs.
RETURNS_MIN_APPEARANCES = 100000

# The publication generation (the site's fence and cache key) advances at most this often.
PUBLISH_EVERY = timedelta(minutes=5)


def publish(conn, now, *, force=False):
    """Advance the publication when a resource changed since the last one, at most every
    PUBLISH_EVERY (or now, with force): the generation is the sum of the resource versions
    at that moment, so it only grows. Returns the new generation, or None."""
    args = {"now": now, "force": force, "every": PUBLISH_EVERY}
    totals = "(SELECT ops.version_total() AS total) v"
    due = "p.source_version <> v.total AND (%(force)s OR p.published_at <= %(now)s - %(every)s)"
    with conn.transaction():
        if conn.execute(f"SELECT 1 FROM ops.publication p, {totals} WHERE {due}", args).fetchone() is None:
            return None
        # Fold append-only version deltas back into ops.version_totals without blocking concurrent writers (#175).
        conn.execute("SELECT ops.compact_version_totals()")
        # Serialize ops.refresh_editions() against calc_loop's ops.drain_dirty_editions() (lock 92004, PERF-WRK-3).
        conn.execute("SELECT pg_advisory_xact_lock(92004)")
        # The editions the reads and the manifest list (agg.editions, 045), as of this generation.
        # Full refresh on force or before the first publication (ops.publication is readable by vega_collect,
        # unlike agg.editions); otherwise refresh only editions marked dirty since last publish (#175).
        if force or not conn.execute("SELECT 1 FROM ops.publication WHERE generation > 0").fetchone():
            conn.execute("SELECT ops.refresh_editions()")
        else:
            dirty = [
                r[0]
                for r in conn.execute(
                    "DELETE FROM ops.dirty_editions RETURNING competition_season_id"
                ).fetchall()
            ]
            if dirty:
                conn.execute("SELECT ops.refresh_editions(%s::integer[])", (dirty,))
        row = conn.execute(
            f"UPDATE ops.publication p SET generation = v.total, source_version = v.total, published_at = %(now)s FROM {totals} WHERE {due} RETURNING p.generation",
            args,
        ).fetchone()
    return row[0] if row else None


class Worker:
    def __init__(self, store, client, *, lanes=DEFAULT_LANES, clock=_now, cohort_delay=600, calc_conn=None, calc_dsn=None, backfill=None, source_get=None, media_io=None, deferred_rollups=None, schedule_windows=False, webhook_queue=None):
        unknown = set(lanes) - set(LANE_ORDER)
        if unknown or not lanes:
            raise ValueError("invalid lanes")
        self.store = store
        self.conn = store.conn
        # Collect role for the queue and core; calc role for agg (doc "Rôles en base").
        # When calc_conn is None and calc_dsn is set (--side-work ecs --calc-work process, PN-96),
        # parent avoids holding a permanent idle vega_v2_calc slot and uses _scoped_calc_conn() transiently.
        self._calc_conn = calc_conn
        self._calc_dsn = calc_dsn
        self.client = client
        self.lanes = tuple(lane for lane in LANE_ORDER if lane in lanes)
        self.clock = clock
        self.cohort_delay = cohort_delay
        self.source_get = source_get  # sources other than PitchAPI; None disables them
        self.media_io = media_io  # (download, put) of the image copies; None disables them
        self.webhook_queue = webhook_queue  # DynamoWebhookQueue (V2_WEBHOOK_TABLE); None disables webhook drain
        self.schedule_windows = bool(schedule_windows)
        # The backfill task plans history only (planner.plan_backfill keyword arguments).
        self.backfill = backfill if backfill is not None else ({} if self.lanes == ("backfill",) else None)
        self.results = Counter()
        self.done = 0  # jobs run since this worker started, across run() calls
        self._analyzed = None  # UTC day of the last ops.analyze_partitioned()
        self._fetch_log_purged = None  # UTC day of the last ops.purge_old_fetch_log() (#178)
        self._archives = None  # UTC day of the last agg.refresh_archive_seasons()
        self._scoped = None  # UTC day of the last scope.purge()
        self._archive_twins = None  # UTC day of the last archives.merge_twins() (independent of scope)
        self._award = None  # UTC day of the last award.due() (§60, 60x)
        self._award_due = set()  # the years it listed that are still to read again
        self._lineups = None  # UTC day of the last look at the line-up model (lineup.refresh)
        self._lineup_seen = {}  # matches whose line-ups gave no forecast: lineup.forecast_matches
        self._probable = None  # when our probable elevens were last computed (probable.refresh, §61)
        self._highlights = None  # when official YouTube highlights were last polled (highlights.refresh)
        self._retry_at = {}  # step of the daily pass that failed -> when it is tried again
        self._persisted_retry_at = {}  # persisted step name -> retry_at loaded from ops.daily_steps (#164)
        self._last_daily_errors = []  # step names that failed during the current/last daily() pass (OP-01)
        self._last_publish_error = None  # error_code from the last publish() call if it failed (OP-01)
        self._provider_paused_until = None  # process-wide pause after DAILY_QUOTA_EXCEEDED / SUBSCRIPTION_SUSPENDED
        self._deferred_rollups = deferred_rollups if deferred_rollups is not None else {}  # competition_season_id -> (first_seen, last_seen) monotonic timestamps (PERF-WRK-4)
        # SideProcess when the daily pass and the image copies run in a process of their own.
        self.side_process = None
        self.side_enabled = True
        # SideProcess for dedicated image mirroring under --side-work ecs (W11-11).
        self.media_process = None
        # EcsDailyDispatcher when the heavy daily pass runs in an on-demand ECS task (--side-work ecs, #167).
        self.daily_dispatcher = None
        # SideProcess of the dedicated aggregate calculator (--calc-work process, #159).
        self.calc_process = None
        self.calc_enabled = True
        # SideProcess of the Transfermarkt reader (--transfermarkt process), else None.
        self.reader_process = None
        self._events = []
        if client is not None:
            client._on_attempt = self._events.append
        self._load_daily_steps()

    @property
    def calc_conn(self):
        return self._calc_conn if self._calc_conn is not None else self.conn

    @calc_conn.setter
    def calc_conn(self, value):
        self._calc_conn = value

    @contextmanager
    def _scoped_calc_conn(self):
        """Yield the persistent calc_conn when open; otherwise open a short-lived transient
        calc connection from `_calc_dsn` and close it immediately on exit (PN-96)."""
        if self._calc_conn is not None or not self._calc_dsn:
            yield self.calc_conn
            return
        conn = connect(self._calc_dsn)
        try:
            yield conn
        finally:
            try:
                conn.close()
            except psycopg.Error:
                pass

    def _load_daily_steps(self):
        """Hydrate persisted daily watermarks and failure backoffs from ops.daily_steps (#164)."""
        if not hasattr(self.conn, "execute"):
            return
        try:
            rows = self.conn.execute(
                "SELECT step, last_success_on, last_success_at, retry_at FROM ops.daily_steps"
            ).fetchall()
        except psycopg.Error:
            return
        date_attrs = {
            "scope": "_scoped",
            "archive twins": "_archive_twins",
            "analyze": "_analyzed",
            "fetch log purge": "_fetch_log_purged",
            "archives": "_archives",
            "lineups": "_lineups",
            "award due": "_award",
        }
        for name, last_on, last_at, retry_at in rows:
            if name in date_attrs and last_on is not None:
                setattr(self, date_attrs[name], last_on)
            elif name == "probable lineups" and last_at is not None:
                self._probable = last_at
            if retry_at is not None:
                self._persisted_retry_at[name] = retry_at

    def _persist_daily_step(self, name, *, success_at=None, retry_at=None, clear_retry=False):
        if not hasattr(self.conn, "execute"):
            return
        try:
            if success_at is not None:
                self.conn.execute(
                    """INSERT INTO ops.daily_steps(step, last_success_on, last_success_at, retry_at, updated_at)
                       VALUES (%s, %s, %s, NULL, now())
                       ON CONFLICT (step) DO UPDATE SET
                         last_success_on = EXCLUDED.last_success_on,
                         last_success_at = EXCLUDED.last_success_at,
                         retry_at = NULL,
                         updated_at = now()""",
                    (name, success_at.date(), success_at),
                )
            elif clear_retry:
                self.conn.execute(
                    "UPDATE ops.daily_steps SET retry_at = NULL, updated_at = now() WHERE step = %s AND retry_at IS NOT NULL",
                    (name,),
                )
            elif retry_at is not None:
                self.conn.execute(
                    """INSERT INTO ops.daily_steps(step, retry_at, updated_at)
                       VALUES (%s, %s, now())
                       ON CONFLICT (step) DO UPDATE SET retry_at = EXCLUDED.retry_at, updated_at = now()""",
                    (name, retry_at),
                )
        except psycopg.Error:
            pass

    def _retry_deadline(self, step):
        name = " ".join(str(part) for part in step)
        in_ram = self._retry_at.get(step)
        persisted = self._persisted_retry_at.get(name)
        if in_ram is not None and persisted is not None:
            return max(in_ram, persisted)
        return in_ram if in_ram is not None else persisted

    # Transport -----------------------------------------------------------

    def fetch(self, family, endpoint, params=None, *, job=None):
        """One provider call; every attempt lands in ops.fetch_log with the job target."""
        self._events.clear()
        try:
            return self.client.fetch(endpoint, params)
        finally:
            target = job or {}
            for event in self._events:
                self.store.log_attempt(
                    family,
                    event,
                    entity_type=target.get("entity_type"),
                    entity_id=target.get("entity_id"),
                    competition_season_id=target.get("competition_season_id"),
                    target_date=target.get("target_date"),
                    global_key=target.get("global_key"),
                )

    def hydrate(self, batch):
        """Fetch competitions and teams a response names without describing them."""
        grouped = defaultdict(dict)
        for ref in batch.references:
            if ref.provider_key and ref.entity_type in ("competition", "team"):
                grouped[(ref.entity_type, ref.provider_key)].update(
                    {k: v for k, v in ref.fields.items() if v is not None}
                )
        for (kind, key), fields in sorted(grouped.items()):
            if fields.get("name") or self.store.has(kind, key):
                continue
            if kind == "team":
                profile = normalize_family("team", self.fetch("team", "/teams/" + key).data)
                profiles.save_profile(self.store, "team", key, profile)
            else:
                profile = normalize_family("league", self.fetch("league", "/leagues/" + key).data)
                self.store.save_references(profile, family="league")

    def _provider_key(self, kind, ident):
        row = self.conn.execute(
            "SELECT provider_key FROM core.provider_ids WHERE entity_type=%s AND provider='pitchapi' AND entity_id=%s AND is_current",
            (kind, ident),
        ).fetchone()
        if not row:
            raise StoreError("UNRESOLVED_REFERENCE")
        return row[0]

    def _own(self, job):
        """Inside a transaction: the lease must still be ours before any write."""
        if not self.conn.execute(
            "SELECT 1 FROM ops.fetch_jobs WHERE id=%s AND lease_token=%s AND state='leased' AND lease_until>clock_timestamp() FOR UPDATE",
            (job["id"], job["lease_token"]),
        ).fetchone():
            raise StoreError("LEASE_LOST")

    # Loop ----------------------------------------------------------------

    def claim_next(self):
        now = self.clock()
        if self._provider_paused_until is not None:
            if now < self._provider_paused_until:
                return None
            self._provider_paused_until = None
        for lane in self.lanes:
            job = claim(self.conn, lane, now=now, lease_seconds=LEASE_SECONDS)
            if job:
                return job
        return None

    def step(self):
        """Claim and run one job; False when every lane is empty."""
        job = self.claim_next()
        if not job:
            return False
        started = time.monotonic()
        lag_seconds = None
        if job.get("run_after") is not None:
            lag_seconds = max(0.0, (self.clock() - job["run_after"]).total_seconds())
        family = job["family"]
        handler = {
            "calendar": self.calendar,
            "league_matches": self.league_matches,
            "league": self.league,
            "team": self.profile,
            "player": self.profile,
            "summary": self.summary,
        }.get(family, self.details)
        reason = None
        retry_after = None
        try:
            handler(job)
            code = "ok"
        except LeaseLost:
            code = "LEASE_LOST"
        except (PitchError, NormalizationError, StoreError, psycopg.Error) as error:
            code = safe_code(error)
            # Why the provider refused (pitchapi._access_reason: a category, never its text).
            reason = getattr(error, "access_reason", None)
            retry_after = getattr(error, "retry_after", None)
        except Exception as error:  # a bug must not crash-loop on the same job
            code = "WORKER_" + type(error).__name__.upper()[:50]
        self.results[(family, code)] += 1
        if code == "STOPPED":
            try:
                release(self.conn, job["id"], job["lease_token"], now=self.clock())
            except psycopg.Error:
                pass
            emit_metric(
                f"job_{family}",
                (time.monotonic() - started) * 1000,
                outcome="stopped",
                lane=job.get("lane"),
                lag_seconds=lag_seconds,
                jobs_done=0,
            )
            return False
        if code in ("DAILY_QUOTA_EXCEEDED", "SUBSCRIPTION_SUSPENDED"):
            now = self.clock()
            if code == "DAILY_QUOTA_EXCEEDED":
                raw_delay = retry_after if (retry_after is not None and retry_after > 0) else _seconds_until_utc_midnight(now)
                delay = min(86400.0, max(60.0, float(raw_delay)))
                outcome_label = "deferred"
            else:
                delay = 900.0
                outcome_label = "billing_error"
            pause_until = now + timedelta(seconds=delay)
            if self._provider_paused_until is None or pause_until > self._provider_paused_until:
                self._provider_paused_until = pause_until
            try:
                released = release(
                    self.conn,
                    job["id"],
                    job["lease_token"],
                    now=now,
                    run_after=pause_until,
                    code=code,
                )
            except psycopg.Error:
                released = None
            if released is True:
                reported_outcome = outcome_label
                release_status = "ok"
            elif released is False:
                reported_outcome = "release_lease_lost"
                release_status = "lease_lost"
            else:
                reported_outcome = "release_failed"
                release_status = "failed"
            print(
                f"family={family} job={job['id']} provider_paused=true outcome={reported_outcome} release={release_status} error={code} retry_after={int(round(delay))}",
                flush=True,
            )
            emit_metric(
                f"job_{family}",
                (time.monotonic() - started) * 1000,
                outcome=reported_outcome,
                lane=job.get("lane"),
                lag_seconds=lag_seconds,
                jobs_done=0,
            )
            return True
        if code not in ("ok", "LEASE_LOST"):
            self.failed(job, code)
            print(f"family={family} job={job['id']} error={code}" + (f" reason={reason}" if reason else ""), flush=True)
        emit_metric(
            f"job_{family}",
            (time.monotonic() - started) * 1000,
            outcome="ok" if code == "ok" else "error",
            lane=job.get("lane"),
            lag_seconds=lag_seconds,
            jobs_done=1,
        )
        return True

    def failed(self, job, code):
        retry = code in TRANSIENT and job["attempts"] < MAX_ATTEMPTS
        lease = (job["id"], job["lease_token"])
        family = job["family"]
        try:
            if family in ("team", "player"):
                key = self._provider_key(family, job["entity_id"])
                profiles.record_failure(self.store, family, key, code, lease, retry=retry)
                return
            with self.conn.transaction():
                if job["entity_type"] == "match":
                    self.store.record_failure(job["entity_id"], family, code, lease=lease)
                    if family == "summary" and not retry:
                        planner.stop_watch(self.conn, job["entity_id"], now=self.clock())
                else:
                    self.conn.execute(
                        "INSERT INTO ops.parse_failures(family,entity_type,entity_id,target_date,competition_season_id,global_key,error_code,message) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
                        (
                            family,
                            job["entity_type"],
                            job["entity_id"],
                            job["target_date"],
                            job["competition_season_id"],
                            job["global_key"],
                            code,
                            code,
                        ),
                    )
                fail(self.conn, *lease, code, retry=retry, now=self.clock())
        except (LeaseLost, StoreError):
            self.results[(family, "LEASE_LOST")] += 1

    # The calculations, the daily pass, the image copies and the planner run in the
    # collection's own process: whatever fails in them is logged and the loop goes on. An
    # error that left one of them (anything but a database error, until 10 November 2026)
    # ended the process; the task started again, ran the daily pass before its first job,
    # failed at the same place, and collected nothing for as long as the season stayed due.

    def calculate(self, limit=500, *, defer_rollups=False, clock=time.monotonic):
        """Fast dirty-edition drains first (keeps home standings off dirty fallback), then season aggregates, then debounced cohorts."""
        started = time.monotonic()
        try:
            now = clock()
            drained = 0
            try:
                row = self.calc_conn.execute("SELECT ops.drain_dirty_editions()").fetchone()
                drained = int(row[0] or 0) if row else 0
            except psycopg.errors.UndefinedFunction:
                drained = 0
            done = calculator.process_dirty(
                self.calc_conn,
                limit=limit,
                deferred_rollups=self._deferred_rollups if defer_rollups else None,
                now=now,
            )
            if done:
                # Drain dirty_editions triggered by process_dirty's own resource_versions bumps so
                # /api/read/home stays on precomputed api.edition_table_form instead of dirty fallback.
                try:
                    row = self.calc_conn.execute("SELECT ops.drain_dirty_editions()").fetchone()
                    drained += int(row[0] or 0) if row else 0
                except psycopg.errors.UndefinedFunction:
                    pass
            flushed = 0
            if defer_rollups:
                flushed = calculator.flush_deferred_rollups(self.calc_conn, self._deferred_rollups, now=clock())
            total = done + drained + flushed + models.process_cohorts(self.calc_conn, min_age_seconds=self.cohort_delay)
            if total:
                emit_metric("calculate", (time.monotonic() - started) * 1000, outcome="ok")
            return total
        except Exception as error:
            emit_metric("calculate", (time.monotonic() - started) * 1000, outcome="error")
            print(f"calculator error={error_code(error)}", flush=True)
            return 0

    def lineup_forecasts(self, *, calc_conn=None):
        """The forecast of the matches about to start, read again with their two confirmed
        line-ups (lineup.forecast_matches). In the collection's own process: a line-up is
        confirmed shortly before kick-off, and the side work can be an hour into a season."""
        from . import lineup

        try:
            if calc_conn is not None:
                written = lineup.forecast_matches(calc_conn, self.clock(), self._lineup_seen)
            else:
                with self._scoped_calc_conn() as scoped_cc:
                    written = lineup.forecast_matches(scoped_cc, self.clock(), self._lineup_seen)
            if written:
                print(f"lineup forecasts matches={written}", flush=True)
            return written
        except Exception as error:
            print(f"lineup forecasts error={error_code(error)}", flush=True)
            return 0

    def match_grades(self, *, calc_conn=None):
        """The matches whose player statistics came after their year's players run, graded with that run's references
        (arrival_grades.refresh, FAILURE_MODES §69). In the collection's own process: the side work can be an hour into
        a season, and the statistics arrive within minutes of the final whistle."""
        from . import arrival_grades

        try:
            if calc_conn is not None:
                done = arrival_grades.refresh(calc_conn, self.clock())
            else:
                with self._scoped_calc_conn() as scoped_cc:
                    done = arrival_grades.refresh(scoped_cc, self.clock())
            if done["matches"]:
                print(f"match grades matches={done['matches']} players={done['players']}", flush=True)
            return done["matches"]
        except Exception as error:
            print(f"match grades error={error_code(error)}", flush=True)
            return 0

    def _daily_step(self, step, now, call, *, persist_success=False):
        """Run one step of the daily pass unless it failed less than RETRY_DAILY_AFTER ago;
        (True, its result), or (False, None) when it waited or failed."""
        name = " ".join(str(part) for part in step)
        deadline = self._retry_deadline(step)
        if deadline is not None and now < deadline:
            return False, None
        started = time.monotonic()
        try:
            result = call()
        except Exception as error:
            retry_at = now + RETRY_DAILY_AFTER
            self._retry_at[step] = retry_at
            self._persisted_retry_at[name] = retry_at
            self._persist_daily_step(name, retry_at=retry_at)
            if hasattr(self, "_last_daily_errors"):
                self._last_daily_errors.append(name)
            emit_metric(str(step[0]).replace(" ", "_"), (time.monotonic() - started) * 1000, outcome="error")
            print(f"daily step={name} error={error_code(error)} retry_at={retry_at.isoformat(timespec='seconds')}", flush=True)
            return False, None
        self._retry_at.pop(step, None)
        self._persisted_retry_at.pop(name, None)
        if persist_success:
            self._persist_daily_step(name, success_at=now)
        else:
            self._persist_daily_step(name, clear_retry=True)
        emit_metric(str(step[0]).replace(" ", "_"), (time.monotonic() - started) * 1000, outcome="ok")
        return True, result

    def probable_lineups(self, now=None):
        """Lightweight probable elevens refresh (probable.EVERY = 15m, ~20 MB RAM): stays in the
        always-on worker under --side-work ecs so DailyTask is not launched 96x/day (#167)."""
        from . import probable

        instant = now or self.clock()
        if self._probable is None or instant >= self._probable + probable.EVERY:
            started = time.monotonic()

            def _refresh_probable():
                with self._scoped_calc_conn() as calc_conn:
                    return probable.refresh(calc_conn, instant)

            ok, counts = self._daily_step(("probable lineups",), instant, _refresh_probable, persist_success=True)
            if ok:
                self._probable = instant
                print(f"probable lineups matches={counts['matches']} sides={counts['sides']} deleted={counts['deleted']} "
                      f"seconds={time.monotonic() - started:.1f}", flush=True)
                return counts
        return None

    def match_highlights(self, now=None, *, stop=None):
        """Lightweight YouTube highlight poll (highlights.EVERY = 30m): runs inside the isolated
        --side-work media child process under --side-work ecs so network stalls never block score
        collection, publish(), or wake DailyTask."""
        if self.source_get is None:
            return None
        from . import highlights

        instant = now or self.clock()
        period = highlights.refresh_period()
        if self._highlights is None or instant >= self._highlights + period:
            started = time.monotonic()
            ok, counts = self._daily_step(
                ("match highlights",),
                instant,
                lambda: highlights.refresh(self.conn, self.source_get, instant, stop=stop),
                persist_success=True,
            )
            if ok:
                if counts and counts.get("incomplete"):
                    # Budget reached: yield to other work (e.g. mirror()) and resume unchecked channels soon.
                    self._highlights = instant - period + timedelta(minutes=2)
                else:
                    self._highlights = instant
                if counts and (counts.get("channels") or counts.get("written")):
                    print(
                        f"match highlights channels={counts['channels']} fetched={counts['fetched']} "
                        f"written={counts['written']} errors={counts['errors']} "
                        f"incomplete={bool(counts.get('incomplete'))} "
                        f"seconds={time.monotonic() - started:.1f}",
                        flush=True,
                    )
                return counts
        return None

    def daily(self, *, stop=None):
        """Levels, competition strength, squad profiles, similarities and power rankings
        (models.refresh_daily) for the seasons due_seasons() names, after the action values
        of the ranked seasons that lack them. Each step stands alone: one that fails is logged
        and waits RETRY_DAILY_AFTER, the others run.

        When `self.schedule_windows` is enabled (`VEGA_SCHEDULE_WINDOWS=1`), global heavy
        steps run only during `schedule.GLOBAL_NIGHT_WINDOW_UTC` (01:00-05:00 UTC) and
        per-edition round/projection passes run only for regions in their ~03:00 local
        night window (`schedule.REGION_WINDOWS_UTC`)."""
        stop = stop or (lambda: False)
        self._last_daily_errors = []
        now = self.clock()
        in_global = (not self.schedule_windows) or schedule.in_global_night_window(now)
        active_regions = None if not self.schedule_windows else schedule.active_regions(now)
        if not in_global and not active_regions:
            print(f"daily skipped=outside_window utc={now.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%MZ')}", flush=True)
            return []
        scalar = lambda sql: lambda: self.calc_conn.execute(sql).fetchone()[0]
        seasons = []
        if in_global:
            if self._scoped != now.date():
                # The competitions the user removed (scope.py): what was written of them before
                # goes, before this pass's levels and rankings are computed.
                ok, removed = self._daily_step(("scope",), now, lambda: scope.purge(self.conn, self.calc_conn), persist_success=True)
                if ok:
                    self._scoped = now.date()
                    if removed:
                        print("scope purge " + " ".join(f"{k}={v}" for k, v in sorted(removed.items())), flush=True)
            if self._archive_twins != now.date():
                # The archive matches stored twice become one (archives.merge_twins), independent of scope.purge (#164).
                from . import archives

                ok, merged = self._daily_step(("archive twins",), now, lambda: archives.merge_twins(self.conn), persist_success=True)
                if ok:
                    self._archive_twins = now.date()
                    if merged:
                        print(f"archive twins merged={sum(merged.values())} seasons={len(merged)}", flush=True)
            if self._analyzed != now.date():
                # Autovacuum analyses each partition, never the partitioned table itself (056).
                ok, tables = self._daily_step(("analyze",), now, scalar("SELECT ops.analyze_partitioned()"), persist_success=True)
                if ok:
                    self._analyzed = now.date()
                    print(f"analyze partitioned tables={tables}", flush=True)
            if self._fetch_log_purged != now.date():
                # Drop monthly fetch_log partitions older than 3 months (#178).
                ok, dropped = self._daily_step(("fetch log purge",), now, scalar("SELECT ops.purge_old_fetch_log(3)"), persist_success=True)
                if ok:
                    self._fetch_log_purged = now.date()
                    if dropped:
                        print(f"fetch log purge dropped={dropped}", flush=True)
            if self._archives != now.date():
                # The archive index's counts per season (058): an import, or goals a collected
                # match brought to an archive match, show in the index at this pass.
                ok, changed = self._daily_step(("archives",), now, scalar("SELECT agg.refresh_archive_seasons()"), persist_success=True)
                if ok:
                    self._archives = now.date()
                    print(f"archive seasons changed={changed}", flush=True)
            if stop():
                return []
            # Our probable elevens of the club matches of the next 7 days (probable.py, §61): display only, nothing of the
            # forecast reads them. Every side in scope is computed again at most every probable.EVERY, before the seasons'
            # models, which can take the rest of the hour: the line-ups and the absence reads that came since are in.
            self.probable_lineups(now)
            self.match_highlights(now, stop=stop)
            _, due = self._daily_step(("due",), now, lambda: due_seasons(self.calc_conn, now))
            # A season whose models failed stays due: it waits like any failed step. The most
            # recent season first: a past season's ranking is the pass that takes the most memory,
            # and when the task is killed on it the season in progress must already be done.
            seasons = sorted(
                (season for season in due or [] if (self._retry_deadline(("season", season)) or now) <= now),
                reverse=True,
            )
            if self.source_get is not None and not stop():
                # Rankings and other sources first: the levels read the UEFA coefficients.
                from . import sources
                from .sources import uefa

                def run_sources():
                    for (name, scope), outcome in sources.run_due(self.conn, self.source_get, now).items():
                        print(f"source={name} scope={scope} outcome={outcome}", flush=True)
                    with self._scoped_calc_conn() as cc:
                        with self.conn.transaction():
                            # As every source scope (sources.LOCK_WAIT): never wait on another writer.
                            self.conn.execute(f"SET LOCAL lock_timeout = '{sources.LOCK_WAIT}'")
                            merged_uefa = uefa.reconcile_teams(self.conn, calc_conn=cc)
                        if merged_uefa:
                            # PN-98: Purge merged UEFA team agg.* rows strictly AFTER self.conn commits!
                            from .panna.reconcile import purge_merged_team_agg

                            purge_merged_team_agg(self.conn, cc, dry_run=False, rebuild_historical=False)

                self._daily_step(("sources",), now, run_sources)
            if stop():
                return seasons
            # The action values of a season whose ranking exists and that has none of the present
            # version (actions.py): one statement, so such a season never becomes due for a whole
            # pass because of them (a past season's pass is its whole ranking again), and before
            # the seasons' models, which can take the rest of the hour.
            from . import actions

            _, waiting = self._daily_step(("actions",), now, lambda: actions.pending(self.calc_conn))
            for season in waiting or []:
                if stop():
                    return seasons
                ok, counts = self._daily_step(("actions", season), now, lambda s=season: actions.refresh(self.calc_conn, s))
                if ok:
                    print(f"action values season={season} players={counts[0]} placed={counts[1]}", flush=True)
            from . import lineup

            if self._lineups != now.date() and not stop():
                # What a line-up is worth (lineup.py): looked at once a day, fitted when there is
                # no model yet or when the base has grown enough since the last fit.
                ok, fitted = self._daily_step(("lineups",), now, lambda: lineup.refresh(self.calc_conn), persist_success=True)
                if ok:
                    self._lineups = now.date()
                    if fitted is not None:
                        print(f"lineup model matches={fitted}", flush=True)
            # Each club's usual line-up of the award year, written again after each ranking of
            # the year: the forecast of a match reads its two confirmed elevens against them.
            _, years = self._daily_step(("usual lineups",), now, lambda: lineup.usuals_due(self.calc_conn, now.date()))
            for year in years or []:
                if stop():
                    return seasons
                ok, clubs = self._daily_step(("usual lineups", year), now, lambda y=year: lineup.refresh_usuals(self.calc_conn, y))
                if ok:
                    print(f"usual lineups year={year} clubs={clubs}", flush=True)
            # A complementary source changed what the Elo reads (elo_due): due without a native season (§37, E04k).
            _, stale_elo = self._daily_step(("elo due",), now, lambda: elo_due(self.calc_conn))
            if (seasons or stale_elo) and not stop():
                # The Elo covers every match in order: once for the pass, never once per season
                # (with ~140 archive seasons due at once it rewrote agg.team_elo 95 times).
                from . import power

                self._daily_step(("elo",), now, lambda: power.refresh_elo(self.calc_conn))
            for season in seasons:
                if stop():
                    return seasons
                ok, _ = self._daily_step(("season", season), now, lambda s=season: models.refresh_daily(self.calc_conn, s, elo=False, global_models=False))
                gc.collect()
                if ok:
                    print(f"daily models season={season} outcome=ok", flush=True)
            if seasons and not stop():
                # Global models (inplay, returns) run ONCE per pass rather than once per due season (#165).
                from . import inplay, returns

                self._daily_step(("inplay",), now, lambda: inplay.refresh(self.calc_conn))
                if not stop():
                    self._daily_step(("returns",), now, lambda: returns.refresh(self.calc_conn, now.date()))
            if stop():
                return seasons
        # The leagues' matchweeks (rounds.py): a round that is over closes, with its Team of the
        # Round and the Player of the Season race, and the leagues' projections take it in.
        from . import forecast, rounds

        if self.schedule_windows:
            if active_regions:
                _, live = self._daily_step(("live seasons",), now, lambda: [s for (s,) in self.calc_conn.execute(
                    "SELECT DISTINCT season_id FROM core.matches WHERE kickoff_at > %s - interval '21 days' AND kickoff_at <= %s ORDER BY 1", (now, now)).fetchall()])
                attempted_editions = defaultdict(set)
                for season in live or []:
                    if stop():
                        return seasons
                    allowed = _active_season_editions(self.calc_conn, season, active_regions)
                    if not allowed:
                        continue
                    ok, closed = self._daily_step(
                        ("rounds", season), now, lambda s=season, eds=allowed: rounds.refresh(self.calc_conn, s, now, editions=eds)
                    )
                    if ok and closed:
                        print(f"rounds season={season} regions={','.join(sorted(active_regions))} closed_editions={len(closed)}", flush=True)
                        closed_eds = frozenset(closed)
                        attempted_editions[season].update(closed_eds)
                        self._daily_step(
                            ("projections", season), now, lambda s=season, eds=closed_eds: forecast.refresh(self.calc_conn, s, editions=eds)
                        )
                _, stale_proj_map = self._daily_step(
                    ("projections due",),
                    now,
                    lambda: projections_due_by_edition(self.calc_conn, active_regions=active_regions),
                    persist_success=False,
                )
                for season, stale_editions in sorted((stale_proj_map or {}).items()):
                    if stop():
                        return seasons
                    remaining = frozenset(stale_editions) - attempted_editions[season]
                    if not remaining:
                        continue
                    attempted_editions[season].update(remaining)
                    self._daily_step(
                        ("projections", season), now, lambda s=season, eds=remaining: forecast.refresh(self.calc_conn, s, editions=eds)
                    )
        else:
            _, live = self._daily_step(("live seasons",), now, lambda: [s for (s,) in self.calc_conn.execute(
                "SELECT DISTINCT season_id FROM core.matches WHERE kickoff_at > %s - interval '21 days' AND kickoff_at <= %s ORDER BY 1", (now, now)).fetchall()])
            attempted_projections = set()
            for season in live or []:
                if stop():
                    return seasons
                ok, closed = self._daily_step(("rounds", season), now, lambda s=season: rounds.refresh(self.calc_conn, s, now))
                if ok and closed:
                    print(f"rounds season={season} closed_editions={len(closed)}", flush=True)
                    attempted_projections.add(season)
                    self._daily_step(("projections", season), now, lambda s=season: forecast.refresh(self.calc_conn, s))
            # Catch up any season whose published projections are older than a closed or amended round
            # (e.g. after a late/amended match or an interrupted daily pass).
            _, stale_proj = self._daily_step(("projections due",), now, lambda: projections_due(self.calc_conn), persist_success=False)
            for season in stale_proj or []:
                if stop():
                    return seasons
                if season in attempted_projections:
                    continue
                attempted_projections.add(season)
                self._daily_step(("projections", season), now, lambda s=season: forecast.refresh(self.calc_conn, s))
        if not in_global:
            return seasons
        # Every season's player ranking is of the present method: a season the rules above leave
        # out (no match in 400 days, an archive season) is ranked again, its ranking alone, most
        # recent first and STALE_RANKINGS a pass. Without player statistics it is a quick, empty run.
        # After them come, oldest first (power.stale_rankings), the years whose level (Score Vega v9.1)
        # is missing, of another version or other settings, or older than the year before's (a
        # year's level reads the year before's), and the years whose ranking read another national
        # Elo than the one the step above published (§56).
        from . import award, power

        # Fast award-only upgrade (e.g. v2.1 -> v2.2 trophy weights): when level is already current
        # and stored individual VOR is version-compatible, reread honours & cards in seconds before
        # power.stale_rankings() would otherwise schedule a full Score Vega recompute.
        award_deferred = _run_award_upgrades(self, now, stop)
        if stop():
            return seasons

        _, stale = self._daily_step(("stale rankings",), now, lambda: power.stale_rankings(self.calc_conn))
        stale = _filter_deferred_award_stale(self, now, stale, award_deferred)
        for season in (stale or [])[:STALE_RANKINGS]:
            if stop():
                return seasons
            ok, players = self._daily_step(("ranking", season), now, lambda s=season: power.refresh_players(self.calc_conn, s))
            gc.collect()
            if ok:
                print(f"player ranking season={season} method={power.METHOD_VERSION} players={players}", flush=True)
        # Then the Ballon d'Or race on the level (award.py, §60): a year whose matches or events of the award
        # year changed after its race started has its honours and cards read again, the ranking and the level as
        # they are. Asked once a UTC day (60x); a year whose reread failed is tried again after the wait that day.

        if self._award != now.date() and not stop():
            ok, due = self._daily_step(("award due",), now, lambda: award.due(self.calc_conn), persist_success=False)
            if ok:
                self._award, self._award_due = now.date(), set(due)
        for season in sorted(self._award_due):
            if stop():
                return seasons
            ok, players = self._daily_step(("award", season), now, lambda s=season: award.reread(self.calc_conn, s))
            gc.collect()
            if ok:
                self._award_due.discard(season)
                print(f"award race season={season} version={award.AWARD_VERSION} players={players}", flush=True)
        if self._award == now.date() and not self._award_due:
            self._persist_daily_step("award due", success_at=now)
        return seasons

    def mirror(self, limit=200):
        """Copies of the images seen since the last pass (media.py)."""
        if self.media_io is None:
            return {}
        started = time.monotonic()
        try:
            outcomes = media.mirror(self.conn, *self.media_io, self.clock(), limit=limit)
        except Exception as error:
            emit_metric("mirror", (time.monotonic() - started) * 1000, outcome="error")
            print(f"media error={error_code(error)}", flush=True)
            return {}
        if outcomes:
            emit_metric("mirror", (time.monotonic() - started) * 1000, outcome="ok")
        for code, count in sorted(outcomes.items()):
            print(f"media outcome={code} count={count}", flush=True)
        return outcomes

    def backfill_references(self):
        """The leagues a backfill names, read first from the league catalogue (the one
        endpoint that lists every season of a league; a league's own profile names only
        the current one), so a past edition can be planned on a base whose weekly
        catalogue has not run yet."""
        wanted = set((self.backfill or {}).get("competitions") or [])
        if not wanted:
            return
        try:
            data = self.fetch("league", "/leagues").data
        except PitchError as error:
            self.results[("league", safe_code(error))] += 1
            return
        for entry in scope.kept((data.get("leagues") or []) if isinstance(data, dict) else []):
            if not isinstance(entry, dict) or entry.get("id") not in wanted:
                continue
            try:
                with self.conn.transaction():
                    self.store.save_references(normalize_family("league", entry), family="league")
            except (NormalizationError, StoreError, psycopg.Error) as error:
                self.results[("league", safe_code(error))] += 1

    def drain_webhooks(self, limit=50):
        if self.webhook_queue is None or self.backfill is not None:
            return Counter()
        started = time.monotonic()
        try:
            counts = webhooks.drain(self.conn, self.webhook_queue, now=self.clock(), limit=limit)
            total = sum(counts.values())
            if total:
                emit_metric("webhooks", (time.monotonic() - started) * 1000, outcome="ok", jobs_done=total)
                parts = " ".join(f"{k}={v}" for k, v in sorted(counts.items()))
                print(f"webhooks drained={total} {parts}", flush=True)
            return counts
        except Exception as error:
            emit_metric("webhooks", (time.monotonic() - started) * 1000, outcome="error")
            print(f"webhooks error={error_code(error)}", flush=True)
            return Counter()

    def run(self, *, max_jobs=None, until_idle=False, plan_every=60, calc_every=30, media_every=300, webhook_every=5, idle_sleep=5, stop=None):
        stop = stop or (lambda: False)
        done = 0
        if self.backfill is not None:
            self.backfill_references()
        last_plan = last_calc = last_media = last_webhooks = float("-inf")
        since_plan = 0  # jobs done since the last planning round
        while not stop():
            # The steps below report a database error and go on; without a database the
            # run ends here and keep_running opens a new one.
            if self.conn.closed or self.calc_conn.closed:
                raise psycopg.OperationalError("connection lost")
            tick = time.monotonic()
            if self.webhook_queue is not None and self.backfill is None and tick - last_webhooks >= webhook_every:
                self.drain_webhooks()
                last_webhooks = time.monotonic()
            if tick - last_plan >= plan_every:
                since_plan = 0
                plan_started = time.monotonic()
                try:
                    if self.backfill is None:
                        planner.plan(self.conn, self.clock())
                    else:
                        planner.plan_backfill(self.conn, self.clock(), **self.backfill)
                    emit_metric("planner", (time.monotonic() - plan_started) * 1000, outcome="ok")
                except Exception as error:
                    emit_metric("planner", (time.monotonic() - plan_started) * 1000, outcome="error")
                    print(f"planner error={error_code(error)}", flush=True)
                if self.backfill is None and self.calc_enabled:
                    if self._calc_conn is None and self._calc_dsn:
                        try:
                            with self._scoped_calc_conn() as tick_cc:
                                self.lineup_forecasts(calc_conn=tick_cc)
                                self.match_grades(calc_conn=tick_cc)
                        except Exception as error:
                            print(f"calc tick error={error_code(error)}", flush=True)
                    else:
                        self.lineup_forecasts()
                        self.match_grades()
                if self.reader_process is not None:
                    self.reader_process.tick()
                if self.calc_process is not None:
                    self.calc_process.tick()
                if self.media_process is not None:
                    self.media_process.tick()
                if self.side_process is not None:
                    self.side_process.tick()
                elif self.daily_dispatcher is not None:
                    self.probable_lineups()
                    self.daily_dispatcher.tick(self)
                elif self.side_enabled and self.backfill is None:
                    self.daily(stop=stop)
                self.publish()
                # Counted from the end of the round: `plan_every` seconds of fetching between
                # two rounds, however long a round lasts (rounds of 35 s counted from their
                # start left the backfill 25 s a minute to fetch, 10 November 2026).
                last_plan = time.monotonic()
            if (
                self.backfill is None
                and self.side_process is None
                and self.media_process is None
                and self.daily_dispatcher is None
                and tick - last_media >= media_every
            ):
                self.mirror()
                last_media = tick
            worked = self.step()
            done += worked
            self.done += worked
            since_plan += worked
            if self.calc_enabled and self.calc_process is None and (not worked or tick - last_calc >= calc_every):
                self.calculate()
                last_calc = tick
            if max_jobs is not None and done >= max_jobs:
                break
            if not worked:
                if until_idle:
                    # Jobs just done can give the planner work (a calendar, then its matches'
                    # families): plan once more, and stop only after a round that adds none.
                    if since_plan:
                        last_plan = float("-inf")
                        continue
                    break
                until_wake = time.monotonic() + idle_sleep
                while time.monotonic() < until_wake and not stop():
                    time.sleep(min(1.0, max(0.0, until_wake - time.monotonic())))
        if not stop():
            if self.calc_enabled and self.calc_process is None:
                self.calculate()
            self.publish(force=True)
        elif done > 0:
            self.publish(force=True)
        return done

    def publish(self, *, force=False):
        started = time.monotonic()
        self._last_publish_error = None
        try:
            generation = publish(self.conn, self.clock(), force=force)
            if generation is not None:
                emit_metric("publish", (time.monotonic() - started) * 1000, outcome="ok")
                print(f"publication generation={generation}", flush=True)
        except Exception as error:
            self._last_publish_error = error_code(error)
            emit_metric("publish", (time.monotonic() - started) * 1000, outcome="error")
            print(f"publication error={error_code(error)}", flush=True)
        # The read API's data versions (182, FAILURE_MODES_OPTIMISATIONS.md GH137A): the committed writes' marks,
        # folded each round so that reading a version stays a few index lookups.
        try:
            with self.conn.transaction():
                self.conn.execute("SELECT ops.fold_data_changes()")
        except Exception as error:
            print(f"data versions error={error_code(error)}", flush=True)

    # Handlers ------------------------------------------------------------

    def _save_calendar(self, batch, job, *, family):
        """Matches of a calendar response, grouped by edition, then their watches."""
        now = self.clock()
        groups = defaultdict(list)
        for row in batch.rows.get("core.matches", []):
            groups[(row.get("provider_competition_id"), row.get("provider_season"))].append(row)
        with self.conn.transaction():
            self._own(job)
            self.store.save_references(
                NormalizedFamily(references=batch.references, unknown_paths=batch.unknown_paths),
                family=family,
            )
            # Sort groups by integer competition_season_id ascending (matching reconcile_matches & repair_duplicate_entities!)
            # so multi-edition calendars NEVER invert fixture_ed advisory lock order against Opta ingestion (40P01).
            ordered_groups = []
            for (competition, season), rows in groups.items():
                sort_ed = 10**9
                try:
                    with self.conn.transaction():
                        ed_probe = self._edition_for(competition, season, rows)
                    if ed_probe is not None:
                        sort_ed = ed_probe
                except StoreError:
                    pass
                ordered_groups.append((sort_ed, str(competition), str(season), competition, season, rows))
            ordered_groups.sort(key=lambda g: (g[0], g[1], g[2]))
            for _sort_ed, _sc, _ss, competition, season, rows in ordered_groups:
                try:
                    with self.conn.transaction():
                        self._save_group(competition, season, rows, family, now)
                except StoreError:
                    # One moved or unreadable match must not cost the other matches of
                    # the day: the group is replayed match by match, failures logged.
                    for row in rows:
                        try:
                            with self.conn.transaction():
                                self._save_group(competition, season, [row], family, now)
                        except StoreError as error:
                            self.conn.execute(
                                "INSERT INTO ops.parse_failures(family,target_date,competition_season_id,error_code,message) VALUES(%s,%s,%s,%s,%s)",
                                (family, job["target_date"], job["competition_season_id"], str(error), str(error)),
                            )
                            self.results[(family, str(error))] += 1
            ack(self.conn, job["id"], job["lease_token"], now=now)

    def _defer_to_summary(self, rows):
        """Once /matches/{id} has given a final result, calendars no longer rewrite it.

        A calendar can be staler than the match endpoint: without this, a day's
        calendar would put back the score that the +24 h correction just fixed.
        """
        final = {
            key
            for (key,) in self.conn.execute(
                """SELECT p.provider_key FROM core.provider_ids p
                   JOIN core.matches m ON m.id = p.entity_id
                   JOIN ops.family_state f ON f.match_id = m.id AND f.family = 'summary' AND f.status = 'ok'
                   WHERE p.entity_type = 'match' AND p.provider = 'pitchapi'
                     AND p.provider_key = ANY(%s) AND m.status = 'finished'""",
                ([row["id"] for row in rows],),
            )
        }
        return [
            {k: v for k, v in row.items() if k not in SUMMARY_FIELDS} if row["id"] in final else row
            for row in rows
        ]

    def _save_group(self, competition, season, rows, family, now):
        edition = self._edition_for(competition, season, rows)
        ids = self.store.save_matches(
            NormalizedFamily(rows={"core.matches": self._defer_to_summary(rows)}), edition, family=family
        )
        today = now.date()
        # PN-48: Always prefer the current PitchAPI key over a historical alias when multiple rows in a calendar
        # resolve to the same canonical mid; if only an alias row appears for an unwatched match, initialize the
        # watch from the canonical core.matches row rather than the stale alias payload.
        row_keys = [row["id"] for row in rows if row.get("id") is not None]
        is_current_by_key = (
            dict(
                self.conn.execute(
                    "SELECT provider_key, is_current FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND provider_key = ANY(%s)",
                    (row_keys,),
                ).fetchall()
            )
            if row_keys
            else {}
        )
        ordered = sorted(
            [(0 if is_current_by_key.get(row.get("id"), True) else 1, idx, mid, row) for idx, (mid, row) in enumerate(zip(ids, rows))],
            key=lambda x: (x[0], x[1]),
        )
        seen_mids = set()
        for is_alias, _idx, mid, row in ordered:
            if mid is None or mid in seen_mids:
                continue
            existing_watch = self.conn.execute("SELECT 1 FROM ops.match_watch WHERE match_id=%s", (mid,)).fetchone()
            if is_alias and existing_watch is not None:
                continue
            seen_mids.add(mid)
            if is_alias:
                canon = self.conn.execute(
                    "SELECT kickoff_at, status::text FROM core.matches WHERE id=%s",
                    (mid,),
                ).fetchone()
                kickoff = canon[0] if canon is not None else row.get("kickoff_at")
                status = canon[1] if canon is not None else row.get("status")
            else:
                kickoff = row.get("kickoff_at")
                status = row.get("status")
            # Watches come from the J-1..J+7 date calendar. A season calendar only moves
            # an existing watch or opens one in that window; history is the backfill's job.
            if not (
                family == "calendar"
                or (kickoff is not None and -1 <= (kickoff.date() - today).days <= 7)
                or existing_watch is not None
            ):
                continue
            planner.observe(
                self.conn,
                mid,
                kickoff_at=kickoff,
                status=status,
                now=now,
            )

    def _edition_for(self, competition, season, rows):
        if competition is not None and season is not None:
            edition, _ = self.store.edition(self.store.resolve("competition", competition), season)
            return edition
        # No edition in the payload: a known match keeps the edition it was stored under.
        known = {
            self.conn.execute(
                "SELECT m.competition_season_id FROM core.matches m JOIN core.provider_ids p ON p.entity_type='match' AND p.provider='pitchapi' AND p.entity_id=m.id WHERE p.provider_key=%s",
                (row["id"],),
            ).fetchone()
            for row in rows
        }
        if len(known) == 1 and None not in known:
            return known.pop()[0]
        # /date gives the competition but not the edition: a new match belongs to the
        # competition's current edition; the weekly season calendar, which names the
        # edition, then confirms it (MATCH_SEASON_CHANGED otherwise, kept visible).
        if competition is not None and None in known and len(known) == 1:
            row = self.conn.execute(
                "SELECT id FROM core.competition_seasons WHERE competition_id=%s ORDER BY is_current DESC NULLS LAST, season_id DESC LIMIT 1",
                (self.store.resolve("competition", competition),),
            ).fetchone()
            if row:
                return row[0]
        raise StoreError("MATCH_SEASON_UNKNOWN")

    def ensure_editions(self, batch):
        """Competitions named without an edition, and with none known yet: fetch them."""
        keys = {
            row["provider_competition_id"]
            for row in batch.rows.get("core.matches", [])
            if row.get("provider_competition_id") and not row.get("provider_season")
        }
        for key in sorted(keys - set(scope.REMOVED)):
            known = self.conn.execute(
                """SELECT 1 FROM core.competition_seasons cs JOIN core.provider_ids p
                     ON p.entity_type='competition' AND p.provider='pitchapi' AND p.entity_id=cs.competition_id
                   WHERE p.provider_key=%s LIMIT 1""",
                (key,),
            ).fetchone()
            if not known:
                profile = normalize_family("league", self.fetch("league", "/leagues/" + key).data)
                self.store.save_references(profile, family="league")

    def calendar(self, job):
        day = job["target_date"]
        result = self.fetch("calendar", "/date/" + day.isoformat(), {"status": "all"}, job=job)
        batch = normalize_family("date", _held(result.data, "matches"))
        self.hydrate(batch)
        self.ensure_editions(batch)
        self._save_calendar(batch, job, family="calendar")

    def league_matches(self, job):
        edition = job["competition_season_id"]
        competition, label = self.conn.execute(
            "SELECT competition_id, native_label FROM core.competition_seasons WHERE id=%s",
            (edition,),
        ).fetchone()
        key = self._provider_key("competition", competition)
        result = self.fetch(
            "league_matches",
            "/leagues/" + key + "/matches",
            {"season": label, "status": "all"},
            job=job,
        )
        identity = result.data.get("league", {}) if isinstance(result.data, dict) else {}
        if identity.get("id") != key or identity.get("season", label) != label:
            raise StoreError("CALENDAR_IDENTITY_MISMATCH")
        batch = normalize_family("league_matches", result.data)
        self.hydrate(batch)
        for row in batch.rows.get("core.matches", []):
            row.setdefault("provider_competition_id", key)
            row.setdefault("provider_season", label)
        self._save_calendar(batch, job, family="league_matches")
        self.conn.execute(
            """INSERT INTO ops.collection_progress(source, competition_season_id, family, expected, done, last_success_at)
               VALUES ('pitchapi', %s, 'league_matches', 1, 1, %s)
               ON CONFLICT (source, competition_season_id, family) DO UPDATE SET done = 1, last_success_at = EXCLUDED.last_success_at, updated_at = now()""",
            (edition, self.clock()),
        )

    def league(self, job):
        if job["global_key"] == "catalogue":
            data = self.fetch("league", "/leagues", job=job).data
            entries = scope.kept(data.get("leagues", []) if isinstance(data, dict) else [])
        else:
            key = self._provider_key("competition", job["entity_id"])
            entries = [self.fetch("league", "/leagues/" + key, job=job).data]
        with self.conn.transaction():
            self._own(job)
            for entry in entries:
                try:
                    with self.conn.transaction():
                        self.store.save_references(normalize_family("league", entry), family="league")
                except (NormalizationError, StoreError) as error:
                    # One unreadable league must not block the catalogue.
                    self.results[("league", safe_code(error))] += 1
            ack(self.conn, job["id"], job["lease_token"], now=self.clock())

    def profile(self, job):
        kind = job["family"]
        key = self._provider_key(kind, job["entity_id"])
        result = self.fetch(kind, "/" + kind + "s/" + key, job=job)
        if result.coverage == "unavailable":
            # No profile under the plan in use (pitchapi.py): an answer, not a failure.
            profiles.record_unavailable(self.store, kind, key, (job["id"], job["lease_token"]))
            return
        batch = normalize_family(kind, result.data)
        profiles.save_profile(self.store, kind, key, batch, (job["id"], job["lease_token"]))

    def summary(self, job):
        mid = job["entity_id"]
        key = self._provider_key("match", mid)
        result = self.fetch("summary", "/matches/" + key, job=job)
        batch = normalize_family("summary", result.data, match_id=key)
        self.hydrate(batch)
        now = self.clock()
        with self.conn.transaction():
            self._own(job)
            edition, competition, before = self.conn.execute(
                "SELECT m.competition_season_id, cs.competition_id, f.fingerprint FROM core.matches m JOIN core.competition_seasons cs ON cs.id=m.competition_season_id LEFT JOIN ops.family_state f ON f.match_id=m.id AND f.family='summary' WHERE m.id=%s",
                (mid,),
            ).fetchone()
            source = batch.rows.get("core.matches", [{}])[0]
            if source.get("provider_season"):
                # The match endpoint names its edition: it wins over the one /date implied
                # (store.save_matches moves the match while it has no after-match facts).
                if source.get("provider_competition_id"):
                    competition = self.store.resolve("competition", source["provider_competition_id"])
                edition, _ = self.store.edition(competition, source["provider_season"])
            self.store.save_matches(batch, edition, family="summary")
            status, kickoff, after = self.conn.execute(
                "SELECT m.status::text, m.kickoff_at, f.fingerprint FROM core.matches m LEFT JOIN ops.family_state f ON f.match_id=m.id AND f.family='summary' WHERE m.id=%s",
                (mid,),
            ).fetchone()
            ack(self.conn, job["id"], job["lease_token"], now=now)
            if job["lane"] == "backfill":
                return  # history: no watch, no correction (the live planner owns those)
            planner.after_summary(
                self.conn,
                mid,
                kickoff_at=kickoff,
                status=status,
                now=now,
                summary_changed=before is not None and bytes(before) != bytes(after),
            )

    def details(self, job):
        family = job["family"]
        suffix, parser = DETAIL_ENDPOINTS[family]
        mid = job["entity_id"]
        key = self._provider_key("match", mid)
        result = self.fetch(family, "/matches/" + key + suffix, job=job)
        batch = (
            normalize_family(parser, result.data, match_id=key)
            if result.coverage == "ok"
            else NormalizedFamily(coverage="unavailable")
        )
        self.hydrate(batch)
        self.store.save_family(mid, family, batch, lease=(job["id"], job["lease_token"]), provider_key=key)


class SideProcess:
    """The side work in a process of its own, started and watched by the collection.

    In the collection's loop a daily pass keeps every job waiting while it runs (the Elo
    of every match, then each due season's models), and whatever ends the process ends
    the collection with it: the player ranking holds a season's appearances in memory,
    and a task that passes its memory limit is killed. The child runs side_loop(); it is
    the process the kernel kills first when the task runs out of memory (prefer_as_oom_victim).
    When it ends, however it ends, it is started again `retry_after` seconds later."""

    def __init__(self, command, *, retry_after=RETRY_DAILY_AFTER.total_seconds(), clock=time.monotonic, popen=subprocess.Popen, name="side"):
        self.command, self.retry_after, self.clock, self.popen, self.name = list(command), retry_after, clock, popen, name
        self.process = None
        self.next_start = float("-inf")

    def tick(self):
        """Start the process when it is due; note its end. Never waits."""
        now = self.clock()
        if self.process is not None:
            code = self.process.poll()
            if code is None:
                return
            # A negative code is the signal that killed it (-9: the kernel, out of memory).
            print(f"{self.name} process exit={code} restart_in={int(self.retry_after)}", flush=True)
            self.process = None
            self.next_start = now + self.retry_after
        if now >= self.next_start:
            try:
                self.process = self.popen(self.command)
            except OSError as error:
                self.next_start = now + self.retry_after
                print(f"{self.name} process error={error_code(error)} restart_in={int(self.retry_after)}", flush=True)
                return
            print(f"{self.name} process started pid={self.process.pid}", flush=True)

    def stop(self, wait=10):
        if self.process is None or self.process.poll() is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


def _stop_children(children, *, wait=10):
    """Terminate all active children in parallel and wait within one shared deadline (#169 M7)."""
    live = [c for c in children if c is not None and c.process is not None and c.process.poll() is None]
    for c in live:
        c.process.terminate()
    deadline = time.monotonic() + wait
    for c in live:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            c.process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            c.process.kill()
            c.process.wait()


def prefer_as_oom_victim(path="/proc/self/oom_score_adj"):
    """Make this process the first the kernel kills when the task runs out of memory
    (Linux; a process may always raise its own score). False where it cannot be set."""
    try:
        with open(path, "w", encoding="ascii") as handle:
            handle.write("1000")
        return True
    except OSError:
        return False


def _db_version_token(conn):
    if not hasattr(conn, "execute"):
        return None
    try:
        row = conn.execute("SELECT ops.version_total()").fetchone()
        return row[0] if row else None
    except psycopg.Error:
        return None


def try_acquire_daily_lock(conn):
    """Non-blocking PostgreSQL session advisory lock preventing overlapping DailyTask runs (W11-1)."""
    row = conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (DAILY_LOCK_NAME,)).fetchone()
    return bool(row and row[0])


def release_daily_lock(conn):
    """Release the session advisory lock acquired by try_acquire_daily_lock (safe if already closed)."""
    if conn is None or getattr(conn, "closed", True):
        return
    try:
        conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (DAILY_LOCK_NAME,))
    except psycopg.Error:
        pass


def _active_daily_backoffs(worker, now):
    """Return sorted step names still held in unexpired retry_at error backoff (in RAM or ops.daily_steps)."""
    active = set()
    for step, dt in (getattr(worker, "_retry_at", None) or {}).items():
        if dt is not None and dt > now:
            name = " ".join(str(part) for part in step) if isinstance(step, tuple) else str(step)
            active.add(name)
    for name, dt in (getattr(worker, "_persisted_retry_at", None) or {}).items():
        if dt is not None and dt > now:
            active.add(str(name))
    return sorted(active)


def run_daily_once(worker, *, stop=None, lock_held=False):
    """Execute one complete heavy daily pass guarded by a non-blocking PG advisory lock (#167 / W11)."""
    stop = stop or (lambda: False)
    started = time.monotonic()
    acquired = lock_held or try_acquire_daily_lock(worker.conn)
    if not acquired:
        emit_metric("daily_once", (time.monotonic() - started) * 1000, outcome="skipped_locked")
        print("daily once skipped=locked", flush=True)
        return "skipped_locked"
    try:
        if hasattr(worker, "_last_daily_errors"):
            worker._last_daily_errors = []
        try:
            worker.daily(stop=stop)
        except TypeError:
            worker.daily()
        failed_steps = list(getattr(worker, "_last_daily_errors", ()))
        now = worker.clock() if callable(getattr(worker, "clock", None)) else _now()
        backoff_steps = _active_daily_backoffs(worker, now)
        gc.collect()
        publish_failed = False
        if not stop():
            if hasattr(worker, "_last_publish_error"):
                worker._last_publish_error = None
            worker.publish(force=True)
            publish_failed = getattr(worker, "_last_publish_error", None) is not None
        if stop():
            emit_metric("daily_once", (time.monotonic() - started) * 1000, outcome="stopped")
            print(f"daily once outcome=stopped failed_steps={len(failed_steps)}", flush=True)
            return "stopped"
        if failed_steps or backoff_steps or publish_failed:
            names = list(dict.fromkeys([*failed_steps, *backoff_steps, *(["publish"] if publish_failed else [])]))
            emit_metric("daily_once", (time.monotonic() - started) * 1000, outcome="partial_error")
            print(f"daily once outcome=partial_error failed_steps={','.join(names)}", flush=True)
            return "partial_error"
        emit_metric("daily_once", (time.monotonic() - started) * 1000, outcome="ok")
        return "ok"
    finally:
        release_daily_lock(worker.conn)


def _read_daily_steps(conn):
    """Read fresh ops.daily_steps watermarks and retry_at deadlines directly from PostgreSQL (W11-4)."""
    if not hasattr(conn, "execute"):
        return {}
    try:
        rows = conn.execute(
            "SELECT step, last_success_on, last_success_at, retry_at FROM ops.daily_steps"
        ).fetchall()
    except psycopg.Error:
        return {}
    return {name: (last_on, last_at, retry_at) for name, last_on, last_at, retry_at in rows}


def _active_season_editions(calc_conn, season, active_regions):
    """Return competition_season_ids in `season` whose competition country falls in `active_regions`."""
    if not active_regions:
        return frozenset()
    rows = calc_conn.execute(
        """SELECT cs.id, c.country_code
             FROM core.competition_seasons cs
             JOIN core.competitions c ON c.id = cs.competition_id
            WHERE cs.season_id = %s AND cs.archive_key IS NULL""",
        (season,),
    ).fetchall()
    return frozenset(eid for eid, code in rows if schedule.region_of(code) in active_regions)


def rounds_due(calc_conn, now, *, blocked=None, schedule_windows=False):
    """Read-only check mirroring rounds.refresh() across live seasons (W11-12).

    Detects time-driven round closures (e.g. 6-hour grace expiry or 7-day hard cap) as well as
    unseen played rounds, updated open rounds, and newly played late matches on closed rounds,
    while honoring persisted ops.daily_steps backoff for `rounds <season>` and avoiding spin on
    rounds whose match list shrank or on permanent 10-player legacy races.
    When `schedule_windows=True`, restricts checks to editions in `schedule.active_regions(now)`.
    """
    from . import rounds

    active_regions = schedule.active_regions(now) if schedule_windows else None
    if schedule_windows and not active_regions:
        return []
    blocked = blocked or (lambda _name: False)
    live = [
        s
        for (s,) in calc_conn.execute(
            "SELECT DISTINCT season_id FROM core.matches WHERE kickoff_at > %s - interval '21 days' AND kickoff_at <= %s ORDER BY 1",
            (now, now),
        ).fetchall()
    ]
    due = []
    for season in live:
        if blocked(f"rounds {season}"):
            continue
        allowed = _active_season_editions(calc_conn, season, active_regions) if schedule_windows else None
        if schedule_windows and not allowed:
            continue
        raw_rows = calc_conn.execute(rounds.MATCHES, (season,)).fetchall()
        by_edition = rounds.season_rounds(raw_rows)
        if allowed is not None:
            by_edition = {e: v for e, v in by_edition.items() if e in allowed}
        if not by_edition:
            continue
        runs = rounds.ranked_at(calc_conn, season)
        known = {
            (e, k): (s, p, m, ex, lm, lb, ws, we)
            for e, k, s, p, m, ex, lm, lb, ws, we in calc_conn.execute(
                """SELECT competition_season_id, round_key, status, played, matches, excused,
                          last_match_at, label, window_start, window_end
                     FROM agg.league_rounds WHERE season_id = %s""",
                (season,),
            ).fetchall()
        }
        closed_keys = {ek for ek, row in known.items() if row[0] != "open"}
        pending_by_round = rounds.pending_round_matches(raw_rows, by_edition, closed_keys=closed_keys)
        known_matches = {
            (e, k): tuple(ids or ())
            for e, k, ids in calc_conn.execute(
                """SELECT m.competition_season_id, m.round_key, array_agg(m.match_id ORDER BY m.match_id)
                     FROM agg.league_round_matches m
                     JOIN agg.league_rounds r
                       ON r.competition_season_id = m.competition_season_id AND r.round_key = m.round_key
                    WHERE r.season_id = %s AND r.status = 'open'
                    GROUP BY 1, 2""",
                (season,),
            ).fetchall()
        }
        needs_work = False
        for edition, by_key in by_edition.items():
            for key, (_round_id, label, matches) in by_key.items():
                last_end = max((k for _, s, k in matches if s == "finished" and k), default=None)
                ran = runs.get(rounds.award_season_of(last_end)) if last_end else None
                state = rounds.round_state(
                    [(s, k) for _, s, k in matches],
                    now,
                    ran,
                    pending=pending_by_round.get((edition, key), ()),
                )
                if state is None:
                    continue
                status, played, excused, end = state
                kicks = [k for _, _, k in matches if k]
                w_start, w_end = min(kicks), max(kicks)
                last_match_at = end - rounds.MATCH_LENGTH
                match_ids = sorted(m for m, _, _ in matches)
                before = known.get((edition, key))
                if before is not None and before[0] == "open" and status == "open":
                    if (
                        before == ("open", played, len(matches), excused, last_match_at, label, w_start, w_end)
                        and set(match_ids).issubset(known_matches.get((edition, key), ()))
                    ):
                        continue
                if before is not None and before[0] != "open" and played <= before[1]:
                    continue
                needs_work = True
                break
            if needs_work:
                break
        if needs_work:
            due.append(season)
    return due


def projections_due_by_edition(calc_conn, *, blocked=None, active_regions=None):
    """Return {season_id: set(competition_season_id)} whose published season projections
    are older than a closed or amended league round of the same edition and season.
    When `active_regions` is provided, only editions in those schedule regions are returned."""
    if active_regions is not None and not active_regions:
        return {}
    blocked = blocked or (lambda _name: False)
    rows = calc_conn.execute(
        """SELECT DISTINCT sp.season_id, sp.competition_season_id, c.country_code
             FROM (
               SELECT sp.season_id, sp.competition_season_id, max(fm.fitted_at) AS fitted_at
                 FROM agg.season_projections sp
                 JOIN agg.forecast_models fm ON fm.id = sp.model_id
                GROUP BY sp.season_id, sp.competition_season_id
             ) sp
             JOIN agg.league_rounds r
               ON r.competition_season_id = sp.competition_season_id
              AND r.season_id = sp.season_id
             JOIN core.competition_seasons cs ON cs.id = sp.competition_season_id
             JOIN core.competitions c ON c.id = cs.competition_id
            WHERE r.status IN ('closed', 'amended')
              AND r.updated_at > sp.fitted_at
            ORDER BY 1, 2"""
    ).fetchall()
    out = defaultdict(set)
    for season, edition, country_code in rows:
        if blocked(f"projections {season}"):
            continue
        if active_regions is not None and schedule.region_of(country_code) not in active_regions:
            continue
        out[season].add(edition)
    return dict(out)


def projections_due(calc_conn, *, blocked=None, now=None, schedule_windows=False):
    """Seasons whose published season projections are older than a closed or amended
    league round of the same edition and season (e.g. after a late/amended match or an
    interrupted daily pass). Honors persisted ops.daily_steps retry backoff on
    `projections <season>`."""
    if schedule_windows:
        active = schedule.active_regions(now or _now())
        return sorted(projections_due_by_edition(calc_conn, blocked=blocked, active_regions=active))
    blocked = blocked or (lambda _name: False)
    rows = calc_conn.execute(
        """SELECT DISTINCT sp.season_id
             FROM (
               SELECT sp.season_id, sp.competition_season_id, max(fm.fitted_at) AS fitted_at
                 FROM agg.season_projections sp
                 JOIN agg.forecast_models fm ON fm.id = sp.model_id
                GROUP BY sp.season_id, sp.competition_season_id
             ) sp
             JOIN agg.league_rounds r
               ON r.competition_season_id = sp.competition_season_id
              AND r.season_id = sp.season_id
            WHERE r.status IN ('closed', 'amended')
              AND r.updated_at > sp.fitted_at
            ORDER BY 1"""
    ).fetchall()
    return [s for (s,) in rows if not blocked(f"projections {s}")]


def daily_work_due(conn, calc_conn, now, *, check_sources=True, schedule_windows=False):
    """Lightweight SQL readiness probe for on-demand DailyTask dispatch (W11-3 / W11-4 / W11-12).

    Returns a list of due heavy-work reasons, or [] when nothing heavy is due. Deliberately excludes
    lightweight `probable lineups` (which runs locally every 15m in WorkerTask) and respects persisted
    `ops.daily_steps.retry_at` and `ops.source_runs` backoff windows so failing steps never spin-launch.
    When `schedule_windows=True`, mirrors Worker.daily() night-window gating exactly so DailyTask is
    never launched outside active global/regional night windows.
    """
    in_global = (not schedule_windows) or schedule.in_global_night_window(now)
    active_regions = None if not schedule_windows else schedule.active_regions(now)
    if not in_global and not active_regions:
        return []

    steps = _read_daily_steps(conn)
    today = now.date()

    def blocked(name):
        entry = steps.get(name)
        return bool(entry and entry[2] is not None and now < entry[2])

    reasons = []
    if in_global:
        for name in DAILY_ONCE_STEPS:
            entry = steps.get(name)
            last_on = entry[0] if entry else None
            if last_on != today and not blocked(name):
                reasons.append(name)

        award_entry = steps.get("award due")
        if (award_entry[0] if award_entry else None) != today and not blocked("award due"):
            from . import award

            due_awards = award.due(calc_conn)
            if not due_awards or any(not blocked(f"award {season}") for season in due_awards):
                reasons.append("award due")

        due = due_seasons(calc_conn, now)
        if any(not blocked(f"season {season}") for season in due):
            reasons.append("due_seasons")

        from . import actions, lineup, power

        if any(not blocked(f"actions {season}") for season in actions.pending(calc_conn)):
            reasons.append("actions")

        if any(not blocked(f"usual lineups {year}") for year in lineup.usuals_due(calc_conn, today)):
            reasons.append("usual_lineups")

        if not blocked("elo") and elo_due(calc_conn):
            reasons.append("elo")

    if schedule_windows:
        if active_regions and rounds_due(calc_conn, now, blocked=blocked, schedule_windows=True):
            reasons.append("rounds")
        if active_regions and projections_due_by_edition(calc_conn, blocked=blocked, active_regions=active_regions):
            reasons.append("projections")
    else:
        if rounds_due(calc_conn, now, blocked=blocked):
            reasons.append("rounds")
        if projections_due(calc_conn, blocked=blocked):
            reasons.append("projections")

    if in_global:
        if any(not blocked(f"ranking {season}") for season in (power.stale_rankings(calc_conn) or [])[:STALE_RANKINGS]):
            reasons.append("stale_rankings")

        if check_sources and not blocked("sources"):
            from . import sources

            for name, adapter in sources.adapters().items():
                if sources.due(conn, now, name, adapter):
                    reasons.append("sources")
                    break

    return reasons


class EcsDailyDispatcher:
    """Periodic lightweight ECS launcher for the on-demand heavy DailyTask (--side-work ecs, #167 / W11).

    Preserves the 5-minute check cadence (#165 idle-throttled up to 10 minutes), deduplicates against any
    active task of the same family via ecs:ListTasks(desiredStatus="RUNNING"), applies exponential backoff on ECS
    errors/capacity failures, and logs structured EMF metrics without interrupting collection.
    """

    def __init__(
        self,
        *,
        cluster,
        task_definition,
        subnets,
        security_groups,
        daily_every=SIDE_DAILY_EVERY,
        idle_max=SIDE_IDLE_MAX,
        backoff=DAILY_DISPATCH_BACKOFF,
        clock=time.monotonic,
        ecs_client=None,
        due_check=daily_work_due,
        started_by="vega-daily",
        schedule_windows=False,
        capacity_provider=None,
    ):
        self.cluster = cluster
        self.task_definition = task_definition
        self.family = task_definition.rsplit("/", 1)[-1].split(":", 1)[0]
        self.subnets = tuple(subnets)
        self.security_groups = tuple(security_groups)
        self.daily_every = daily_every
        self.idle_max = idle_max
        self._initial_backoff = backoff[0]
        self._max_backoff = backoff[1]
        self._backoff = backoff[0]
        self._next_retry = float("-inf")
        self._last_check = float("-inf")
        self._last_version = None
        self._last_day = None
        self.clock = clock
        self._client = ecs_client
        self.due_check = due_check
        self.started_by = started_by
        self.schedule_windows = bool(schedule_windows)
        self.capacity_provider = (capacity_provider or "").strip() or None

    def _ecs(self):
        if self._client is None:
            import boto3

            self._client = boto3.client("ecs")
        return self._client

    def active_tasks(self):
        """Return ARNs of active DailyTask runs in the cluster.

        In AWS ECS, every RunTask starts with desiredStatus="RUNNING" (covering PROVISIONING, PENDING,
        ACTIVATING, and RUNNING lastStatus values); ECS never sets desiredStatus to PENDING.
        """
        resp = self._ecs().list_tasks(cluster=self.cluster, family=self.family, desiredStatus="RUNNING")
        return list(resp.get("taskArns") or [])

    def tick(self, worker, *, force=False):
        now_mono = self.clock()
        retrying = self._next_retry != float("-inf")
        if not force:
            if retrying:
                if now_mono < self._next_retry:
                    return "backoff"
                elapsed = float("inf")
            else:
                elapsed = now_mono - self._last_check
                if elapsed < self.daily_every:
                    return "throttled"
        else:
            elapsed = float("inf")

        cur_version = _db_version_token(worker.conn)
        now_utc = worker.clock() if hasattr(worker, "clock") else None
        if now_utc is None:
            cur_day = None
        elif self.schedule_windows:
            cur_day = (now_utc.date(), schedule.window_signature(now_utc))
        else:
            cur_day = now_utc.date()
        if (
            not force
            and not retrying
            and cur_version is not None
            and cur_version == self._last_version
            and cur_day == self._last_day
            and elapsed < self.idle_max
        ):
            return "throttled"

        started = self.clock()
        if (
            self.schedule_windows
            and self.due_check is daily_work_due
            and now_utc is not None
            and not schedule.in_global_night_window(now_utc)
            and not schedule.active_regions(now_utc)
        ):
            self._last_check = self.clock()
            self._last_version = cur_version
            self._last_day = cur_day
            self._backoff = self._initial_backoff
            self._next_retry = float("-inf")
            return "idle"
        due_kwargs = {"check_sources": getattr(worker, "source_get", None) is not None}
        if self.schedule_windows:
            due_kwargs["schedule_windows"] = True
        transient_calc_cm = None
        transient_calc_conn = None
        try:
            if hasattr(worker, "_scoped_calc_conn") and getattr(worker, "_calc_conn", None) is None:
                try:
                    transient_calc_cm = worker._scoped_calc_conn()
                    transient_calc_conn = transient_calc_cm.__enter__()
                except psycopg.OperationalError as error:
                    if getattr(worker.conn, "closed", False):
                        raise
                    delay = self._backoff
                    self._last_check = self.clock()
                    self._next_retry = self.clock() + delay
                    self._backoff = min(delay * 2, self._max_backoff)
                    emit_metric("daily_dispatch", (self.clock() - started) * 1000, outcome="error")
                    print(f"daily dispatch outcome=error error={error_code(error)} retry_in={int(delay)}", flush=True)
                    return "error"
                try:
                    reasons = self.due_check(
                        worker.conn,
                        transient_calc_conn,
                        worker.clock(),
                        **due_kwargs,
                    )
                except psycopg.OperationalError as error:
                    if getattr(transient_calc_conn, "closed", False) and not getattr(worker.conn, "closed", False):
                        delay = self._backoff
                        self._last_check = self.clock()
                        self._next_retry = self.clock() + delay
                        self._backoff = min(delay * 2, self._max_backoff)
                        emit_metric("daily_dispatch", (self.clock() - started) * 1000, outcome="error")
                        print(f"daily dispatch outcome=error error={error_code(error)} retry_in={int(delay)}", flush=True)
                        return "error"
                    raise
                finally:
                    transient_calc_cm.__exit__(None, None, None)
                    transient_calc_cm = None
                    transient_calc_conn = None
            elif hasattr(worker, "_scoped_calc_conn"):
                with worker._scoped_calc_conn() as calc_conn:
                    reasons = self.due_check(
                        worker.conn,
                        calc_conn,
                        worker.clock(),
                        **due_kwargs,
                    )
            else:
                reasons = self.due_check(
                    worker.conn,
                    worker.calc_conn,
                    worker.clock(),
                    **due_kwargs,
                )
            self._last_check = self.clock()
            self._last_version = cur_version
            self._last_day = cur_day
            if not reasons:
                self._backoff = self._initial_backoff
                self._next_retry = float("-inf")
                return "idle"
            active = self.active_tasks()
            if active:
                self._backoff = self._initial_backoff
                self._next_retry = float("-inf")
                emit_metric("daily_dispatch", (self.clock() - started) * 1000, outcome="already_running")
                print(f"daily dispatch outcome=already_running family={self.family} tasks={len(active)}", flush=True)
                return "already_running"
            base_req = {
                "cluster": self.cluster,
                "taskDefinition": self.task_definition,
                "count": 1,
                "startedBy": self.started_by,
                "networkConfiguration": {
                    "awsvpcConfiguration": {
                        "subnets": list(self.subnets),
                        "securityGroups": list(self.security_groups),
                        "assignPublicIp": "ENABLED",
                    }
                },
            }
            if self.capacity_provider == "FARGATE_SPOT":
                try:
                    resp = self._ecs().run_task(
                        **base_req,
                        capacityProviderStrategy=[{"capacityProvider": "FARGATE_SPOT", "weight": 1}],
                    )
                except Exception:
                    resp = {}
                if resp.get("failures") or not resp.get("tasks"):
                    # Immediate same-tick fallback to on-demand FARGATE when Spot capacity is unavailable or errors.
                    resp = self._ecs().run_task(**base_req, launchType="FARGATE")
            else:
                resp = self._ecs().run_task(**base_req, launchType="FARGATE")
            failures = resp.get("failures") or []
            tasks = resp.get("tasks") or []
            if failures or not tasks:
                reason = (failures[0].get("reason") if failures and isinstance(failures[0], dict) else "NO_TASK") or "NO_TASK"
                delay = self._backoff
                self._next_retry = self.clock() + delay
                self._backoff = min(delay * 2, self._max_backoff)
                emit_metric("daily_dispatch", (self.clock() - started) * 1000, outcome="error")
                print(f"daily dispatch outcome=error reason={reason} retry_in={int(delay)}", flush=True)
                return "error"
            self._backoff = self._initial_backoff
            self._next_retry = float("-inf")
            arn = tasks[0].get("taskArn", "?")
            emit_metric("daily_dispatch", (self.clock() - started) * 1000, outcome="launched")
            print(f"daily dispatch outcome=launched task={arn} reasons={','.join(reasons)}", flush=True)
            return "launched"
        except psycopg.OperationalError:
            raise
        except Exception as error:
            delay = self._backoff
            self._last_check = self.clock()
            self._next_retry = self.clock() + delay
            self._backoff = min(delay * 2, self._max_backoff)
            emit_metric("daily_dispatch", (self.clock() - started) * 1000, outcome="error")
            print(f"daily dispatch outcome=error error={error_code(error)} retry_in={int(delay)}", flush=True)
            return "error"


def side_loop(worker, *, stop, daily_every=SIDE_DAILY_EVERY, media_every=SIDE_MEDIA_EVERY, idle_max=SIDE_IDLE_MAX, sleep=time.sleep, clock=time.monotonic, recycle=None):
    """The side work of a worker, until `stop`: the daily pass and the image copies, each
    on its rhythm. Skips unchanged idle checks up to `idle_max` when ops.version_total()
    and UTC date have not moved (#165). Calls optional `recycle()` after each daily pass so
    long-lived side-work backends release heap/relcache memory on db.t4g.medium (PERF-WRK-5).
    Ends with psycopg.OperationalError when the DB is lost."""
    last_daily = last_media = float("-inf")
    last_version = None
    last_day = None
    while not stop():
        if worker.conn.closed or worker.calc_conn.closed:
            raise psycopg.OperationalError("connection lost")
        tick = clock()
        elapsed_daily = tick - last_daily
        if elapsed_daily >= daily_every:
            cur_version = _db_version_token(worker.conn)
            now_utc = worker.clock() if hasattr(worker, "clock") else None
            if now_utc is None:
                cur_day = None
            elif getattr(worker, "schedule_windows", False):
                cur_day = (now_utc.date(), schedule.window_signature(now_utc))
            else:
                cur_day = now_utc.date()
            unchanged = (
                cur_version is not None
                and cur_version == last_version
                and cur_day == last_day
                and elapsed_daily < idle_max
            )
            if not unchanged:
                try:
                    worker.daily(stop=stop)
                except TypeError:
                    worker.daily()
                last_daily = clock()  # counted from the end, as the planning round
                last_version = cur_version
                last_day = cur_day
                if recycle is not None and not stop():
                    recycle()
        if tick - last_media >= media_every:
            worker.mirror()
            last_media = tick
        sleep(1)


def media_loop(worker, *, stop, media_every=SIDE_MEDIA_EVERY, sleep=time.sleep, clock=time.monotonic):
    """Dedicated lightweight image-mirroring & highlights loop for --side-work ecs (W11-11).

    Keeps sequential external HTTP work (image downloads + YouTube/broadcaster highlight polling)
    completely off the collector loop without opening calc_conn or running heavy daily computation.
    Ends with psycopg.OperationalError when the DB is lost.
    """
    last_media = float("-inf")
    while not stop():
        if worker.conn.closed:
            raise psycopg.OperationalError("connection lost")
        tick = clock()
        if tick - last_media >= media_every:
            worker.mirror()
            if hasattr(worker, "match_highlights") and not stop():
                worker.match_highlights(stop=stop)
            last_media = clock()
        sleep(1)


def calc_loop(worker, *, stop, every=CALC_EVERY, sleep=time.sleep, clock=time.monotonic):
    """Dedicated lightweight aggregate & cohort calculator process (#159, PERF-WRK-3/4)."""
    last_calc = float("-inf")
    try:
        while not stop():
            if worker.calc_conn.closed:
                raise psycopg.OperationalError("connection lost")
            tick = clock()
            if tick - last_calc >= every:
                try:
                    done = worker.calculate(defer_rollups=True, clock=clock)
                except TypeError:
                    done = worker.calculate()
                last_calc = clock()
                if done:
                    continue
            sleep(1)
    finally:
        if hasattr(worker, "calc_conn") and not getattr(worker.calc_conn, "closed", True):
            try:
                calculator.flush_deferred_rollups(worker.calc_conn, getattr(worker, "_deferred_rollups", None), now=clock(), force=True)
            except Exception as error:
                print(f"calculator flush error={error_code(error)}", flush=True)


def keep_running(session, *, stop, sleep=time.sleep, clock=time.monotonic):
    """Call session() until it ends by itself; True when it did.

    session() opens its own connections and runs a worker on them. A database that
    restarts (recovery, resize, maintenance) ends it with psycopg.OperationalError: it is
    started again on new connections, after 5 s then up to 60 s. A session that held
    HEALTHY_AFTER seconds starts the count again; the task gives up (False) when the
    database stayed away RECONNECT_FOR seconds, or when it is asked to stop.
    """
    lost_at, wait = None, RECONNECT_WAIT[0]
    while True:
        began = clock()
        try:
            session()
            return True
        except psycopg.OperationalError as error:
            now = clock()
            if now - began >= HEALTHY_AFTER:
                lost_at, wait = None, RECONNECT_WAIT[0]
            lost_at = now if lost_at is None else lost_at
            if stop():
                return False
            if now - lost_at >= RECONNECT_FOR:
                print(f"database lost error={safe_code(error)} outcome=gave_up", flush=True)
                return False
            print(f"database lost error={safe_code(error)} retry_in={wait}", flush=True)
            until = now + wait
            while clock() < until and not stop():
                sleep(1)
            wait = min(wait * 2, RECONNECT_WAIT[1])


REPORT_QUERIES = (
    (
        "Watches",
        ("State", "Matches"),
        "SELECT state::text, count(*) FROM ops.match_watch GROUP BY 1 ORDER BY 1",
    ),
    (
        "Jobs",
        ("Lane", "Family", "State", "Jobs"),
        "SELECT lane::text, family::text, state::text, count(*) FROM ops.fetch_jobs GROUP BY 1,2,3 ORDER BY 1,2,3",
    ),
    (
        "PitchAPI attempts",
        ("Family", "HTTP", "Error", "Attempts", "Mean ms", "P95 ms"),
        "SELECT family::text, http_status, coalesce(error_code,''), count(*), round(avg(duration_ms)), round(percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms)::numeric) FROM ops.fetch_log GROUP BY 1,2,3 ORDER BY 1,2,3",
    ),
    (
        "Controlled failures",
        ("Family", "Code", "Count"),
        "SELECT family::text, error_code, count(*) FROM ops.parse_failures GROUP BY 1,2 ORDER BY 1,2",
    ),
    (
        "Unknown provider fields (paths only)",
        ("Family", "Path", "Count"),
        "SELECT family::text, field_path, occurrences FROM ops.unknown_fields ORDER BY 1,2",
    ),
    (
        "Rows",
        ("Table", "Rows"),
        """SELECT t, n FROM (VALUES
             ('core.competitions', (SELECT count(*) FROM core.competitions)),
             ('core.competition_seasons', (SELECT count(*) FROM core.competition_seasons)),
             ('core.matches', (SELECT count(*) FROM core.matches)),
             ('core.teams', (SELECT count(*) FROM core.teams)),
             ('core.players', (SELECT count(*) FROM core.players)),
             ('agg.player_season_stats', (SELECT count(*) FROM agg.player_season_stats)),
             ('agg.team_season_stats', (SELECT count(*) FROM agg.team_season_stats)),
             ('agg.standings', (SELECT count(*) FROM agg.standings)),
             ('agg.cohorts', (SELECT count(*) FROM agg.cohorts)),
             ('agg.team_percentiles', (SELECT count(*) FROM agg.team_percentiles)),
             ('agg.player_percentiles', (SELECT count(*) FROM agg.player_percentiles)),
             ('agg.team_index', (SELECT count(*) FROM agg.team_index)),
             ('agg.player_role_scores', (SELECT count(*) FROM agg.player_role_scores)),
             ('agg.team_levels', (SELECT count(*) FROM agg.team_levels)),
             ('ops.dirty_scopes', (SELECT count(*) FROM ops.dirty_scopes)),
             ('ops.data_warnings', (SELECT count(*) FROM ops.data_warnings)),
             ('api.match_list', (SELECT count(*) FROM api.match_list)),
             ('api.standings', (SELECT count(*) FROM api.standings))
           ) AS r(t, n)""",
    ),
)


def report(worker, path, *, jobs, seconds):
    """Measurements only: counts, codes, field paths and timings, never provider values."""
    lines = [
        "# Vega worker loop",
        "",
        f"UTC: {datetime.now(timezone.utc).isoformat()}",
        f"Lanes: {', '.join(worker.lanes)}",
        f"Jobs run: {jobs}",
        f"HTTP attempts: {worker.client.requests}",
        f"Wall seconds: {seconds:.1f}",
        "",
        "| Family | Outcome | Jobs |",
        "|---|---|---:|",
        *(f"| {f} | {o} | {n} |" for (f, o), n in sorted(worker.results.items())),
    ]
    for title, header, query in REPORT_QUERIES:
        lines += ["", "## " + title, "", "| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
        lines += ["| " + " | ".join("" if v is None else str(v) for v in row) + " |" for row in worker.conn.execute(query)]
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lanes", default=",".join(DEFAULT_LANES))
    parser.add_argument("--until-idle", action="store_true", help="exit once every lane is empty")
    parser.add_argument("--max-jobs", type=int)
    parser.add_argument("--interval", type=float, default=0.5, help="minimum seconds between PitchAPI calls")
    parser.add_argument("--max-requests", type=int, help="PitchAPI attempts allowed, retries included (a bounded run: the pilot); default none")
    parser.add_argument("--migrate", action="store_true")
    parser.add_argument("--report", help="write a measurements-only Markdown report")
    parser.add_argument("--cohort-delay", type=int, default=600, help="seconds a changed cohort waits before recalculation")
    parser.add_argument("--backfill-from", type=int, default=2021, help="first season (start year) of the backfill")
    parser.add_argument("--backfill-to", type=int, help="last season (start year) of the backfill; default the current one")
    parser.add_argument("--backfill-competitions", help="comma-separated PitchAPI league ids; default every league")
    parser.add_argument(
        "--side-work",
        choices=("inline", "process", "only", "once", "ecs", "media", "off"),
        default="inline",
        help="the daily pass and the image copies: in the loop (inline), in a child process (process), "
        "only the side loop (only), one advisory-locked heavy daily pass then exit (once), "
        "dispatch heavy daily pass to ECS on demand with media in a child process (ecs), "
        "only the image mirroring loop (media), or disabled (off)",
    )
    parser.add_argument(
        "--calc-work",
        choices=("inline", "process", "only", "off"),
        default="inline",
        help="aggregate & cohort calculation (#159): inline, dedicated child process (process/only), or disabled (off, backfill)",
    )
    parser.add_argument(
        "--transfermarkt",
        choices=("off", "process", "only"),
        default="off",
        help="the Transfermarkt reader (vega/transfermarkt.py): off, in a child process this one starts and watches (process), "
        "or nothing else (only: what the child runs)",
    )
    parser.add_argument(
        "--schedule-windows",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="gate heavy daily work and regional round/projection passes to local ~03:00 night windows "
        "(default: VEGA_SCHEDULE_WINDOWS env var)",
    )
    args = parser.parse_args(argv)
    schedule_windows = schedule.enabled_from_env() if args.schedule_windows is None else bool(args.schedule_windows)
    if args.transfermarkt != "off" and (args.lanes == "backfill" or args.until_idle or args.max_jobs is not None or args.report or args.side_work in ("only", "once", "media") or args.calc_work == "only"):
        parser.error("--transfermarkt process/only is for the long-running worker")
    if args.side_work in ("process", "only", "ecs", "media") and (args.lanes == "backfill" or args.until_idle or args.max_jobs is not None or args.report or args.calc_work == "only"):
        parser.error(f"--side-work {args.side_work} is for the long-running worker")
    if args.side_work == "once" and (args.lanes == "backfill" or args.until_idle or args.max_jobs is not None or args.report or args.calc_work in ("process", "only") or args.transfermarkt != "off"):
        parser.error("--side-work once runs a single heavy daily pass alone")
    if args.calc_work in ("process", "only") and (args.lanes == "backfill" or args.until_idle or args.max_jobs is not None or args.report or args.side_work in ("only", "once", "media")):
        parser.error("--calc-work process/only is for the long-running worker")
    if args.max_requests is not None and args.max_requests < 1:
        parser.error("--max-requests must be 1 or more")
    dsn, key = os.environ.get("V2_DATABASE_URL"), os.environ.get("PITCHAPI_API_KEY")
    if not dsn or (args.side_work not in ("once", "media") and not key):
        print("V2_DATABASE_URL and PITCHAPI_API_KEY are required", file=sys.stderr)
        return 2
    dispatcher = None
    if args.side_work == "ecs":
        daily_cluster = (os.environ.get("VEGA_DAILY_CLUSTER") or "").strip()
        daily_taskdef = (os.environ.get("VEGA_DAILY_TASK_DEFINITION") or "").strip()
        daily_subnets = tuple(s.strip() for s in (os.environ.get("VEGA_DAILY_SUBNETS") or "").split(",") if s.strip())
        daily_sgs = tuple(s.strip() for s in (os.environ.get("VEGA_DAILY_SECURITY_GROUPS") or "").split(",") if s.strip())
        missing = [
            name
            for name, val in (
                ("VEGA_DAILY_CLUSTER", daily_cluster),
                ("VEGA_DAILY_TASK_DEFINITION", daily_taskdef),
                ("VEGA_DAILY_SUBNETS", daily_subnets),
                ("VEGA_DAILY_SECURITY_GROUPS", daily_sgs),
            )
            if not val
        ]
        if missing:
            print(f"--side-work ecs requires {', '.join(missing)}", file=sys.stderr)
            return 2
        dispatcher = EcsDailyDispatcher(
            cluster=daily_cluster,
            task_definition=daily_taskdef,
            subnets=daily_subnets,
            security_groups=daily_sgs,
            schedule_windows=schedule_windows,
            capacity_provider=(os.environ.get("VEGA_DAILY_CAPACITY_PROVIDER") or "").strip() or None,
        )
    calc_dsn = os.environ.get("V2_CALC_DATABASE_URL")
    bucket = os.environ.get("V2_MEDIA_BUCKET")
    webhook_table = os.environ.get("V2_WEBHOOK_TABLE", "").strip()
    stopping = []
    signal.signal(signal.SIGTERM, lambda *_: stopping.append(True))
    client = PitchClient(key, interval=args.interval, max_requests=args.max_requests, stop=lambda: bool(stopping)) if key else None
    results, state = Counter(), {"done": 0, "migrate": args.migrate, "pending_rollups": {}}
    started = time.monotonic()
    side = None
    media_proc = None
    if args.side_work == "process":
        # The child is this module again, with this process's environment (its connections are its own).
        side_cmd = [sys.executable, "-m", "vega.worker", "--side-work", "only", "--cohort-delay", str(args.cohort_delay)]
        if args.schedule_windows is True:
            side_cmd.append("--schedule-windows")
        elif args.schedule_windows is False:
            side_cmd.append("--no-schedule-windows")
        side = SideProcess(side_cmd)
    elif args.side_work == "ecs":
        # Keep sequential external HTTP work (image downloads + match highlight polling) off the
        # collector thread (W11-11): dedicated lightweight child on 1 collect conn.
        media_proc = SideProcess([sys.executable, "-m", "vega.worker", "--side-work", "media"], name="media")
    elif args.side_work in ("only", "media"):
        print(f"side work oom_victim={prefer_as_oom_victim()}", flush=True)
    calc = None
    if args.calc_work == "process":
        # Lightweight 4th child process for calculate(): never OOM-prioritized and never blocked behind 1h daily() (#159).
        calc = SideProcess(
            [sys.executable, "-m", "vega.worker", "--calc-work", "only", "--cohort-delay", str(args.cohort_delay)],
            retry_after=30,
            name="calc",
        )
    reader = None
    if args.transfermarkt == "process":
        # The reader waits a second or more between its requests and pauses for hours when it
        # is refused: a process of its own, so neither ever holds the collection or the daily pass.
        reader = SideProcess([sys.executable, "-m", "vega.worker", "--transfermarkt", "only"], retry_after=300, name="transfermarkt")

    def session():
        calc_only = args.calc_work == "only" and bool(calc_dsn)
        media_only = args.side_work == "media"
        # PN-96: When WorkerTask runs with --side-work ecs --calc-work process, the dedicated calc child
        # holds the persistent vega_v2_calc slot; parent uses transient _scoped_calc_conn() instead so
        # WorkerTask consumes 1 calc slot instead of 2 (leaving headroom under CONNECTION LIMIT 4).
        ecs_calc_child = args.side_work == "ecs" and args.calc_work == "process"
        # F11: BackfillTask (--lanes backfill --calc-work off) and --calc-work off --side-work off never write agg.*,
        # so NEVER open V2_CALC_DATABASE_URL (preserves vega_v2_calc's tight 4-connection limit).
        # DailyTask (--side-work once --calc-work off) DOES still need calc_conn for daily() agg writes once locked.
        needs_calc = (
            bool(calc_dsn)
            and not calc_only
            and not media_only
            and not ecs_calc_child
            and not (args.calc_work == "off" and (args.lanes == "backfill" or args.side_work == "off"))
        )
        conns = [connect(calc_dsn if calc_only else dsn)]
        worker = None
        daily_lock_held = False
        try:
            if state["migrate"]:
                migrate(conns[0])
                state["migrate"] = False
            if args.transfermarkt == "only":
                from . import transfermarkt

                transfermarkt.run(conns[0], stop=lambda: bool(stopping))
                return
            if args.side_work == "once":
                # Acquire the non-blocking advisory lock BEFORE opening calc_conn so duplicate DailyTasks
                # never consume the tighter calc connection limit (4) (W11-1).
                if not try_acquire_daily_lock(conns[0]):
                    emit_metric("daily_once", 0, outcome="skipped_locked")
                    print("daily once skipped=locked", flush=True)
                    return
                daily_lock_held = True
            if needs_calc:
                conns.append(connect(calc_dsn))
            if client is not None and args.side_work not in ("only", "once", "media") and args.calc_work != "only":
                client._pacer = DbPacer(conns[0], bucket="pitchapi")
            worker = Worker(
                Store(conns[0]),
                client,
                lanes=tuple(x for x in args.lanes.split(",") if x),
                cohort_delay=args.cohort_delay,
                calc_conn=conns[0] if (calc_only or media_only) else (conns[1] if needs_calc else None),
                calc_dsn=calc_dsn if ecs_calc_child else None,
                deferred_rollups=state["pending_rollups"],
                source_get=(
                    None
                    if args.lanes == "backfill" or args.calc_work == "only"
                    else __import__("vega.sources.http", fromlist=["json_getter"]).json_getter(
                        interval=0.25, retries=1, timeout=10
                    )
                    if media_only
                    else __import__("vega.sources.http", fromlist=["json_getter"]).json_getter()
                ),
                backfill=(
                    {"first_season": args.backfill_from, "last_season": args.backfill_to,
                     "competitions": args.backfill_competitions.split(",") if args.backfill_competitions else None}
                    if args.lanes == "backfill"
                    else None
                ),
                schedule_windows=schedule_windows,
                webhook_queue=(
                    webhooks.DynamoWebhookQueue(webhook_table)
                    if webhook_table and args.lanes != "backfill" and args.side_work not in ("only", "once", "media") and args.calc_work != "only"
                    else None
                ),
            )
            if bucket and args.lanes != "backfill" and side is None and args.calc_work != "only" and args.side_work not in ("once", "ecs"):
                worker.media_io = (media.downloader(), media.s3_writer(bucket))
            if media_only:
                media_loop(worker, stop=lambda: bool(stopping))
                return
            if args.side_work == "once":
                daily_lock_held = False  # run_daily_once owns releasing the lock in its finally block
                run_daily_once(worker, stop=lambda: bool(stopping), lock_held=True)
                return
            if args.side_work == "only":
                def _recycle_side_conns():
                    for old in list(conns):
                        try:
                            old.close()
                        except psycopg.Error:
                            pass
                    conns.clear()
                    conns.append(connect(dsn))
                    if calc_dsn:
                        conns.append(connect(calc_dsn))
                    worker.store.conn = conns[0]
                    worker.conn = conns[0]
                    worker.calc_conn = conns[1] if calc_dsn else conns[0]

                side_loop(worker, stop=lambda: bool(stopping), recycle=_recycle_side_conns)
                return
            if args.calc_work == "only":
                calc_loop(worker, stop=lambda: bool(stopping))
                return
            worker.side_process = side
            worker.side_enabled = args.side_work != "off"
            worker.media_process = media_proc
            worker.daily_dispatcher = dispatcher
            worker.calc_process = calc
            worker.calc_enabled = args.calc_work != "off"
            worker.reader_process = reader
            left = None if args.max_jobs is None else args.max_jobs - state["done"]
            worker.run(max_jobs=left, until_idle=args.until_idle, stop=lambda: bool(stopping))
            if args.report:
                report(worker, args.report, jobs=state["done"] + worker.done, seconds=time.monotonic() - started)
        finally:
            if daily_lock_held and conns:
                release_daily_lock(conns[0])
            if client is not None:
                client._pacer = None
            if worker is not None:
                results.update(worker.results)
                state["done"] += worker.done
            for conn in conns:
                try:
                    conn.close()
                except psycopg.Error:
                    pass

    try:
        ended = keep_running(session, stop=lambda: bool(stopping))
    finally:
        _stop_children((side, media_proc, calc, reader), wait=10)
        if client is not None:
            client.close()
    for (family, outcome), count in sorted(results.items()):
        print(f"family={family} outcome={outcome} count={count}", flush=True)
    print(f"jobs={state['done']}", flush=True)
    return 0 if ended or stopping else 1


if __name__ == "__main__":
    sys.exit(main())
