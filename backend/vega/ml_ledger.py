"""Prospective dual-horizon (J-2 / T-60) forecast ledger runtime, frozen incumbent, and evaluator.

Implements the complete Phase 1 prospective experiment engine over `ml_shadow`
(migrations `232`–`234`, GPT-6.3 Astra §12.1–§12.9, §24–§25):
- Prespecified J-2 (kickoff - 48h) and T-60 (kickoff - 60m) opportunity registration with explicit
  early execution windows and rejection of non-exact kickoffs (zero invented midnight UTC).
- Physical exclusion of target-fixture confirmed XI at J-2; dual-timestamp (`published_at <= T`
  AND `received_at <= T`) confirmed XI gate at T-60 with registered `MISSING_CONFIRMED_XI`
  fallback and separate `supplemental_confirmed_xi` opportunity support for late arrivals.
- Concurrency-safe, idempotent immutable forecast issuance (`UNIQUE (opportunity_id, system_id)`).
- Frozen `Forecast-v4` native `11x11` incumbent issuer and bit-exact deterministic replay verifier.
- Evaluator-only outcome/benchmark ingestion, paired common `0-10+` ScoreLL & 1X2 LL scoring,
  7-day / 14-day block standard errors, full denominator accounting, and daily external digest export.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from typing import Any, Mapping, Sequence
from uuid import NAMESPACE_URL, UUID, uuid5

from . import forecast, ml_grid, ml_observations, ml_registry

HORIZON_OFFSETS: dict[str, timedelta] = {
    "J2": timedelta(hours=48),
    "T60": timedelta(minutes=60),
}
DEFAULT_EARLY_TOLERANCE = timedelta(seconds=60)
WRITER_VERSION = "vega-ml-ledger-v1"
INCUMBENT_SYSTEM_ID = "incumbent_forecast_v4"
MISSING_CONFIRMED_XI_FALLBACK = "MISSING_CONFIRMED_XI"
EXCLUDED_J2_LINEUP_HASH = hashlib.sha256(b"vega:j2:target_xi_physically_excluded").digest()


class LedgerValidationError(ValueError):
    """Raised when an opportunity, issue, or evaluation violates prospective ledger invariants."""


class ReplayMismatchError(RuntimeError):
    """Raised when deterministic replay disagrees with a persisted immutable forecast issue."""


def _require_utc(dt: datetime, field_name: str) -> datetime:
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise LedgerValidationError(f"{field_name} must be a timezone-aware datetime")
    return dt.astimezone(timezone.utc)


def _canonical_sha256(payload: Mapping[str, Any]) -> bytes:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).digest()


def deterministic_opportunity_id(
    *,
    experiment_id: UUID,
    season_id: int,
    match_id: int,
    schedule_revision: int,
    horizon: str,
    opportunity_kind: str = "primary",
) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        f"vega-ml-opp:{experiment_id}:{int(season_id)}:{int(match_id)}:{int(schedule_revision)}:{horizon}:{opportunity_kind}",
    )


def deterministic_issue_id(*, opportunity_id: UUID, system_id: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"vega-ml-issue:{opportunity_id}:{system_id}")


def register_opportunity(
    conn,
    *,
    experiment_id: UUID | str,
    season_id: int,
    match_id: int,
    competition_id: int,
    universe: str,
    schedule_revision: int,
    scheduled_kickoff_at: datetime | None,
    kickoff_precision: str,
    horizon: str,
    eligibility_rule_sha256: bytes | str,
    schedule_snapshot_sha256: bytes | str,
    early_tolerance: timedelta = DEFAULT_EARLY_TOLERANCE,
    opportunity_kind: str = "primary",
    parent_opportunity_id: UUID | str | None = None,
    target_issue_at: datetime | None = None,
    window_open_at: datetime | None = None,
) -> dict[str, Any]:
    """Register an immutable forecast opportunity for an eligible fixture (rejects non-exact kickoffs)."""
    exp_id = ml_registry.parse_uuid(experiment_id, field_name="experiment_id")
    if horizon not in HORIZON_OFFSETS:
        raise LedgerValidationError(f"Unsupported horizon {horizon!r}; expected one of {sorted(HORIZON_OFFSETS)}")
    if opportunity_kind not in ("primary", "supplemental_confirmed_xi"):
        raise LedgerValidationError(f"Unsupported opportunity_kind {opportunity_kind!r}")
    if kickoff_precision != "exact" or scheduled_kickoff_at is None:
        raise LedgerValidationError(
            f"Cannot register prospective opportunity with kickoff_precision={kickoff_precision!r} "
            "(never invent midnight UTC for non-exact kickoffs)"
        )
    ko = _require_utc(scheduled_kickoff_at, "scheduled_kickoff_at")
    if early_tolerance < timedelta(0):
        raise LedgerValidationError("early_tolerance must be >= 0")

    target_ts = _require_utc(target_issue_at, "target_issue_at") if target_issue_at is not None else (ko - HORIZON_OFFSETS[horizon])
    open_ts = _require_utc(window_open_at, "window_open_at") if window_open_at is not None else (target_ts - early_tolerance)
    if open_ts > target_ts or target_ts > ko:
        raise LedgerValidationError("Expected window_open_at <= target_issue_at <= scheduled_kickoff_at")

    elig_sha = ml_registry.parse_sha256(eligibility_rule_sha256, field_name="eligibility_rule_sha256")
    sched_sha = ml_registry.parse_sha256(schedule_snapshot_sha256, field_name="schedule_snapshot_sha256")
    parent_id = ml_registry.parse_uuid(parent_opportunity_id, field_name="parent_opportunity_id") if parent_opportunity_id else None

    opp_id = deterministic_opportunity_id(
        experiment_id=exp_id,
        season_id=int(season_id),
        match_id=int(match_id),
        schedule_revision=int(schedule_revision),
        horizon=horizon,
        opportunity_kind=opportunity_kind,
    )

    inserted = conn.execute(
        """INSERT INTO ml_shadow.forecast_opportunities (
             opportunity_id, experiment_id, season_id, match_id, competition_id,
             universe, schedule_revision, scheduled_kickoff_at, horizon, opportunity_kind,
             target_issue_at, window_open_at, eligibility_rule_sha256,
             schedule_snapshot_sha256, parent_opportunity_id
           ) VALUES (
             %s, %s, %s, %s, %s,
             %s, %s, %s, %s, %s,
             %s, %s, %s,
             %s, %s
           )
           ON CONFLICT (experiment_id, season_id, match_id, schedule_revision, horizon, opportunity_kind)
           DO NOTHING
           RETURNING opportunity_id""",
        (
            opp_id,
            exp_id,
            int(season_id),
            int(match_id),
            int(competition_id),
            universe,
            int(schedule_revision),
            ko,
            horizon,
            opportunity_kind,
            target_ts,
            open_ts,
            elig_sha,
            sched_sha,
            parent_id,
        ),
    ).fetchone()

    if inserted is not None:
        conn.execute(
            """INSERT INTO ml_shadow.forecast_opportunity_events (
                 opportunity_id, event_type, reason_code, evidence_sha256
               ) VALUES (%s, 'registered', %s, %s)""",
            (opp_id, f"REGISTERED_{horizon}_{opportunity_kind.upper()}", sched_sha),
        )
        return {"status": "registered", "opportunity_id": opp_id, "target_issue_at": target_ts, "window_open_at": open_ts}

    existing = conn.execute(
        """SELECT opportunity_id, target_issue_at, window_open_at
           FROM ml_shadow.forecast_opportunities
           WHERE experiment_id = %s AND season_id = %s AND match_id = %s
             AND schedule_revision = %s AND horizon = %s AND opportunity_kind = %s""",
        (exp_id, int(season_id), int(match_id), int(schedule_revision), horizon, opportunity_kind),
    ).fetchone()
    return {
        "status": "already_registered",
        "opportunity_id": existing[0],
        "target_issue_at": existing[1].astimezone(timezone.utc),
        "window_open_at": existing[2].astimezone(timezone.utc),
    }


def record_opportunity_event(
    conn,
    *,
    opportunity_id: UUID | str,
    event_type: str,
    reason_code: str,
    evidence_sha256: bytes | str,
    replacement_opportunity_id: UUID | str | None = None,
) -> int:
    opp_id = ml_registry.parse_uuid(opportunity_id, field_name="opportunity_id")
    rep_id = (
        ml_registry.parse_uuid(replacement_opportunity_id, field_name="replacement_opportunity_id")
        if replacement_opportunity_id is not None
        else None
    )
    ev_sha = ml_registry.parse_sha256(evidence_sha256, field_name="evidence_sha256")
    row = conn.execute(
        """INSERT INTO ml_shadow.forecast_opportunity_events (
             opportunity_id, event_type, replacement_opportunity_id, reason_code, evidence_sha256
           ) VALUES (%s, %s, %s, %s, %s)
           RETURNING event_id""",
        (opp_id, event_type, rep_id, reason_code.strip(), ev_sha),
    ).fetchone()
    return int(row[0])


def register_postponement_replacement(
    conn,
    *,
    old_opportunity_id: UUID | str,
    new_schedule_revision: int,
    new_kickoff_at: datetime,
    new_schedule_snapshot_sha256: bytes | str,
    reason_code: str = "KICKOFF_POSTPONED",
    early_tolerance: timedelta = DEFAULT_EARLY_TOLERANCE,
) -> dict[str, Any]:
    """Preserve original opportunity history, log postponement, and create linked replacement opportunity."""
    old_id = ml_registry.parse_uuid(old_opportunity_id, field_name="old_opportunity_id")
    old = conn.execute(
        """SELECT experiment_id, season_id, match_id, competition_id, universe,
                  schedule_revision, horizon, opportunity_kind, eligibility_rule_sha256
           FROM ml_shadow.forecast_opportunities
           WHERE opportunity_id = %s""",
        (old_id,),
    ).fetchone()
    if old is None:
        raise LookupError(f"Unknown opportunity_id {old_id}")
    if int(new_schedule_revision) <= int(old[5]):
        raise LedgerValidationError(
            f"new_schedule_revision ({new_schedule_revision}) must exceed old revision ({old[5]})"
        )
    sched_sha = ml_registry.parse_sha256(new_schedule_snapshot_sha256, field_name="new_schedule_snapshot_sha256")

    replacement = register_opportunity(
        conn,
        experiment_id=old[0],
        season_id=int(old[1]),
        match_id=int(old[2]),
        competition_id=int(old[3]),
        universe=old[4],
        schedule_revision=int(new_schedule_revision),
        scheduled_kickoff_at=new_kickoff_at,
        kickoff_precision="exact",
        horizon=old[6],
        opportunity_kind=old[7],
        eligibility_rule_sha256=bytes(old[8]),
        schedule_snapshot_sha256=sched_sha,
        early_tolerance=early_tolerance,
        parent_opportunity_id=old_id,
    )
    record_opportunity_event(
        conn,
        opportunity_id=old_id,
        event_type="postponed",
        replacement_opportunity_id=replacement["opportunity_id"],
        reason_code=reason_code,
        evidence_sha256=sched_sha,
    )
    record_opportunity_event(
        conn,
        opportunity_id=old_id,
        event_type="replaced_by",
        replacement_opportunity_id=replacement["opportunity_id"],
        reason_code=f"REPLACED_BY_REV_{new_schedule_revision}",
        evidence_sha256=sched_sha,
    )
    return replacement


def register_supplemental_confirmed_xi_opportunity(
    conn,
    *,
    primary_t60_opportunity_id: UUID | str,
    confirmed_xi_received_at: datetime,
    evidence_sha256: bytes | str,
) -> dict[str, Any]:
    """Register a separate supplemental confirmed-XI opportunity when official XI arrives after T-60."""
    prim_id = ml_registry.parse_uuid(primary_t60_opportunity_id, field_name="primary_t60_opportunity_id")
    prim = conn.execute(
        """SELECT experiment_id, season_id, match_id, competition_id, universe,
                  schedule_revision, scheduled_kickoff_at, horizon, opportunity_kind,
                  eligibility_rule_sha256, schedule_snapshot_sha256
           FROM ml_shadow.forecast_opportunities
           WHERE opportunity_id = %s""",
        (prim_id,),
    ).fetchone()
    if prim is None:
        raise LookupError(f"Unknown primary opportunity_id {prim_id}")
    if prim[7] != "T60" or prim[8] != "primary":
        raise LedgerValidationError("Supplemental confirmed-XI opportunity must link to a primary T60 opportunity")

    ko = prim[6].astimezone(timezone.utc)
    rec_ts = _require_utc(confirmed_xi_received_at, "confirmed_xi_received_at")
    if rec_ts > ko:
        raise LedgerValidationError("Late confirmed XI received after kickoff cannot open a prematch supplemental opportunity")
    ev_sha = ml_registry.parse_sha256(evidence_sha256, field_name="evidence_sha256")

    supp = register_opportunity(
        conn,
        experiment_id=prim[0],
        season_id=int(prim[1]),
        match_id=int(prim[2]),
        competition_id=int(prim[3]),
        universe=prim[4],
        schedule_revision=int(prim[5]),
        scheduled_kickoff_at=ko,
        kickoff_precision="exact",
        horizon="T60",
        opportunity_kind="supplemental_confirmed_xi",
        eligibility_rule_sha256=bytes(prim[9]),
        schedule_snapshot_sha256=bytes(prim[10]),
        parent_opportunity_id=prim_id,
        target_issue_at=rec_ts,
        window_open_at=rec_ts,
    )
    record_opportunity_event(
        conn,
        opportunity_id=prim_id,
        event_type="late_confirmed_xi_received",
        replacement_opportunity_id=supp["opportunity_id"],
        reason_code="LATE_CONFIRMED_XI_SUPPLEMENTAL",
        evidence_sha256=ev_sha,
    )
    return supp


def resolve_horizon_lineups(
    conn,
    *,
    horizon: str,
    season_id: int,
    match_id: int,
    home_team_id: int,
    away_team_id: int,
    deadline_at: datetime,
    require_published_at: bool = True,
) -> dict[str, Any]:
    """Resolve lineup availability for J-2 (physically excluded) or T-60 (strict dual-side gate)."""
    if horizon == "J2":
        # Physically exclude target-fixture confirmed XI at J-2 — never query lineup_observations.
        return {
            "xi_complete": False,
            "home_xi_status": "excluded_j2",
            "away_xi_status": "excluded_j2",
            "home_xi_published_at": None,
            "away_xi_published_at": None,
            "home_xi_received_at": None,
            "away_xi_received_at": None,
            "lineup_snapshot_sha256": EXCLUDED_J2_LINEUP_HASH,
            "fallback_code": None,
            "missing_sources": [],
            "home_starters": (),
            "away_starters": (),
        }
    if horizon != "T60":
        raise LedgerValidationError(f"Unsupported horizon {horizon!r}")

    home_obs = ml_observations.get_admissible_lineup_as_of(
        conn,
        season_id=season_id,
        match_id=match_id,
        team_id=home_team_id,
        deadline_at=deadline_at,
        require_published_at=require_published_at,
    )
    away_obs = ml_observations.get_admissible_lineup_as_of(
        conn,
        season_id=season_id,
        match_id=match_id,
        team_id=away_team_id,
        deadline_at=deadline_at,
        require_published_at=require_published_at,
    )
    both_ok = bool(home_obs["admissible"] and away_obs["admissible"])
    missing: list[str] = []
    if not home_obs["admissible"]:
        missing.append(f"home_xi:{home_obs['reason']}")
    if not away_obs["admissible"]:
        missing.append(f"away_xi:{away_obs['reason']}")

    snap_sha = _canonical_sha256({
        "horizon": "T60",
        "deadline_at": _require_utc(deadline_at, "deadline_at").isoformat(),
        "home_hash": home_obs["lineup_hash"].hex() if home_obs["lineup_hash"] else None,
        "away_hash": away_obs["lineup_hash"].hex() if away_obs["lineup_hash"] else None,
        "home_admissible": home_obs["admissible"],
        "away_admissible": away_obs["admissible"],
    })
    return {
        "xi_complete": both_ok,
        "home_xi_status": "confirmed" if home_obs["admissible"] else "fallback_missing",
        "away_xi_status": "confirmed" if away_obs["admissible"] else "fallback_missing",
        "home_xi_published_at": home_obs["published_at"] if home_obs["admissible"] else None,
        "away_xi_published_at": away_obs["published_at"] if away_obs["admissible"] else None,
        "home_xi_received_at": home_obs["received_at"] if home_obs["admissible"] else None,
        "away_xi_received_at": away_obs["received_at"] if away_obs["admissible"] else None,
        "lineup_snapshot_sha256": snap_sha,
        "fallback_code": None if both_ok else MISSING_CONFIRMED_XI_FALLBACK,
        "missing_sources": missing,
        "home_starters": home_obs["starter_ids"] if home_obs["admissible"] else (),
        "away_starters": away_obs["starter_ids"] if away_obs["admissible"] else (),
    }


def compute_issue_record_sha256(
    *,
    opportunity_id: UUID,
    system_id: str,
    release_id: UUID,
    input_snapshot_id: UUID,
    issued_at: datetime,
    computed_at: datetime,
    latest_observation_at: datetime,
    latest_available_at: datetime,
    filter_state_sha256: bytes,
    filter_state_uri: str,
    calibration_sha256: bytes,
    feature_vector_sha256: bytes,
    input_manifest_sha256: bytes,
    home_xi_status: str,
    away_xi_status: str,
    home_xi_published_at: datetime | None,
    away_xi_published_at: datetime | None,
    home_xi_received_at: datetime | None,
    away_xi_received_at: datetime | None,
    lineup_snapshot_sha256: bytes,
    fallback_code: str | None,
    fallback_model_id: str | None,
    coverage_flags: int,
    missing_sources: Sequence[str],
    grid_sha256: bytes,
    grid_rows: int,
    grid_cols: int,
    tail_policy: str,
    writer_version: str,
) -> bytes:
    """Deterministic content-addressed SHA-256 over the full immutable forecast issue."""
    return _canonical_sha256({
        "opportunity_id": str(opportunity_id),
        "system_id": system_id,
        "release_id": str(release_id),
        "input_snapshot_id": str(input_snapshot_id),
        "issued_at": issued_at.astimezone(timezone.utc).isoformat(),
        "computed_at": computed_at.astimezone(timezone.utc).isoformat(),
        "latest_observation_at": latest_observation_at.astimezone(timezone.utc).isoformat(),
        "latest_available_at": latest_available_at.astimezone(timezone.utc).isoformat(),
        "filter_state_sha256": filter_state_sha256.hex(),
        "filter_state_uri": filter_state_uri,
        "calibration_sha256": calibration_sha256.hex(),
        "feature_vector_sha256": feature_vector_sha256.hex(),
        "input_manifest_sha256": input_manifest_sha256.hex(),
        "home_xi_status": home_xi_status,
        "away_xi_status": away_xi_status,
        "home_xi_published_at": home_xi_published_at.astimezone(timezone.utc).isoformat() if home_xi_published_at else None,
        "away_xi_published_at": away_xi_published_at.astimezone(timezone.utc).isoformat() if away_xi_published_at else None,
        "home_xi_received_at": home_xi_received_at.astimezone(timezone.utc).isoformat() if home_xi_received_at else None,
        "away_xi_received_at": away_xi_received_at.astimezone(timezone.utc).isoformat() if away_xi_received_at else None,
        "lineup_snapshot_sha256": lineup_snapshot_sha256.hex(),
        "fallback_code": fallback_code,
        "fallback_model_id": fallback_model_id,
        "coverage_flags": int(coverage_flags),
        "missing_sources": list(missing_sources),
        "grid_sha256": grid_sha256.hex(),
        "grid_rows": int(grid_rows),
        "grid_cols": int(grid_cols),
        "tail_policy": tail_policy,
        "writer_version": writer_version,
    })


def issue_forecast(
    conn,
    *,
    opportunity_id: UUID | str,
    system_id: str,
    release_id: UUID | str,
    input_snapshot_id: UUID | str,
    grid: Sequence[Sequence[float]],
    tail_policy: str,
    issued_at: datetime,
    computed_at: datetime,
    latest_observation_at: datetime,
    latest_available_at: datetime,
    filter_state_sha256: bytes | str,
    filter_state_uri: str,
    calibration_sha256: bytes | str,
    feature_vector_sha256: bytes | str,
    input_manifest_sha256: bytes | str,
    lineup_info: Mapping[str, Any],
    fallback_code: str | None = None,
    fallback_model_id: str | None = None,
    coverage_flags: int = 0,
    missing_sources: Sequence[str] = (),
    worker_id: str = "worker-local",
    attempt_no: int = 1,
    writer_version: str = WRITER_VERSION,
) -> dict[str, Any]:
    """Validate and atomically append an immutable forecast issue + operational attempt record.

    Handles duplicate delivery and concurrent worker races via `ON CONFLICT (opportunity_id, system_id)
    DO NOTHING`: exactly one primary issue is ever written per `(opportunity_id, system_id)`.
    """
    started_ts = datetime.now(timezone.utc)
    opp_id = ml_registry.parse_uuid(opportunity_id, field_name="opportunity_id")
    rel_id = ml_registry.parse_uuid(release_id, field_name="release_id")
    snap_id = ml_registry.parse_uuid(input_snapshot_id, field_name="input_snapshot_id")
    sys_id = system_id.strip()
    if not sys_id:
        raise LedgerValidationError("system_id must be non-empty")
    if tail_policy not in ml_grid.TAIL_POLICIES:
        raise LedgerValidationError(f"Invalid tail_policy {tail_policy!r}")

    ml_registry.verify_release_permitted(conn, rel_id, "prospective_shadow")

    opp = conn.execute(
        """SELECT window_open_at, target_issue_at, scheduled_kickoff_at, horizon, opportunity_kind
           FROM ml_shadow.forecast_opportunities
           WHERE opportunity_id = %s""",
        (opp_id,),
    ).fetchone()
    if opp is None:
        raise LookupError(f"Unknown opportunity_id {opp_id}")

    win_open = opp[0].astimezone(timezone.utc)
    ko = opp[2].astimezone(timezone.utc)
    iss_ts = _require_utc(issued_at, "issued_at")
    comp_ts = _require_utc(computed_at, "computed_at")
    obs_ts = _require_utc(latest_observation_at, "latest_observation_at")
    avail_ts = _require_utc(latest_available_at, "latest_available_at")
    if iss_ts < win_open:
        raise LedgerValidationError(f"issued_at ({iss_ts.isoformat()}) precedes window_open_at ({win_open.isoformat()})")
    if iss_ts > ko:
        raise LedgerValidationError(f"issued_at ({iss_ts.isoformat()}) exceeds scheduled_kickoff_at ({ko.isoformat()})")
    if obs_ts > iss_ts or avail_ts > iss_ts:
        raise LedgerValidationError("latest_observation_at and latest_available_at must be <= issued_at")

    payload, grid_sha, n = ml_grid.encode_score_grid(grid)
    markets = ml_grid.derive_grid_markets(grid)

    fs_sha = ml_registry.parse_sha256(filter_state_sha256, field_name="filter_state_sha256")
    cal_sha = ml_registry.parse_sha256(calibration_sha256, field_name="calibration_sha256")
    fv_sha = ml_registry.parse_sha256(feature_vector_sha256, field_name="feature_vector_sha256")
    im_sha = ml_registry.parse_sha256(input_manifest_sha256, field_name="input_manifest_sha256")
    lu_sha = ml_registry.parse_sha256(lineup_info["lineup_snapshot_sha256"], field_name="lineup_snapshot_sha256")

    eff_fallback = fallback_code if fallback_code is not None else lineup_info.get("fallback_code")
    eff_missing = list(missing_sources) if missing_sources else list(lineup_info.get("missing_sources", ()))
    home_pub = lineup_info.get("home_xi_published_at")
    away_pub = lineup_info.get("away_xi_published_at")
    home_rec = lineup_info.get("home_xi_received_at")
    away_rec = lineup_info.get("away_xi_received_at")

    record_sha = compute_issue_record_sha256(
        opportunity_id=opp_id,
        system_id=sys_id,
        release_id=rel_id,
        input_snapshot_id=snap_id,
        issued_at=iss_ts,
        computed_at=comp_ts,
        latest_observation_at=obs_ts,
        latest_available_at=avail_ts,
        filter_state_sha256=fs_sha,
        filter_state_uri=filter_state_uri,
        calibration_sha256=cal_sha,
        feature_vector_sha256=fv_sha,
        input_manifest_sha256=im_sha,
        home_xi_status=lineup_info["home_xi_status"],
        away_xi_status=lineup_info["away_xi_status"],
        home_xi_published_at=home_pub,
        away_xi_published_at=away_pub,
        home_xi_received_at=home_rec,
        away_xi_received_at=away_rec,
        lineup_snapshot_sha256=lu_sha,
        fallback_code=eff_fallback,
        fallback_model_id=fallback_model_id,
        coverage_flags=coverage_flags,
        missing_sources=eff_missing,
        grid_sha256=grid_sha,
        grid_rows=n,
        grid_cols=n,
        tail_policy=tail_policy,
        writer_version=writer_version,
    )

    issue_id = deterministic_issue_id(opportunity_id=opp_id, system_id=sys_id)
    idem_key = f"{opp_id}:{sys_id}"

    row = conn.execute(
        """INSERT INTO ml_shadow.forecast_issues (
             issue_id, opportunity_id, system_id, release_id, input_snapshot_id,
             issued_at, computed_at, latest_observation_at, latest_available_at,
             filter_state_sha256, filter_state_uri, calibration_sha256,
             feature_vector_sha256, input_manifest_sha256,
             home_xi_status, away_xi_status, home_xi_published_at, away_xi_published_at,
             home_xi_received_at, away_xi_received_at, lineup_snapshot_sha256,
             fallback_code, fallback_model_id, coverage_flags, missing_sources,
             grid_payload, grid_sha256, grid_format, grid_rows, grid_cols, tail_policy, axis_order,
             p_home, p_draw, p_away, p_over_25, p_btts, expected_home_goals, expected_away_goals,
             record_sha256, idempotency_key, writer_version
           ) VALUES (
             %s, %s, %s, %s, %s,
             %s, %s, %s, %s,
             %s, %s, %s,
             %s, %s,
             %s, %s, %s, %s,
             %s, %s, %s,
             %s, %s, %s, %s,
             %s, %s, %s, %s, %s, %s, %s,
             %s, %s, %s, %s, %s, %s, %s,
             %s, %s, %s
           )
           ON CONFLICT DO NOTHING
           RETURNING issue_id""",
        (
            issue_id,
            opp_id,
            sys_id,
            rel_id,
            snap_id,
            iss_ts,
            comp_ts,
            obs_ts,
            avail_ts,
            fs_sha,
            filter_state_uri,
            cal_sha,
            fv_sha,
            im_sha,
            lineup_info["home_xi_status"],
            lineup_info["away_xi_status"],
            home_pub,
            away_pub,
            home_rec,
            away_rec,
            lu_sha,
            eff_fallback,
            fallback_model_id,
            int(coverage_flags),
            eff_missing,
            payload,
            grid_sha,
            ml_grid.GRID_FORMAT,
            n,
            n,
            tail_policy,
            ml_grid.AXIS_ORDER,
            markets["p_home"],
            markets["p_draw"],
            markets["p_away"],
            markets["p_over_25"],
            markets["p_btts"],
            markets["expected_home_goals"],
            markets["expected_away_goals"],
            record_sha,
            idem_key,
            writer_version,
        ),
    ).fetchone()

    finished_ts = datetime.now(timezone.utc)
    duration_ms = max(0, int((finished_ts - started_ts).total_seconds() * 1000))
    if row is not None:
        outcome = "fallback_issued" if eff_fallback is not None else "issued"
        conn.execute(
            """INSERT INTO ml_shadow.forecast_attempts (
                 opportunity_id, system_id, release_id, worker_id, attempt_no,
                 started_at, finished_at, duration_ms, outcome, issue_id
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (opp_id, sys_id, rel_id, worker_id, int(attempt_no), started_ts, finished_ts, duration_ms, outcome, issue_id),
        )
        return {
            "status": outcome,
            "issue_id": issue_id,
            "grid_sha256": grid_sha,
            "record_sha256": record_sha,
            "fallback_code": eff_fallback,
        }

    existing = conn.execute(
        """SELECT issue_id, grid_sha256, record_sha256, fallback_code
           FROM ml_shadow.forecast_issues
           WHERE opportunity_id = %s AND system_id = %s""",
        (opp_id, sys_id),
    ).fetchone()
    if existing is None:
        raise LedgerValidationError(
            f"Insert conflicted on unique key without matching (opportunity_id={opp_id}, system_id={sys_id})"
        )
    conn.execute(
        """INSERT INTO ml_shadow.forecast_attempts (
             opportunity_id, system_id, release_id, worker_id, attempt_no,
             started_at, finished_at, duration_ms, outcome, issue_id
           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'duplicate_noop', %s)""",
        (opp_id, sys_id, rel_id, worker_id, int(attempt_no), started_ts, finished_ts, duration_ms, existing[0]),
    )
    return {
        "status": "duplicate_noop",
        "issue_id": existing[0],
        "grid_sha256": bytes(existing[1]),
        "record_sha256": bytes(existing[2]),
        "fallback_code": existing[3],
    }


