"""CLI entry point: python -m vega.panna [--mode sync|backfill|identity|dry-run|status|review|resolve-reviews]."""

import argparse
import json
import os
from pathlib import Path
import sys

import psycopg

from ..store import CONNECTION
from .reconcile import (
    repair_duplicate_entities,
    repair_duplicate_players,
    resolve_pending_team_reviews,
    unmerge_incompatible_merges,
)
from .sync import run_sync


def _dsn(arg: str | None) -> str:
    url = arg or os.environ.get("V2_DATABASE_URL")
    if not url:
        raise SystemExit("V2_DATABASE_URL or --database-url is required")
    return url


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Native PannaData (blocs A+B+C+D) sync into Vega RDS.")
    parser.add_argument(
        "--mode",
        choices=("sync", "backfill", "identity", "dry-run", "status", "review", "resolve-reviews", "repair-duplicate-players", "repair-entities", "repair-incompatible-merges", "unmerge-false-positives"),
        default="sync",
    )
    parser.add_argument("--since", default="2026-11-30T10:00:00Z", help="ISO timestamp cutoff for unmerge-false-positives")
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--calc-database-url", default=None)
    parser.add_argument("--scratch", default=None)
    parser.add_argument("--only", action="append", default=None, help="Restrict to specific release tags, handlers, or asset names")
    parser.add_argument("--force", action="store_true", help="Reprocess assets even if already marked ok")
    parser.add_argument("--dry-run", action="store_true", help="Audit without writing (for repair-duplicate-players or sync)")
    args = parser.parse_args(argv)

    with psycopg.connect(_dsn(args.database_url), autocommit=True, **CONNECTION) as conn:
        if args.mode == "status":
            rows = conn.execute(
                """SELECT release_tag, status, count(*), sum(rows_processed), sum(rows_written), max(completed_at)
                   FROM ops.panna_sync_state GROUP BY 1, 2 ORDER BY 1, 2"""
            ).fetchall()
            pending_reviews = conn.execute(
                "SELECT entity_type::text, provider::text, status, count(*) FROM ops.identity_review GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
            ).fetchall()
            print(json.dumps({
                "sync_state": [
                    {
                        "release": r[0],
                        "status": r[1],
                        "assets": int(r[2] or 0),
                        "rows_processed": int(r[3] or 0),
                        "rows_written": int(r[4] or 0),
                        "last_completed": str(r[5]),
                    }
                    for r in rows
                ],
                "identity_reviews": [
                    {"entity_type": r[0], "provider": r[1], "status": r[2], "count": int(r[3] or 0)}
                    for r in pending_reviews
                ],
            }, indent=2, default=str))
            return 0

        if args.mode == "review":
            rows = conn.execute(
                """SELECT id, entity_type::text, provider::text, provider_key, provider_name, candidate_entity_ids, reason, context
                   FROM ops.identity_review WHERE status='pending' ORDER BY id LIMIT 200"""
            ).fetchall()
            print(json.dumps([
                {"id": r[0], "entity_type": r[1], "provider": r[2], "provider_key": r[3],
                 "provider_name": r[4], "candidates": r[5], "reason": r[6], "context": r[7]}
                for r in rows
            ], indent=2, default=str))
            return 0

        if args.mode == "resolve-reviews":
            summary = resolve_pending_team_reviews(conn)
            print(json.dumps(summary, indent=2, default=str))
            return 0

        if args.mode == "repair-duplicate-players":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            if calc_url:
                with psycopg.connect(calc_url, autocommit=True, **CONNECTION) as calc_conn:
                    summary = repair_duplicate_players(conn, calc_conn=calc_conn, dry_run=args.dry_run)
            else:
                summary = repair_duplicate_players(conn, dry_run=args.dry_run)
            print(json.dumps(summary, indent=2, default=str))
            return 0

        if args.mode == "repair-entities":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            if calc_url:
                with psycopg.connect(calc_url, autocommit=True, **CONNECTION) as calc_conn:
                    summary = repair_duplicate_entities(conn, calc_conn=calc_conn, dry_run=args.dry_run)
            else:
                summary = repair_duplicate_entities(conn, dry_run=args.dry_run)
            print(json.dumps(summary, indent=2, default=str))
            return 0

        if args.mode in ("repair-incompatible-merges", "unmerge-false-positives"):
            summary = unmerge_incompatible_merges(conn, since=args.since, dry_run=args.dry_run)
            print(json.dumps(summary, indent=2, default=str))
            return 0

        only = set(args.only) if args.only else None
        if args.mode in ("identity", "dry-run"):
            only = {"opta_fixtures.parquet"}
        result = run_sync(
            conn,
            scratch_dir=Path(args.scratch) if args.scratch else None,
            only=only,
            force=args.force or (args.mode == "backfill"),
            dry_run=args.dry_run or (args.mode == "dry-run"),
        )
        print(json.dumps(result, default=str))
        return 0 if result.get("errors", 0) == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
