"""Incremental, resumable orchestrator for PannaData (blocs A+B+C+D) sync into Vega RDS."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import urllib.request
import uuid

from .catalog import asset_sort_key, classify_asset, discover_github_assets
from .ingest import (
    _drain_shots_agg_pending,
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
from .reep import (
    REEP_RELEASE_JSON_SHA256,
    REEP_RELEASE_STAMP,
    build_reep_index,
    collect_db_candidate_keys,
    record_reep_attribution,
    stage_reverse_transfermarkt_reads,
    promote_staged_reverse_transfermarkt,
    generate_stub_merge_reviews,
    verify_and_prepare_reep_dir,
)


def _log(event: str, **fields):
    print(json.dumps({"event": event, "at": datetime.now(timezone.utc).isoformat(), **fields}, default=str), flush=True)


_HEX_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class PannaIntegrityError(RuntimeError):
    """Raised when a PannaData asset fails byte-size or SHA-256 verification (PN-83 / F06)."""


def _hash_local_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def _materialize_ephemeral(
    asset: dict,
    scratch_dir: Path,
    token: str | None = None,
) -> tuple[Path, bool, str, int]:
    """Return (local_path, should_delete_after_use, actual_sha256, actual_size) with SHA-256 & byte-size verification (PN-83 / F06).

    Remote downloads stream to a `.part` file, verify declared size/sha256 before atomic `os.replace`,
    and unlink `.part` immediately on any mismatch or error.
    """
    expected_size = asset.get("size")
    raw_sha = (asset.get("sha256") or "").strip()
    has_sha_prefix = raw_sha.lower().startswith("sha256:")
    expected_sha = raw_sha.lower().removeprefix("sha256:") or None
    # R3-P1-8: Reject explicit empty/malformed "sha256:..." BEFORE both local and remote download branches!
    if has_sha_prefix and (not expected_sha or not _HEX_SHA256_RE.match(expected_sha)):
        raise PannaIntegrityError(f"SHA256_MALFORMED:{asset.get('name')}:expected={raw_sha}")

    def _verify_local_sha(actual_sha: str) -> None:
        if not expected_sha:
            return
        # R2-P1-10: Fail closed on explicit 'sha256:...' digest OR any valid 64-hex digest; preserve bare legacy test labels!
        if has_sha_prefix or _HEX_SHA256_RE.match(expected_sha):
            if actual_sha != expected_sha:
                raise PannaIntegrityError(f"SHA256_MISMATCH:{asset.get('name')}:expected={raw_sha},actual={actual_sha}")

    if asset.get("path"):
        local_p = Path(asset["path"])
        actual_sha, actual_size = _hash_local_file(local_p)
        if expected_size is not None and int(expected_size) > 0 and actual_size != int(expected_size):
            raise PannaIntegrityError(f"SIZE_MISMATCH:{asset.get('name')}:expected={expected_size},actual={actual_size}")
        _verify_local_sha(actual_sha)
        return local_p, False, actual_sha, actual_size

    url = asset["url"]
    if url.startswith("file://"):
        local_p = Path(url.removeprefix("file://"))
        actual_sha, actual_size = _hash_local_file(local_p)
        if expected_size is not None and int(expected_size) > 0 and actual_size != int(expected_size):
            raise PannaIntegrityError(f"SIZE_MISMATCH:{asset.get('name')}:expected={expected_size},actual={actual_size}")
        _verify_local_sha(actual_sha)
        return local_p, False, actual_sha, actual_size

    scratch_dir.mkdir(parents=True, exist_ok=True)
    # P1-12c: Unique per-call suffix prevents concurrent callers in a shared scratch dir from clobbering each other!
    uniq = uuid.uuid4().hex[:8]
    tmp_path = scratch_dir / f"{asset['release_tag']}__{asset['name']}.{uniq}.tmp"
    part_path = scratch_dir / f"{asset['release_tag']}__{asset['name']}.{uniq}.part"
    headers = {"User-Agent": "vega-sport-panna-sync"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    h = hashlib.sha256()
    bytes_written = 0
    try:
        with urllib.request.urlopen(req, timeout=180) as resp, part_path.open("wb") as out:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
                bytes_written += len(chunk)
        actual_sha = h.hexdigest()
        if expected_size is not None and int(expected_size) > 0 and bytes_written != int(expected_size):
            raise PannaIntegrityError(f"SIZE_MISMATCH:{asset.get('name')}:expected={expected_size},actual={bytes_written}")
        if expected_sha and actual_sha != expected_sha:
            raise PannaIntegrityError(f"SHA256_MISMATCH:{asset.get('name')}:expected={expected_sha},actual={actual_sha}")
        os.replace(part_path, tmp_path)
    except Exception:
        part_path.unlink(missing_ok=True)
        raise
    return tmp_path, True, actual_sha, bytes_written


def _is_refreshable_integrity_error(exc: PannaIntegrityError) -> bool:
    """True only for size/digest drift that can result from an upstream mid-sync re-upload."""
    msg = str(exc)
    return msg.startswith(("SIZE_MISMATCH:", "SHA256_MISMATCH:"))


def _is_remote_asset(asset: dict) -> bool:
    if asset.get("path"):
        return False
    url = (asset.get("url") or "").strip().lower()
    return url.startswith(("http://", "https://"))


def _refresh_remote_asset(asset: dict, *, token: str | None = None) -> dict | None:
    """Re-query GitHub release metadata for a single asset's release tag."""
    tag = asset["release_tag"]
    name = asset["name"]
    for candidate in discover_github_assets(token=token, releases=(tag,)):
        if candidate.get("release_tag") == tag and candidate.get("name") == name:
            return candidate
    return None