def compute_frozen_forecast_v4_grid(
    *,
    model: Mapping[str, Any],
    home_elo: float,
    away_elo: float,
    neutral: bool = False,
    home_scale: float = 1.0,
    away_scale: float = 1.0,
    rho: float | None = None,
    lineup_home_delta_elo: float = 0.0,
    lineup_away_delta_elo: float = 0.0,
) -> tuple[tuple[float, ...], ...]:
    """Compute the frozen production `Forecast-v4` native 11x11 score grid (`0..10+` tail lumped)."""
    eff_rho = float(model["rho"]) if rho is None else float(rho)
    lh, la = forecast.rates(
        model,
        float(home_elo) + float(lineup_home_delta_elo),
        float(away_elo) + float(lineup_away_delta_elo),
        neutral,
    )
    grid = forecast.score_grid(lh * float(home_scale), la * float(away_scale), eff_rho)
    return ml_grid.validate_score_grid(grid, expected_size=11)


def issue_frozen_incumbent(
    conn,
    *,
    opportunity_id: UUID | str,
    release_id: UUID | str,
    input_snapshot_id: UUID | str,
    model: Mapping[str, Any],
    home_elo: float,
    away_elo: float,
    home_team_id: int,
    away_team_id: int,
    issued_at: datetime,
    latest_observation_at: datetime,
    latest_available_at: datetime,
    neutral: bool = False,
    home_scale: float = 1.0,
    away_scale: float = 1.0,
    rho: float | None = None,
    confirmed_xi_home_delta_elo: float = 0.0,
    confirmed_xi_away_delta_elo: float = 0.0,
    system_id: str = INCUMBENT_SYSTEM_ID,
    worker_id: str = "worker-incumbent",
    attempt_no: int = 1,
    require_published_at: bool = True,
) -> dict[str, Any]:
    """Issue a frozen `Forecast-v4` native 11x11 forecast for a J-2 or T-60 opportunity."""
    opp_id = ml_registry.parse_uuid(opportunity_id, field_name="opportunity_id")
    opp = conn.execute(
        """SELECT season_id, match_id, horizon, target_issue_at
           FROM ml_shadow.forecast_opportunities
           WHERE opportunity_id = %s""",
        (opp_id,),
    ).fetchone()
    if opp is None:
        raise LookupError(f"Unknown opportunity_id {opp_id}")
    season_id, match_id, horizon = int(opp[0]), int(opp[1]), opp[2]

    lineup_info = resolve_horizon_lineups(
        conn,
        horizon=horizon,
        season_id=season_id,
        match_id=match_id,
        home_team_id=home_team_id,
        away_team_id=away_team_id,
        deadline_at=issued_at,
        require_published_at=require_published_at,
    )

    use_xi = horizon == "T60" and lineup_info["xi_complete"]
    h_delta = float(confirmed_xi_home_delta_elo) if use_xi else 0.0
    a_delta = float(confirmed_xi_away_delta_elo) if use_xi else 0.0

    grid = compute_frozen_forecast_v4_grid(
        model=model,
        home_elo=home_elo,
        away_elo=away_elo,
        neutral=neutral,
        home_scale=home_scale,
        away_scale=away_scale,
        rho=rho,
        lineup_home_delta_elo=h_delta,
        lineup_away_delta_elo=a_delta,
    )

    state_payload = {
        "model": {
            "home": [float(model["home"][0]), float(model["home"][1])],
            "away": [float(model["away"][0]), float(model["away"][1])],
            "rho": float(model["rho"]) if rho is None else float(rho),
        },
        "home_elo": float(home_elo),
        "away_elo": float(away_elo),
        "neutral": bool(neutral),
        "home_scale": float(home_scale),
        "away_scale": float(away_scale),
        "use_xi": use_xi,
        "lineup_home_delta_elo": h_delta,
        "lineup_away_delta_elo": a_delta,
    }
    state_sha = _canonical_sha256(state_payload)
    cal_sha = _canonical_sha256({"incumbent": "forecast-v4", "rho": state_payload["model"]["rho"]})
    fv_sha = _canonical_sha256({"horizon": horizon, "state": state_payload, "lineup_sha": lineup_info["lineup_snapshot_sha256"].hex()})
    im_sha = _canonical_sha256({"input_snapshot_id": str(input_snapshot_id), "feature_vector_sha256": fv_sha.hex()})

    return issue_forecast(
        conn,
        opportunity_id=opp_id,
        system_id=system_id,
        release_id=release_id,
        input_snapshot_id=input_snapshot_id,
        grid=grid,
        tail_policy="tail_bin_lumped",
        issued_at=issued_at,
        computed_at=issued_at,
        latest_observation_at=latest_observation_at,
        latest_available_at=latest_available_at,
        filter_state_sha256=state_sha,
        filter_state_uri=f"inline://forecast-v4/{state_sha.hex()}",
        calibration_sha256=cal_sha,
        feature_vector_sha256=fv_sha,
        input_manifest_sha256=im_sha,
        lineup_info=lineup_info,
        fallback_code=lineup_info["fallback_code"],
        fallback_model_id=("forecast-v4-no-xi" if lineup_info["fallback_code"] else None),
        coverage_flags=(0 if use_xi or horizon == "J2" else 1),
        missing_sources=lineup_info["missing_sources"],
        worker_id=worker_id,
        attempt_no=attempt_no,
    )


