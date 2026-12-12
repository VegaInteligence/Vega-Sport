"""Content-addressed Gate A release admission and provenance registry for `ml_shadow`.

Implements the consumer-side validation and persistence contract for frozen model releases,
artifacts, gate evaluations, input snapshots, and audit events stored in `ml_shadow.*`
(migration `232_ml_shadow_registry.sql`).

Every admitted release is verified independently by Vega-Sport before acceptance:
- Clean 40-character lowercase hexadecimal Git commit SHA (no dirty/working-tree hashes).
- Exact 32-byte SHA-256 digests for manifests, artifacts, schemas, and registries.
- Explicit scientific status and non-empty permitted-use allowlist.
- Idempotent re-admission on byte-identical manifests (zero writes, `xmin` preserved) and
  hard failure on conflicting manifests or modified provenance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
from uuid import UUID

SCIENTIFIC_STATUSES = frozenset({
    "registered",
    "retrospective_only",
    "shadow_admitted",
    "prospective_active",
    "promoted",
    "deprecated",
    "revoked",
})

PERMITTED_USES = frozenset({
    "retrospective_research",
    "historical_asof",
    "completed_match_serving",
    "prospective_shadow",
    "live_inference",
    "public_serving",
})

GATE_RESULTS = frozenset({"pass", "fail", "warn", "skipped"})

RELEASE_EVENT_TYPES = frozenset({
    "admitted",
    "gate_recorded",
    "status_changed",
    "permissions_changed",
    "deprecated",
    "revoked",
})

_CLEAN_GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_HEX_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class GateAValidationError(ValueError):
    """Raised when a model release, artifact, or snapshot fails Gate A validation."""


class ReleaseConflictError(RuntimeError):
    """Raised when an admission attempts to overwrite existing immutable provenance."""


class ReleasePermissionError(PermissionError):
    """Raised when a release or artifact is not permitted for the requested operational use."""


def parse_uuid(value: UUID | str, *, field_name: str = "uuid") -> UUID:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str) or not value.strip():
        raise GateAValidationError(f"{field_name} must be a valid UUID")
    try:
        return UUID(value.strip())
    except ValueError as exc:
        raise GateAValidationError(f"{field_name} is not a valid UUID: {value!r}") from exc


def parse_sha256(value: bytes | bytearray | memoryview | str, *, field_name: str = "sha256") -> bytes:
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        if len(raw) != 32:
            raise GateAValidationError(f"{field_name} must be exactly 32 bytes (got {len(raw)})")
        return raw
    if isinstance(value, str):
        text = value.strip()
        if not _HEX_SHA256_RE.fullmatch(text):
            raise GateAValidationError(
                f"{field_name} must be a 64-character lowercase hexadecimal SHA-256 digest"
            )
        return bytes.fromhex(text)
    raise GateAValidationError(f"{field_name} must be 32 bytes or 64-char hex string")


def validate_clean_git_sha(git_sha: str) -> str:
    if not isinstance(git_sha, str) or not _CLEAN_GIT_SHA_RE.fullmatch(git_sha):
        raise GateAValidationError(
            f"git_sha must be a clean 40-char lowercase hex commit SHA (got {git_sha!r})"
        )
    return git_sha


def _require_non_empty(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GateAValidationError(f"{field_name} must be a non-empty string")
    return value.strip()


def _require_tz_aware(dt: datetime, field_name: str) -> datetime:
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise GateAValidationError(f"{field_name} must be a timezone-aware datetime")
    return dt.astimezone(timezone.utc)


def canonical_manifest_bytes(payload: Mapping[str, Any]) -> bytes:
    """Serialize a JSON-compatible manifest deterministically for content-addressing."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def compute_manifest_sha256(payload: Mapping[str, Any]) -> bytes:
    return hashlib.sha256(canonical_manifest_bytes(payload)).digest()


def compute_file_sha256(path: Path | str, *, chunk_size: int = 1024 * 1024) -> bytes:
    hasher = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.digest()


