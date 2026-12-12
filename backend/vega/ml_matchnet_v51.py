"""Vega-MatchNet v5.1 (signed commit db5a8c6) dedicated bundle admission & out-of-process adapter.

Implements Phase 1 / PR 10 of the GPT-6.3 Astra production integration architecture (§10, §12,
§24, §25 Gate A/B/C/D) against the frozen signed `Vega-Prediction` Model 2 `v5.1` release:
- Signed commit SHA: `db5a8c6a4e68ff5be601e3d0889c0015ac250af4`
- Frozen bundle URI (`MODAL_PROFILE=vega`):
  `modal://vega-runs/02_vega_matchnet_v5_1/dbb03020539654ab6526f1c1529c93810fe741d515c31a41d6338159b7ecda53/bundle`
- Out-of-band trusted manifest SHA-256:
  `a3bee4dfb73d8dfaf46328372dfe59e5753e01c8e690c474758a0157d656ea76`
- Zero LightGBM / SciPy / PyTorch dependencies inside `Vega-Sport`: inference runs strictly
  out-of-process against a Gate-A-verified bundle root via `MatchNetSubprocessAdapter`.
- Clean separation with `ml_ledger.py`: `shadow.py` intentionally rejects missing confirmed XI
  at T-60 so an unconfirmed XI can NEVER silently pass as confirmed T-60; this adapter routes
  missing-XI T-60 opportunities explicitly to the J-2 fallback horizon with
  `fallback_code='MISSING_CONFIRMED_XI'` and `fallback_model_id='matchnet_v51_j2_fallback'`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
from typing import Any, Callable, Mapping, Sequence
from uuid import UUID

from . import ml_grid, ml_ledger, ml_registry

MATCHNET_V51_COMMIT_SHA = "db5a8c6a4e68ff5be601e3d0889c0015ac250af4"
MATCHNET_V51_MANIFEST_SHA256 = "a3bee4dfb73d8dfaf46328372dfe59e5753e01c8e690c474758a0157d656ea76"
MATCHNET_V51_BUNDLE_URI = (
    "modal://vega-runs/02_vega_matchnet_v5_1/"
    "dbb03020539654ab6526f1c1529c93810fe741d515c31a41d6338159b7ecda53/bundle"
)
MATCHNET_V51_TRAINED_THROUGH = "2026-12-07"
MATCHNET_V51_NATIVE_MODELS = 27
MATCHNET_V51_GRID_DIM = 17
MATCHNET_V51_SYSTEM_ID = "matchnet_v51"
MATCHNET_V51_FALLBACK_MODEL_ID = "matchnet_v51_j2_fallback"
MATCHNET_V51_RUNTIME_PINS: dict[str, str] = {
    "numpy": "2.5.5",
    "scipy": "1.18.1",
    "lightgbm": "4.7.0",
}
MATCHNET_V51_GLOBAL_J2_WEIGHTS: dict[str, float] = {
    "lineup_expert": 0.531,
    "club_only": 0.469,
}
MATCHNET_V51_SEALED_VERDICTS: dict[str, tuple[str, ...]] = {
    "promoted": (
        "clean_a0_order_invariant_s",
        "no_end_date_primary",
        "d_minus_3_injury_lag",
        "separate_club_national_histories",
        "global_j2_mixture_53_1_46_9",
        "intercept_only_conditional_tilt",
    ),
    "shadow_only": ("gk_bridge",),
    "retired": (
        "centered_xi_d",
        "isolated_league_b",
        "shooter_finishing_control",
        "adaptive_j2_mixture",
        "additive_f24",
        "additive_f24_lem",
        "p3_ctmc",
    ),
}

INJURY_LAG_DAYS = 3
VALUATION_CUTOFF_DAYS = 7
MAX_LINEUP_UNCERTAINTY = 2.0

_FORBIDDEN_ODDS_KEY_RE = re.compile(
    r"(^|_)(odds|bookmaker|pinnacle|bet365|b365|footballdata|implied_prob|closing_line|offered_line|market_prob|vig)($|_)",
    re.IGNORECASE,
)


class MatchNetBundleError(ValueError):
    """Raised when a MatchNet v5.1 bundle fails Gate A integrity verification."""


class MatchNetFiltrationError(ValueError):
    """Raised when a MatchNet v5.1 issue input violates Gate B chronology, XI, or ZERO-ODDS rules."""


def _require_utc(ts: datetime | str, field_name: str) -> datetime:
    if isinstance(ts, str):
        parsed = datetime.fromisoformat(ts)
    elif isinstance(ts, datetime):
        parsed = ts
    else:
        raise MatchNetFiltrationError(f"{field_name} must be a datetime or ISO-8601 string")
    if parsed.tzinfo is None:
        raise MatchNetFiltrationError(f"{field_name} must be timezone-aware UTC")
    return parsed.astimezone(timezone.utc)


def _file_sha256_hex(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _canonical_sha256(payload: Any) -> bytes:
    raw = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(raw).digest()


def _assert_zero_odds(obj: Any, path: str = "$") -> None:
    """Recursively reject ANY betting-odds or bookmaker field in model inputs (ZERO-ODDS Gate B)."""
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            key_str = str(k)
            if _FORBIDDEN_ODDS_KEY_RE.search(key_str):
                raise MatchNetFiltrationError(
                    f"ZERO-ODDS violation: forbidden betting/market key {key_str!r} at {path}.{key_str}"
                )
            _assert_zero_odds(v, f"{path}.{key_str}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _assert_zero_odds(item, f"{path}[{idx}]")


# ---------------------------------------------------------------------------
# 1. Gate A Bundle Verification & Registry Admission
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VerifiedMatchNetBundle:
    bundle_root: Path
    manifest_sha256_hex: str
    trained_through: str
    runtime_pins: dict[str, str]
    file_hashes: dict[str, str]
    native_models: int
    replay_max_abs: dict[str, float]
    filter_state_sha256_hex: str
    calibration_sha256_hex: str


def verify_matchnet_bundle(
    bundle_root: Path | str,
    *,
    expected_manifest_sha256: str = MATCHNET_V51_MANIFEST_SHA256,
    expected_runtime_pins: Mapping[str, str] = MATCHNET_V51_RUNTIME_PINS,
    required_files: Sequence[str] = ("predictor.pkl", "filters.pkl", "tm.pkl"),
) -> VerifiedMatchNetBundle:
    """Verify a downloaded MatchNet v5.1 bundle BEFORE executing or unpickling anything (Gate A).

    Follows `Vega-Prediction/programs/p02_vega_matchnet/v5_1/shadow.py:145-159`:
    1. Compares SHA-256 of `release.json` against the out-of-band trusted digest.
    2. Verifies SHA-256 of every constituent artifact listed in `meta["files"]` and refuses
       path traversal or missing required files (`predictor.pkl`, `filters.pkl`, `tm.pkl`).
    3. Verifies pinned runtime versions, `native_models == 27`, and `replay_max_abs == 0.0`.
    """
    root = Path(bundle_root).resolve()
    manifest_path = root / "release.json"
    if not manifest_path.is_file():
        raise MatchNetBundleError(f"Missing release.json in bundle root {root}")

    actual_manifest_sha = _file_sha256_hex(manifest_path)
    expected_norm = expected_manifest_sha256.strip().lower()
    if actual_manifest_sha != expected_norm:
        raise MatchNetBundleError(
            f"Untrusted MatchNet release.json SHA-256: expected {expected_norm}, got {actual_manifest_sha}"
        )

    meta = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(meta, Mapping):
        raise MatchNetBundleError("release.json must decode to a JSON object")

    if meta.get("schema_version") not in (None, "5.1", "MatchNet-5.1"):
        raise MatchNetBundleError(f"Incompatible MatchNet schema_version={meta.get('schema_version')!r}")

    native_models = int(meta.get("native_models", 0))
    if native_models != MATCHNET_V51_NATIVE_MODELS:
        raise MatchNetBundleError(
            f"Expected {MATCHNET_V51_NATIVE_MODELS} native LightGBM learners, got {native_models}"
        )

    runtime = meta.get("runtime")
    if not isinstance(runtime, Mapping):
        raise MatchNetBundleError("release.json missing pinned runtime dictionary")
    for pkg, expected_ver in expected_runtime_pins.items():
        if runtime.get(pkg) != expected_ver:
            raise MatchNetBundleError(
                f"Runtime pin mismatch for {pkg}: expected {expected_ver!r}, got {runtime.get(pkg)!r}"
            )

    files_map = meta.get("files")
    if not isinstance(files_map, Mapping) or not files_map:
        raise MatchNetBundleError("release.json missing non-empty constituent files map")

    for req_name in required_files:
        if req_name not in files_map:
            raise MatchNetBundleError(f"release.json missing required constituent artifact {req_name!r}")

    verified_files: dict[str, str] = {}
    for rel_name, expected_hash in files_map.items():
        if not isinstance(rel_name, str) or not rel_name or rel_name.startswith("/") or ".." in Path(rel_name).parts:
            raise MatchNetBundleError(f"Unsafe artifact path in release.json: {rel_name!r}")
        full_path = (root / rel_name).resolve()
        if root not in full_path.parents or not full_path.is_file():
            raise MatchNetBundleError(f"Missing constituent artifact {rel_name!r}")
        got_hash = _file_sha256_hex(full_path)
        exp_hash = str(expected_hash).strip().lower()
        if got_hash != exp_hash:
            raise MatchNetBundleError(
                f"Corrupt constituent artifact {rel_name!r}: expected {exp_hash}, got {got_hash}"
            )
        verified_files[rel_name] = got_hash

    replay_max_abs_raw = meta.get("replay_max_abs", {})
    if not isinstance(replay_max_abs_raw, Mapping) or not replay_max_abs_raw:
        raise MatchNetBundleError("release.json missing replay_max_abs proof")
    replay_max_abs: dict[str, float] = {}
    for k, v in replay_max_abs_raw.items():
        fv = float(v)
        if not math.isfinite(fv) or fv > 1e-10:
            raise MatchNetBundleError(f"Replay verification failed for {k!r}: max_abs={v!r}")
        replay_max_abs[str(k)] = fv

    through = str(meta.get("through", "")).strip()
    if not through:
        raise MatchNetBundleError("release.json missing 'through' training cutoff date")

    return VerifiedMatchNetBundle(
        bundle_root=root,
        manifest_sha256_hex=actual_manifest_sha,
        trained_through=through,
        runtime_pins={str(k): str(v) for k, v in runtime.items()},
        file_hashes=verified_files,
        native_models=native_models,
        replay_max_abs=replay_max_abs,
        filter_state_sha256_hex=verified_files["filters.pkl"],
        calibration_sha256_hex=verified_files["predictor.pkl"],
    )


def build_matchnet_v51_release_manifest(
    verified: VerifiedMatchNetBundle,
    *,
    release_id: UUID,
    git_sha: str = MATCHNET_V51_COMMIT_SHA,
    artifact_uri: str = MATCHNET_V51_BUNDLE_URI,
    frozen_at: datetime | None = None,
    scientific_status: str = "prospective_active",
    permitted_uses: Sequence[str] = ("prospective_shadow",),
) -> ml_registry.ReleaseManifest:
    """Build a Gate-A-validated `ReleaseManifest` for a verified MatchNet v5.1 bundle."""
    if "public_serving" in permitted_uses or scientific_status == "promoted":
        raise MatchNetBundleError(
            "MatchNet v5.1 is frozen strictly for 2027 H1 prospective shadow comparison; "
            "public_serving/promoted admission is prohibited until H1 gate completion"
        )
    through_date = date.fromisoformat(verified.trained_through)
    through_dt = datetime.fromisoformat(f"{verified.trained_through}T23:59:59+00:00")
    frozen_ts = _require_utc(frozen_at or datetime.now(timezone.utc), "frozen_at")

    feature_schema_sha = _canonical_sha256({
        "model": "vega-matchnet-5.1",
        "native_models": verified.native_models,
        "global_j2_weights": MATCHNET_V51_GLOBAL_J2_WEIGHTS,
        "sealed_verdicts": MATCHNET_V51_SEALED_VERDICTS,
    })
    registry_sha = _canonical_sha256({
        "runtime_pins": verified.runtime_pins,
        "through": verified.trained_through,
    })
    runtime_digest = "sha256:" + _canonical_sha256(verified.runtime_pins).hex()

    artifacts = tuple(
        ml_registry.ArtifactSpec(
            artifact_name=name,
            object_uri=f"{artifact_uri.rstrip('/')}/{name}",
            object_version=verified.manifest_sha256_hex[:16],
            sha256=digest,
            schema_sha256=feature_schema_sha,
            regime="prospective_shadow",
            available_after=frozen_ts,
            row_count=None,
            minimum_date=None,
            maximum_date=through_date,
        )
        for name, digest in sorted(verified.file_hashes.items())
    )

    return ml_registry.ReleaseManifest(
        release_id=release_id,
        program="m2_matchnet",
        model_version="vega-matchnet-v5.1",
        git_sha=git_sha,
        schema_version="5.1",
        trained_through=through_dt,
        frozen_at=frozen_ts,
        manifest_sha256=verified.manifest_sha256_hex,
        artifact_uri=artifact_uri,
        artifact_sha256=verified.calibration_sha256_hex,
        feature_schema_sha256=feature_schema_sha,
        registry_sha256=registry_sha,
        runtime_digest=runtime_digest,
        scientific_status=scientific_status,
        permitted_uses=tuple(permitted_uses),
        artifacts=artifacts,
    )


def admit_matchnet_v51_release(
    conn: Any,
    verified: VerifiedMatchNetBundle,
    *,
    release_id: UUID,
    git_sha: str = MATCHNET_V51_COMMIT_SHA,
    artifact_uri: str = MATCHNET_V51_BUNDLE_URI,
    frozen_at: datetime | None = None,
    scientific_status: str = "prospective_active",
    permitted_uses: Sequence[str] = ("prospective_shadow",),
) -> UUID:
    """Admit a Gate-A-verified MatchNet v5.1 bundle into `ml_shadow.model_releases` + `release_artifacts`.

    Forbids admitting directly to `public_serving` without completing the 2027 H1 prospective gate.
    """
    manifest = build_matchnet_v51_release_manifest(
        verified,
        release_id=release_id,
        git_sha=git_sha,
        artifact_uri=artifact_uri,
        frozen_at=frozen_at,
        scientific_status=scientific_status,
        permitted_uses=permitted_uses,
    )
    ml_registry.admit_release(conn, manifest)
    return release_id


# ---------------------------------------------------------------------------
# 2. Gate B Chronology, Filtration, Uncertainty & ZERO-ODDS Validator
# ---------------------------------------------------------------------------


def validate_matchnet_issue_input(
    payload: Mapping[str, Any],
    *,
    bundle_through: str = MATCHNET_V51_TRAINED_THROUGH,
    issued_at: datetime | None = None,
    deadline_horizon: str | None = None,
    allow_late_supplemental: bool = False,
) -> dict[str, Any]:
    """Enforce every Gate B filtration, chronology, XI, uncertainty, and ZERO-ODDS rule."""
    _assert_zero_odds(payload)

    required = (
        "match_id",
        "horizon",
        "kickoff",
        "latest",
        "fixture_asof",
        "fixture",
        "completed",
        "history_through",
    )
    for k in required:
        if k not in payload:
            raise MatchNetFiltrationError(f"Missing required MatchNet input field {k!r}")

    horizon = str(payload["horizon"])
    if horizon not in ("J2", "T60"):
        raise MatchNetFiltrationError(f"Invalid horizon={horizon!r}; expected 'J2' or 'T60'")
    clock_horizon = deadline_horizon or horizon
    if clock_horizon not in ("J2", "T60"):
        raise MatchNetFiltrationError(f"Invalid deadline_horizon={clock_horizon!r}")

    kickoff = _require_utc(payload["kickoff"], "kickoff")
    latest = _require_utc(payload["latest"], "latest")
    fixture_asof = _require_utc(payload["fixture_asof"], "fixture_asof")
    if allow_late_supplemental:
        cutoff = kickoff
    else:
        cutoff = kickoff - timedelta(hours=1 if clock_horizon == "T60" else 48)
    eff_issued = _require_utc(issued_at, "issued_at") if issued_at is not None else latest

    if fixture_asof > latest:
        raise MatchNetFiltrationError("fixture_asof exceeds latest observation timestamp")
    if latest > eff_issued or eff_issued > cutoff:
        raise MatchNetFiltrationError(
            f"Clock filtration violated: require latest ({latest.isoformat()}) <= issued "
            f"({eff_issued.isoformat()}) <= cutoff ({cutoff.isoformat()})"
        )

    ko_day = kickoff.date()
    expected_history_through = (ko_day - timedelta(days=1 if horizon == "T60" else 3)).isoformat()
    if str(payload["history_through"]) != expected_history_through:
        raise MatchNetFiltrationError(
            f"history_through must be {expected_history_through!r} for {horizon}, got {payload['history_through']!r}"
        )

    fx = payload["fixture"]
    if not isinstance(fx, Mapping):
        raise MatchNetFiltrationError("fixture must be an object")
    required_fx = {"home_team_id", "away_team_id", "competition", "is_neutral"}
    if not required_fx.issubset(fx.keys()):
        raise MatchNetFiltrationError(f"fixture missing required fields {sorted(required_fx - set(fx.keys()))}")
    is_intl = bool(fx.get("is_international", False))

    if horizon == "J2":
        # Gate B: NEVER supply target XI (not even fallback) at J-2!
        for forbidden in ("h_starters", "a_starters", "xi_published"):
            if payload.get(forbidden):
                raise MatchNetFiltrationError(f"Gate B violation: target XI field {forbidden!r} forbidden at J2")
    else:
        xi_pub = payload.get("xi_published")
        if not xi_pub:
            raise MatchNetFiltrationError("T60 confirmed input requires xi_published")
        xi_pub_ts = _require_utc(xi_pub, "xi_published")
        if xi_pub_ts > latest:
            raise MatchNetFiltrationError("xi_published exceeds latest observation timestamp")
        seen_players: set[str] = set()
        for side_key in ("h_starters", "a_starters"):
            xi = payload.get(side_key)
            if not isinstance(xi, Sequence) or len(xi) != 11:
                raise MatchNetFiltrationError(f"T60 {side_key} must contain exactly 11 starters")
            side_ids = {str(p[0]) for p in xi}
            if len(side_ids) != 11:
                raise MatchNetFiltrationError(f"T60 {side_key} contains duplicate starter IDs")
            if seen_players & side_ids:
                raise MatchNetFiltrationError("T60 h_starters and a_starters share player IDs")
            seen_players |= side_ids

    # Lineup uncertainty check (fixes Astra sparse-squad negative uncertainty defect: 0 <= u <= 2).
    if "lineup_uncertainty" in payload and payload["lineup_uncertainty"] is not None:
        u = float(payload["lineup_uncertainty"])
        if not math.isfinite(u) or u < 0.0 or u > MAX_LINEUP_UNCERTAINTY:
            raise MatchNetFiltrationError(
                f"Gate B violation: lineup_uncertainty={u!r} outside [0.0, {MAX_LINEUP_UNCERTAINTY}]"
            )

    # Validate completed match history chronology, club/national separation, and no self/duplicate matches.
    completed = payload["completed"]
    if not isinstance(completed, Sequence):
        raise MatchNetFiltrationError("completed must be a list of completed matches")
    seen_mids: set[str] = set()
    target_mid = str(payload["match_id"])
    last_ds = bundle_through
    for idx, row in enumerate(completed):
        if not isinstance(row, Mapping) or "match" not in row or "available_at" not in row:
            raise MatchNetFiltrationError(f"completed[{idx}] missing match or available_at")
        m = row["match"]
        mid = str(m["match_id"])
        ds = str(m["match_date"])
        avail = _require_utc(row["available_at"], f"completed[{idx}].available_at")
        if not (bundle_through < ds <= expected_history_through) or ds < last_ds or avail > latest:
            raise MatchNetFiltrationError(f"completed[{idx}] violates history chronology or availability cutoff")
        if mid in seen_mids or mid == target_mid or not m.get("stints"):
            raise MatchNetFiltrationError(f"completed[{idx}] is duplicate, self-referential, or missing stints")
        if "is_international" in m and bool(m["is_international"]) != is_intl:
            raise MatchNetFiltrationError(
                f"Gate B violation: completed[{idx}] mixes club and national histories"
            )
        last_ds = ds
        seen_mids.add(mid)

    # Validate optional TM public snapshot (strict d-7 valuations, d-3 injury onset policy).
    if "public_snapshot" in payload and payload["public_snapshot"] is not None:
        snap = payload["public_snapshot"]
        snap_avail = _require_utc(snap["available_at"], "public_snapshot.available_at")
        if snap_avail > latest:
            raise MatchNetFiltrationError("public_snapshot.available_at exceeds latest observation timestamp")
        val_max_day = ko_day - timedelta(days=VALUATION_CUTOFF_DAYS)
        inj_max_day = ko_day - timedelta(days=INJURY_LAG_DAYS)
        if snap.get("latest_valuation_date"):
            if date.fromisoformat(str(snap["latest_valuation_date"])) > val_max_day:
                raise MatchNetFiltrationError(
                    f"Gate B violation: valuation date exceeds d-{VALUATION_CUTOFF_DAYS} cutoff ({val_max_day})"
                )
        if snap.get("latest_injury_onset_date"):
            if date.fromisoformat(str(snap["latest_injury_onset_date"])) > inj_max_day:
                raise MatchNetFiltrationError(
                    f"Gate B violation: injury onset date exceeds d-{INJURY_LAG_DAYS} cutoff ({inj_max_day})"
                )

    return dict(payload)


# ---------------------------------------------------------------------------
# 3. Dedicated Out-of-Process Serving Adapter & Ledger Issuance
# ---------------------------------------------------------------------------


class MatchNetSubprocessAdapter:
    """Isolated out-of-process MatchNet v5.1 inference adapter (zero LightGBM/SciPy in worker).

    Accepts either:
    - a verified `bundle` + `python_executable` (runs `python -B -m programs.p02_vega_matchnet.v5_1.shadow`), or
    - a custom `runner` callable `(verified_bundle, validated_input) -> dict` for deterministic testing.
    """

    def __init__(
        self,
        verified_bundle: VerifiedMatchNetBundle,
        *,
        python_executable: str = "python3",
        timeout_seconds: float = 60.0,
        runner: Callable[[VerifiedMatchNetBundle, Mapping[str, Any]], Mapping[str, Any]] | None = None,
    ) -> None:
        self.bundle = verified_bundle
        self.python_executable = python_executable
        self.timeout_seconds = float(timeout_seconds)
        self._runner = runner

    def predict_grid(
        self,
        issue_input: Mapping[str, Any],
        *,
        issued_at: datetime | None = None,
        deadline_horizon: str | None = None,
        allow_late_supplemental: bool = False,
    ) -> dict[str, Any]:
        """Validate Gate B input, run isolated inference, and validate the exact 17x17 output grid."""
        validated = validate_matchnet_issue_input(
            issue_input,
            bundle_through=self.bundle.trained_through,
            issued_at=issued_at,
            deadline_horizon=deadline_horizon,
            allow_late_supplemental=allow_late_supplemental,
        )
        if self._runner is not None:
            raw_out = dict(self._runner(self.bundle, validated))
        else:
            cmd = [
                self.python_executable,
                "-B",
                "-m",
                "programs.p02_vega_matchnet.v5_1.shadow",
                "predict-json",
                "--root",
                str(self.bundle.bundle_root),
                "--digest",
                self.bundle.manifest_sha256_hex,
            ]
            proc = subprocess.run(
                cmd,
                input=json.dumps(validated, sort_keys=True, allow_nan=False).encode("utf-8"),
                capture_output=True,
                timeout=self.timeout_seconds,
                check=False,
            )
            if proc.returncode != 0:
                stderr_preview = proc.stderr.decode("utf-8", errors="replace")[:500]
                raise RuntimeError(f"MatchNet v5.1 subprocess failed (rc={proc.returncode}): {stderr_preview}")
            raw_out = json.loads(proc.stdout.decode("utf-8"))

        if "grid" not in raw_out:
            raise MatchNetBundleError("MatchNet v5.1 inference response missing 'grid'")
        grid = ml_grid.validate_score_grid(raw_out["grid"], expected_size=MATCHNET_V51_GRID_DIM)
        payload_bytes, grid_sha, n = ml_grid.encode_score_grid(grid, expected_size=MATCHNET_V51_GRID_DIM)
        return {
            "grid": grid,
            "grid_bytes": payload_bytes,
            "grid_sha256": grid_sha,
            "grid_dim": n,
            "feature_vector_sha256": _canonical_sha256(
                raw_out.get("feature_vector_sha256", {"input": validated, "horizon": validated["horizon"]})
            ),
            "filter_state_sha256": bytes.fromhex(self.bundle.filter_state_sha256_hex),
            "calibration_sha256": bytes.fromhex(self.bundle.calibration_sha256_hex),
            "input_manifest_sha256": _canonical_sha256(validated),
        }


def issue_matchnet_v51_challenger(
    conn: Any,
    *,
    adapter: MatchNetSubprocessAdapter,
    opportunity_id: UUID | str,
    release_id: UUID | str,
    input_snapshot_id: UUID | str,
    fixture: Mapping[str, Any],
    home_team_id: int,
    away_team_id: int,
    completed: Sequence[Mapping[str, Any]],
    issued_at: datetime,
    latest_observation_at: datetime,
    latest_available_at: datetime,
    fixture_asof: datetime | None = None,
    public_snapshot: Mapping[str, Any] | None = None,
    lineup_uncertainty: float | None = None,
    home_starters_override: Sequence[tuple[str, str]] | None = None,
    away_starters_override: Sequence[tuple[str, str]] | None = None,
    system_id: str = MATCHNET_V51_SYSTEM_ID,
    worker_id: str = "worker-matchnet-v51",
    attempt_no: int = 1,
    require_published_at: bool = True,
) -> dict[str, Any]:
    """Issue a frozen `Vega-MatchNet v5.1` 17x17 challenger forecast into `ml_shadow.forecast_issues`.

    Cleanly bridges `ml_ledger.py` and `Vega-Prediction`'s `shadow.py`:
    - At `J2`: physically strips/forbids all target XI fields and invokes MatchNet `J2`.
    - At `T60` with complete dual-timestamped official XI: invokes MatchNet `T60`.
    - At `T60` when official XI is missing (`MISSING_CONFIRMED_XI`): NEVER passes an unconfirmed XI
      as confirmed T-60; routes explicitly to MatchNet `J2` fallback with
      `fallback_code='MISSING_CONFIRMED_XI'` and `fallback_model_id='matchnet_v51_j2_fallback'`.
    """
    opp_id = ml_registry.parse_uuid(opportunity_id, field_name="opportunity_id")
    opp = conn.execute(
        """SELECT season_id, match_id, horizon, scheduled_kickoff_at, opportunity_kind
           FROM ml_shadow.forecast_opportunities
           WHERE opportunity_id = %s""",
        (opp_id,),
    ).fetchone()
    if opp is None:
        raise LookupError(f"Unknown opportunity_id {opp_id}")
    season_id, match_id, horizon = int(opp[0]), int(opp[1]), str(opp[2])
    kickoff_at = opp[3].astimezone(timezone.utc)
    opportunity_kind = str(opp[4])

    iss_ts = _require_utc(issued_at, "issued_at")
    obs_ts = _require_utc(latest_observation_at, "latest_observation_at")
    avail_ts = _require_utc(latest_available_at, "latest_available_at")
    fx_asof = _require_utc(fixture_asof, "fixture_asof") if fixture_asof is not None else obs_ts

    lineup_info = ml_ledger.resolve_horizon_lineups(
        conn,
        horizon=horizon,
        season_id=season_id,
        match_id=match_id,
        home_team_id=home_team_id,
        away_team_id=away_team_id,
        deadline_at=iss_ts,
        require_published_at=require_published_at,
    )

    use_confirmed_t60 = horizon == "T60" and bool(lineup_info["xi_complete"])
    effective_model_horizon = "T60" if use_confirmed_t60 else "J2"
    history_lag_days = 1 if effective_model_horizon == "T60" else 3
    history_through = (kickoff_at.date() - timedelta(days=history_lag_days)).isoformat()

    # Keep only completed matches admissible for the effective model horizon.
    admissible_completed = [
        row for row in completed if str(row["match"]["match_date"]) <= history_through
    ]
    model_input: dict[str, Any] = {
        "match_id": str(match_id),
        "horizon": effective_model_horizon,
        "kickoff": kickoff_at.isoformat(),
        "latest": max(obs_ts, avail_ts).isoformat(),
        "fixture_asof": fx_asof.isoformat(),
        "fixture": dict(fixture),
        "completed": admissible_completed,
        "history_through": history_through,
    }
    if public_snapshot is not None:
        model_input["public_snapshot"] = dict(public_snapshot)
    if lineup_uncertainty is not None:
        model_input["lineup_uncertainty"] = float(lineup_uncertainty)

    if use_confirmed_t60:
        if home_starters_override is not None and away_starters_override is not None:
            h_xi = [list(x) for x in home_starters_override]
            a_xi = [list(x) for x in away_starters_override]
        else:
            h_xi = [[str(pid), "UNK"] for pid in lineup_info["home_starters"]]
            a_xi = [[str(pid), "UNK"] for pid in lineup_info["away_starters"]]
        xi_pub = max(
            t for t in (lineup_info["home_xi_published_at"], lineup_info["away_xi_published_at"]) if t is not None
        )
        model_input["h_starters"] = h_xi
        model_input["a_starters"] = a_xi
        model_input["xi_published"] = xi_pub.isoformat()
        model_input["latest"] = max(obs_ts, avail_ts, xi_pub).isoformat()

    pred = adapter.predict_grid(
        model_input,
        issued_at=iss_ts,
        deadline_horizon=horizon,
        allow_late_supplemental=(opportunity_kind == "supplemental_confirmed_xi"),
    )
    fallback_code = lineup_info.get("fallback_code")
    fallback_model_id = MATCHNET_V51_FALLBACK_MODEL_ID if fallback_code else None

    result = ml_ledger.issue_forecast(
        conn,
        opportunity_id=opp_id,
        system_id=system_id,
        release_id=release_id,
        input_snapshot_id=input_snapshot_id,
        grid=pred["grid"],
        tail_policy="truncate_and_renormalize",
        issued_at=iss_ts,
        computed_at=iss_ts,
        latest_observation_at=obs_ts,
        latest_available_at=avail_ts,
        filter_state_sha256=pred["filter_state_sha256"],
        filter_state_uri=f"{MATCHNET_V51_BUNDLE_URI}/filters.pkl",
        calibration_sha256=pred["calibration_sha256"],
        feature_vector_sha256=pred["feature_vector_sha256"],
        input_manifest_sha256=pred["input_manifest_sha256"],
        lineup_info=lineup_info,
        fallback_code=fallback_code,
        fallback_model_id=fallback_model_id,
        coverage_flags=(0 if use_confirmed_t60 or horizon == "J2" else 1),
        missing_sources=lineup_info.get("missing_sources", ()),
        worker_id=worker_id,
        attempt_no=attempt_no,
    )
    result["effective_model_horizon"] = effective_model_horizon
    result["model_input"] = model_input
    return result


def replay_and_verify_matchnet_issue(
    conn: Any,
    *,
    adapter: MatchNetSubprocessAdapter,
    issue_id: UUID | str,
    archived_model_input: Mapping[str, Any],
    issued_at: datetime,
    deadline_horizon: str | None = None,
    allow_late_supplemental: bool = False,
    tol: float = 0.0,
) -> dict[str, Any]:
    """Deterministically replay an archived MatchNet v5.1 input and verify bit-exact parity (`0.0`)."""
    pred = adapter.predict_grid(
        archived_model_input,
        issued_at=issued_at,
        deadline_horizon=deadline_horizon,
        allow_late_supplemental=allow_late_supplemental,
    )
    return ml_ledger.verify_deterministic_replay(
        conn,
        issue_id=issue_id,
        replayed_grid=pred["grid"],
        tol=tol,
    )