def verify_deterministic_replay(
    conn,
    *,
    issue_id: UUID | str,
    replayed_grid: Sequence[Sequence[float]],
    tol: float = 1e-12,
) -> dict[str, Any]:
    """Verify bit-exact float64 grid, derived probabilities, and `record_sha256` against stored issue."""
    iid = ml_registry.parse_uuid(issue_id, field_name="issue_id")
    row = conn.execute(
        """SELECT opportunity_id, system_id, release_id, input_snapshot_id,
                  issued_at, computed_at, latest_observation_at, latest_available_at,
                  filter_state_sha256, filter_state_uri, calibration_sha256,
                  feature_vector_sha256, input_manifest_sha256,
                  home_xi_status, away_xi_status, home_xi_published_at, away_xi_published_at,
                  home_xi_received_at, away_xi_received_at, lineup_snapshot_sha256,
                  fallback_code, fallback_model_id, coverage_flags, missing_sources,
                  grid_payload, grid_sha256, grid_rows, grid_cols, tail_policy,
                  p_home, p_draw, p_away, p_over_25, p_btts, expected_home_goals, expected_away_goals,
                  record_sha256, writer_version
           FROM ml_shadow.forecast_issues
           WHERE issue_id = %s""",
        (iid,),
    ).fetchone()
    if row is None:
        raise LookupError(f"Unknown issue_id {iid}")

    stored_payload = bytes(row[24])
    stored_grid_sha = bytes(row[25])
    rows_n, cols_n = int(row[26]), int(row[27])
    decoded_stored = ml_grid.decode_score_grid(
        stored_payload, rows=rows_n, cols=cols_n, expected_sha256=stored_grid_sha
    )
    replayed_payload, replayed_sha, rep_n = ml_grid.encode_score_grid(replayed_grid, expected_size=rows_n)
    if replayed_payload != stored_payload or replayed_sha != stored_grid_sha:
        raise ReplayMismatchError(
            f"Replay grid mismatch for issue {iid}: stored sha={stored_grid_sha.hex()}, replayed sha={replayed_sha.hex()}"
        )

    markets = ml_grid.derive_grid_markets(decoded_stored)
    checks = (
        ("p_home", row[29], markets["p_home"]),
        ("p_draw", row[30], markets["p_draw"]),
        ("p_away", row[31], markets["p_away"]),
        ("p_over_25", row[32], markets["p_over_25"]),
        ("p_btts", row[33], markets["p_btts"]),
        ("expected_home_goals", row[34], markets["expected_home_goals"]),
        ("expected_away_goals", row[35], markets["expected_away_goals"]),
    )
    for name, stored_v, derived_v in checks:
        if abs(float(stored_v) - float(derived_v)) > tol:
            raise ReplayMismatchError(f"Derived market {name} mismatch for {iid}: stored={stored_v}, derived={derived_v}")

    recomputed_record_sha = compute_issue_record_sha256(
        opportunity_id=row[0],
        system_id=row[1],
        release_id=row[2],
        input_snapshot_id=row[3],
        issued_at=row[4],
        computed_at=row[5],
        latest_observation_at=row[6],
        latest_available_at=row[7],
        filter_state_sha256=bytes(row[8]),
        filter_state_uri=row[9],
        calibration_sha256=bytes(row[10]),
        feature_vector_sha256=bytes(row[11]),
        input_manifest_sha256=bytes(row[12]),
        home_xi_status=row[13],
        away_xi_status=row[14],
        home_xi_published_at=row[15],
        away_xi_published_at=row[16],
        home_xi_received_at=row[17],
        away_xi_received_at=row[18],
        lineup_snapshot_sha256=bytes(row[19]),
        fallback_code=row[20],
        fallback_model_id=row[21],
        coverage_flags=int(row[22]),
        missing_sources=list(row[23]),
        grid_sha256=stored_grid_sha,
        grid_rows=rows_n,
        grid_cols=cols_n,
        tail_policy=row[28],
        writer_version=row[37],
    )
    if recomputed_record_sha != bytes(row[36]):
        raise ReplayMismatchError(f"record_sha256 mismatch for issue {iid}")

    return {
        "verified": True,
        "issue_id": iid,
        "grid_size": rep_n,
        "grid_sha256": stored_grid_sha.hex(),
        "record_sha256": recomputed_record_sha.hex(),
    }


