"""Chunked, idempotent repairs for GH #379 / VI-199:
1. Nullify Opta keeper-column pollution (goals_conceded, 0.0 xgot_faced/goals_prevented, 0 saves)
   on outfield rows in core.player_match_stats while preserving all real (starting, substitute,
   Opta-only quiet) and emergency goalkeepers, and enqueueing downstream agg.* recomputation.
2. Assign Opta-only summer qualifying matches in UEFA club competitions (UCL, UEL, UECL) to
   core.rounds(name='Qualifying', stage='qualifying') following universal fixture_ed / 92002
   lock ordering and 017_roles.sql collect/calc role separation, then refresh agg.standings
   (+ optional forecasts under the daily pass advisory lock).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import psycopg

from .. import calculator, forecast, models
from .reconcile import _in_transaction, _run_tx_with_retry


UEFA_PITCHAPI_KEYS = ("l_0bfbkO", "l_38d9HA", "l_2WZ2tt")
DAILY_LOCK_NAME = "vega_v2_daily_pass"

_OUTFIELD_POLLUTED_PREDICATE = """
  (
    s.goals_conceded IS NOT NULL
    OR s.xgot_faced IS NOT NULL
    OR s.goals_prevented IS NOT NULL
    OR s.saves IS NOT NULL
    OR s.saves_inside_box IS NOT NULL
    OR s.diving_saves IS NOT NULL
    OR s.high_claims IS NOT NULL
    OR s.punches IS NOT NULL
    OR s.sweeper_actions IS NOT NULL
    OR s.penalties_saved IS NOT NULL
    OR s.shootout_penalties_saved IS NOT NULL
  )
  AND coalesce(lp.position_id, -1) <> 11
  AND coalesce(s.position_id, -1) <> 11
  AND lower(coalesce(old.position, '')) <> 'goalkeeper'
  AND lower(coalesce(old.sub_position, '')) <> 'goalkeeper'
  AND NOT (
    coalesce(lp.position_id, s.position_id, -1) = 0
    AND NOT (
      (s.position_id IS NOT NULL AND s.position_id NOT IN (0, 11))
      OR (
        pl.position_id IS NOT NULL
        AND pl.position_id NOT IN (0, 11)
        AND s.saves IS NULL
        AND s.diving_saves IS NULL
        AND s.high_claims IS NULL
        AND s.punches IS NULL
        AND s.saves_inside_box IS NULL
        AND s.sweeper_actions IS NULL
      )
    )
  )
  AND NOT (
    coalesce(lp.position_id, s.position_id) IS NULL
    AND (
      coalesce(pl.position_id, -1) IN (0, 11)
      OR EXISTS (
        SELECT 1 FROM core.lineup_players lp2
        WHERE lp2.player_id = s.player_id AND lp2.position_id = 11
      )
      OR (
        s.saves IS NOT NULL
        AND (
          s.diving_saves IS NOT NULL
          OR s.high_claims IS NOT NULL
          OR s.punches IS NOT NULL
          OR s.saves_inside_box IS NOT NULL
          OR s.sweeper_actions IS NOT NULL
        )
      )
    )
  )
  AND coalesce(s.saves, 0) = 0
  AND coalesce(s.saves_inside_box, 0) = 0
  AND coalesce(s.diving_saves, 0) = 0
  AND coalesce(s.high_claims, 0) = 0
  AND coalesce(s.punches, 0) = 0
  AND coalesce(s.sweeper_actions, 0) = 0
  AND coalesce(s.penalties_saved, 0) = 0
  AND coalesce(s.shootout_penalties_saved, 0) = 0
  AND coalesce(s.xgot_faced, 0) = 0
  AND coalesce(s.goals_prevented, 0) = 0
  AND NOT EXISTS (
    SELECT 1 FROM core.shots sh
    WHERE sh.season_id = s.season_id
      AND sh.match_id = s.match_id
      AND sh.keeper_id = s.player_id
  )
