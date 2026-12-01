"""The hand-over to core (doc "Live", steps after the final whistle).

1. At the whistle in the live feed the state turns `finished`: the site shows a
   provisional result.
2. The site moves from live to core family by family (score, events, stats) as soon as
   core has each one: the live state carries the families core already has.
3. On a difference between the live feed and core (score, scorer), core wins and the
   difference goes to ops.live_discrepancies; the live data itself is not kept.
4. The live data is deleted 24 h after core is complete, and 72 h after the match at the
   latest when a family never arrives (reads filter on expires_at).
"""

import contextlib
from datetime import timedelta
import hashlib
import json

from .model import GOAL_TYPES

KEEP_AFTER_CORE = timedelta(hours=24)
KEEP_AT_MOST = timedelta(hours=72)
SETTLED_STATUSES = frozenset(("abandoned", "postponed", "cancelled", "canceled", "awarded"))
HANDOFF_LOCK_NS = 92011


def _tx_context(conn):
    if hasattr(conn, "transaction"):
        return conn.transaction()
    if hasattr(conn, "__enter__") and hasattr(conn, "__exit__"):
        return conn
    return contextlib.nullcontext()


def _is_postgres_conn(conn):
    return getattr(conn, "pgconn", None) is not None


def _read_core_snapshot(conn, match_id):
    if _is_postgres_conn(conn):
        # Claude R4 P2-4: read match status/score/coverage AND ordered non-shootout goals in ONE single SQL statement
        # so score and goals ALWAYS come from the exact same MVCC snapshot under READ COMMITTED after pg_advisory_xact_lock!
        row = conn.execute(
            """SELECT m.status::text, m.home_score, m.away_score, mc.events::text, mc.team_stats::text,
                      m.season_id, m.revision, m.home_penalty_score, m.away_penalty_score,
                      CASE WHEN mc.events::text = 'ok' THEN COALESCE(
                        (SELECT json_agg(
                                  json_build_array(e.team_id, e.minute, e.player_id)
                                  ORDER BY coalesce(e.minute, 999), coalesce(e.minute_added, 0), e.seq
                                )
                         FROM core.match_events e
                         WHERE e.season_id = m.season_id AND e.match_id = m.id
                           AND e.event_type = 'goal'
                           AND (e.period IS NULL OR e.period <> 'penalties')),
                        '[]'::json
                      ) ELSE '[]'::json END AS goals_json
               FROM core.matches m
               LEFT JOIN core.match_coverage mc ON mc.season_id = m.season_id AND mc.match_id = m.id
               WHERE m.id = %s""",
            (match_id,),
        ).fetchone()
        if row is None:
            return None
        status, home_score, away_score, events, stats, season, core_rev, home_pen, away_pen, goals_json = row
        raw_goals = json.loads(goals_json) if isinstance(goals_json, str) else (goals_json or [])
        goals = [tuple(g) for g in raw_goals]
    else:
        row = conn.execute(
            """SELECT m.status::text, m.home_score, m.away_score, mc.events::text, mc.team_stats::text,
                      m.season_id, m.revision, m.home_penalty_score, m.away_penalty_score
               FROM core.matches m
               LEFT JOIN core.match_coverage mc ON mc.season_id = m.season_id AND mc.match_id = m.id
               WHERE m.id = %s""",
            (match_id,),
        ).fetchone()
        if row is None:
            return None
        status, home_score, away_score, events, stats, season, core_rev, home_pen, away_pen = row
        goals = []
        if events == "ok":
            goals = conn.execute(
                """SELECT e.team_id, e.minute, e.player_id
                   FROM core.match_events e
                   WHERE e.season_id = %s AND e.match_id = %s
                     AND e.event_type = 'goal'
                     AND (e.period IS NULL OR e.period <> 'penalties')
                   ORDER BY coalesce(e.minute, 999), coalesce(e.minute_added, 0), e.seq""",
                (season, match_id),
            ).fetchall()
    penalty_score = (home_pen, away_pen) if (home_pen is not None or away_pen is not None) else None
    return {
        "status": status,
        "score": (home_score, away_score) if status == "finished" and home_score is not None and away_score is not None else None,
        "events": events == "ok",
        "stats": stats == "ok",
        "events_status": events,
        "stats_status": stats,
        "goals": goals,
        "core_revision": core_rev,
        "penalty_score": penalty_score,
    }