# ---------------------------------------------------------------------------
# Evaluator-only ingestion, scoring, denominators & daily digest (vega_ml_evaluator)
# ---------------------------------------------------------------------------


def record_match_outcome(
    conn,
    *,
    season_id: int,
    match_id: int,
    source: str,
    status: str,
    home_goals_90: int | None,
    away_goals_90: int | None,
    regulation_complete: bool,
    observed_at: datetime,
) -> dict[str, Any]:
    """Append a versioned regulation-time outcome under `vega_ml_evaluator` (deduplicated by hash)."""
    obs = _require_utc(observed_at, "observed_at")
    src_hash = _canonical_sha256({
        "season_id": int(season_id),
        "match_id": int(match_id),
        "source": source.strip(),
        "status": status.strip(),
        "home_goals_90": home_goals_90,
        "away_goals_90": away_goals_90,
        "regulation_complete": bool(regulation_complete),
    })
    latest = conn.execute(
        """SELECT outcome_id, outcome_revision, source_hash
           FROM ml_shadow.match_outcomes
           WHERE season_id = %s AND match_id = %s
           ORDER BY outcome_revision DESC
           LIMIT 1""",
        (int(season_id), int(match_id)),
    ).fetchone()
    if latest is not None and bytes(latest[2]) == src_hash:
        return {"inserted": False, "outcome_id": int(latest[0]), "outcome_revision": int(latest[1])}
    next_rev = 1 if latest is None else int(latest[1]) + 1
    row = conn.execute(
        """INSERT INTO ml_shadow.match_outcomes (
             season_id, match_id, outcome_revision, source, status,
             home_goals_90, away_goals_90, regulation_complete, observed_at, source_hash
           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           RETURNING outcome_id, outcome_revision""",
        (
            int(season_id),
            int(match_id),
            next_rev,
            source.strip(),
            status.strip(),
            home_goals_90,
            away_goals_90,
            bool(regulation_complete),
            obs,
            src_hash,
        ),
    ).fetchone()
    return {"inserted": True, "outcome_id": int(row[0]), "outcome_revision": int(row[1])}


