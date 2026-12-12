"""Streamed PyArrow Parquet admission and identity reconciliation for Vega-LEM v5.1 (`e510585`).

Implements Phase 2 / PRs 11-12 of the Vega-Prediction production integration architecture
(GPT-6.3 Astra §10, §13.1, §24, §25 Gate A):
- Streams Parquet files strictly via `pyarrow.parquet.ParquetFile.iter_batches(batch_size=...)`
  (NEVER loads full multi-million-row tables into Python lists/pandas — safe on 1 GiB Fargate).
- Independently verifies Gate A invariants BEFORE ingesting a single row:
  - File SHA-256 digest matches manifest.
  - `schema_version == "5.1"` (rejects v3.1 / v4.0 / unknown schemas).
  - Exact manifest column schema and primary-key uniqueness across batches.
  - Denies `_research_oof` and `_legacy` regimes for chronological/production ingestion.
  - Enforces `shooter_placement_enabled == False`, `gk_adjustment == "shadow_only"`,
    `fit_end < match_date` on strict as-of shot files, and `psxg IS NULL` when `NOT has_valid_gm102`.
  - Strips realized `is_goal` labels so `ml_shadow.shot_predictions` never carries realized targets.
- Reconciles Opta provider keys against `core.provider_ids`, preserving nullable `shooter_id` /
  `goalkeeper_id` and recording every unresolved identity into `ml_shadow.ingestion_exclusions`.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence
from uuid import UUID

import pyarrow.parquet as pq

from . import ml_registry

EXPECTED_SCHEMA_VERSION = "5.1"
DEFAULT_BATCH_SIZE = 8192

DENIED_CHRONOLOGICAL_REGIMES = frozenset({"research_oof", "legacy", "retrospective_research"})
ALLOWED_SHOT_REGIMES = frozenset({"historical_asof", "production_frozen", "completed_match_serving"})

SHOT_BRIDGE_REQUIRED_COLUMNS = (
    "match_id",
    "event_id",
    "team_id",
    "shooter_id",
    "gk_player_id",
    "period_id",
    "minute",
    "second",
    "is_penalty",
    "is_on_target",
    "has_valid_gm102",
    "match_date",
    "schema_version",
    "shooter_placement_enabled",
    "gk_adjustment",
    "available_after",
    "fit_end",
    "is_strict_asof",
    "model_id",
    "regime",
    "xg_v5_1",
    "psxg_v5_1",
)

# Columns read from the shot Parquet (explicitly EXCLUDES realized `is_goal`!).
_SHOT_READ_COLUMNS = list(SHOT_BRIDGE_REQUIRED_COLUMNS)


class LemAdmissionError(ValueError):
    """Raised when a Vega-LEM v5.1 artifact fails Gate A validation or regime checks."""


def _parse_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    if not text or text.lower() in ("nat", "none", "nan"):
        return None
    return date.fromisoformat(text[:10])


def _parse_available_at(val: Any, fallback_date: date | None) -> datetime:
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc) if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day, tzinfo=timezone.utc)
    if val is not None:
        text = str(val).strip()
        if text and text.lower() not in ("nat", "none", "nan"):
            if len(text) == 10 and text[4] == "-" and text[7] == "-":
                d = date.fromisoformat(text)
                return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    if fallback_date is not None:
        return datetime(fallback_date.year, fallback_date.month, fallback_date.day, tzinfo=timezone.utc)
    raise LemAdmissionError("Shot row missing both available_after and match_date")


def validate_v51_manifest(
    manifest: Mapping[str, Any],
    parquet_path: Path | str,
    *,
    required_columns: Sequence[str],
    require_chronological: bool = True,
    allowed_regimes: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Validate a Vega-LEM v5.1 JSON manifest and verify the Parquet file digest & Arrow schema."""
    path = Path(parquet_path)
    if not path.is_file():
        raise LemAdmissionError(f"Parquet file not found: {path}")

    schema_ver = str(manifest.get("schema_version", "")).strip()
    if schema_ver != EXPECTED_SCHEMA_VERSION:
        raise LemAdmissionError(
            f"Unsupported schema_version {schema_ver!r}; Vega-LEM v5.1 requires {EXPECTED_SCHEMA_VERSION!r}"
        )

    declared_sha = manifest.get("sha256")
    if not declared_sha:
        raise LemAdmissionError("Manifest missing sha256")
    try:
        verified_sha = ml_registry.verify_artifact_sha256(path, declared_sha)
    except ml_registry.GateAValidationError as exc:
        raise LemAdmissionError(str(exc)) from exc

    regime = str(manifest.get("regime", "")).strip()
    is_strict = bool(manifest.get("is_strict_asof", False))
    if require_chronological:
        if regime in DENIED_CHRONOLOGICAL_REGIMES or not is_strict:
            raise LemAdmissionError(
                f"Artifact {manifest.get('artifact_name')!r} with regime={regime!r}, is_strict_asof={is_strict} "
                "is denied for chronological/production inputs"
            )
    if allowed_regimes is not None and regime not in allowed_regimes:
        raise LemAdmissionError(
            f"Artifact {manifest.get('artifact_name')!r} regime {regime!r} not in allowed {sorted(allowed_regimes)}"
        )

    pf = pq.ParquetFile(path)
    actual_cols = list(pf.schema_arrow.names)
    declared_cols = manifest.get("columns")
    if declared_cols is not None and list(declared_cols) != actual_cols:
        raise LemAdmissionError(
            f"Parquet columns mismatch manifest for {manifest.get('artifact_name')!r}"
        )
    missing = [c for c in required_columns if c not in actual_cols]
    if missing:
        raise LemAdmissionError(f"Parquet missing required columns: {missing}")

    declared_rows = manifest.get("n_rows")
    actual_rows = int(pf.metadata.num_rows)
    if declared_rows is not None and int(declared_rows) != actual_rows:
        raise LemAdmissionError(
            f"Parquet row count {actual_rows} != manifest n_rows {declared_rows}"
        )

    return {
        "artifact_name": str(manifest.get("artifact_name", path.stem)),
        "sha256": verified_sha,
        "regime": regime,
        "is_strict_asof": is_strict,
        "n_rows": actual_rows,
        "columns": actual_cols,
        "model": str(manifest.get("model", "")),
        "primary_key": list(manifest.get("primary_key", ())),
    }