def _materialize_with_metadata_retry(
    asset: dict,
    scratch_dir: Path,
    *,
    token: str | None = None,
    allow_refresh: bool = False,
) -> tuple[dict, tuple[Path, bool, str, int]]:
    """Materialize an asset, retrying once with fresh GitHub metadata if upstream updated it mid-sync.

    Fails closed (re-raises the original PannaIntegrityError) when refresh is disabled, the asset is
    local, the error is malformed metadata, GitHub cannot be queried, or upstream metadata is unchanged.
    """
    try:
        return asset, _materialize_ephemeral(asset, scratch_dir, token=token)
    except PannaIntegrityError as exc:
        if not allow_refresh or not _is_remote_asset(asset) or not _is_refreshable_integrity_error(exc):
            raise
        try:
            refreshed = _refresh_remote_asset(asset, token=token)
        except Exception as refresh_exc:
            _log(
                "asset_metadata_refresh_warn",
                release=asset.get("release_tag"),
                asset=asset.get("name"),
                detail=f"{type(refresh_exc).__name__}: {str(refresh_exc)[:200]}",
            )
            raise exc from refresh_exc
        if refreshed is None:
            raise
        old_sig = (asset.get("sha256"), asset.get("size"), asset.get("updated_at"), asset.get("url"))
        new_sig = (refreshed.get("sha256"), refreshed.get("size"), refreshed.get("updated_at"), refreshed.get("url"))
        if new_sig == old_sig:
            raise
        _log(
            "asset_metadata_refreshed",
            release=asset["release_tag"],
            asset=asset["name"],
            reason=str(exc)[:200],
            old_size=asset.get("size"),
            new_size=refreshed.get("size"),
            old_sha256=asset.get("sha256"),
            new_sha256=refreshed.get("sha256"),
        )
        return refreshed, _materialize_ephemeral(refreshed, scratch_dir, token=token)