def record_benchmark_odds(
    conn,
    *,
    season_id: int,
    match_id: int,
    horizon: str,
    bookmaker: str,
    captured_at: datetime,
    odds_home: float,
    odds_draw: float,
    odds_away: float,
) -> dict[str, Any]:
    """Append an evaluation-only bookmaker odds snapshot with exact no-vig implied probabilities."""
    if min(odds_home, odds_draw, odds_away) <= 1.0:
        raise LedgerValidationError("Decimal odds must be strictly > 1.0")
    cap = _require_utc(captured_at, "captured_at")
    inv_h, inv_d, inv_a = 1.0 / float(odds_home), 1.0 / float(odds_draw), 1.0 / float(odds_away)
    overround = inv_h + inv_d + inv_a
    p_h, p_d, p_a = inv_h / overround, inv_d / overround, inv_a / overround
    shash = _canonical_sha256({
        "season_id": int(season_id),
        "match_id": int(match_id),
        "horizon": horizon,
        "bookmaker": bookmaker.strip(),
        "captured_at": cap.isoformat(),
        "odds": [float(odds_home), float(odds_draw), float(odds_away)],
    })
    row = conn.execute(
        """INSERT INTO ml_shadow.forecast_benchmark_odds (
             season_id, match_id, horizon, bookmaker, captured_at,
             odds_home, odds_draw, odds_away,
             p_home_novig, p_draw_novig, p_away_novig, overround, source_hash
           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (season_id, match_id, horizon, bookmaker, captured_at) DO NOTHING
           RETURNING benchmark_id""",
        (int(season_id), int(match_id), horizon, bookmaker.strip(), cap, odds_home, odds_draw, odds_away, p_h, p_d, p_a, overround, shash),
    ).fetchone()
    return {"inserted": row is not None, "benchmark_id": int(row[0]) if row else None, "overround": overround}