def verify_artifact_sha256(path: Path | str, expected_sha256: bytes | str) -> bytes:
    """Verify an artifact file's SHA-256 matches the registered digest before loading."""
    expected = parse_sha256(expected_sha256, field_name="expected_sha256")
    actual = compute_file_sha256(path)
    if actual != expected:
        raise GateAValidationError(
            f"Artifact SHA-256 mismatch for {path}: expected {expected.hex()}, got {actual.hex()}"
        )
    return actual


@dataclass(frozen=True)
class ArtifactSpec:
    artifact_name: str
    object_uri: str
    object_version: str
    sha256: bytes | str
    schema_sha256: bytes | str
    regime: str
    available_after: datetime
    row_count: int | None = None
    minimum_date: date | None = None
    maximum_date: date | None = None


@dataclass(frozen=True)
class ReleaseManifest:
    release_id: UUID | str
    program: str
    model_version: str
    git_sha: str
    schema_version: str
    trained_through: datetime
    frozen_at: datetime
    manifest_sha256: bytes | str
    artifact_uri: str
    artifact_sha256: bytes | str
    feature_schema_sha256: bytes | str
    registry_sha256: bytes | str
    runtime_digest: str
    scientific_status: str
    permitted_uses: Sequence[str]
    parent_release_ids: Sequence[UUID | str] = ()
    artifacts: Sequence[ArtifactSpec] = ()
    manifest_payload: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class SnapshotSourceSpec:
    source_kind: str
    source_revision: str
    content_sha256: bytes | str
    latest_event_at: datetime | None = None
    latest_published_at: datetime | None = None
    latest_received_at: datetime | None = None
    coverage: float | None = None
    missing_reason: str | None = None


@dataclass(frozen=True)
class InputSnapshotSpec:
    snapshot_id: UUID | str
    as_of: datetime
    observation_cutoff: datetime
    identity_map_sha256: bytes | str
    source_manifest_sha256: bytes | str
    source_manifest_uri: str
    sources: Sequence[SnapshotSourceSpec] = field(default_factory=tuple)


