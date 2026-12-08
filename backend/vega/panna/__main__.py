"""CLI entry point: python -m vega.panna [--mode sync|backfill|identity|dry-run|status|review|resolve-item|entity-alias|unhijack-team|resolve-reviews|reep-audit|reep-bridge]."""

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import time

import psycopg

from ..store import CONNECTION
from .identity_cli import (
    list_identity_reviews,
    manage_entity_alias,
    repair_match_pairs,
    resolve_identity_review,
    rotate_team_key,
    unhijack_team,
)
from .ingest import repair_opta_events, repair_shot_coords, repair_shot_situations
from .ownership import (
    merge_reep_zero_fact_stubs,
    purge_phantom_pms,
    repair_false_dob_merges,
    repair_pitchapi_lineup_duplicates,
    repair_stranded_merged_pfo,
)
from .reconcile import (
    purge_merged_team_agg,
    purge_orphan_match_forecasts,
    repair_duplicate_entities,
    repair_duplicate_players,
    repair_opta_over11_starters,
    repair_phase3_cleanup,
    repair_player_ownership,
    repair_zeroed_team_xmetrics,
    resolve_pending_team_reviews,
    unfreeze_unplayed_dual_matches,
    unmerge_incompatible_merges,
)
from .reep import (
    build_reep_index,
    collect_db_candidate_keys,
    get_last_reep_load_state,
    reset_last_reep_load_state,
    run_reep_audit,
    run_reep_bridge,
    verify_and_prepare_reep_dir,
)
from .sync import run_sync


def _dsn(arg: str | None) -> str:
    url = arg or os.environ.get("V2_DATABASE_URL")
    if not url:
        raise SystemExit("V2_DATABASE_URL or --database-url is required")
    return url


def _has_agg_delete_privilege(conn) -> bool:
    """Return True iff `conn`'s active role can DELETE & UPDATE `agg.player_match_grades` (or table doesn't exist)."""
    has_agg = bool(conn.execute("SELECT has_schema_privilege(current_user, 'agg', 'USAGE')").fetchone()[0])
    if not has_agg:
        return False
    has_pmg = bool(conn.execute("SELECT to_regclass('agg.player_match_grades') IS NOT NULL").fetchone()[0])
    if not has_pmg:
        return True
    return bool(
        conn.execute(
            """SELECT has_table_privilege(current_user, 'agg.player_match_grades', 'DELETE')
                  AND has_table_privilege(current_user, 'agg.player_match_grades', 'UPDATE')"""
        ).fetchone()[0]
    )


def _check_calc_privilege_ephemeral(calc_url: str) -> bool:
    """Open a brief ephemeral calc connection solely to verify agg.* privilege, then close immediately (PN-96)."""
    with psycopg.connect(calc_url, autocommit=True, **CONNECTION) as probe:
        return _has_agg_delete_privilege(probe)


class _LazyCalcConn:
    """Lazy proxy for V2_CALC_DATABASE_URL that opens a psycopg connection ONLY on first real DB call (PN-96).

    Prevents long-running sync/repair CLI tasks from holding one of `vega_v2_calc`'s 4 connection slots
    idle across Parquet downloads/scans or dry-run executions.
    """

    def __init__(self, dsn: str, *, connect_fn=None):
        self._dsn = dsn
        self._connect_fn = connect_fn or (lambda u: psycopg.connect(u, autocommit=True, **CONNECTION))
        self._conn = None

    @property
    def is_open(self) -> bool:
        return self._conn is not None and not getattr(self._conn, "closed", False)

    @property
    def closed(self) -> bool:
        return False if self._conn is None else bool(self._conn.closed)

    def _ensure(self):
        if self._conn is None or getattr(self._conn, "closed", False):
            self._conn = self._connect_fn(self._dsn)
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def __getattr__(self, name: str):
        return getattr(self._ensure(), name)


def _fail_missing_agg_privilege(mode: str, *, is_calc_conn: bool) -> int:
    """Emit structured error JSON + stderr message and return non-zero BEFORE any core mutation (Astra P1-7)."""
    target_desc = "--calc-database-url / V2_CALC_DATABASE_URL connection" if is_calc_conn else "primary connection (no --calc-database-url / V2_CALC_DATABASE_URL set)"
    msg = (
        f"--mode {mode} (non-dry-run) aborted before edits: the {target_desc} "
        "lacks DELETE/UPDATE privilege on agg.player_match_grades"
    )
    print(msg, file=sys.stderr, flush=True)
    print(json.dumps({
        "status": "error",
        "error": msg,
        "dry_run": False,
        "hijacks_repaired": 0,
        "contaminated_rows_purged": 0,
        "dual_pitchapi_merged": 0,
        "dual_opta_aliases_merged": 0,
        "agg_rows_deleted": 0,
    }, indent=2))
    return 1