def record_benchmark_prediction(
    conn,
    *,
    season_id: int,
    match_id: int,
    horizon: str,
    provider: str,
    captured_at: datetime,
    p_home: float,
    p_draw: float,
    p_away: float,
    p_over_25: float | None = None,
    p_btts: float | None = None,
) -> dict[str, Any]:
    """Append an evaluation-only external prediction system snapshot (e.g. PannaData)."""
    cap = _require_utc(captured_at, "captured_at")
    if abs((p_home + p_draw + p_away) - 1.0) > 1e-6:
        raise LedgerValidationError("Benchmark 1X2 probabilities must sum to 1.0 within 1e-6")
    shash = _canonical_sha256({
        "season_id": int(season_id),
        "match_id": int(match_id),
        "horizon": horizon,
        "provider": provider.strip(),
        "captured_at": cap.isoformat(),
        "probs": [float(p_home), float(p_draw), float(p_away), p_over_25, p_btts],
    })
    row = conn.execute(
        """INSERT INTO ml_shadow.forecast_benchmark_predictions (
             season_id, match_id, horizon, provider, captured_at,
             p_home, p_draw, p_away, p_over_25, p_btts, source_hash
           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (season_id, match_id, horizon, provider, captured_at) DO NOTHING
           RETURNING prediction_id""",
        (int(season_id), int(match_id), horizon, provider.strip(), cap, p_home, p_draw, p_away, p_over_25, p_btts, shash),
    ).fetchone()
    return {"inserted": row is not None, "prediction_id": int(row[0]) if row else None}