def validate_release_manifest(manifest: ReleaseManifest) -> dict[str, Any]:
    """Validate all Gate A invariants and return normalized database-ready values."""
    release_id = parse_uuid(manifest.release_id, field_name="release_id")
    program = _require_non_empty(manifest.program, "program")
    model_version = _require_non_empty(manifest.model_version, "model_version")
    git_sha = validate_clean_git_sha(manifest.git_sha)
    schema_version = _require_non_empty(manifest.schema_version, "schema_version")
    trained_through = _require_tz_aware(manifest.trained_through, "trained_through")
    frozen_at = _require_tz_aware(manifest.frozen_at, "frozen_at")
    manifest_sha256 = parse_sha256(manifest.manifest_sha256, field_name="manifest_sha256")
    if manifest.manifest_payload is not None:
        computed = compute_manifest_sha256(manifest.manifest_payload)
        if computed != manifest_sha256:
            raise GateAValidationError(
                f"manifest_sha256 mismatch against manifest_payload: declared {manifest_sha256.hex()}, computed {computed.hex()}"
            )
    artifact_uri = _require_non_empty(manifest.artifact_uri, "artifact_uri")
    artifact_sha256 = parse_sha256(manifest.artifact_sha256, field_name="artifact_sha256")
    feature_schema_sha256 = parse_sha256(manifest.feature_schema_sha256, field_name="feature_schema_sha256")
    registry_sha256 = parse_sha256(manifest.registry_sha256, field_name="registry_sha256")
    runtime_digest = _require_non_empty(manifest.runtime_digest, "runtime_digest")

    if manifest.scientific_status not in SCIENTIFIC_STATUSES:
        raise GateAValidationError(
            f"scientific_status {manifest.scientific_status!r} not in {sorted(SCIENTIFIC_STATUSES)}"
        )

    uses = tuple(dict.fromkeys(manifest.permitted_uses))
    if not uses:
        raise GateAValidationError("permitted_uses must contain at least one valid use")
    bad_uses = [u for u in uses if u not in PERMITTED_USES]
    if bad_uses:
        raise GateAValidationError(f"Unknown permitted_uses entries: {bad_uses}")

    parents = tuple(parse_uuid(pid, field_name="parent_release_ids[]") for pid in manifest.parent_release_ids)

    seen_names: set[str] = set()
    artifacts: list[dict[str, Any]] = []
    for art in manifest.artifacts:
        aname = _require_non_empty(art.artifact_name, "artifact_name")
        if aname in seen_names:
            raise GateAValidationError(f"Duplicate artifact_name in release manifest: {aname!r}")
        seen_names.add(aname)
        if art.regime not in PERMITTED_USES:
            raise GateAValidationError(f"Artifact {aname!r} has invalid regime {art.regime!r}")
        if art.row_count is not None and art.row_count < 0:
            raise GateAValidationError(f"Artifact {aname!r} row_count must be >= 0")
        if art.minimum_date is not None and art.maximum_date is not None and art.minimum_date > art.maximum_date:
            raise GateAValidationError(
                f"Artifact {aname!r} minimum_date {art.minimum_date} > maximum_date {art.maximum_date}"
            )
        artifacts.append({
            "release_id": release_id,
            "artifact_name": aname,
            "object_uri": _require_non_empty(art.object_uri, f"artifacts[{aname}].object_uri"),
            "object_version": _require_non_empty(art.object_version, f"artifacts[{aname}].object_version"),
            "sha256": parse_sha256(art.sha256, field_name=f"artifacts[{aname}].sha256"),
            "row_count": art.row_count,
            "schema_sha256": parse_sha256(art.schema_sha256, field_name=f"artifacts[{aname}].schema_sha256"),
            "regime": art.regime,
            "available_after": _require_tz_aware(art.available_after, f"artifacts[{aname}].available_after"),
            "minimum_date": art.minimum_date,
            "maximum_date": art.maximum_date,
        })

    return {
        "release_id": release_id,
        "program": program,
        "model_version": model_version,
        "git_sha": git_sha,
        "schema_version": schema_version,
        "trained_through": trained_through,
        "frozen_at": frozen_at,
        "manifest_sha256": manifest_sha256,
        "artifact_uri": artifact_uri,
        "artifact_sha256": artifact_sha256,
        "feature_schema_sha256": feature_schema_sha256,
        "registry_sha256": registry_sha256,
        "runtime_digest": runtime_digest,
        "parent_release_ids": list(parents),
        "scientific_status": manifest.scientific_status,
        "permitted_uses": list(uses),
        "artifacts": artifacts,
    }


def _norm_db_row_bytes(val: Any) -> bytes:
    return bytes(val)


