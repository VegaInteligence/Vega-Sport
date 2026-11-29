"""Incremental, resumable orchestrator for PannaData (blocs A+B+C+D) sync into Vega RDS."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import urllib.request

from .catalog import asset_sort_key, classify_asset, discover_github_assets
from .ingest import (
    load_events,
    load_fbref_asset,
    load_fixtures,
    load_lineups,
    load_match_actions,
    load_player_stats,
    load_players_bio,
    load_shot_aggregates,
    load_shot_events,
    load_squads,
    load_understat_asset,
    load_xmetrics,
    read_players_bio_map,
)


def _log(event: str, **fields):
    print(json.dumps({"event": event, "at": datetime.now(timezone.utc).isoformat(), **fields}, default=str), flush=True)


def _materialize_ephemeral(asset: dict, scratch_dir: Path, token: str | None = None) -> tuple[Path, bool]:
    """Return (local_path, should_delete_after_use). Remote downloads go to ephemeral scratch and are always deleted."""
    if asset.get("path"):
        return Path(asset["path"]), False
    url = asset["url"]
    if url.startswith("file://"):
        return Path(url.removeprefix("file://")), False
    scratch_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = scratch_dir / f"{asset['release_tag']}__{asset['name']}.tmp"
    headers = {"User-Agent": "vega-sport-panna-sync"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=180) as resp, tmp_path.open("wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)
    return tmp_path, True


def _asset_is_current(conn, release_tag: str, name: str, sha256: str | None, updated_at: str | None) -> bool:
    row = conn.execute(
        "SELECT status, asset_sha256, asset_updated_at FROM ops.panna_sync_state WHERE release_tag=%s AND asset_name=%s",
        (release_tag, name),
    ).fetchone()
    if not row or row[0] != "ok":
        return False
    if sha256 and row[1]:
        return row[1] == sha256
    if updated_at and row[2]:
        try:
            u = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
            return row[2] == u
        except ValueError:
            pass
    return False


def _set_state(conn, asset: dict, status: str, *, rows_processed: int = 0, rows_written: int = 0, checkpoint: str | None = None, error_code: str | None = None, error_detail: str | None = None):
    with conn.transaction():
        conn.execute(
            """INSERT INTO ops.panna_sync_state
                 (release_tag, asset_name, asset_sha256, asset_size, asset_updated_at, status,
                  rows_processed, rows_written, checkpoint, error_code, error_detail, started_at, completed_at, updated_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                       CASE WHEN %s = 'running' THEN now() END,
                       CASE WHEN %s = 'ok' THEN now() END,
                       now())
               ON CONFLICT (release_tag, asset_name) DO UPDATE
               SET asset_sha256 = coalesce(EXCLUDED.asset_sha256, ops.panna_sync_state.asset_sha256),
                   asset_size = coalesce(EXCLUDED.asset_size, ops.panna_sync_state.asset_size),
                   asset_updated_at = coalesce(EXCLUDED.asset_updated_at, ops.panna_sync_state.asset_updated_at),
                   status = EXCLUDED.status,
                   rows_processed = EXCLUDED.rows_processed,
                   rows_written = EXCLUDED.rows_written,
                   checkpoint = EXCLUDED.checkpoint,
                   error_code = EXCLUDED.error_code,
                   error_detail = EXCLUDED.error_detail,
                   started_at = CASE WHEN EXCLUDED.status = 'running' THEN now() ELSE ops.panna_sync_state.started_at END,
                   completed_at = CASE WHEN EXCLUDED.status = 'ok' THEN now() ELSE ops.panna_sync_state.completed_at END,
                   updated_at = now()""",
            (
                asset["release_tag"], asset["name"], asset.get("sha256"), asset.get("size"),
                asset.get("updated_at"), status, rows_processed, rows_written, checkpoint,
                error_code, (error_detail or "")[:1000] if error_detail else None,
                status, status,
            ),
        )


def run_sync(
    conn,
    *,
    assets: list[dict] | None = None,
    scratch_dir: Path | None = None,
    token: str | None = None,
    only: set[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> dict:
    """Discover (or consume) A+B+C+D PannaData assets and sync them incrementally into core.*."""
    t0 = time.monotonic()
    # Advisory lock prevents overlapping Fargate tasks on the same RDS
    got_lock = conn.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0]
    if not got_lock:
        return {"status": "locked", "assets_processed": 0, "assets_skipped": 0, "rows_written": 0, "errors": 0}

    try:
        if assets is None:
            assets = discover_github_assets(token=token or os.environ.get("GITHUB_TOKEN"))
        else:
            assets = sorted([a for a in assets if classify_asset(a["release_tag"], a["name"]) is not None], key=asset_sort_key)

        if only:
            assets = [
                a for a in assets
                if a["name"] in only or a["release_tag"] in only or classify_asset(a["release_tag"], a["name"]) in only
            ]

        scratch = Path(scratch_dir) if scratch_dir else Path(tempfile.mkdtemp(prefix="vega-panna-scratch-"))
        country_cache = {r[0] for r in conn.execute("SELECT code FROM core.countries")}
        season_cache = {r[0] for r in conn.execute("SELECT id FROM core.seasons")}
        bio_map: dict[str, dict] = {}
        players_bio_asset = next((a for a in assets if classify_asset(a["release_tag"], a["name"]) == "opta_players"), None)

        def _ensure_bio_map():
            nonlocal bio_map
            if bio_map or players_bio_asset is None:
                return
            p_path = None
            p_del = False
            try:
                p_path, p_del = _materialize_ephemeral(players_bio_asset, scratch, token=token or os.environ.get("GITHUB_TOKEN"))
                _, _, bio_map = read_players_bio_map(p_path)
            except Exception as exc:
                _log("bio_preload_warn", detail=str(exc)[:300])
            finally:
                if p_del and p_path is not None:
                    p_path.unlink(missing_ok=True)

        processed = 0
        skipped = 0
        total_written = 0
        errors = 0
        details = {}

        for asset in assets:
            tag = asset["release_tag"]
            name = asset["name"]
            handler = classify_asset(tag, name)
            if handler is None:
                continue

            # Preload bio_map even if opta_players.parquet is already up-to-date? Only when needed by lineups/stats.
            if not dry_run and not force and _asset_is_current(conn, tag, name, asset.get("sha256"), asset.get("updated_at")):
                skipped += 1
                continue

            _log("asset_start", release=tag, asset=name, handler=handler, dry_run=dry_run)
            if not dry_run:
                _set_state(conn, asset, "running")

            local_path = None
            should_delete = False
            try:
                local_path, should_delete = _materialize_ephemeral(asset, scratch, token=token or os.environ.get("GITHUB_TOKEN"))
                t_asset = time.monotonic()

                if handler == "opta_fixtures":
                    r_proc, r_writ, info = load_fixtures(conn, local_path, country_cache, season_cache, dry_run=dry_run)
                    details[name] = info
                elif dry_run:
                    r_proc, r_writ = 0, 0
                elif handler == "opta_players":
                    r_proc, r_writ, bio_map = load_players_bio(conn, local_path, country_cache)
                elif handler == "squads":
                    r_proc, r_writ = load_squads(conn, local_path, country_cache, season_cache)
                elif handler == "opta_lineups":
                    _ensure_bio_map()
                    r_proc, r_writ = load_lineups(conn, local_path, bio_map, country_cache)
                elif handler == "opta_events":
                    r_proc, r_writ = load_events(conn, local_path)
                elif handler == "opta_shot_events":
                    r_proc, r_writ = load_shot_events(conn, local_path)
                elif handler == "opta_shots":
                    r_proc, r_writ = load_shot_aggregates(conn, local_path)
                elif handler == "opta_player_stats":
                    _ensure_bio_map()
                    r_proc, r_writ = load_player_stats(conn, local_path, bio_map, country_cache)
                elif handler == "opta_xmetrics_bymatch":
                    r_proc, r_writ = load_xmetrics(conn, local_path)
                elif handler == "opta_match_actions":
                    r_proc, r_writ = load_match_actions(conn, local_path)
                elif tag == "fbref-latest":
                    r_proc, r_writ = load_fbref_asset(conn, name, local_path)
                elif tag == "understat-latest":
                    r_proc, r_writ = load_understat_asset(conn, name, local_path)
                else:
                    r_proc, r_writ = 0, 0

                if not dry_run:
                    _set_state(conn, asset, "ok", rows_processed=r_proc, rows_written=r_writ, checkpoint="complete")
                processed += 1
                total_written += r_writ
                _log("asset_done", release=tag, asset=name, rows_processed=r_proc, rows_written=r_writ, seconds=round(time.monotonic() - t_asset, 2))

            except Exception as exc:
                errors += 1
                err_code = type(exc).__name__.upper()[:60]
                if not dry_run and not conn.closed:
                    try:
                        _set_state(conn, asset, "error", error_code=err_code, error_detail=str(exc))
                    except Exception:
                        pass
                _log("asset_error", release=tag, asset=name, error_code=err_code, detail=str(exc)[:300])
                if conn.closed:
                    break
            finally:
                if should_delete and local_path is not None:
                    local_path.unlink(missing_ok=True)

        summary = {
            "status": "ok" if errors == 0 else "partial",
            "assets_processed": processed,
            "assets_skipped": skipped,
            "rows_written": total_written,
            "errors": errors,
            "seconds": round(time.monotonic() - t0, 2),
            "details": details,
        }
        _log("sync_complete", **{k: v for k, v in summary.items() if k != "details"})
        return summary
    finally:
        if not conn.closed:
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")
            except Exception:
                pass