def _require_idle_connection(conn):
    info = getattr(conn, "info", None)
    if info is not None:
        tx_status = getattr(info, "transaction_status", None)
        if tx_status is not None and tx_status != 0:
            raise RuntimeError("HANDOFF_REQUIRES_IDLE_CONNECTION")


def core_view(conn, match_id):
    """Coherent REPEATABLE READ snapshot of core state for match_id: final score, coverage,
    revision, penalty shootout score, and non-shootout goals as (team_id, minute, player_id)."""
    _require_idle_connection(conn)
    info = getattr(conn, "info", None)
    idle = info is not None and getattr(info, "transaction_status", None) == 0
    if idle and hasattr(conn, "transaction"):
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            return _read_core_snapshot(conn, match_id)
    return _read_core_snapshot(conn, match_id)


def families(view):
    """The families the site reads from core now (in FAMILIES order; strictly 'ok' only)."""
    if view is None:
        return []
    return [f for f, ok in (("score", view["score"] is not None), ("events", view["events"]), ("stats", view["stats"])) if ok]


def is_settled(view, state_status=None):
    """Whether core handoff is complete enough to stop keeping the live ingestor alive (#170).

    Separates display handoff (`families`, strictly 'ok' so frontend never switches to empty core)
    from task completion (`core_complete_at`, accepting 'unavailable' families and abandoned/awarded matches).
    """
    if view is not None:
        if view.get("status") in SETTLED_STATUSES:
            return True
        if (
            view["score"] is not None
            and view.get("events_status") in ("ok", "unavailable")
            and view.get("stats_status") in ("ok", "unavailable")
        ):
            return True
    if state_status in SETTLED_STATUSES and (view is None or view.get("status") in SETTLED_STATUSES):
        return True
    return False


def _goal_sort_key(event):
    minute = event.get("minute")
    return (
        minute if minute is not None else 999,
        event.get("minute_added") or 0,
        event.get("seq", 0),
    )


def discrepancies(state, events, view, public=None, *, log=None):
    """[(field, live value, final value)] where the live feed and core disagree.

    Cancelled goals and shootout kicks (`period == "penalties"`) are excluded; live goals are
    sorted chronologically before comparison. Opta shootout rows stored under non-`penalties`
    periods are guarded safely.
    """
    public = public or {}
    out = []
    if view is None:
        return out
    if (
        view["score"] is not None
        and state.get("home_score") is not None
        and state.get("away_score") is not None
    ):
        live = f"{state['home_score']}-{state['away_score']}"
        final = f"{view['score'][0]}-{view['score'][1]}"
        if live != final:
            out.append(("score", live, final))
    if view["events"]:
        # Opta shootout guard (panna/ingest.py assigns first_half/second_half to shootout kicks):
        # if penalty_score is set and core goal rows exceed regulation/ET score sum, skip ambiguous goal comparison.
        if (
            view.get("penalty_score") is not None
            and view.get("score") is not None
            and len(view["goals"]) > (view["score"][0] + view["score"][1])
        ):
            if log:
                log(f"live match={state.get('match')} outcome=goal_comparison_skipped_shootout_ambiguous")
            return out
        live_goals = sorted(
            (
                e
                for e in events
                if e.get("event_type") in GOAL_TYPES
                and not e.get("is_cancelled")
                and e.get("period") != "penalties"
            ),
            key=_goal_sort_key,
        )
        if len(live_goals) != len(view["goals"]):
            out.append(("goals", str(len(live_goals)), str(len(view["goals"]))))
        else:
            for n, (live, (team, minute, player_id)) in enumerate(zip(live_goals, view["goals"]), 1):
                final_team = public.get(("team", team))
                if live.get("team_id") and final_team and live["team_id"] != final_team:
                    out.append((f"goal:{n}:team", live["team_id"], final_team))
                final_player = public.get(("player", player_id))
                if live.get("player_id") and final_player and live["player_id"] != final_player:
                    out.append((f"goal:{n}:scorer", live["player_id"], final_player))
    return out