def admit_release(
    conn,
    manifest: ReleaseManifest,
    *,
    reason: str = "gate_a_admitted",
    evidence_sha256: bytes | str | None = None,
) -> dict[str, Any]:
    """Admit a validated release and its artifacts idempotently into `ml_shadow`.

    Returns `{"status": "admitted" | "already_admitted", "release_id": UUID}`.
    On repeat admission of an exact matching release, performs zero writes (`xmin` preserved).
    Raises `ReleaseConflictError` if `release_id` or `manifest_sha256` collides with different content.
    """
    norm = validate_release_manifest(manifest)
    reason_clean = _require_non_empty(reason, "reason")
    ev_sha = parse_sha256(
        manifest.manifest_sha256 if evidence_sha256 is None else evidence_sha256,
        field_name="evidence_sha256",
    )

    existing = conn.execute(
        """SELECT release_id, program, model_version, git_sha, schema_version,
                  trained_through, frozen_at, manifest_sha256, artifact_uri,
                  artifact_sha256, feature_schema_sha256, registry_sha256,
                  runtime_digest, parent_release_ids
           FROM ml_shadow.model_releases
           WHERE release_id = %s OR manifest_sha256 = %s""",
        (norm["release_id"], norm["manifest_sha256"]),
    ).fetchall()

    if existing:
        if len(existing) != 1:
            raise ReleaseConflictError(
                f"Conflicting releases match release_id={norm['release_id']} or manifest_sha256={norm['manifest_sha256'].hex()}"
            )
        row = existing[0]
        expected_tuple = (
            norm["release_id"],
            norm["program"],
            norm["model_version"],
            norm["git_sha"],
            norm["schema_version"],
            norm["trained_through"],
            norm["frozen_at"],
            norm["manifest_sha256"],
            norm["artifact_uri"],
            norm["artifact_sha256"],
            norm["feature_schema_sha256"],
            norm["registry_sha256"],
            norm["runtime_digest"],
            norm["parent_release_ids"],
        )
        stored_tuple = (
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            row[5].astimezone(timezone.utc),
            row[6].astimezone(timezone.utc),
            _norm_db_row_bytes(row[7]),
            row[8],
            _norm_db_row_bytes(row[9]),
            _norm_db_row_bytes(row[10]),
            _norm_db_row_bytes(row[11]),
            row[12],
            list(row[13]),
        )
        if stored_tuple != expected_tuple:
            raise ReleaseConflictError(
                f"Immutable provenance mismatch for release_id={norm['release_id']} / manifest_sha256={norm['manifest_sha256'].hex()}"
            )
        stored_arts = {
            r[0]: (
                r[1],
                r[2],
                _norm_db_row_bytes(r[3]),
                r[4],
                _norm_db_row_bytes(r[5]),
                r[6],
                r[7].astimezone(timezone.utc),
                r[8],
                r[9],
            )
            for r in conn.execute(
                """SELECT artifact_name, object_uri, object_version, sha256, row_count,
                          schema_sha256, regime, available_after, minimum_date, maximum_date
                   FROM ml_shadow.release_artifacts
                   WHERE release_id = %s""",
                (norm["release_id"],),
            ).fetchall()
        }
        expected_arts = {
            a["artifact_name"]: (
                a["object_uri"],
                a["object_version"],
                a["sha256"],
                a["row_count"],
                a["schema_sha256"],
                a["regime"],
                a["available_after"],
                a["minimum_date"],
                a["maximum_date"],
            )
            for a in norm["artifacts"]
        }
        if stored_arts != expected_arts:
            raise ReleaseConflictError(
                f"Immutable artifact set mismatch for already-admitted release_id={norm['release_id']}"
            )
        return {"status": "already_admitted", "release_id": norm["release_id"]}

    conn.execute(
        """INSERT INTO ml_shadow.model_releases (
             release_id, program, model_version, git_sha, schema_version,
             trained_through, frozen_at, manifest_sha256, artifact_uri,
             artifact_sha256, feature_schema_sha256, registry_sha256,
             runtime_digest, parent_release_ids, scientific_status, permitted_uses
           ) VALUES (
             %s, %s, %s, %s, %s,
             %s, %s, %s, %s,
             %s, %s, %s,
             %s, %s, %s, %s
           )""",
        (
            norm["release_id"],
            norm["program"],
            norm["model_version"],
            norm["git_sha"],
            norm["schema_version"],
            norm["trained_through"],
            norm["frozen_at"],
            norm["manifest_sha256"],
            norm["artifact_uri"],
            norm["artifact_sha256"],
            norm["feature_schema_sha256"],
            norm["registry_sha256"],
            norm["runtime_digest"],
            norm["parent_release_ids"],
            norm["scientific_status"],
            norm["permitted_uses"],
        ),
    )

    for art in norm["artifacts"]:
        conn.execute(
            """INSERT INTO ml_shadow.release_artifacts (
                 release_id, artifact_name, object_uri, object_version, sha256,
                 row_count, schema_sha256, regime, available_after, minimum_date, maximum_date
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                art["release_id"],
                art["artifact_name"],
                art["object_uri"],
                art["object_version"],
                art["sha256"],
                art["row_count"],
                art["schema_sha256"],
                art["regime"],
                art["available_after"],
                art["minimum_date"],
                art["maximum_date"],
            ),
        )

    conn.execute(
        """INSERT INTO ml_shadow.release_events (release_id, event_type, reason, evidence_sha256)
           VALUES (%s, 'admitted', %s, %s)""",
        (norm["release_id"], reason_clean, ev_sha),
    )
    return {"status": "admitted", "release_id": norm["release_id"]}


def record_gate_result(
    conn,
    *,
    release_id: UUID | str,
    gate_name: str,
    scope: str,
    result: str,
    metric: str,
    evidence_sha256: bytes | str,
    evaluated_at: datetime,
    threshold: float | None = None,
    estimate: float | None = None,
    ci_low: float | None = None,
    ci_high: float | None = None,
    cohort_n: int | None = None,
) -> str:
    """Persist an immutable gate evaluation result (idempotent on exact match)."""
    rid = parse_uuid(release_id, field_name="release_id")
    gname = _require_non_empty(gate_name, "gate_name")
    scp = _require_non_empty(scope, "scope")
    if result not in GATE_RESULTS:
        raise GateAValidationError(f"Invalid gate result {result!r}")
    met = _require_non_empty(metric, "metric")
    ev_sha = parse_sha256(evidence_sha256, field_name="evidence_sha256")
    eval_ts = _require_tz_aware(evaluated_at, "evaluated_at")
    if ci_low is not None and ci_high is not None and ci_low > ci_high:
        raise GateAValidationError(f"ci_low ({ci_low}) > ci_high ({ci_high})")
    if cohort_n is not None and cohort_n < 0:
        raise GateAValidationError("cohort_n must be >= 0")

    row = conn.execute(
        """SELECT result, metric, threshold, estimate, ci_low, ci_high,
                  cohort_n, evidence_sha256, evaluated_at
           FROM ml_shadow.release_gate_results
           WHERE release_id = %s AND gate_name = %s AND scope = %s""",
        (rid, gname, scp),
    ).fetchone()
    expected = (result, met, threshold, estimate, ci_low, ci_high, cohort_n, ev_sha, eval_ts)
    if row is not None:
        stored = (row[0], row[1], row[2], row[3], row[4], row[5], row[6], _norm_db_row_bytes(row[7]), row[8].astimezone(timezone.utc))
        if stored != expected:
            raise ReleaseConflictError(
                f"Conflicting immutable gate result for ({rid}, {gname!r}, {scp!r})"
            )
        return "already_recorded"

    conn.execute(
        """INSERT INTO ml_shadow.release_gate_results (
             release_id, gate_name, scope, result, metric, threshold, estimate,
             ci_low, ci_high, cohort_n, evidence_sha256, evaluated_at
           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (rid, gname, scp, result, met, threshold, estimate, ci_low, ci_high, cohort_n, ev_sha, eval_ts),
    )
    conn.execute(
        """INSERT INTO ml_shadow.release_events (release_id, event_type, reason, evidence_sha256)
           VALUES (%s, 'gate_recorded', %s, %s)""",
        (rid, f"{gname}:{scp}={result}", ev_sha),
    )
    return "recorded"


def transition_release(
    conn,
    *,
    release_id: UUID | str,
    scientific_status: str,
    permitted_uses: Sequence[str],
    reason: str,
    evidence_sha256: bytes | str,
    event_type: str = "status_changed",
) -> bool:
    """Update a release's mutable status/permissions with an IS DISTINCT FROM guard and audit event."""
    rid = parse_uuid(release_id, field_name="release_id")
    if scientific_status not in SCIENTIFIC_STATUSES:
        raise GateAValidationError(f"Invalid scientific_status {scientific_status!r}")
    uses = list(dict.fromkeys(permitted_uses))
    if not uses or any(u not in PERMITTED_USES for u in uses):
        raise GateAValidationError(f"Invalid permitted_uses {permitted_uses!r}")
    if event_type not in RELEASE_EVENT_TYPES:
        raise GateAValidationError(f"Invalid event_type {event_type!r}")
    reason_clean = _require_non_empty(reason, "reason")
    ev_sha = parse_sha256(evidence_sha256, field_name="evidence_sha256")

    updated = conn.execute(
        """UPDATE ml_shadow.model_releases
           SET scientific_status = %s,
               permitted_uses = %s
           WHERE release_id = %s
             AND (scientific_status IS DISTINCT FROM %s OR permitted_uses IS DISTINCT FROM %s)
           RETURNING release_id""",
        (scientific_status, uses, rid, scientific_status, uses),
    ).fetchone()
    if updated is None:
        exists = conn.execute(
            "SELECT 1 FROM ml_shadow.model_releases WHERE release_id = %s",
            (rid,),
        ).fetchone()
        if exists is None:
            raise LookupError(f"Unknown release_id {rid}")
        return False

    conn.execute(
        """INSERT INTO ml_shadow.release_events (release_id, event_type, reason, evidence_sha256)
           VALUES (%s, %s, %s, %s)""",
        (rid, event_type, reason_clean, ev_sha),
    )
    return True


def register_input_snapshot(conn, spec: InputSnapshotSpec) -> dict[str, Any]:
    """Persist an immutable input snapshot and its source cutoffs (idempotent on exact match)."""
    sid = parse_uuid(spec.snapshot_id, field_name="snapshot_id")
    as_of = _require_tz_aware(spec.as_of, "as_of")
    cutoff = _require_tz_aware(spec.observation_cutoff, "observation_cutoff")
    if cutoff > as_of:
        raise GateAValidationError(f"observation_cutoff ({cutoff}) cannot exceed as_of ({as_of})")
    id_sha = parse_sha256(spec.identity_map_sha256, field_name="identity_map_sha256")
    manifest_sha = parse_sha256(spec.source_manifest_sha256, field_name="source_manifest_sha256")
    manifest_uri = _require_non_empty(spec.source_manifest_uri, "source_manifest_uri")

    norm_sources: dict[str, tuple[Any, ...]] = {}
    for src in spec.sources:
        kind = _require_non_empty(src.source_kind, "source_kind")
        if kind in norm_sources:
            raise GateAValidationError(f"Duplicate source_kind in input snapshot: {kind!r}")
        rev = _require_non_empty(src.source_revision, f"sources[{kind}].source_revision")
        csha = parse_sha256(src.content_sha256, field_name=f"sources[{kind}].content_sha256")
        if src.coverage is not None and not (0.0 <= src.coverage <= 1.0):
            raise GateAValidationError(f"sources[{kind}].coverage must be in [0, 1]")
        norm_sources[kind] = (
            rev,
            _require_tz_aware(src.latest_event_at, "latest_event_at") if src.latest_event_at is not None else None,
            _require_tz_aware(src.latest_published_at, "latest_published_at") if src.latest_published_at is not None else None,
            _require_tz_aware(src.latest_received_at, "latest_received_at") if src.latest_received_at is not None else None,
            src.coverage,
            src.missing_reason,
            csha,
        )

    existing = conn.execute(
        """SELECT as_of, observation_cutoff, identity_map_sha256, source_manifest_sha256, source_manifest_uri
           FROM ml_shadow.input_snapshots
           WHERE snapshot_id = %s""",
        (sid,),
    ).fetchone()
    if existing is not None:
        stored_hdr = (
            existing[0].astimezone(timezone.utc),
            existing[1].astimezone(timezone.utc),
            _norm_db_row_bytes(existing[2]),
            _norm_db_row_bytes(existing[3]),
            existing[4],
        )
        if stored_hdr != (as_of, cutoff, id_sha, manifest_sha, manifest_uri):
            raise ReleaseConflictError(f"Conflicting immutable input_snapshot for snapshot_id={sid}")
        stored_srcs = {
            r[0]: (
                r[1],
                r[2].astimezone(timezone.utc) if r[2] is not None else None,
                r[3].astimezone(timezone.utc) if r[3] is not None else None,
                r[4].astimezone(timezone.utc) if r[4] is not None else None,
                r[5],
                r[6],
                _norm_db_row_bytes(r[7]),
            )
            for r in conn.execute(
                """SELECT source_kind, source_revision, latest_event_at, latest_published_at,
                          latest_received_at, coverage, missing_reason, content_sha256
                   FROM ml_shadow.snapshot_sources
                   WHERE snapshot_id = %s""",
                (sid,),
            ).fetchall()
        }
        if stored_srcs != norm_sources:
            raise ReleaseConflictError(f"Conflicting snapshot_sources for snapshot_id={sid}")
        return {"status": "already_registered", "snapshot_id": sid}

    conn.execute(
        """INSERT INTO ml_shadow.input_snapshots (
             snapshot_id, as_of, observation_cutoff, identity_map_sha256,
             source_manifest_sha256, source_manifest_uri
           ) VALUES (%s, %s, %s, %s, %s, %s)""",
        (sid, as_of, cutoff, id_sha, manifest_sha, manifest_uri),
    )
    for kind, vals in norm_sources.items():
        conn.execute(
            """INSERT INTO ml_shadow.snapshot_sources (
                 snapshot_id, source_kind, source_revision, latest_event_at,
                 latest_published_at, latest_received_at, coverage, missing_reason, content_sha256
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (sid, kind, *vals),
        )
    return {"status": "registered", "snapshot_id": sid}


def verify_release_permitted(conn, release_id: UUID | str, required_use: str) -> dict[str, Any]:
    """Ensure a release exists, is not revoked/deprecated, and permits `required_use`."""
    rid = parse_uuid(release_id, field_name="release_id")
    if required_use not in PERMITTED_USES:
        raise GateAValidationError(f"Unknown required_use {required_use!r}")
    row = conn.execute(
        """SELECT release_id, program, model_version, git_sha, scientific_status, permitted_uses
           FROM ml_shadow.model_releases
           WHERE release_id = %s""",
        (rid,),
    ).fetchone()
    if row is None:
        raise ReleasePermissionError(f"Release {rid} is not registered in ml_shadow.model_releases")
    status = row[4]
    uses = tuple(row[5])
    if status in ("deprecated", "revoked"):
        raise ReleasePermissionError(f"Release {rid} has non-active scientific_status={status!r}")
    if required_use not in uses:
        raise ReleasePermissionError(
            f"Release {rid} does not permit {required_use!r} (permitted_uses={uses})"
        )
    return {
        "release_id": row[0],
        "program": row[1],
        "model_version": row[2],
        "git_sha": row[3],
        "scientific_status": status,
        "permitted_uses": uses,
    }


def verify_artifact_regime(
    conn,
    release_id: UUID | str,
    artifact_name: str,
    required_regime: str,
    *,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Ensure an artifact exists, matches `required_regime`, and respects `available_after`."""
    rid = parse_uuid(release_id, field_name="release_id")
    aname = _require_non_empty(artifact_name, "artifact_name")
    if required_regime not in PERMITTED_USES:
        raise GateAValidationError(f"Unknown required_regime {required_regime!r}")
    row = conn.execute(
        """SELECT object_uri, object_version, sha256, schema_sha256, regime, available_after
           FROM ml_shadow.release_artifacts
           WHERE release_id = %s AND artifact_name = %s""",
        (rid, aname),
    ).fetchone()
    if row is None:
        raise ReleasePermissionError(f"Artifact {aname!r} is not registered for release {rid}")
    if row[4] != required_regime:
        raise ReleasePermissionError(
            f"Artifact {aname!r} regime {row[4]!r} does not match required regime {required_regime!r}"
        )
    avail = row[5].astimezone(timezone.utc)
    if as_of is not None:
        cutoff = _require_tz_aware(as_of, "as_of")
        if avail > cutoff:
            raise ReleasePermissionError(
                f"Artifact {aname!r} available_after ({avail.isoformat()}) exceeds as_of ({cutoff.isoformat()})"
            )
    return {
        "object_uri": row[0],
        "object_version": row[1],
        "sha256": _norm_db_row_bytes(row[2]),
        "schema_sha256": _norm_db_row_bytes(row[3]),
        "regime": row[4],
        "available_after": avail,
    }