"""


def _enqueue_dirty_editions(conn, edition_ids: set[int]) -> int:
    if not edition_ids:
        return 0
    ordered = sorted(edition_ids)
    conn.execute(
        """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
           SELECT 'competition_season'::ops.scope_kind, NULL::integer, NULL::integer, cs_id
           FROM unnest(%s::integer[]) AS t(cs_id)
           ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id)
           DO UPDATE SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
        (ordered,),
    )
    return len(ordered)


def _bump_resource_versions(conn, pairs: list[tuple[str, int]]) -> None:
    if not pairs:
        return
    ordered = sorted(set(pairs))
    conn.execute(
        """INSERT INTO ops.resource_versions(resource_kind, resource_id, published_at)
           SELECT k::ops.resource_kind, i, now()
           FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
           ON CONFLICT (resource_kind, resource_id) DO UPDATE
           SET version = ops.resource_versions.version + 1, published_at = now(), updated_at = now()""",
        ([k for k, _ in ordered], [i for _, i in ordered]),
    )


def repair_outfield_keeper_pollution(
    conn,
    *,
    calc_conn=None,
    apply: bool = False,
    refresh_agg: bool = False,
    chunk_matches: int = 1000,
    seasons: list[int] | None = None,
) -> dict:
    """Clean Opta keeper-column pollution from outfield rows in chunked PK-ordered transactions.

    Follows universal lock ordering (core.matches FOR NO KEY UPDATE -> player_match_stats FOR UPDATE
    in ascending PK order -> ops.dirty_scopes sorted by edition), touches core.matches.updated_at
    on mutated finished matches so worker.due_seasons refreshes historical level/power/grades, and
    optionally runs synchronous calculator.refresh_competition_season on calc_conn.
    """
    if chunk_matches < 1:
        raise ValueError(f"chunk_matches must be >= 1, got {chunk_matches}")

    if seasons is None:
        with conn.transaction():
            season_ids = [
                int(r[0])
                for r in conn.execute("SELECT id FROM core.seasons ORDER BY id").fetchall()
            ]
    else:
        season_ids = sorted({int(s) for s in seasons})

    candidate_rows = 0
    candidate_matches = 0
    updated_rows = 0
    chunks = 0
    dirty_editions: set[int] = set()
    per_season: dict[int, dict[str, int]] = {}

    for sid in season_ids:
        with conn.transaction():
            match_ids = [
                int(r[0])
                for r in conn.execute(
                    f"""SELECT DISTINCT s.match_id
                        FROM core.player_match_stats s
                        LEFT JOIN core.lineup_players lp
                          ON lp.season_id = s.season_id AND lp.match_id = s.match_id AND lp.player_id = s.player_id
                        LEFT JOIN core.opta_lineup_details old
                          ON old.season_id = s.season_id AND old.match_id = s.match_id AND old.player_id = s.player_id
                        LEFT JOIN core.players pl ON pl.id = s.player_id
                        WHERE s.season_id = %s AND {_OUTFIELD_POLLUTED_PREDICATE}
                        ORDER BY s.match_id""",
                    (sid,),
                ).fetchall()
            ]
        if not match_ids:
            continue
        candidate_matches += len(match_ids)
        s_cand = 0
        s_upd = 0
        for start in range(0, len(match_ids), chunk_matches):
            batch_mids = match_ids[start : start + chunk_matches]
            if not apply:
                with conn.transaction():
                    cnt = conn.execute(
                        f"""SELECT count(*)
                            FROM core.player_match_stats s
                            LEFT JOIN core.lineup_players lp
                              ON lp.season_id = s.season_id AND lp.match_id = s.match_id AND lp.player_id = s.player_id
                            LEFT JOIN core.opta_lineup_details old
                              ON old.season_id = s.season_id AND old.match_id = s.match_id AND old.player_id = s.player_id
                            LEFT JOIN core.players pl ON pl.id = s.player_id
                            WHERE s.season_id = %s AND s.match_id = ANY(%s)
                              AND {_OUTFIELD_POLLUTED_PREDICATE}""",
                        (sid, batch_mids),
                    ).fetchone()[0]
                s_cand += int(cnt)
                continue

            def _apply_chunk(sid_=sid, mids_=batch_mids):
                # Align lock order with store.save_family: lock core.matches in ascending id order first.
                conn.execute(
                    "SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                    (mids_,),
                )
                mutated = conn.execute(
                    f"""WITH targets AS (
                          SELECT s.season_id, s.match_id, s.player_id
                          FROM core.player_match_stats s
                          LEFT JOIN core.lineup_players lp
                            ON lp.season_id = s.season_id AND lp.match_id = s.match_id AND lp.player_id = s.player_id
                          LEFT JOIN core.opta_lineup_details old
                            ON old.season_id = s.season_id AND old.match_id = s.match_id AND old.player_id = s.player_id
                          LEFT JOIN core.players pl ON pl.id = s.player_id
                          WHERE s.season_id = %s AND s.match_id = ANY(%s)
                            AND {_OUTFIELD_POLLUTED_PREDICATE}
                          ORDER BY s.season_id, s.match_id, s.player_id
                          FOR UPDATE OF s
                        )
                        UPDATE core.player_match_stats s
                        SET saves = NULL,
                            saves_inside_box = NULL,
                            diving_saves = NULL,
                            high_claims = NULL,
                            punches = NULL,
                            sweeper_actions = NULL,
                            goals_conceded = NULL,
                            penalties_saved = NULL,
                            shootout_penalties_saved = NULL,
                            goals_prevented = NULL,
                            xgot_faced = NULL,
                            updated_at = now()
                        FROM targets t
                        WHERE s.season_id = t.season_id
                          AND s.match_id = t.match_id
                          AND s.player_id = t.player_id
                        RETURNING s.match_id""",
                    (sid_, mids_),
                ).fetchall()
                if not mutated:
                    return 0, set()
                mutated_mids = sorted({int(r[0]) for r in mutated})
                # Touch core.matches.updated_at (already locked in ascending id order) so worker.due_seasons
                # detects historical season changes for player_level / player_power / player_match_grades.
                eds = {
                    int(r[0])
                    for r in conn.execute(
                        """UPDATE core.matches
                           SET updated_at = now()
                           WHERE id = ANY(%s) AND status = 'finished'
                           RETURNING competition_season_id""",
                        (mutated_mids,),
                    ).fetchall()
                    if r[0] is not None
                }
                if eds:
                    _enqueue_dirty_editions(conn, eds)
                return len(mutated), eds

            rows_updated, chunk_eds = _run_tx_with_retry(
                conn, _apply_chunk, label=f"repair_outfield:{sid}:{start}",
            )
            s_cand += rows_updated
            s_upd += rows_updated
            dirty_editions.update(chunk_eds)
            chunks += 1
        candidate_rows += s_cand
        updated_rows += s_upd
        per_season[sid] = {"matches": len(match_ids), "candidate_rows": s_cand, "updated_rows": s_upd}

    refreshed_editions = 0
    if apply and refresh_agg and dirty_editions:
        agg = calc_conn if calc_conn is not None else conn
        for cs_id in sorted(dirty_editions):
            def _refresh_one(cs_=cs_id):
                agg.execute("SELECT pg_advisory_xact_lock(92002, %s)", (cs_,))
                dirty_row = agg.execute(
                    "SELECT id, revision FROM ops.dirty_scopes WHERE scope_kind = 'competition_season' AND competition_season_id = %s",
                    (cs_,),
                ).fetchone()
                calculator.refresh_competition_season(agg, cs_, _locked=True, defer_rollups=False)
                if agg.execute("SELECT to_regclass('ops.deferred_edition_rollups')").fetchone()[0]:
                    agg.execute("DELETE FROM ops.deferred_edition_rollups WHERE competition_season_id = %s", (cs_,))
                if dirty_row:
                    agg.execute(
                        "DELETE FROM ops.dirty_scopes WHERE id = %s AND revision = %s",
                        dirty_row,
                    )
                models.mark_cohorts(agg, cs_)
                _bump_resource_versions(agg, [("competition_season", cs_), ("home", 1)])

            _run_tx_with_retry(agg, _refresh_one, label=f"repair_outfield_agg:{cs_id}")
            refreshed_editions += 1

    return {
        "apply": apply,
        "candidate_matches": candidate_matches,
        "candidate_rows": candidate_rows,
        "updated_rows": updated_rows,
        "chunks": chunks,
        "dirty_editions_queued": len(dirty_editions),
        "refreshed_editions": refreshed_editions,
        "per_season": per_season,
    }