def _resolve_recent_days(cli_recent_days: int | None, *, mode: str, force: bool) -> int | None:
    """Resolve incremental sync window (days) for --mode sync; disabled on --force and --mode backfill."""
    if force or mode != "sync":
        return None
    if cli_recent_days is not None:
        return int(cli_recent_days) if int(cli_recent_days) > 0 else None
    raw = (os.environ.get("VEGA_PANNA_RECENT_DAYS") or "").strip()
    if not raw:
        return None
    try:
        val = int(raw)
    except ValueError:
        return None
    return val if val > 0 else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Native PannaData (blocs A+B+C+D) sync into Vega RDS.")
    parser.add_argument(
        "--mode",
        choices=(
            "sync", "backfill", "identity", "dry-run", "status", "review", "resolve-reviews",
            "resolve-item", "entity-alias", "unhijack-team", "repair-match-pairs", "rotate-team-key",
            "repair-duplicate-players", "repair-player-ownership", "repair-entities",
            "repair-incompatible-merges", "unmerge-false-positives",
            "repair-shot-coords", "repair-shot-situations", "repair-opta-events", "repair-phase3-cleanup",
            "merge-reep-zero-fact-stubs", "purge-phantom-pms", "repair-stranded-pfo",
            "repair-false-dob-merges", "repair-pitchapi-dup-players",
            "purge-merged-team-agg", "purge-orphan-forecasts",
            "unfreeze-unplayed-dual", "repair-zeroed-xmetrics", "repair-over11-starters",
            "reep-audit", "reep-bridge",
        ),
        default="sync",
    )
    parser.add_argument("--since", default="2026-11-30T10:00:00Z", help="ISO timestamp cutoff for unmerge-false-positives")
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--calc-database-url", default=None)
    parser.add_argument("--scratch", default=None)
    parser.add_argument("--opta-fixtures", default=None, help="Optional path to opta_fixtures.parquet for repair-entities Stage 3c withdrawal checks")
    parser.add_argument("--opta-players", default=None, help="Optional path to opta_players.parquet for unmerge-false-positives / repair-incompatible-merges / phase3")
    parser.add_argument("--opta-lineups", default=None, help="Optional path to opta_lineups.parquet for --mode purge-phantom-pms / repair-over11-starters / repair-phase3-cleanup")
    parser.add_argument("--opta-shot-events", default=None, help="Optional path to opta_shot_events.parquet for --mode repair-shot-coords / repair-shot-situations")
    parser.add_argument("--opta-events", default=None, help="Optional path to opta_events.parquet for --mode repair-opta-events")
    parser.add_argument("--opta-player-stats", default=None, help="Optional path to opta_player_stats.parquet for --mode purge-phantom-pms / repair-over11-starters / repair-phase3-cleanup")
    parser.add_argument("--reep-dir", default=None, help="Local directory holding verified Reep v1 parquet files and release.json")
    parser.add_argument("--latest", action="store_true", help="Inspect unpinned upstream latest.json (ONLY valid with read-only --mode reep-audit)")
    parser.add_argument("--with-reep", action="store_true", help="Enable Stage 0 Reep v1 deterministic bridge during sync/backfill/identity")
    parser.add_argument("--replay-external", action="store_true", help="Replay frozen FBref/Understat assets when the pinned Reep release updates")
    parser.add_argument("--no-reverse-tm", action="store_true", help="Skip Phase 2 staged reverse Transfermarkt queueing/promotion in --mode reep-bridge")
    parser.add_argument("--tm-max-players", type=int, default=2000, help="Daily cap on priority-9 staged reverse TM player profile reads")
    parser.add_argument("--tm-max-clubs", type=int, default=200, help="Daily cap on priority-9 staged reverse TM club reads")
    parser.add_argument("--only", action="append", default=None, help="Restrict to specific release tags, handlers, or asset names")
    parser.add_argument("--recent-days", type=int, default=None, help="Skip already-loaded finished Opta matches older than N days during --mode sync (0 disables VEGA_PANNA_RECENT_DAYS)")
    parser.add_argument("--force", action="store_true", help="Reprocess assets even if already marked ok (or override already-resolved review)")
    parser.add_argument("--dry-run", action="store_true", help="Audit without writing (for repair-duplicate-players, reep-bridge, sync, resolve-item, or entity-alias)")
    # Operator review buffer & entity-alias management flags (PN-104..PN-105)
    parser.add_argument("--entity-type", choices=("team", "player", "match", "competition"), default=None, help="Entity type filter/target for review, resolve-item, or entity-alias")
    parser.add_argument("--provider", default=None, help="Provider filter/target for review or resolve-item")
    parser.add_argument("--provider-key", default=None, help="Provider key for resolve-item natural-key lookup")
    parser.add_argument("--reason", default=None, help="Reason filter for review (supports trailing '*' prefix)")
    parser.add_argument("--review-status", choices=("pending", "linked", "created", "ignored", "all"), default="pending", help="Status filter for --mode review")
    parser.add_argument("--limit", type=int, default=200, help="Max rows returned by --mode review (1..1000)")
    parser.add_argument("--review-id", type=int, default=None, help="ops.identity_review.id for --mode resolve-item")
    parser.add_argument("--action", choices=("link", "create", "ignore"), default=None, help="Adjudication action for --mode resolve-item")
    parser.add_argument("--target-id", type=int, default=None, help="Canonical Vega entity ID for --mode resolve-item or --mode entity-alias")
    parser.add_argument("--resolved-by", default="manual", help="Operator label recorded in ops.identity_review.resolved_by")
    parser.add_argument("--retire-old-key", action="store_true", help="Demote target's existing current provider key to is_current=false when linking")
    parser.add_argument("--record-historical-name", action="store_true", help="Record review provider_name in core.entity_names(kind='historical') when linking")
    parser.add_argument("--rename-to", default=None, help="New current name for --mode entity-alias (archives previous name as kind='historical')")
    parser.add_argument("--add-name", action="append", default=None, help="Add an alias/historical/short/official name in core.entity_names (repeatable)")
    parser.add_argument("--name-kind", action="append", choices=("official", "short", "alias", "historical", "source_spelling"), default=None, help="core.name_kind for --add-name (single value applies to all, or repeat once per --add-name)")
    parser.add_argument("--valid-from", default=None, help="Optional ISO start date (YYYY-MM-DD) for historical name")
    parser.add_argument("--valid-to", default=None, help="Optional ISO end date (YYYY-MM-DD) for historical name / rename")
    parser.add_argument("--add-old-id", action="append", default=None, help="Attach retired provider key <provider>:<key> (is_current=false) (repeatable)")
    parser.add_argument("--set-provider-id", action="append", default=None, help="Promote verified provider key <provider>:<key> as is_current=true (repeatable)")
    parser.add_argument("--replace-wrong-key", action="append", default=None, help="Delete verified misassigned <provider>:<key> from target entity (repeatable)")
    parser.add_argument("--reset-wikidata", action="store_true", help="Clear team founded_year & wikidata_fetched_at so Wikidata refreshes cleanly")
    parser.add_argument("--quarantine-link", action="append", default=None, help="Quarantine <provider>:<key> in ops.provider_links and ops.reep_links (repeatable)")
    parser.add_argument("--quarantine-reason", default=None, help="Lowercase snake_case reason (^[a-z_]{1,40}$) for --quarantine-link")
    parser.add_argument("--canon-id", type=int, default=None, help="Canonical club core.teams.id for --mode unhijack-team or --mode rotate-team-key")
    parser.add_argument("--dup-id", type=int, default=None, help="Duplicate club core.teams.id to merge into --canon-id for --mode unhijack-team or --mode rotate-team-key")
    parser.add_argument("--canon-name", default=None, help="Optional restored display name for --canon-id in --mode unhijack-team or --mode rotate-team-key")
    parser.add_argument("--detached-name", default=None, help="Optional display name for the isolated amateur team in --mode unhijack-team")
    parser.add_argument("--pair", action="append", default=None, help="Explicit '<dup_mid>:<canon_mid>' match pair for --mode repair-match-pairs (repeatable)")
    parser.add_argument("--allow-same-provider", action="store_true", help="Allow merging non-cross-provider pairs in --mode repair-match-pairs")
    parser.add_argument("--allow-loser-forecasts", action="store_true", help="Transfer/deduplicate retained loser forecast logs before merging in --mode repair-match-pairs or --mode rotate-team-key")
    parser.add_argument("--keep-canon-key", action="store_true", help="Keep --canon-id's current provider key instead of promoting --dup-id's key in --mode rotate-team-key")
    args = parser.parse_args(argv)

    if args.latest and args.mode != "reep-audit":
        print("--latest is permitted ONLY with read-only --mode reep-audit (PN-60)", file=sys.stderr, flush=True)
        return 1

    with psycopg.connect(_dsn(args.database_url), autocommit=True, **CONNECTION) as conn:
        if args.mode == "status":
            rows = conn.execute(
                """SELECT release_tag, status, count(*), sum(rows_processed), sum(rows_written), max(completed_at)
                   FROM ops.panna_sync_state
                   WHERE release_tag NOT IN ('_ownership_agg_pending', '_fixture_agg_pending', '_shots_agg_pending')
                   GROUP BY 1, 2 ORDER BY 1, 2"""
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
            try:
                summary = list_identity_reviews(
                    conn,
                    entity_type=args.entity_type,
                    provider=args.provider,
                    reason=args.reason,
                    status=args.review_status,
                    limit=args.limit,
                )
            except (ValueError, psycopg.Error) as exc:
                print(str(exc), file=sys.stderr, flush=True)
                print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
                return 1
            print(json.dumps(summary, indent=2, default=str))
            return 0

        if args.mode == "resolve-item":
            try:
                if not args.action:
                    raise ValueError("--mode resolve-item requires --action {link,create,ignore}")
                summary = resolve_identity_review(
                    conn,
                    review_id=args.review_id,
                    entity_type=args.entity_type,
                    provider=args.provider,
                    provider_key=args.provider_key,
                    action=args.action,
                    target_id=args.target_id,
                    record_historical_name=args.record_historical_name,
                    valid_from=args.valid_from,
                    valid_to=args.valid_to,
                    retire_old_key=args.retire_old_key,
                    resolved_by=args.resolved_by,
                    force=args.force,
                    dry_run=args.dry_run,
                )
            except (ValueError, psycopg.Error) as exc:
                print(str(exc), file=sys.stderr, flush=True)
                print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
                return 1
            print(json.dumps(summary, indent=2, default=str))
            return 0

        if args.mode == "entity-alias":
            try:
                if not args.entity_type or args.target_id is None:
                    raise ValueError("--mode entity-alias requires --entity-type {team,player} and --target-id <id>")
                summary = manage_entity_alias(
                    conn,
                    entity_type=args.entity_type,
                    target_id=args.target_id,
                    rename_to=args.rename_to,
                    add_names=args.add_name or (),
                    name_kinds=args.name_kind,
                    valid_from=args.valid_from,
                    valid_to=args.valid_to,
                    add_old_ids=args.add_old_id or (),
                    set_provider_ids=args.set_provider_id or (),
                    replace_wrong_keys=args.replace_wrong_key or (),
                    reset_wikidata=args.reset_wikidata,
                    quarantine_links=args.quarantine_link or (),
                    quarantine_reason=args.quarantine_reason,
                    dry_run=args.dry_run,
                )
            except (ValueError, psycopg.Error) as exc:
                print(str(exc), file=sys.stderr, flush=True)
                print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
                return 1
            print(json.dumps(summary, indent=2, default=str))
            return 0

        if args.mode == "unhijack-team":
            try:
                if args.canon_id is None or args.dup_id is None:
                    raise ValueError("--mode unhijack-team requires --canon-id <id> and --dup-id <id>")
                calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
                if calc_url:
                    if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                    with _LazyCalcConn(calc_url) as calc_conn:
                        summary = unhijack_team(
                            conn,
                            canon_id=args.canon_id,
                            dup_id=args.dup_id,
                            canon_name=args.canon_name,
                            detached_name=args.detached_name,
                            calc_conn=calc_conn,
                            dry_run=args.dry_run,
                        )
                else:
                    if not args.dry_run and not _has_agg_delete_privilege(conn):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                    summary = unhijack_team(
                        conn,
                        canon_id=args.canon_id,
                        dup_id=args.dup_id,
                        canon_name=args.canon_name,
                        detached_name=args.detached_name,
                        dry_run=args.dry_run,
                    )
            except (ValueError, psycopg.Error) as exc:
                print(str(exc), file=sys.stderr, flush=True)
                print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
                return 1
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "repair-match-pairs":
            try:
                if not args.pair:
                    raise ValueError("--mode repair-match-pairs requires at least one --pair <dup_mid>:<canon_mid>")
                calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
                if calc_url:
                    if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                    with _LazyCalcConn(calc_url) as calc_conn:
                        summary = repair_match_pairs(
                            conn,
                            pairs=args.pair,
                            allow_same_provider=args.allow_same_provider,
                            allow_loser_forecasts=args.allow_loser_forecasts,
                            calc_conn=calc_conn,
                            dry_run=args.dry_run,
                        )
                else:
                    if not args.dry_run and not _has_agg_delete_privilege(conn):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                    summary = repair_match_pairs(
                        conn,
                        pairs=args.pair,
                        allow_same_provider=args.allow_same_provider,
                        allow_loser_forecasts=args.allow_loser_forecasts,
                        dry_run=args.dry_run,
                    )
            except (ValueError, RuntimeError, psycopg.Error) as exc:
                print(str(exc), file=sys.stderr, flush=True)
                print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
                return 1
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "rotate-team-key":
            try:
                if args.canon_id is None or args.dup_id is None:
                    raise ValueError("--mode rotate-team-key requires --canon-id <id> and --dup-id <id>")
                calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
                if calc_url:
                    if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                    with _LazyCalcConn(calc_url) as calc_conn:
                        summary = rotate_team_key(
                            conn,
                            canon_id=args.canon_id,
                            dup_id=args.dup_id,
                            provider=args.provider or "pitchapi",
                            promote_dup_key=not args.keep_canon_key,
                            canon_name=args.canon_name,
                            allow_loser_forecasts=args.allow_loser_forecasts,
                            calc_conn=calc_conn,
                            dry_run=args.dry_run,
                        )
                else:
                    if not args.dry_run and not _has_agg_delete_privilege(conn):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                    summary = rotate_team_key(
                        conn,
                        canon_id=args.canon_id,
                        dup_id=args.dup_id,
                        provider=args.provider or "pitchapi",
                        promote_dup_key=not args.keep_canon_key,
                        canon_name=args.canon_name,
                        allow_loser_forecasts=args.allow_loser_forecasts,
                        dry_run=args.dry_run,
                    )
            except (ValueError, RuntimeError, psycopg.Error) as exc:
                print(str(exc), file=sys.stderr, flush=True)
                print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
                return 1
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "resolve-reviews":
            summary = resolve_pending_team_reviews(conn)
            print(json.dumps(summary, indent=2, default=str))
            return 0

        if args.mode == "repair-duplicate-players":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            if calc_url:
                with _LazyCalcConn(calc_url) as calc_conn:
                    summary = repair_duplicate_players(conn, calc_conn=calc_conn, dry_run=args.dry_run)
            else:
                summary = repair_duplicate_players(conn, dry_run=args.dry_run)
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        def _load_optional_reep(conn_r, *, required: bool = False):
            env_r_dir = (os.environ.get("VEGA_REEP_DIR") or "").strip()
            env_r_en = (os.environ.get("VEGA_REEP_ENABLED") or "").strip().lower() in ("1", "true", "yes", "on")
            eff_r_dir = Path(args.reep_dir) if args.reep_dir else (Path(env_r_dir) if env_r_dir else None)
            if not (required or args.with_reep or eff_r_dir is not None or env_r_en):
                return None, None
            rf_r = verify_and_prepare_reep_dir(
                reep_dir=eff_r_dir,
                scratch_dir=Path(args.scratch) if args.scratch else None,
            )
            b_size = rf_r.files["bridges.parquet"].stat().st_size
            cands_r = collect_db_candidate_keys(conn_r) if b_size > 20 * 1024 * 1024 else None
            idx_r = build_reep_index(rf_r, candidate_keys=cands_r)
            return idx_r, rf_r

        if args.mode == "repair-player-ownership":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            scratch_path = Path(args.scratch) if args.scratch else None
            rf_own = None
            idx_own = None
            try:
                try:
                    idx_own, rf_own = _load_optional_reep(conn, required=False)
                except Exception as exc:
                    print(f"Optional Reep index load failed (continuing without Reep): {exc}", file=sys.stderr, flush=True)
                if calc_url:
                    if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                    with _LazyCalcConn(calc_url) as calc_conn:
                        summary = repair_player_ownership(
                            conn, scratch_dir=scratch_path, calc_conn=calc_conn, reep_index=idx_own, dry_run=args.dry_run,
                        )
                else:
                    if not args.dry_run and not _has_agg_delete_privilege(conn):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                    summary = repair_player_ownership(
                        conn, scratch_dir=scratch_path, reep_index=idx_own, dry_run=args.dry_run,
                    )
            finally:
                if rf_own is not None and rf_own.is_ephemeral:
                    shutil.rmtree(rf_own.directory, ignore_errors=True)
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "repair-shot-coords":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            scratch_path = Path(args.scratch) if args.scratch else None
            sh_path = Path(args.opta_shot_events) if args.opta_shot_events else None
            if calc_url:
                if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                with _LazyCalcConn(calc_url) as calc_conn:
                    summary = repair_shot_coords(
                        conn, sh_path, calc_conn=calc_conn, scratch_dir=scratch_path, dry_run=args.dry_run,
                    )
            else:
                if not args.dry_run and not _has_agg_delete_privilege(conn):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                summary = repair_shot_coords(
                    conn, sh_path, scratch_dir=scratch_path, dry_run=args.dry_run,
                )
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "repair-shot-situations":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            scratch_path = Path(args.scratch) if args.scratch else None
            sh_path = Path(args.opta_shot_events) if args.opta_shot_events else None
            if calc_url:
                if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                with _LazyCalcConn(calc_url) as calc_conn:
                    summary = repair_shot_situations(
                        conn, sh_path, calc_conn=calc_conn, scratch_dir=scratch_path, dry_run=args.dry_run,
                    )
            else:
                if not args.dry_run and not _has_agg_delete_privilege(conn):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                summary = repair_shot_situations(
                    conn, sh_path, scratch_dir=scratch_path, dry_run=args.dry_run,
                )
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "repair-opta-events":
            scratch_path = Path(args.scratch) if args.scratch else None
            ev_path = Path(args.opta_events) if args.opta_events else None
            summary = repair_opta_events(
                conn, ev_path, scratch_dir=scratch_path, dry_run=args.dry_run,
            )
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "repair-phase3-cleanup":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            scratch_path = Path(args.scratch) if args.scratch else None
            op_path = Path(args.opta_players) if args.opta_players else None
            lu_path = Path(args.opta_lineups) if args.opta_lineups else None
            ps_path = Path(args.opta_player_stats) if args.opta_player_stats else None
            rf_p3 = None
            idx_p3 = None
            try:
                try:
                    idx_p3, rf_p3 = _load_optional_reep(conn, required=False)
                except Exception as exc:
                    print(f"Optional Reep index load failed (continuing without Reep): {exc}", file=sys.stderr, flush=True)
                if calc_url:
                    if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                    with _LazyCalcConn(calc_url) as calc_conn:
                        summary = repair_phase3_cleanup(
                            conn, calc_conn=calc_conn, reep_index=idx_p3,
                            opta_players_path=op_path, opta_lineups_path=lu_path, opta_player_stats_path=ps_path,
                            require_lineups=True, scratch_dir=scratch_path, dry_run=args.dry_run,
                        )
                else:
                    if not args.dry_run and not _has_agg_delete_privilege(conn):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                    summary = repair_phase3_cleanup(
                        conn, reep_index=idx_p3,
                        opta_players_path=op_path, opta_lineups_path=lu_path, opta_player_stats_path=ps_path,
                        require_lineups=True, scratch_dir=scratch_path, dry_run=args.dry_run,
                    )
            finally:
                if rf_p3 is not None and rf_p3.is_ephemeral:
                    shutil.rmtree(rf_p3.directory, ignore_errors=True)
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "merge-reep-zero-fact-stubs":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            op_path = Path(args.opta_players) if args.opta_players else None
            rf_st = None
            try:
                idx_st, rf_st = _load_optional_reep(conn, required=True)
                if calc_url:
                    if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                    with _LazyCalcConn(calc_url) as calc_conn:
                        summary = merge_reep_zero_fact_stubs(
                            conn, reep_index=idx_st, opta_players_path=op_path, calc_conn=calc_conn, dry_run=args.dry_run,
                        )
                else:
                    if not args.dry_run and not _has_agg_delete_privilege(conn):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                    summary = merge_reep_zero_fact_stubs(
                        conn, reep_index=idx_st, opta_players_path=op_path, dry_run=args.dry_run,
                    )
            finally:
                if rf_st is not None and rf_st.is_ephemeral:
                    shutil.rmtree(rf_st.directory, ignore_errors=True)
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "purge-phantom-pms":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            scratch_path = Path(args.scratch) if args.scratch else None
            lu_path = Path(args.opta_lineups) if args.opta_lineups else None
            ps_path = Path(args.opta_player_stats) if args.opta_player_stats else None
            if calc_url:
                if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                with _LazyCalcConn(calc_url) as calc_conn:
                    summary = purge_phantom_pms(
                        conn, ps_path, opta_lineups_path=lu_path, require_lineups=True,
                        calc_conn=calc_conn, scratch_dir=scratch_path, dry_run=args.dry_run,
                    )
            else:
                if not args.dry_run and not _has_agg_delete_privilege(conn):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                summary = purge_phantom_pms(
                    conn, ps_path, opta_lineups_path=lu_path, require_lineups=True,
                    scratch_dir=scratch_path, dry_run=args.dry_run,
                )
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "repair-stranded-pfo":
            summary = repair_stranded_merged_pfo(conn, dry_run=args.dry_run)
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "repair-false-dob-merges":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            scratch_path = Path(args.scratch) if args.scratch else None
            lu_path = Path(args.opta_lineups) if args.opta_lineups else None
            op_path = Path(args.opta_players) if args.opta_players else None
            if calc_url:
                if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                with _LazyCalcConn(calc_url) as calc_conn:
                    summary = repair_false_dob_merges(
                        conn, opta_lineups_path=lu_path, opta_players_path=op_path,
                        calc_conn=calc_conn, scratch_dir=scratch_path, dry_run=args.dry_run,
                    )
            else:
                if not args.dry_run and not _has_agg_delete_privilege(conn):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                summary = repair_false_dob_merges(
                    conn, opta_lineups_path=lu_path, opta_players_path=op_path,
                    scratch_dir=scratch_path, dry_run=args.dry_run,
                )
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "repair-pitchapi-dup-players":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            if calc_url:
                if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                with _LazyCalcConn(calc_url) as calc_conn:
                    summary = repair_pitchapi_lineup_duplicates(
                        conn, calc_conn=calc_conn, dry_run=args.dry_run,
                    )
            else:
                if not args.dry_run and not _has_agg_delete_privilege(conn):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                summary = repair_pitchapi_lineup_duplicates(
                    conn, dry_run=args.dry_run,
                )
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "purge-merged-team-agg":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            if calc_url:
                if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                with _LazyCalcConn(calc_url) as calc_conn:
                    summary = purge_merged_team_agg(conn, calc_conn, dry_run=args.dry_run, rebuild_historical=True)
            else:
                if not args.dry_run and not _has_agg_delete_privilege(conn):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                summary = purge_merged_team_agg(conn, conn, dry_run=args.dry_run, rebuild_historical=True)
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "purge-orphan-forecasts":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            if calc_url:
                if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                with _LazyCalcConn(calc_url) as calc_conn:
                    summary = purge_orphan_match_forecasts(calc_conn, dry_run=args.dry_run)
            else:
                if not args.dry_run and not _has_agg_delete_privilege(conn):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                summary = purge_orphan_match_forecasts(conn, dry_run=args.dry_run)
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "unfreeze-unplayed-dual":
            summary = unfreeze_unplayed_dual_matches(conn, dry_run=args.dry_run)
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "repair-zeroed-xmetrics":
            summary = repair_zeroed_team_xmetrics(conn, dry_run=args.dry_run)
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "repair-over11-starters":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            scratch_path = Path(args.scratch) if args.scratch else None
            lu_path = Path(args.opta_lineups) if args.opta_lineups else None
            ps_path = Path(args.opta_player_stats) if args.opta_player_stats else None
            if calc_url:
                if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                with _LazyCalcConn(calc_url) as calc_conn:
                    summary = repair_opta_over11_starters(
                        conn, opta_lineups_path=lu_path, opta_player_stats_path=ps_path,
                        calc_conn=calc_conn, scratch_dir=scratch_path, dry_run=args.dry_run,
                    )
            else:
                if not args.dry_run and not _has_agg_delete_privilege(conn):
                    return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
                summary = repair_opta_over11_starters(
                    conn, opta_lineups_path=lu_path, opta_player_stats_path=ps_path,
                    scratch_dir=scratch_path, dry_run=args.dry_run,
                )
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode == "repair-entities":
            calc_url = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
            if not calc_url and not args.dry_run and not _has_agg_delete_privilege(conn):
                return _fail_missing_agg_privilege(args.mode, is_calc_conn=False)
            fx_path = Path(args.opta_fixtures) if args.opta_fixtures else None
            cleanup_fx = False
            if fx_path is None and args.scratch:
                try:
                    from .ownership import _materialize_asset_if_needed

                    fx_path, cleanup_fx = _materialize_asset_if_needed("opta_fixtures", Path(args.scratch), None)
                except Exception:
                    fx_path = None
            try:
                if calc_url:
                    if not args.dry_run and not _check_calc_privilege_ephemeral(calc_url):
                        return _fail_missing_agg_privilege(args.mode, is_calc_conn=True)
                    with _LazyCalcConn(calc_url) as calc_conn:
                        summary = repair_duplicate_entities(
                            conn, calc_conn=calc_conn, dry_run=args.dry_run, opta_fixtures_path=fx_path,
                        )
                else:
                    summary = repair_duplicate_entities(conn, dry_run=args.dry_run, opta_fixtures_path=fx_path)
            finally:
                if cleanup_fx and fx_path is not None:
                    fx_path.unlink(missing_ok=True)
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        if args.mode in ("repair-incompatible-merges", "unmerge-false-positives"):
            import tempfile

            op_path = Path(args.opta_players) if args.opta_players else None
            cleanup_op = False
            tmp_op_dir: tempfile.TemporaryDirectory | None = None
            if op_path is None:
                if args.scratch and (Path(args.scratch) / "opta_players.parquet").is_file():
                    op_path = Path(args.scratch) / "opta_players.parquet"
                else:
                    try:
                        from .ownership import _materialize_asset_if_needed

                        if args.scratch:
                            mat_dir = Path(args.scratch)
                        else:
                            tmp_op_dir = tempfile.TemporaryDirectory(prefix="vega-panna-unmerge-")
                            mat_dir = Path(tmp_op_dir.name)
                        op_path, cleanup_op = _materialize_asset_if_needed("opta_players", mat_dir, None)
                    except Exception:
                        op_path = None
            try:
                summary = unmerge_incompatible_merges(
                    conn, since=args.since, dry_run=args.dry_run, opta_players_path=op_path,
                )
            finally:
                if cleanup_op and op_path is not None:
                    op_path.unlink(missing_ok=True)
                if tmp_op_dir is not None:
                    tmp_op_dir.cleanup()
            print(json.dumps(summary, indent=2, default=str))
            return 0 if summary.get("status", "ok") == "ok" else 1

        env_reep_dir = (os.environ.get("VEGA_REEP_DIR") or "").strip()
        env_reep_enabled = (os.environ.get("VEGA_REEP_ENABLED") or "").strip().lower() in ("1", "true", "yes", "on")
        env_no_reverse_tm = (os.environ.get("VEGA_REEP_NO_REVERSE_TM") or "").strip().lower() in ("1", "true", "yes", "on")

        if args.mode in ("reep-audit", "reep-bridge"):
            rf = None
            t_cli_start = time.monotonic()
            eff_cli_reep_dir = (
                Path(args.reep_dir)
                if args.reep_dir
                else (Path(env_reep_dir) if (env_reep_dir and not args.latest) else None)
            )
            try:
                t_prep0 = time.monotonic()
                rf = verify_and_prepare_reep_dir(
                    reep_dir=eff_cli_reep_dir,
                    scratch_dir=Path(args.scratch) if args.scratch else None,
                    latest=bool(args.latest and args.mode == "reep-audit"),
                )
                prepare_seconds = time.monotonic() - t_prep0
                t_build0 = time.monotonic()
                bridges_size = rf.files["bridges.parquet"].stat().st_size
                cands = collect_db_candidate_keys(conn) if bridges_size > 20 * 1024 * 1024 else None
                idx = build_reep_index(rf, candidate_keys=cands)
                build_index_seconds = time.monotonic() - t_build0
                if args.mode == "reep-audit":
                    report = run_reep_audit(
                        conn,
                        idx,
                        started_monotonic=t_cli_start,
                        prepare_seconds=prepare_seconds,
                        build_index_seconds=build_index_seconds,
                    )
                    print(json.dumps(report, indent=2, default=str))
                    return 0 if report.get("status", "ok") == "ok" else 1
                summary = run_reep_bridge(
                    conn,
                    idx,
                    release_files=rf,
                    dry_run=args.dry_run,
                    reverse_tm=(not args.no_reverse_tm and not env_no_reverse_tm),
                    max_tm_players=args.tm_max_players,
                    max_tm_clubs=args.tm_max_clubs,
                    started_monotonic=t_cli_start,
                    prepare_seconds=prepare_seconds,
                    build_index_seconds=build_index_seconds,
                )
                print(json.dumps(summary, indent=2, default=str))
                return 0 if summary.get("status", "ok") == "ok" else 1
            except Exception as exc:
                degraded = {
                    "mode": args.mode,
                    "status": "degraded",
                    "reep_status": "degraded",
                    "read_only": (args.mode == "reep-audit" or bool(args.dry_run)),
                    "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                    "resource": {
                        "elapsed_seconds": round(time.monotonic() - t_cli_start, 3),
                    },
                }
                print(degraded["error"], file=sys.stderr, flush=True)
                print(json.dumps(degraded, indent=2, default=str))
                return 1
            finally:
                if rf is not None and rf.is_ephemeral:
                    shutil.rmtree(rf.directory, ignore_errors=True)

        only = set(args.only) if args.only else None
        if args.mode in ("identity", "dry-run"):
            only = {"opta_fixtures.parquet"}
        eff_reep_dir = Path(args.reep_dir) if args.reep_dir else (Path(env_reep_dir) if env_reep_dir else None)
        eff_with_reep = bool(args.with_reep or eff_reep_dir is not None or env_reep_enabled)
        eff_reverse_tm = bool(eff_with_reep and not args.no_reverse_tm and not env_no_reverse_tm)
        reset_last_reep_load_state()
        eff_force = args.force or (args.mode == "backfill")
        eff_recent_days = _resolve_recent_days(args.recent_days, mode=args.mode, force=eff_force)
        calc_url_sync = args.calc_database_url or os.environ.get("V2_CALC_DATABASE_URL")
        if calc_url_sync:
            with _LazyCalcConn(calc_url_sync) as sync_calc_conn:
                result = run_sync(
                    conn,
                    calc_conn=sync_calc_conn,
                    scratch_dir=Path(args.scratch) if args.scratch else None,
                    only=only,
                    force=eff_force,
                    dry_run=args.dry_run or (args.mode == "dry-run"),
                    with_reep=eff_with_reep,
                    reep_dir=eff_reep_dir,
                    replay_external=args.replay_external,
                    reep_reverse_tm=eff_reverse_tm,
                    recent_days=eff_recent_days,
                )
        else:
            result = run_sync(
                conn,
                scratch_dir=Path(args.scratch) if args.scratch else None,
                only=only,
                force=eff_force,
                dry_run=args.dry_run or (args.mode == "dry-run"),
                with_reep=eff_with_reep,
                reep_dir=eff_reep_dir,
                replay_external=args.replay_external,
                reep_reverse_tm=eff_reverse_tm,
                recent_days=eff_recent_days,
            )
        if isinstance(result, dict):
            if eff_with_reep:
                load_state = get_last_reep_load_state()
                if load_state.get("status") == "degraded":
                    result["reep_status"] = "degraded"
                    result["reep_error"] = load_state.get("error") or result.get("reep_error")
                    if result.get("status") == "ok":
                        result["status"] = "degraded"
                elif result.get("reep_status") == "degraded":
                    if result.get("status") == "ok":
                        result["status"] = "degraded"
                elif load_state.get("status") == "ok":
                    result["reep_status"] = "ok"
                elif result.get("status") in ("locked", "skipped"):
                    result["reep_status"] = result["status"]
                elif "reep_status" in result:
                    pass
                elif result.get("status") == "ok" and load_state.get("status") == "idle":
                    result["reep_status"] = "ok"
                else:
                    result["reep_status"] = "degraded"
                    if result.get("status") == "ok":
                        result["status"] = "degraded"
            else:
                result.setdefault("reep_status", "disabled")
        print(json.dumps(result, default=str))
        if result.get("errors", 0) != 0:
            return 1
        if eff_with_reep and (result.get("status") == "degraded" or result.get("reep_status") == "degraded"):
            return 1
        return 0


if __name__ == "__main__":
    sys.exit(main())