def _asset_is_current(
    conn,
    release_tag: str,
    name: str,
    sha256: str | None,
    updated_at: str | None,
    *,
    reep_stamp: str | None = None,
    replay_external: bool = False,
) -> bool:
    row = conn.execute(
        "SELECT status, asset_sha256, asset_updated_at, checkpoint FROM ops.panna_sync_state WHERE release_tag=%s AND asset_name=%s",
        (release_tag, name),
    ).fetchone()
    if not row or row[0] != "ok":
        return False
    # PN-62 / P1-5: Allow targeted replay of frozen FBref/Understat assets when a newer Reep pin unlocks skipped rows.
    # Parse exact token (avoiding substring prefix collisions like reep=2026-11-23.1 matching reep=2026-11-23.10!).
    if release_tag in ("fbref-latest", "understat-latest") and reep_stamp:
        import re as _re

        ckpt = row[3] or ""
        m_reep = _re.search(r"(?:^|[:;])reep=([^:;]+)(?:$|[:;])", ckpt)
        ckpt_stamp = m_reep.group(1) if m_reep else None
        if replay_external and ckpt_stamp != reep_stamp:
            return False
        if ckpt_stamp is not None and ckpt_stamp != reep_stamp:
            return False
    s_clean = (sha256 or "").strip()
    if s_clean:
        # R4-P1-4: Validate sha256 BEFORE checking row[1] and never fall through to timestamp
        # equality when caller supplies a digest while stored asset_sha256 is NULL!
        if s_clean.lower().startswith("sha256:"):
            s_hex = s_clean.lower().removeprefix("sha256:")
            if not _HEX_SHA256_RE.match(s_hex):
                return False
            if not row[1]:
                return False
            return row[1].strip().lower().removeprefix("sha256:") == s_hex
        if not row[1]:
            return False
        if _HEX_SHA256_RE.match(s_clean):
            return row[1].strip().lower().removeprefix("sha256:") == s_clean.lower()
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
    calc_conn=None,
    assets: list[dict] | None = None,
    scratch_dir: Path | None = None,
    token: str | None = None,
    only: set[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
    with_reep: bool = False,
    reep_dir: Path | None = None,
    reep_expected_stamp: str = REEP_RELEASE_STAMP,
    reep_expected_sha256: str = REEP_RELEASE_JSON_SHA256,
    replay_external: bool = False,
    reep_reverse_tm: bool = False,
    recent_days: int | None = None,
) -> dict:
    """Discover (or consume) A+B+C+D PannaData assets and sync them incrementally into core.*."""
    t0 = time.monotonic()
    env_reep_dir = os.environ.get("VEGA_REEP_DIR")
    eff_reep_dir = Path(reep_dir) if reep_dir is not None else (Path(env_reep_dir) if env_reep_dir else None)
    use_reep = bool(with_reep or eff_reep_dir is not None or os.environ.get("VEGA_REEP_ENABLED") == "1")
    # Advisory lock prevents overlapping Fargate tasks on the same RDS
    got_lock = conn.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0]
    if not got_lock:
        return {
            "status": "locked",
            "reep_status": ("locked" if use_reep else "disabled"),
            "assets_processed": 0,
            "assets_skipped": 0,
            "rows_written": 0,
            "errors": 0,
        }

    reep_files = None
    reep_index = None
    reep_projected = False
    opta_keys_added = False
    ephemeral_scratch: Path | None = None
    discovered_from_github = assets is None
    eff_token = token or os.environ.get("GITHUB_TOKEN")
    eff_recent_days = int(recent_days) if (recent_days is not None and int(recent_days) > 0 and not force) else None
    sync_started_at = conn.execute("SELECT now()").fetchone()[0] if eff_recent_days is not None else None
    try:
        if assets is None:
            assets = discover_github_assets(token=eff_token)
        else:
            assets = sorted([a for a in assets if classify_asset(a["release_tag"], a["name"]) is not None], key=asset_sort_key)

        if only:
            assets = [
                a for a in assets
                if a["name"] in only or a["release_tag"] in only or classify_asset(a["release_tag"], a["name"]) in only
            ]

        if scratch_dir is not None:
            scratch = Path(scratch_dir)
        else:
            scratch = Path(tempfile.mkdtemp(prefix="vega-panna-scratch-"))
            ephemeral_scratch = scratch
        country_cache = {r[0] for r in conn.execute("SELECT code FROM core.countries")}
        season_cache = {r[0] for r in conn.execute("SELECT id FROM core.seasons")}
        bio_map: dict[str, dict] = {}
        players_bio_asset = next((a for a in assets if classify_asset(a["release_tag"], a["name"]) == "opta_players"), None)

        # Stage 0 Reep preparation strictly OUTSIDE any DB transaction; fail-soft on any error (PN-60).
        if use_reep:
            from .reep import _record_reep_load_state, reset_last_reep_load_state

            reset_last_reep_load_state()
            try:
                reep_files = verify_and_prepare_reep_dir(
                    reep_dir=eff_reep_dir,
                    scratch_dir=scratch,
                    expected_stamp=reep_expected_stamp,
                    expected_release_sha256=reep_expected_sha256,
                )
                bridges_size = reep_files.files["bridges.parquet"].stat().st_size
                if bridges_size > 20 * 1024 * 1024:
                    cands = collect_db_candidate_keys(conn)
                    reep_index = build_reep_index(reep_files, candidate_keys=cands)
                    reep_projected = True
                else:
                    reep_index = build_reep_index(reep_files, candidate_keys=None)
                if not dry_run:
                    record_reep_attribution(conn, reep_files)
            except Exception as exc:
                _record_reep_load_state("degraded", error=f"{type(exc).__name__}: {str(exc)[:200]}")
                _log("reep_load_warn", detail=str(exc)[:300])
                reep_index = None

        def _ensure_bio_map():
            nonlocal bio_map, players_bio_asset
            if bio_map or players_bio_asset is None:
                return
            p_path = None
            p_del = False
            try:
                players_bio_asset, mat = _materialize_with_metadata_retry(
                    players_bio_asset,
                    scratch,
                    token=eff_token,
                    allow_refresh=discovered_from_github,
                )
                p_path, p_del = mat[0], mat[1]
                _, _, bio_map = read_players_bio_map(p_path)
            except PannaIntegrityError:
                raise
            except Exception as exc:
                _log("bio_preload_warn", detail=str(exc)[:300])
            finally:
                if p_del and p_path is not None:
                    p_path.unlink(missing_ok=True)

        # P1-4: Drain any pending _shots_agg_pending entries at startup BEFORE skipping unchanged assets!
        if not dry_run:
            _drain_shots_agg_pending(conn, calc_conn=calc_conn)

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

            if not dry_run and not force and _asset_is_current(
                conn,
                tag,
                name,
                asset.get("sha256"),
                asset.get("updated_at"),
                reep_stamp=(reep_index.stamp if reep_index is not None else None),
                replay_external=replay_external,
            ):
                skipped += 1
                continue

            # Only enable incremental skipping for assets whose previous import completed cleanly ('ok');
            # retries after a crashed/errored run (or brand-new assets) reload fully so partial batch
            # commits and fixture updates from a failed run are always recovered.
            prev_row = (
                conn.execute(
                    "SELECT status, started_at FROM ops.panna_sync_state WHERE release_tag=%s AND asset_name=%s",
                    (tag, name),
                ).fetchone()
                if (eff_recent_days is not None and not dry_run)
                else None
            )
            if eff_recent_days is not None and prev_row and prev_row[0] == "ok":
                asset_recent_days = eff_recent_days
                prev_started_at = prev_row[1]
                asset_cutoff = (
                    min(sync_started_at, prev_started_at)
                    if (sync_started_at is not None and prev_started_at is not None)
                    else (prev_started_at or sync_started_at)
                )
            else:
                asset_recent_days = None
                asset_cutoff = sync_started_at

            _log("asset_start", release=tag, asset=name, handler=handler, dry_run=dry_run)
            if not dry_run:
                _set_state(conn, asset, "running")

            local_path = None
            should_delete = False
            verified_asset = asset
            try:
                asset, mat = _materialize_with_metadata_retry(
                    asset,
                    scratch,
                    token=eff_token,
                    allow_refresh=discovered_from_github,
                )
                local_path, should_delete = mat[0], mat[1]
                verified_asset = asset
                if len(mat) >= 4:
                    raw_sha = (asset.get("sha256") or "").strip().lower().removeprefix("sha256:")
                    persisted_sha = mat[2] if (should_delete or not raw_sha or _HEX_SHA256_RE.match(raw_sha)) else asset["sha256"]
                    verified_asset = {**asset, "sha256": persisted_sha, "size": mat[3]}
                t_asset = time.monotonic()

                # Refresh projected Reep index before external loaders if Opta handlers added new Opta keys
                if reep_projected and opta_keys_added and reep_files is not None and tag in ("fbref-latest", "understat-latest"):
                    try:
                        cands = collect_db_candidate_keys(conn)
                        reep_index = build_reep_index(reep_files, candidate_keys=cands)
                        opta_keys_added = False
                    except Exception as exc:
                        _log("reep_refresh_warn", detail=str(exc)[:300])

                if handler == "opta_fixtures":
                    r_proc, r_writ, info = load_fixtures(
                        conn, local_path, country_cache, season_cache, dry_run=dry_run, reep_index=reep_index,
                    )
                    details[name] = info
                    opta_keys_added = True
                elif dry_run:
                    r_proc, r_writ = 0, 0
                elif handler == "opta_players":
                    r_proc, r_writ, bio_map = load_players_bio(conn, local_path, country_cache)
                    opta_keys_added = True
                elif handler == "squads":
                    r_proc, r_writ = load_squads(conn, local_path, country_cache, season_cache)
                elif handler == "opta_lineups":
                    _ensure_bio_map()
                    r_proc, r_writ = load_lineups(
                        conn,
                        local_path,
                        bio_map,
                        country_cache,
                        reep_index=reep_index,
                        recent_days=asset_recent_days,
                        sync_started_at=asset_cutoff,
                    )
                    opta_keys_added = True
                elif handler == "opta_events":
                    r_proc, r_writ = load_events(
                        conn, local_path, recent_days=asset_recent_days, sync_started_at=asset_cutoff,
                    )
                elif handler == "opta_shot_events":
                    r_proc, r_writ = load_shot_events(
                        conn,
                        local_path,
                        calc_conn=calc_conn,
                        recent_days=asset_recent_days,
                        sync_started_at=asset_cutoff,
                    )
                elif handler == "opta_shots":
                    r_proc, r_writ = load_shot_aggregates(
                        conn, local_path, recent_days=asset_recent_days, sync_started_at=asset_cutoff,
                    )
                elif handler == "opta_player_stats":
                    _ensure_bio_map()
                    r_proc, r_writ = load_player_stats(
                        conn,
                        local_path,
                        bio_map,
                        country_cache,
                        reep_index=reep_index,
                        recent_days=asset_recent_days,
                        sync_started_at=asset_cutoff,
                    )
                    opta_keys_added = True
                elif handler == "opta_xmetrics_bymatch":
                    r_proc, r_writ = load_xmetrics(
                        conn, local_path, recent_days=asset_recent_days, sync_started_at=asset_cutoff,
                    )
                elif handler == "opta_match_actions":
                    r_proc, r_writ = load_match_actions(
                        conn, local_path, recent_days=asset_recent_days, sync_started_at=asset_cutoff,
                    )
                elif tag == "fbref-latest":
                    r_proc, r_writ = load_fbref_asset(conn, name, local_path, reep_index=reep_index)
                elif tag == "understat-latest":
                    r_proc, r_writ = load_understat_asset(conn, name, local_path, reep_index=reep_index)
                else:
                    r_proc, r_writ = 0, 0

                if not dry_run:
                    ckpt = f"complete:reep={reep_index.stamp}" if reep_index is not None else "complete"
                    _set_state(conn, verified_asset, "ok", rows_processed=r_proc, rows_written=r_writ, checkpoint=ckpt)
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

        if reep_index is not None and reep_reverse_tm and not dry_run and not conn.closed:
            try:
                if reep_projected and opta_keys_added and reep_files is not None:
                    cands = collect_db_candidate_keys(conn)
                    reep_index = build_reep_index(reep_files, candidate_keys=cands)
                    opta_keys_added = False
                details["reep_reverse_tm_staged"] = stage_reverse_transfermarkt_reads(conn, reep_index)
                details["reep_reverse_tm_promoted"] = promote_staged_reverse_transfermarkt(conn, reep_index)
                details["reep_stub_merge_reviews"] = generate_stub_merge_reviews(conn, reep_index)
            except Exception as exc:
                _log("reep_reverse_tm_warn", detail=str(exc)[:300])

        sync_status = "ok" if errors == 0 else "partial"
        reep_status = "disabled"
        reep_error = None
        if use_reep:
            from .reep import get_last_reep_load_state

            load_state = get_last_reep_load_state()
            if load_state.get("status") == "ok" and reep_index is not None:
                reep_status = "ok"
            else:
                reep_status = "degraded"
                reep_error = load_state.get("error") or ("reep_index_unavailable" if reep_index is None else None)
                if sync_status == "ok":
                    sync_status = "degraded"
        summary = {
            "status": sync_status,
            "reep_status": reep_status,
            "assets_processed": processed,
            "assets_skipped": skipped,
            "rows_written": total_written,
            "errors": errors,
            "seconds": round(time.monotonic() - t0, 2),
            "recent_days": eff_recent_days,
            "details": details,
        }
        if reep_error is not None:
            summary["reep_error"] = reep_error
        _log("sync_complete", **{k: v for k, v in summary.items() if k != "details"})
        return summary
    finally:
        if reep_files is not None and reep_files.is_ephemeral:
            shutil.rmtree(reep_files.directory, ignore_errors=True)
        if ephemeral_scratch is not None:
            shutil.rmtree(ephemeral_scratch, ignore_errors=True)
        if not conn.closed:
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")
            except Exception:
                pass