def compute_time_block_se(
    dated_diffs: Sequence[tuple[datetime, float]],
    *,
    block_days: int,
) -> float | None:
    """Compute clustered block standard error over non-overlapping `block_days`-day UTC blocks.

    Uses ratio-of-sums / Horvitz-Thompson cluster variance on block totals centered at the overall
    mean, appropriate for unequal match counts per calendar block (Astra §12.9).
    """
    n = len(dated_diffs)
    if n < 2:
        return None
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    block_secs = block_days * 86400
    mean_diff = sum(v for _, v in dated_diffs) / n
    blocks: dict[int, float] = defaultdict(float)
    for ts, val in dated_diffs:
        b = int((ts.astimezone(timezone.utc) - epoch).total_seconds() // block_secs)
        blocks[b] += val - mean_diff
    k = len(blocks)
    if k < 2:
        return None
    var_est = (k / (k - 1)) * sum(s * s for s in blocks.values()) / (n * n)
    return math.sqrt(max(0.0, var_est))


def evaluate_experiment(
    conn,
    *,
    experiment_id: UUID | str,
    horizon: str,
    evaluation_version: str = "eval-v1",
    system_ids: Sequence[str] | None = None,
    primary_pair: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Evaluate primary opportunities for `(experiment_id, horizon)` under `vega_ml_evaluator`.

    Persists immutable `ml_shadow.forecast_evaluations` rows using common `0-10+` support for
    paired ScoreLL (collapsing 17x17 onto 11x11; never zero-padding incumbent) and computes
    exact denominator accounting plus 7-day & 14-day block uncertainty.
    """
    exp_id = ml_registry.parse_uuid(experiment_id, field_name="experiment_id")
    if horizon not in HORIZON_OFFSETS:
        raise LedgerValidationError(f"Unsupported horizon {horizon!r}")

    opps = conn.execute(
        """SELECT opportunity_id, season_id, match_id, scheduled_kickoff_at
           FROM ml_shadow.forecast_opportunities
           WHERE experiment_id = %s AND horizon = %s AND opportunity_kind = 'primary'
           ORDER BY scheduled_kickoff_at, opportunity_id""",
        (exp_id, horizon),
    ).fetchall()
    opp_ids = [r[0] for r in opps]
    opp_meta = {
        r[0]: {"season_id": int(r[1]), "match_id": int(r[2]), "kickoff_at": r[3].astimezone(timezone.utc)}
        for r in opps
    }

    events_by_opp: dict[UUID, set[str]] = defaultdict(set)
    if opp_ids:
        for oid, etype in conn.execute(
            """SELECT opportunity_id, event_type
               FROM ml_shadow.forecast_opportunity_events
               WHERE opportunity_id = ANY(%s)""",
            (opp_ids,),
        ).fetchall():
            events_by_opp[oid].add(etype)

    issues_rows = []
    if opp_ids:
        if system_ids is not None:
            issues_rows = conn.execute(
                """SELECT issue_id, opportunity_id, system_id, fallback_code,
                          grid_payload, grid_sha256, grid_rows, grid_cols,
                          p_home, p_draw, p_away, p_over_25, p_btts
                   FROM ml_shadow.forecast_issues
                   WHERE opportunity_id = ANY(%s) AND system_id = ANY(%s)""",
                (opp_ids, list(system_ids)),
            ).fetchall()
        else:
            issues_rows = conn.execute(
                """SELECT issue_id, opportunity_id, system_id, fallback_code,
                          grid_payload, grid_sha256, grid_rows, grid_cols,
                          p_home, p_draw, p_away, p_over_25, p_btts
                   FROM ml_shadow.forecast_issues
                   WHERE opportunity_id = ANY(%s)""",
                (opp_ids,),
            ).fetchall()

    # Fetch latest realized outcome per (season_id, match_id).
    match_pairs = sorted({(m["season_id"], m["match_id"]) for m in opp_meta.values()})
    outcomes: dict[tuple[int, int], tuple[Any, ...]] = {}
    if match_pairs:
        sids = sorted({s for s, _ in match_pairs})
        mids = sorted({m for _, m in match_pairs})
        for r in conn.execute(
            """SELECT DISTINCT ON (season_id, match_id)
                      season_id, match_id, outcome_id, status, home_goals_90, away_goals_90, regulation_complete
               FROM ml_shadow.match_outcomes
               WHERE season_id = ANY(%s) AND match_id = ANY(%s)
               ORDER BY season_id, match_id, outcome_revision DESC""",
            (sids, mids),
        ).fetchall():
            outcomes[(int(r[0]), int(r[1]))] = r

    # Active opportunities exclude superseded/postponed/cancelled ones from primary scoring.
    postponed_opps = {oid for oid in opp_ids if "postponed" in events_by_opp[oid] or "replaced_by" in events_by_opp[oid]}
    cancelled_opps = {oid for oid in opp_ids if "cancelled" in events_by_opp[oid]}
    excluded_opps = postponed_opps | cancelled_opps

    issues_by_sys: dict[str, dict[UUID, tuple[Any, ...]]] = defaultdict(dict)
    for row in issues_rows:
        issues_by_sys[row[2]][row[1]] = row

    all_systems = sorted(set(system_ids or ()) | set(issues_by_sys.keys()))
    per_system_scores: dict[str, dict[UUID, dict[str, float]]] = defaultdict(dict)
    denominators: dict[str, dict[str, int]] = {}

    for sys_id in all_systems:
        sys_issues = issues_by_sys.get(sys_id, {})
        active_opps = [oid for oid in opp_ids if oid not in excluded_opps]
        issued_active = [oid for oid in active_opps if oid in sys_issues]
        fallback_active = [oid for oid in issued_active if sys_issues[oid][3] is not None]
        missed_active = [oid for oid in active_opps if oid not in sys_issues]
        evaluated_count = 0

        for oid, row in sys_issues.items():
            meta = opp_meta[oid]
            out = outcomes.get((meta["season_id"], meta["match_id"]))
            if out is None:
                continue
            outcome_id, out_status, hg, ag, reg_complete = int(out[2]), out[3], out[4], out[5], bool(out[6])
            included = (oid not in excluded_opps) and reg_complete and out_status == "finished"
            if oid in postponed_opps:
                reason = "EXCLUDED_POSTPONED_OR_REPLACED"
            elif oid in cancelled_opps:
                reason = "EXCLUDED_CANCELLED"
            elif not reg_complete:
                reason = f"EXCLUDED_OUTCOME_{out_status.upper()}"
            else:
                reason = "PRIMARY_FALLBACK" if row[3] is not None else "PRIMARY_COMPLETE"

            ll_1x2 = ll_common = ll_native = ll_ou25 = ll_btts = br_1x2 = None
            if reg_complete and hg is not None and ag is not None:
                grid_native = ml_grid.decode_score_grid(
                    row[4], rows=int(row[6]), cols=int(row[7]), expected_sha256=row[5]
                )
                grid_common = ml_grid.collapse_grid_to_support(grid_native, max_goals=10)
                ll_1x2 = ml_grid.outcome_1x2_log_loss(row[8], row[9], row[10], hg, ag)
                ll_common = ml_grid.score_log_loss(grid_common, hg, ag)
                ll_native = ml_grid.score_log_loss(grid_native, hg, ag)
                ll_ou25 = ml_grid.binary_log_loss(row[11], (hg + ag) >= 3)
                ll_btts = ml_grid.binary_log_loss(row[12], (hg >= 1 and ag >= 1))
                br_1x2 = ml_grid.brier_1x2(row[8], row[9], row[10], hg, ag)
                if included:
                    evaluated_count += 1
                    per_system_scores[sys_id][oid] = {
                        "ll_1x2": ll_1x2,
                        "ll_score_common_11": ll_common,
                        "ll_score_native": ll_native,
                        "ll_ou25": ll_ou25,
                        "ll_btts": ll_btts,
                        "brier_1x2": br_1x2,
                    }

            conn.execute(
                """INSERT INTO ml_shadow.forecast_evaluations (
                     issue_id, outcome_id, evaluation_version, included_in_primary, inclusion_reason,
                     ll_1x2, ll_score_common_11, ll_score_native, ll_ou25, ll_btts, brier_1x2
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (issue_id, outcome_id, evaluation_version) DO NOTHING""",
                (row[0], outcome_id, evaluation_version, included, reason, ll_1x2, ll_common, ll_native, ll_ou25, ll_btts, br_1x2),
            )

        denominators[sys_id] = {
            "eligible": len(active_opps),
            "issued": len(issued_active),
            "fallback": len(fallback_active),
            "missed": len(missed_active),
            "postponed": len(postponed_opps),
            "cancelled": len(cancelled_opps),
            "evaluated": evaluated_count,
        }

    paired_summary: dict[str, Any] | None = None
    if primary_pair is not None:
        sys_a, sys_b = primary_pair
        joint_opps = sorted(
            set(per_system_scores.get(sys_a, {})) & set(per_system_scores.get(sys_b, {})),
            key=lambda oid: (opp_meta[oid]["kickoff_at"], str(oid)),
        )
        diffs_1x2 = [
            (opp_meta[oid]["kickoff_at"], per_system_scores[sys_a][oid]["ll_1x2"] - per_system_scores[sys_b][oid]["ll_1x2"])
            for oid in joint_opps
        ]
        diffs_score = [
            (
                opp_meta[oid]["kickoff_at"],
                per_system_scores[sys_a][oid]["ll_score_common_11"] - per_system_scores[sys_b][oid]["ll_score_common_11"],
            )
            for oid in joint_opps
        ]
        paired_summary = {
            "systems": [sys_a, sys_b],
            "jointly_evaluated": len(joint_opps),
            "mean_diff_ll_1x2": (sum(v for _, v in diffs_1x2) / len(diffs_1x2)) if diffs_1x2 else None,
            "block_se_7d_ll_1x2": compute_time_block_se(diffs_1x2, block_days=7),
            "block_se_14d_ll_1x2": compute_time_block_se(diffs_1x2, block_days=14),
            "mean_diff_ll_score_common_11": (sum(v for _, v in diffs_score) / len(diffs_score)) if diffs_score else None,
            "block_se_7d_ll_score_common_11": compute_time_block_se(diffs_score, block_days=7),
            "block_se_14d_ll_score_common_11": compute_time_block_se(diffs_score, block_days=14),
        }

    return {
        "experiment_id": str(exp_id),
        "horizon": horizon,
        "evaluation_version": evaluation_version,
        "denominators": denominators,
        "paired": paired_summary,
    }


def export_daily_ledger_digest(conn, *, for_date: date) -> dict[str, Any]:
    """Build deterministic daily digest of issue IDs & hashes for external immutable storage (Astra §12.6)."""
    start_ts = datetime(for_date.year, for_date.month, for_date.day, tzinfo=timezone.utc)
    end_ts = start_ts + timedelta(days=1)
    rows = conn.execute(
        """SELECT issue_id, opportunity_id, system_id, release_id, issued_at, grid_sha256, record_sha256
           FROM ml_shadow.forecast_issues
           WHERE recorded_at >= %s AND recorded_at < %s
           ORDER BY recorded_at ASC, issue_id ASC""",
        (start_ts, end_ts),
    ).fetchall()
    entries = [
        {
            "issue_id": str(r[0]),
            "opportunity_id": str(r[1]),
            "system_id": r[2],
            "release_id": str(r[3]),
            "issued_at": r[4].astimezone(timezone.utc).isoformat(),
            "grid_sha256": bytes(r[5]).hex(),
            "record_sha256": bytes(r[6]).hex(),
        }
        for r in rows
    ]
    payload = {"date": for_date.isoformat(), "issue_count": len(entries), "entries": entries}
    digest_hex = _canonical_sha256(payload).hex()
    return {**payload, "digest_sha256": digest_hex}