def compute_check_key(state_revision, view, fams):
    if view is None:
        return None
    sig_src = json.dumps(
        {
            "rev": state_revision,
            "core_rev": view.get("core_revision"),
            "status": view.get("status"),
            "score": view.get("score"),
            "pen": view.get("penalty_score"),
            "fams": fams,
            "goals": view.get("goals", []),
        },
        separators=(",", ":"),
    ).encode("utf-8")
    return f"{state_revision}:{view.get('core_revision')}:{','.join(fams)}:{hashlib.sha256(sig_src).hexdigest()[:12]}"


def _apply_discrepancies_tx(conn, match_id, provider, found, now):
    fields = [field for field, _, _ in found]
    for field, live, final in found:
        conn.execute(
            """INSERT INTO ops.live_discrepancies(match_id, provider, field, live_value, final_value, detected_at)
               VALUES (%s,%s,%s,%s,%s,%s)
               ON CONFLICT (match_id, provider, field) DO UPDATE SET live_value=EXCLUDED.live_value,
                 final_value=EXCLUDED.final_value, detected_at=EXCLUDED.detected_at""",
            (match_id, provider, field, live, final, now),
        )
    if fields:
        conn.execute(
            "DELETE FROM ops.live_discrepancies WHERE match_id = %s AND provider = %s AND NOT (field = ANY(%s::text[]))",
            (match_id, provider, fields),
        )
    else:
        conn.execute(
            "DELETE FROM ops.live_discrepancies WHERE match_id = %s AND provider = %s",
            (match_id, provider),
        )


def reconcile_discrepancies(conn, match_id, provider, found, now):
    """Atomically upsert current discrepancies and delete obsolete fields resolved by later core edits."""
    _require_idle_connection(conn)
    with _tx_context(conn):
        _apply_discrepancies_tx(conn, match_id, provider, found, now)


def reconcile_locked(
    conn,
    match_id,
    provider,
    state,
    events,
    now,
    *,
    verify_owner=None,
    public_resolver=None,
    log=None,
):
    """Serialized per-match handoff reconciliation (Astra P1-10).

    Acquires a per-match PostgreSQL advisory transaction lock (`pg_advisory_xact_lock`),
    verifies live ownership BEFORE reading core, reads core + computes discrepancies from that
    serialized view, re-verifies ownership IMMEDIATELY before mutating `ops.live_discrepancies`
    (blocking superseded owners even when `found == []`), and commits atomically.
    """
    _require_idle_connection(conn)
    with _tx_context(conn):
        if _is_postgres_conn(conn):
            conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (HANDOFF_LOCK_NS, int(match_id)))
        if verify_owner is not None:
            verify_owner()
        view = _read_core_snapshot(conn, match_id)
        fams = families(view)
        settled = is_settled(view, state.get("status"))
        should_complete = settled and not state.get("core_complete_at")
        check_key = compute_check_key(state.get("revision", 0), view, fams)
        need_discrepancy_check = (
            view is not None
            and check_key != state.get("discrepancy_checked_key")
            and not state.get("forced_finish")
            and (fams != state.get("core_families") or should_complete or state.get("discrepancy_checked_key") is not None)
        )
        if need_discrepancy_check:
            public = public_resolver(conn, view) if public_resolver is not None else {}
            found = discrepancies(state, events, view, public, log=log)
            if verify_owner is not None:
                verify_owner()
            _apply_discrepancies_tx(conn, match_id, provider, found, now)
        return view, fams, settled, should_complete, check_key, need_discrepancy_check


def record(conn, match_id, provider, found, now):
    with conn.transaction():
        for field, live, final in found:
            conn.execute(
                """INSERT INTO ops.live_discrepancies(match_id, provider, field, live_value, final_value, detected_at)
                   VALUES (%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (match_id, provider, field) DO UPDATE SET live_value=EXCLUDED.live_value,
                     final_value=EXCLUDED.final_value, detected_at=EXCLUDED.detected_at""",
                (match_id, provider, field, live, final, now),
            )


def expiry(kickoff_at, complete_at=None):
    """When the live data goes: 24 h after core is complete, 72 h after the match at most."""
    latest = kickoff_at + KEEP_AT_MOST
    return min(latest, complete_at + KEEP_AFTER_CORE) if complete_at else latest