def iter_parquet_column_batches(
    parquet_path: Path | str,
    columns: Sequence[str],
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> Iterator[dict[str, list[Any]]]:
    """Stream bounded column dicts from a Parquet file via `ParquetFile.iter_batches` (never full-table load)."""
    pf = pq.ParquetFile(parquet_path)
    col_list = list(columns)
    for batch in pf.iter_batches(batch_size=int(batch_size), columns=col_list):
        yield {name: batch.column(idx).to_pylist() for idx, name in enumerate(col_list)}


def _resolve_provider_batch(
    conn,
    *,
    entity_type: str,
    provider: str,
    keys: set[str],
) -> dict[str, int]:
    """Resolve a bounded batch of provider keys against `core.provider_ids`."""
    if not keys:
        return {}
    rows = conn.execute(
        """SELECT provider_key, entity_id
           FROM core.provider_ids
           WHERE entity_type = %s AND provider = %s AND provider_key = ANY(%s)""",
        (entity_type, provider, sorted(keys)),
    ).fetchall()
    return {str(k): int(eid) for k, eid in rows}


def _resolve_match_seasons(conn, match_ids: set[int]) -> dict[int, int]:
    if not match_ids:
        return {}
    rows = conn.execute(
        "SELECT id, season_id FROM core.matches WHERE id = ANY(%s)",
        (sorted(match_ids),),
    ).fetchall()
    return {int(mid): int(sid) for mid, sid in rows}


def compute_identity_map_sha256(
    match_map: Mapping[str, int],
    team_map: Mapping[str, int],
    player_map: Mapping[str, int],
) -> bytes:
    payload = {
        "matches": sorted(match_map.items()),
        "teams": sorted(team_map.items()),
        "players": sorted(player_map.items()),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).digest()


def _clean_opt_key(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, float) and math.isnan(val):
        return None
    text = str(val).strip()
    if not text or text.lower() in ("none", "nan", "null", ""):
        return None
    return text


def _recipes_for_regime(regime: str, model_id: str) -> tuple[str, str]:
    mid = (model_id or "").strip()
    if regime == "production_frozen":
        return "v4_stack_xg", "v5_nested_stack_psxg"
    if mid:
        return f"{mid}:xg", f"{mid}:psxg"
    return "rolling_geometry_EB_51:xg", "rolling_geometry_EB_51:psxg"


def ingest_shot_predictions_parquet(
    conn,
    *,
    release_id: UUID | str,
    manifest: Mapping[str, Any],
    parquet_path: Path | str,
    provider: str = "opta",
    batch_size: int = DEFAULT_BATCH_SIZE,
    require_chronological: bool = True,
) -> dict[str, Any]:
    """Stream and validate a Vega-LEM v5.1 shot bridge Parquet into `ml_shadow.shot_predictions`.

    Enforces Gate A manifest/SHA-256/regime checks, excludes realized `is_goal` labels, preserves
    nullable `shooter_id` and `goalkeeper_id`, logs every unresolved match/team/player key to
    `ml_shadow.ingestion_exclusions`, and uses `ON CONFLICT DO NOTHING` for idempotent restarts.
    """
    rid = ml_registry.parse_uuid(release_id, field_name="release_id")
    ml_registry.verify_release_permitted(conn, rid, "completed_match_serving")

    meta = validate_v51_manifest(
        manifest,
        parquet_path,
        required_columns=SHOT_BRIDGE_REQUIRED_COLUMNS,
        require_chronological=require_chronological,
        allowed_regimes=ALLOWED_SHOT_REGIMES,
    )
    artifact_name = meta["artifact_name"]
    artifact_sha = meta["sha256"]
    manifest_regime = meta["regime"]

    seen_pks: set[tuple[str, str]] = set()
    rows_read = 0
    rows_inserted = 0
    rows_skipped_duplicate = 0
    exclusions_logged = 0
    batches_processed = 0

    for cols in iter_parquet_column_batches(parquet_path, _SHOT_READ_COLUMNS, batch_size=batch_size):
        batches_processed += 1
        n = len(cols["event_id"])
        if n == 0:
            continue

        raw_mkeys: set[str] = set()
        raw_tkeys: set[str] = set()
        raw_pkeys: set[str] = set()
        for i in range(n):
            mk = _clean_opt_key(cols["match_id"][i])
            if mk:
                raw_mkeys.add(mk)
            tk = _clean_opt_key(cols["team_id"][i])
            if tk:
                raw_tkeys.add(tk)
            sk = _clean_opt_key(cols["shooter_id"][i])
            if sk:
                raw_pkeys.add(sk)
            gk = _clean_opt_key(cols["gk_player_id"][i])
            if gk:
                raw_pkeys.add(gk)

        match_map = _resolve_provider_batch(conn, entity_type="match", provider=provider, keys=raw_mkeys)
        season_map = _resolve_match_seasons(conn, set(match_map.values()))
        team_map = _resolve_provider_batch(conn, entity_type="team", provider=provider, keys=raw_tkeys)
        player_map = _resolve_provider_batch(conn, entity_type="player", provider=provider, keys=raw_pkeys)
        id_map_sha = compute_identity_map_sha256(match_map, team_map, player_map)

        shot_params: list[tuple[Any, ...]] = []
        excl_params: list[tuple[Any, ...]] = []

        for i in range(n):
            rows_read += 1
            raw_mid = _clean_opt_key(cols["match_id"][i])
            ev_key = _clean_opt_key(cols["event_id"][i])
            if not raw_mid or not ev_key:
                raise LemAdmissionError(f"Shot row {rows_read} missing match_id or event_id")

            pk = (raw_mid, ev_key)
            if pk in seen_pks:
                raise LemAdmissionError(f"Duplicate primary key in Parquet: {pk}")
            seen_pks.add(pk)

            row_ver = str(cols["schema_version"][i]).strip()
            if row_ver != EXPECTED_SCHEMA_VERSION:
                raise LemAdmissionError(f"Row {pk} schema_version={row_ver!r} != {EXPECTED_SCHEMA_VERSION!r}")
            row_regime = str(cols["regime"][i]).strip()
            if row_regime != manifest_regime:
                raise LemAdmissionError(f"Row {pk} regime={row_regime!r} != manifest regime={manifest_regime!r}")
            if bool(cols["shooter_placement_enabled"][i]):
                raise LemAdmissionError(f"Row {pk} violates v5.1 invariant: shooter_placement_enabled must be False")
            if str(cols["gk_adjustment"][i]).strip() != "shadow_only":
                raise LemAdmissionError(f"Row {pk} violates v5.1 invariant: gk_adjustment must be 'shadow_only'")

            md = _parse_date(cols["match_date"][i])
            fit_end = _parse_date(cols["fit_end"][i])
            if meta["is_strict_asof"]:
                if not bool(cols["is_strict_asof"][i]):
                    raise LemAdmissionError(f"Row {pk} has is_strict_asof=False inside strict as-of artifact")
                if fit_end is not None and md is not None and not (fit_end < md):
                    raise LemAdmissionError(f"Row {pk} violates causality: fit_end ({fit_end}) >= match_date ({md})")

            xg_val = cols["xg_v5_1"][i]
            if xg_val is None or not math.isfinite(float(xg_val)) or not (0.0 <= float(xg_val) <= 1.0):
                raise LemAdmissionError(f"Row {pk} invalid xg_v5_1={xg_val!r}")
            xg_f = float(xg_val)

            has_gm102 = bool(cols["has_valid_gm102"][i])
            is_ot = bool(cols["is_on_target"][i])
            is_pen = bool(cols["is_penalty"][i])
            raw_psxg = cols["psxg_v5_1"][i]
            if raw_psxg is None or (isinstance(raw_psxg, float) and math.isnan(raw_psxg)):
                psxg_f = None
            else:
                psxg_f = float(raw_psxg)
                if not math.isfinite(psxg_f) or not (0.0 <= psxg_f <= 1.0):
                    raise LemAdmissionError(f"Row {pk} invalid psxg_v5_1={raw_psxg!r}")
                if not has_gm102:
                    raise LemAdmissionError(
                        f"Row {pk} has non-null psxg_v5_1={psxg_f} despite has_valid_gm102=False"
                    )

            internal_mid = match_map.get(raw_mid)
            if internal_mid is None or internal_mid not in season_map:
                excl_params.append((
                    rid,
                    artifact_name,
                    f"{raw_mid}:{ev_key}",
                    "UNRESOLVED_MATCH_ID",
                    "match",
                    raw_mid,
                    artifact_sha,
                ))
                continue

            sid = season_map[internal_mid]
            qflags = 0

            raw_tid = _clean_opt_key(cols["team_id"][i])
            internal_tid = team_map.get(raw_tid) if raw_tid else None
            if raw_tid and internal_tid is None:
                qflags |= 1
                excl_params.append((
                    rid, artifact_name, f"{raw_mid}:{ev_key}", "UNRESOLVED_TEAM_ID", "team", raw_tid, artifact_sha
                ))

            raw_shooter = _clean_opt_key(cols["shooter_id"][i])
            internal_shooter = player_map.get(raw_shooter) if raw_shooter else None
            if raw_shooter and internal_shooter is None:
                qflags |= 2
                excl_params.append((
                    rid, artifact_name, f"{raw_mid}:{ev_key}", "UNRESOLVED_SHOOTER_ID", "player", raw_shooter, artifact_sha
                ))

            raw_gk = _clean_opt_key(cols["gk_player_id"][i])
            internal_gk = player_map.get(raw_gk) if raw_gk else None
            if raw_gk and internal_gk is None:
                qflags |= 4
                excl_params.append((
                    rid, artifact_name, f"{raw_mid}:{ev_key}", "UNRESOLVED_GOALKEEPER_ID", "player", raw_gk, artifact_sha
                ))

            xg_recipe, psxg_recipe = _recipes_for_regime(manifest_regime, str(cols["model_id"][i] or ""))
            avail_ts = _parse_available_at(cols["available_after"][i], md)
            period_id = int(cols["period_id"][i]) if cols["period_id"][i] is not None else 1

            shot_params.append((
                rid,
                manifest_regime,
                sid,
                internal_mid,
                ev_key,
                None,
                internal_tid,
                internal_shooter,
                internal_gk,
                period_id,
                None,
                has_gm102,
                is_ot,
                is_pen,
                xg_f,
                psxg_f,
                xg_recipe,
                psxg_recipe,
                fit_end,
                avail_ts,
                id_map_sha,
                artifact_sha,
                qflags,
            ))

        if excl_params:
            for ep in excl_params:
                res = conn.execute(
                    """INSERT INTO ml_shadow.ingestion_exclusions (
                         release_id, artifact_name, source_key, exclusion_reason,
                         raw_entity_kind, raw_entity_key, source_artifact_sha256
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (release_id, artifact_name, source_key, exclusion_reason, raw_entity_kind, raw_entity_key)
                       DO NOTHING
                       RETURNING exclusion_id""",
                    ep,
                ).fetchone()
                if res is not None:
                    exclusions_logged += 1

        if shot_params:
            for sp in shot_params:
                res = conn.execute(
                    """INSERT INTO ml_shadow.shot_predictions (
                         release_id, regime, season_id, match_id, event_key, shot_no,
                         team_id, shooter_id, goalkeeper_id, period_id, event_at,
                         has_valid_gm102, is_on_target, is_penalty, xg, psxg,
                         xg_recipe, psxg_recipe, fit_end, available_at,
                         identity_map_sha256, source_artifact_sha256, quality_flags
                       ) VALUES (
                         %s, %s, %s, %s, %s, %s,
                         %s, %s, %s, %s, %s,
                         %s, %s, %s, %s, %s,
                         %s, %s, %s, %s,
                         %s, %s, %s
                       )
                       ON CONFLICT (season_id, match_id, event_key, release_id, regime) DO NOTHING
                       RETURNING event_key""",
                    sp,
                ).fetchone()
                if res is not None:
                    rows_inserted += 1
                else:
                    rows_skipped_duplicate += 1

    return {
        "artifact_name": artifact_name,
        "regime": manifest_regime,
        "batches_processed": batches_processed,
        "rows_read": rows_read,
        "rows_inserted": rows_inserted,
        "rows_skipped_duplicate": rows_skipped_duplicate,
        "exclusions_logged": exclusions_logged,
    }