def repair_uefa_qualifying_rounds(
    conn,
    *,
    calc_conn=None,
    apply: bool = False,
    refresh_forecasts: bool = False,
    seasons: list[int] | None = None,
) -> dict:
    """Assign Opta-only summer qualifying matches in UCL/UEL/UECL to stage='qualifying' and refresh standings.

    Uses separate core (`conn`, under `fixture_ed:{cs}`) and agg (`calc_conn`, under `(92002, cs)`)
    transactions to preserve 017_roles.sql privilege isolation and prevent AB/BA deadlocks vs store.save_matches.
    """
    season_filter = ""
    params: list = [list(UEFA_PITCHAPI_KEYS)]
    if seasons is not None:
        season_filter = " AND cs.season_id = ANY(%s)"
        params.append(sorted({int(s) for s in seasons}))

    with conn.transaction():
        editions = conn.execute(
            f"""SELECT cs.id, cs.season_id, p.provider_key, c.name
                FROM core.competition_seasons cs
                JOIN core.competitions c ON c.id = cs.competition_id
                JOIN core.provider_ids p
                  ON p.entity_type = 'competition'
                 AND p.entity_id = cs.competition_id
                 AND p.provider = 'pitchapi'
                 AND p.is_current
                WHERE p.provider_key = ANY(%s)
                  AND cs.season_id >= 2021
                  AND cs.cup_key IS NULL
                  AND cs.archive_key IS NULL
                  {season_filter}
                ORDER BY cs.season_id, p.provider_key, cs.id""",
            params,
        ).fetchall()

    agg = calc_conn if calc_conn is not None else conn
    candidate_matches = 0
    updated_matches = 0
    touched_seasons: set[int] = set()
    details: list[dict] = []

    for cs_id, sid, pkey, cname in editions:
        cs_i, sid_i = int(cs_id), int(sid)
        with conn.transaction():
            targets = conn.execute(
                """SELECT m.id
                   FROM core.matches m
                   WHERE m.competition_season_id = %s
                     AND m.round_id IS NULL
                     AND m.match_date IS NOT NULL
                     AND m.match_date >= make_date(%s, 6, 1)
                     AND m.match_date < make_date(%s, 9, 5)
                     AND NOT EXISTS (
                       SELECT 1 FROM core.provider_ids pa
                       WHERE pa.entity_type = 'match'
                         AND pa.provider = 'pitchapi'
                         AND pa.is_current
                         AND pa.entity_id = m.id
                     )
                   ORDER BY m.id""",
                (cs_i, sid_i, sid_i),
            ).fetchall()
        mids = [int(r[0]) for r in targets]
        if not mids:
            continue
        candidate_matches += len(mids)
        upd = 0
        if apply:
            # Phase 1: core writes on conn under fixture_ed:{cs} lock -> core.matches FOR UPDATE -> core.rounds -> ops.dirty_scopes.
            def _apply_core(cs_=cs_i, sid_=sid_i):
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"fixture_ed:{cs_}",))
                locked_mids = [
                    int(r[0])
                    for r in conn.execute(
                        """SELECT m.id
                           FROM core.matches m
                           WHERE m.competition_season_id = %s
                             AND m.round_id IS NULL
                             AND m.match_date IS NOT NULL
                             AND m.match_date >= make_date(%s, 6, 1)
                             AND m.match_date < make_date(%s, 9, 5)
                             AND NOT EXISTS (
                               SELECT 1 FROM core.provider_ids pa
                               WHERE pa.entity_type = 'match'
                                 AND pa.provider = 'pitchapi'
                                 AND pa.is_current
                                 AND pa.entity_id = m.id
                             )
                           ORDER BY m.id
                           FOR UPDATE""",
                        (cs_, sid_, sid_),
                    ).fetchall()
                ]
                if not locked_mids:
                    return 0
                existing_r = conn.execute(
                    "SELECT id FROM core.rounds WHERE competition_season_id = %s AND name = 'Qualifying' AND stage = 'qualifying'",
                    (cs_,),
                ).fetchone()
                if existing_r:
                    qual_rid = int(existing_r[0])
                else:
                    upserted_r = conn.execute(
                        """INSERT INTO core.rounds(competition_season_id, name, seq, stage)
                           VALUES (%s, 'Qualifying', 0, 'qualifying')
                           ON CONFLICT (competition_season_id, name) DO UPDATE
                           SET stage = 'qualifying', updated_at = now()
                           WHERE core.rounds.stage IS DISTINCT FROM 'qualifying'
                           RETURNING id""",
                        (cs_,),
                    ).fetchone()
                    if upserted_r is None:
                        upserted_r = conn.execute(
                            "SELECT id FROM core.rounds WHERE competition_season_id = %s AND name = 'Qualifying'",
                            (cs_,),
                        ).fetchone()
                    qual_rid = int(upserted_r[0])
                n_upd = conn.execute(
                    """UPDATE core.matches
                       SET round_id = %s, revision = revision + 1, updated_at = now()
                       WHERE id = ANY(%s) AND round_id IS NULL""",
                    (qual_rid, locked_mids),
                ).rowcount
                if n_upd > 0:
                    _enqueue_dirty_editions(conn, {cs_})
                return n_upd

            upd = _run_tx_with_retry(conn, _apply_core, label=f"repair_uefa_core:{cs_i}")
            if upd > 0:
                # Phase 2: agg standings refresh on calc_conn under (92002, cs) lock.
                def _apply_agg(cs_=cs_i):
                    agg.execute("SELECT pg_advisory_xact_lock(92002, %s)", (cs_,))
                    agg.execute(calculator.STANDINGS_SQL, {"cs": cs_})
                    agg.execute(calculator.STANDINGS_STALE_SQL, {"cs": cs_})
                    _bump_resource_versions(agg, [("competition_season", cs_), ("home", 1)])

                _run_tx_with_retry(agg, _apply_agg, label=f"repair_uefa_agg:{cs_i}")
                updated_matches += upd
                touched_seasons.add(sid_i)
        details.append({
            "competition_season_id": cs_i,
            "season_id": sid_i,
            "league_id": pkey,
            "name": cname,
            "candidate_matches": len(mids),
            "updated_matches": upd,
        })

    forecast_summary: dict[int, tuple[int, int]] = {}
    if apply and refresh_forecasts and touched_seasons:
        # Temporarily switch to autocommit=True (if IDLE) so forecast.refresh()'s read-only helper calls
        # outside `with conn.transaction():` (identity.pairs / open_league_matches) never leave agg
        # INTRANS and turn its write transactions into uncommitted savepoints (Round 2 P0-1).
        prev_autocommit = agg.autocommit
        switched_ac = False
        if not prev_autocommit and not _in_transaction(agg):
            agg.autocommit = True
            switched_ac = True
        lock_acquired = False
        try:
            with agg.transaction():
                agg.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (DAILY_LOCK_NAME,))
            lock_acquired = True
            for sid in sorted(touched_seasons):
                forecast_summary[sid] = forecast.refresh(agg, sid)
                if not agg.autocommit and _in_transaction(agg):
                    agg.commit()
        finally:
            if not getattr(agg, "closed", True):
                try:
                    if not agg.autocommit and _in_transaction(agg):
                        agg.rollback()
                    if lock_acquired:
                        with agg.transaction():
                            agg.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (DAILY_LOCK_NAME,))
                except psycopg.Error:
                    pass
                if switched_ac:
                    try:
                        agg.autocommit = prev_autocommit
                    except psycopg.Error:
                        pass

    return {
        "apply": apply,
        "candidate_matches": candidate_matches,
        "updated_matches": updated_matches,
        "editions": details,
        "forecasts_refreshed": forecast_summary,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Repair outfield GK-column pollution and UEFA qualifying round isolation.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Report counts without mutating the database.")
    mode.add_argument("--apply", action="store_true", help="Apply chunked idempotent repairs.")
    parser.add_argument("--outfield", action="store_true", help="Run outfield keeper-column cleanup.")
    parser.add_argument("--uefa", action="store_true", help="Run UEFA summer qualifying round isolation.")
    parser.add_argument("--refresh-agg", action="store_true", help="Synchronously rebuild agg.* for repaired outfield editions.")
    parser.add_argument("--refresh-forecasts", action="store_true", help="Recompute forecast.refresh() for touched UEFA seasons.")
    parser.add_argument("--chunk-matches", type=int, default=1000, help="Matches per transaction for outfield cleanup.")
    parser.add_argument("--seasons", type=int, nargs="*", default=None, help="Optional season_id filter.")
    parser.add_argument("--dsn", default=None, help="Collector/owner PostgreSQL DSN (defaults to V2_DATABASE_URL / DATABASE_URL).")
    parser.add_argument("--calc-dsn", default=None, help="Calculator PostgreSQL DSN (defaults to V2_CALC_DATABASE_URL or --dsn).")
    args = parser.parse_args(argv)

    run_outfield = args.outfield or not (args.outfield or args.uefa)
    run_uefa = args.uefa or not (args.outfield or args.uefa)
    dsn = args.dsn or os.environ.get("V2_DATABASE_URL") or os.environ.get("DATABASE_URL")
    calc_dsn = args.calc_dsn or os.environ.get("V2_CALC_DATABASE_URL")
    if not dsn:
        print("V2_DATABASE_URL (or DATABASE_URL / --dsn) is required", file=sys.stderr)
        return 2

    out = {}
    with psycopg.connect(dsn, autocommit=True) as conn:
        if calc_dsn and calc_dsn != dsn:
            with psycopg.connect(calc_dsn, autocommit=True) as calc_conn:
                if run_uefa:
                    out["uefa"] = repair_uefa_qualifying_rounds(
                        conn,
                        calc_conn=calc_conn,
                        apply=args.apply,
                        refresh_forecasts=args.refresh_forecasts,
                        seasons=args.seasons,
                    )
                if run_outfield:
                    out["outfield"] = repair_outfield_keeper_pollution(
                        conn,
                        calc_conn=calc_conn,
                        apply=args.apply,
                        refresh_agg=args.refresh_agg,
                        chunk_matches=args.chunk_matches,
                        seasons=args.seasons,
                    )
        else:
            if run_uefa:
                out["uefa"] = repair_uefa_qualifying_rounds(
                    conn,
                    apply=args.apply,
                    refresh_forecasts=args.refresh_forecasts,
                    seasons=args.seasons,
                )
            if run_outfield:
                out["outfield"] = repair_outfield_keeper_pollution(
                    conn,
                    apply=args.apply,
                    refresh_agg=args.refresh_agg,
                    chunk_matches=args.chunk_matches,
                    seasons=args.seasons,
                )
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
