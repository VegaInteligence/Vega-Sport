"""Vega-TacticRL v3.1 (signed commit 8696b4a) shadow serving, IPF anchoring & caching contract.

Implements Phase 3 PRs 20-21 (GPT-6.3 Astra §14, §24, §25 Gate C & Gate F):
- Exact alternating two-marginal IPF (`solve_two_marginal_ipf`) verifying BOTH row and column
  margins independently below `1e-10` on returned normalized conditional branches.
- Exact halftime remaining-goals scoreline accounting (`summarize_scoreline_grid`) with separate
  `(home_score_cur, away_score_cur)` and WDL projection (`project_remaining_grid_to_wdl_anchor`).
- Strict positive-schema validation per `(request_type, dimension, status)` plus recursive
  monetary/euro prohibition across the entire payload (including nested diagnostics).
- Content-based cache identity (`compute_request_sha256`) hashing all 10 dependency dimensions.
- Signed v3.1 capability manifest enforcement:
    * Supported: M=3 conditional club repertoire (`opponent_style_in_forecast=False`), exact
      2-marginal IPF, verified MatchNet exact grids, factual co-pilot, portable quality.
    * Exploratory only: conditional signing production (`shots_xg`, `prog_passes`, `def_actions`
      strictly conditional on `>= 180` mins) & descriptive M1 state overlap.
    * Revoked/Withheld (`ABSTAIN`/`UNAVAILABLE`): generative branching H1/H3/H5, tactical
      recommendations, numerical HOLD forecasts, signing utilization (never defaults to 85%),
      teammate redistribution (never emits arrows/numbers), unlocked plans, opponent adaptation,
      named HT substitution advice, and ALL euro/monetary conversions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from typing import Any, Mapping, Sequence
from uuid import UUID, uuid4

import numpy as np

from . import ml_grid

TACTICRL_SCHEMA_VERSION = "vega-tactic-rl-v3.1-shadow-v1"
EURO_CONVERSION_POLICY = "PROHIBITED_UNTIL_CAUSAL_CERTIFICATION"
CONDITIONAL_PRODUCTION_MIN_MINUTES = 180

VALID_REQUEST_TYPES = frozenset({"prematch", "halftime", "signing"})
VALID_ANCHOR_MODES = frozenset({
    "EXACT_17X17_GRID",
    "HALFTIME_LIVEWP_PROJECTED_GRID",
    "WDL_MARGINAL_ONLY",
    "UNAVAILABLE",
})
VALID_DIMENSION_STATUSES = frozenset({
    "SUPPORTED",
    "EXPLORATORY",
    "INSUFFICIENT_EVIDENCE",
    "UNAVAILABLE",
    "ABSTAIN",
})
REQUIRED_SIGNING_DIMENSIONS: tuple[str, ...] = (
    "portable_quality",
    "immediate_fit",
    "teammate_redistribution",
    "unlocked_plans",
    "adaptation_burden",
)

# Signed Vega-TacticRL v3.1 (commit 8696b4a) capability manifest.
DEFAULT_V31_CAPABILITY_MANIFEST: dict[str, dict[str, Any]] = {
    "repertoire_m3_conditional_club": {
        "status": "SUPPORTED",
        "m_regimes": 3,
        "opponent_style_in_forecast": False,
    },
    "two_marginal_ipf_anchoring": {
        "status": "SUPPORTED",
        "margin_tol": 1e-10,
    },
    "factual_copilot_anchor": {
        "status": "SUPPORTED",
    },
    "portable_quality": {
        "status": "SUPPORTED",
    },
    "conditional_signing_production": {
        "status": "EXPLORATORY",
        "min_minutes_condition": CONDITIONAL_PRODUCTION_MIN_MINUTES,
        "targets": ["shots_xg", "prog_passes", "def_actions"],
    },
    "m1_state_overlap_descriptive": {
        "status": "EXPLORATORY",
    },
    "generative_branching_h1_h3_h5": {
        "status": "UNAVAILABLE",
        "reason": "world_model_gates_failed_v31",
    },
    "tactical_intervention_recommendations": {
        "status": "ABSTAIN",
        "reason": "action_outcome_ll_gate_failed",
    },
    "numerical_hold_forecast": {
        "status": "UNAVAILABLE",
        "reason": "hold_counterfactual_unidentified",
    },
    "signing_utilization": {
        "status": "UNAVAILABLE",
        "reason": "utilization_model_revoked_v31",
    },
    "teammate_redistribution": {
        "status": "UNAVAILABLE",
        "reason": "redistribution_unidentified_v31",
    },
    "unlocked_tactical_plans": {
        "status": "UNAVAILABLE",
        "reason": "unlocked_plans_revoked_v31",
    },
    "opponent_adaptation": {
        "status": "UNAVAILABLE",
        "reason": "opponent_adaptation_revoked_v31",
    },
    "named_ht_substitution_advice": {
        "status": "UNAVAILABLE",
        "reason": "named_sub_advice_revoked_v31",
    },
    "euro_monetary_conversion": {
        "status": "UNAVAILABLE",
        "policy": EURO_CONVERSION_POLICY,
    },
}

# Positive schema allowlist of permitted metric_values keys per (dimension, status) (Astra §14.4).
# Any key NOT listed here is rejected structurally — preventing blacklist bypasses.
PERMITTED_DIMENSION_METRIC_KEYS: dict[tuple[str, str], frozenset[str]] = {
    ("factual_forecast", "SUPPORTED"): frozenset({
        "p_win",
        "p_draw",
        "p_loss",
        "exp_pts_home",
        "exp_pts_away",
        "exp_goals_home",
        "exp_goals_away",
        "exp_rem_goals_home",
        "exp_rem_goals_away",
        "p_0_0",
        "p_1_1",
        "p_btts",
        "p_over_2_5",
    }),
    ("club_repertoire", "SUPPORTED"): frozenset({
        "buildup_given_pass",
        "opponent_style_in_forecast",
        "m_regimes",
    }),
    ("tactical_intervention", "ABSTAIN"): frozenset(),
    ("hold_counterfactual", "UNAVAILABLE"): frozenset(),
    ("portable_quality", "SUPPORTED"): frozenset({
        "portable_quality_score",
        "portable_quality_percentile",
        "role_cohort",
        "observed_minutes",
    }),
    ("immediate_fit", "EXPLORATORY"): frozenset({
        "conditional_min_minutes",
        "pred_shots_xg_per_90",
        "pred_prog_passes_per_90",
        "pred_def_actions_per_90",
        "m1_state_overlap_cosine",
    }),
    ("teammate_redistribution", "UNAVAILABLE"): frozenset(),
    ("unlocked_plans", "UNAVAILABLE"): frozenset(),
    ("adaptation_burden", "UNAVAILABLE"): frozenset(),
}

_MONETARY_KEY_RE = re.compile(
    r"(^|_)(eur|euro|euros|meur|keur|gbp|usd|fee|price|worth|salary|wage|valuation|monetary|currency)($|_)|€|\$|£",
    re.IGNORECASE,
)


class TacticRLContractError(ValueError):
    """Raised when a TacticRL v3.1 report, dimension, anchor, or IPF invariant is violated."""


def _canonical_json_bytes(payload: Any) -> bytes:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def _canonical_sha256(payload: Any) -> bytes:
    return hashlib.sha256(_canonical_json_bytes(payload)).digest()


def capability_manifest_sha256(manifest: Mapping[str, Any] = DEFAULT_V31_CAPABILITY_MANIFEST) -> bytes:
    return _canonical_sha256(manifest)


def _normalize_ts(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        raise TacticRLContractError("Timestamps must be timezone-aware UTC datetimes")
    return ts.astimezone(timezone.utc)


def _validate_no_monetary_keys(obj: Any, path: str = "$") -> None:
    """Recursively reject ANY monetary/euro key across the entire payload including nested diagnostics."""
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            key_str = str(k)
            if key_str == "euro_conversion_policy":
                if v != EURO_CONVERSION_POLICY:
                    raise TacticRLContractError(
                        f"euro_conversion_policy at {path} must be {EURO_CONVERSION_POLICY!r}, got {v!r}"
                    )
                continue
            if _MONETARY_KEY_RE.search(key_str):
                raise TacticRLContractError(
                    f"Prohibited monetary/euro field {key_str!r} detected at {path}.{key_str}"
                )
            _validate_no_monetary_keys(v, f"{path}.{key_str}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _validate_no_monetary_keys(item, f"{path}[{idx}]")


def _validate_finite_numbers(obj: Any, path: str = "$") -> None:
    if isinstance(obj, bool) or obj is None or isinstance(obj, str):
        return
    if isinstance(obj, (int, float)):
        if not math.isfinite(float(obj)):
            raise TacticRLContractError(f"Non-finite numeric value at {path}: {obj!r}")
        return
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            _validate_finite_numbers(v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _validate_finite_numbers(item, f"{path}[{idx}]")


# ---------------------------------------------------------------------------
# 1. Exact Scoreline Accounting, WDL Projection & Two-Marginal IPF (Astra §14.5, Gate C)
# ---------------------------------------------------------------------------


def summarize_scoreline_grid(
    grid: np.ndarray,
    *,
    home_score_cur: int = 0,
    away_score_cur: int = 0,
) -> dict[str, float]:
    """Derive 100% coherent final-match markets from a remaining-goals grid + separate current scores."""
    hc = int(home_score_cur)
    ac = int(away_score_cur)
    if hc < 0 or ac < 0:
        raise TacticRLContractError(f"Current scores must be non-negative, got ({hc}, {ac})")
    g = np.asarray(grid, dtype=np.float64)
    if g.ndim != 2 or g.shape[0] != g.shape[1] or g.shape[0] < 2:
        raise TacticRLContractError(f"Expected square 2D score grid, got shape {g.shape}")
    if not np.isfinite(g).all() or float(np.min(g)) < 0.0:
        raise TacticRLContractError("Score grid contains negative or non-finite values")
    total = float(np.sum(g))
    if not math.isclose(total, 1.0, rel_tol=0.0, abs_tol=1e-6):
        raise TacticRLContractError(f"Score grid must sum to 1.0, got {total}")
    g = g / total

    gh, ga = g.shape
    dh = np.arange(gh, dtype=np.int64)[:, None]
    da = np.arange(ga, dtype=np.int64)[None, :]
    fh = hc + dh
    fa = ac + da
    fdiff = fh - fa

    p_win = float(np.sum(g[fdiff > 0]))
    p_draw = float(np.sum(g[fdiff == 0]))
    p_loss = float(np.sum(g[fdiff < 0]))
    exp_dh = float(np.sum(g * dh))
    exp_da = float(np.sum(g * da))

    return {
        "p_win": p_win,
        "p_draw": p_draw,
        "p_loss": p_loss,
        "exp_pts_home": 3.0 * p_win + p_draw,
        "exp_pts_away": 3.0 * p_loss + p_draw,
        "exp_rem_goals_home": exp_dh,
        "exp_rem_goals_away": exp_da,
        "exp_goals_home": float(hc) + exp_dh,
        "exp_goals_away": float(ac) + exp_da,
        "p_0_0": float(np.sum(g[(fh == 0) & (fa == 0)])),
        "p_1_1": float(np.sum(g[(fh == 1) & (fa == 1)])),
        "p_btts": float(np.sum(g[(fh >= 1) & (fa >= 1)])),
        "p_over_2_5": float(np.sum(g[(fh + fa) >= 3])),
    }


def project_remaining_grid_to_wdl_anchor(
    base_rem_grid: np.ndarray,
    target_wdl: tuple[float, float, float],
    *,
    home_score_cur: int = 0,
    away_score_cur: int = 0,
) -> tuple[np.ndarray, float]:
    """Minimum-KL projection of a remaining-goals grid onto an exact WDL marginal anchor (LiveWP v2.1)."""
    hc = int(home_score_cur)
    ac = int(away_score_cur)
    if hc < 0 or ac < 0:
        raise TacticRLContractError("Current scores must be non-negative")
    g0 = np.asarray(base_rem_grid, dtype=np.float64)
    tp = np.asarray(target_wdl, dtype=np.float64)
    if g0.ndim != 2 or g0.shape[0] != g0.shape[1]:
        raise TacticRLContractError("base_rem_grid must be square 2D")
    if tp.shape != (3,):
        raise TacticRLContractError("target_wdl must have length 3")
    if any(not np.isfinite(x).all() or float(np.min(x)) < 0.0 or float(np.sum(x)) <= 0.0 for x in (g0, tp)):
        raise TacticRLContractError("Invalid WDL projection inputs")

    g0 = g0 / float(np.sum(g0))
    tp = tp / float(np.sum(tp))

    gh, ga = g0.shape
    fdiff = (hc + np.arange(gh)[:, None]) - (ac + np.arange(ga)[None, :])
    masks = (fdiff > 0, fdiff == 0, fdiff < 0)

    proj = np.zeros_like(g0)
    for mask, target_mass in zip(masks, tp):
        if target_mass <= 0.0:
            continue
        cur_mass = float(np.sum(g0[mask]))
        if cur_mass <= 0.0:
            raise TacticRLContractError("Infeasible WDL support in base remaining-goals grid")
        proj[mask] = g0[mask] * (target_mass / cur_mass)
    proj /= float(np.sum(proj))

    pos = (proj > 1e-15) & (g0 > 1e-15)
    kl = float(np.sum(proj[pos] * (np.log(proj[pos]) - np.log(g0[pos]))))
    return proj, max(kl, 0.0)


@dataclass(frozen=True)
class TwoMarginalIPFResult:
    joint_star: np.ndarray
    branch_weights: np.ndarray
    anchored_branch_grids: np.ndarray
    anchored_factual_grid: np.ndarray
    col_multipliers: np.ndarray
    row_multipliers: np.ndarray
    row_margin_l1: float
    col_margin_l1: float
    kl_joint_from_init: float
    n_iterations: int
    converged: bool


def solve_two_marginal_ipf(
    branch_grids: np.ndarray,
    pi_b: np.ndarray,
    anchor_grid: np.ndarray,
    *,
    tol: float = 1e-12,
    verify_tol: float = 1e-10,
    max_iter: int = 500,
) -> TwoMarginalIPFResult:
    """Genuine alternating two-marginal IPF solving min KL(J || J_0) s.t. J1 = pi_b and J^T 1 = G.

    Matches `Vega-Prediction/programs/p03_vega_tactic_rl/v3_worldmodel/proposal3_ipf_anchoring.py`
    and independently verifies BOTH margins below `verify_tol` (`1e-10`) on the returned
    normalized conditional branch arrays (Astra §14.5 & §25 Gate C).
    """
    q_raw = np.asarray(branch_grids, dtype=np.float64)
    pb_raw = np.asarray(pi_b, dtype=np.float64)
    g_raw = np.asarray(anchor_grid, dtype=np.float64)
    if q_raw.ndim != 3:
        raise TacticRLContractError(f"Expected branch_grids [Z, G, G], got shape {q_raw.shape}")
    n_z, gh, ga = q_raw.shape
    if pb_raw.shape != (n_z,) or g_raw.shape != (gh, ga):
        raise TacticRLContractError("Mismatched shapes between branch_grids, pi_b, and anchor_grid")
    if any(not np.isfinite(x).all() or float(np.min(x)) < 0.0 for x in (q_raw, pb_raw, g_raw)):
        raise TacticRLContractError("IPF inputs contain negative or non-finite values")
    if np.any(q_raw.sum(axis=(1, 2)) <= 0.0):
        raise TacticRLContractError("Each branch grid must have positive total mass")

    n_g = gh * ga
    g_target = g_raw.reshape(n_g)
    g_sum = float(np.sum(g_target))
    pb_sum = float(np.sum(pb_raw))
    if g_sum <= 0.0 or pb_sum <= 0.0:
        raise TacticRLContractError("anchor_grid and pi_b must have positive probability mass")
    g_target = g_target / g_sum
    pb = pb_raw / pb_sum

    q_flat = q_raw.reshape(n_z, n_g).copy()
    active_cols = g_target > 0.0
    active_rows = pb > 0.0

    col_has_mass = np.sum(q_flat[active_rows], axis=0) > 0.0
    if np.any(active_cols & (~col_has_mass)):
        raise TacticRLContractError("Infeasible IPF structural support: active anchor cell has zero branch mass")

    q_flat[:, ~active_cols] = 0.0
    row_sums = np.sum(q_flat, axis=1, keepdims=True)
    if np.any(row_sums[active_rows] <= 0.0):
        raise TacticRLContractError("Zero probability mass on an active branch over anchor support")
    q_norm = np.where(row_sums > 0.0, q_flat / np.maximum(row_sums, 1e-30), 0.0)

    j0 = pb[:, None] * q_norm
    u = np.ones(n_z, dtype=np.float64)
    v = np.ones(n_g, dtype=np.float64)
    u[~active_rows] = 0.0
    v[~active_cols] = 0.0

    converged = False
    n_it = 0
    for it in range(1, max_iter + 1):
        n_it = it
        col_s = (u[:, None] * j0).sum(axis=0)
        v = np.where(active_cols & (col_s > 0.0), g_target / np.maximum(col_s, 1e-300), 0.0)
        row_s = (j0 * v[None, :]).sum(axis=1)
        u = np.where(active_rows & (row_s > 0.0), pb / np.maximum(row_s, 1e-300), 0.0)

        j_cur = (u[:, None] * j0) * v[None, :]
        r_err = float(np.sum(np.abs(j_cur.sum(axis=1) - pb)))
        c_err = float(np.sum(np.abs(j_cur.sum(axis=0) - g_target)))
        if max(r_err, c_err) <= tol:
            converged = True
            break

    j_star_flat = (u[:, None] * j0) * v[None, :]
    p_star_flat = np.zeros_like(j_star_flat)
    for z in range(n_z):
        if active_rows[z]:
            row_z = np.clip(j_star_flat[z] / pb[z], 0.0, None)
            rs = float(np.sum(row_z))
            p_star_flat[z] = row_z / rs if rs > 0.0 else g_target.copy()
        else:
            proj_z = np.clip(q_norm[z] * v, 0.0, None)
            rs = float(np.sum(proj_z))
            p_star_flat[z] = proj_z / rs if rs > 0.0 else g_target.copy()

    returned_branches = p_star_flat.reshape(n_z, gh, ga)
    reconstructed_factual = np.tensordot(pb, returned_branches, axes=([0], [0]))
    row_margin_l1 = float(max(abs(float(np.sum(returned_branches[z])) - 1.0) for z in range(n_z)))
    col_margin_l1 = float(np.sum(np.abs(reconstructed_factual.reshape(n_g) - g_target)))

    pos = (j_star_flat > 1e-15) & (j0 > 1e-15)
    kl_j = float(np.sum(j_star_flat[pos] * (np.log(j_star_flat[pos]) - np.log(j0[pos]))))
    ok = bool(converged and max(row_margin_l1, col_margin_l1) <= verify_tol)

    return TwoMarginalIPFResult(
        joint_star=j_star_flat.reshape(n_z, gh, ga),
        branch_weights=pb,
        anchored_branch_grids=returned_branches,
        anchored_factual_grid=reconstructed_factual,
        col_multipliers=v.reshape(gh, ga),
        row_multipliers=u,
        row_margin_l1=row_margin_l1,
        col_margin_l1=col_margin_l1,
        kl_joint_from_init=max(kl_j, 0.0),
        n_iterations=n_it,
        converged=ok,
    )


# ---------------------------------------------------------------------------
# 2. Content-Based Cache Key & Positive Schema Validation (Astra §14.3, §14.4, Gate F)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CacheIdentityInputs:
    """All 10 dependency dimensions defining a TacticRL decision cache key (Astra §14.3)."""

    request_type: str
    decision_cutoff: str
    decision_at: datetime
    m1_release_sha256: bytes
    m1_snapshot_sha256: bytes
    m2_release_sha256: bytes
    m2_state_sha256: bytes
    m3_release_sha256: bytes
    capability_manifest_sha256: bytes
    competition_registry_revision: str
    feature_schema_version: str
    match_id: int | None = None
    season_id: int | None = None
    acting_team_id: int | None = None
    player_id: int | None = None
    destination_team_id: int | None = None
    incumbent_player_id: int | None = None
    event_revision: str | None = None
    anchor_issue_id: UUID | None = None
    anchor_issue_sha256: bytes | None = None


def compute_request_sha256(inputs: CacheIdentityInputs) -> bytes:
    if inputs.request_type not in VALID_REQUEST_TYPES:
        raise TacticRLContractError(f"Unsupported request_type={inputs.request_type!r}")
    payload = {
        "request_type": inputs.request_type,
        "entities": {
            "match_id": inputs.match_id,
            "season_id": inputs.season_id,
            "acting_team_id": inputs.acting_team_id,
            "player_id": inputs.player_id,
            "destination_team_id": inputs.destination_team_id,
            "incumbent_player_id": inputs.incumbent_player_id,
        },
        "decision_cutoff": inputs.decision_cutoff,
        "decision_at": _normalize_ts(inputs.decision_at).isoformat(),
        "event_revision": inputs.event_revision,
        "anchor_issue_id": str(inputs.anchor_issue_id) if inputs.anchor_issue_id else None,
        "anchor_issue_sha256": inputs.anchor_issue_sha256.hex() if inputs.anchor_issue_sha256 else None,
        "m1_release_sha256": inputs.m1_release_sha256.hex(),
        "m1_snapshot_sha256": inputs.m1_snapshot_sha256.hex(),
        "m2_release_sha256": inputs.m2_release_sha256.hex(),
        "m2_state_sha256": inputs.m2_state_sha256.hex(),
        "m3_release_sha256": inputs.m3_release_sha256.hex(),
        "capability_manifest_sha256": inputs.capability_manifest_sha256.hex(),
        "competition_registry_revision": inputs.competition_registry_revision,
        "feature_schema_version": inputs.feature_schema_version,
    }
    return _canonical_sha256(payload)


@dataclass(frozen=True)
class DecisionDimensionPayload:
    dimension: str
    status: str
    metric_values: dict[str, Any]
    uncertainty: dict[str, Any]
    support_counts: dict[str, Any]
    reason_codes: tuple[str, ...]
    evidence_release_id: UUID | None = None


@dataclass(frozen=True)
class DecisionReportPayload:
    report_id: UUID
    request_type: str
    model_release_id: UUID
    capability_manifest_sha256: bytes
    input_snapshot_id: UUID | None
    match_id: int | None
    season_id: int | None
    acting_team_id: int | None
    player_id: int | None
    destination_team_id: int | None
    incumbent_player_id: int | None
    decision_at: datetime
    anchor_issue_id: UUID | None
    anchor_mode: str
    event_revision: str | None
    request_sha256: bytes
    input_sha256: bytes
    report_sha256: bytes
    decision_status: str
    schema_version: str
    result_json: dict[str, Any]
    dimensions: tuple[DecisionDimensionPayload, ...]


def validate_dimension_payload(dim: DecisionDimensionPayload) -> None:
    if dim.status not in VALID_DIMENSION_STATUSES:
        raise TacticRLContractError(f"Invalid status={dim.status!r} for dimension={dim.dimension!r}")
    _validate_finite_numbers(dim.metric_values, f"dimension.{dim.dimension}.metric_values")
    _validate_finite_numbers(dim.uncertainty, f"dimension.{dim.dimension}.uncertainty")
    _validate_no_monetary_keys(dim.metric_values, f"dimension.{dim.dimension}.metric_values")
    _validate_no_monetary_keys(dim.uncertainty, f"dimension.{dim.dimension}.uncertainty")
    _validate_no_monetary_keys(dim.support_counts, f"dimension.{dim.dimension}.support_counts")

    if dim.status in ("INSUFFICIENT_EVIDENCE", "UNAVAILABLE"):
        if dim.metric_values:
            raise TacticRLContractError(
                f"Dimension {dim.dimension!r} with status={dim.status!r} MUST have empty metric_values={{}}, "
                f"found {sorted(dim.metric_values.keys())}"
            )
        return

    allowed = PERMITTED_DIMENSION_METRIC_KEYS.get((dim.dimension, dim.status))
    if allowed is None:
        raise TacticRLContractError(
            f"Unsupported (dimension, status) pair ({dim.dimension!r}, {dim.status!r}) in positive schema"
        )
    disallowed = set(dim.metric_values.keys()) - allowed
    if disallowed:
        raise TacticRLContractError(
            f"Disallowed metric_values keys {sorted(disallowed)} for ({dim.dimension!r}, {dim.status!r}); "
            f"permitted keys are {sorted(allowed)}"
        )
    if dim.dimension == "club_repertoire" and dim.metric_values.get("opponent_style_in_forecast") is not False:
        raise TacticRLContractError("club_repertoire MUST keep opponent_style_in_forecast=False in v3.1")
    if dim.dimension == "immediate_fit" and dim.status == "EXPLORATORY":
        min_mins = dim.metric_values.get("conditional_min_minutes")
        if min_mins is not None and int(min_mins) < CONDITIONAL_PRODUCTION_MIN_MINUTES:
            raise TacticRLContractError(
                f"conditional_min_minutes must be >= {CONDITIONAL_PRODUCTION_MIN_MINUTES}, got {min_mins}"
            )


def validate_decision_report(report: DecisionReportPayload) -> None:
    if report.request_type not in VALID_REQUEST_TYPES:
        raise TacticRLContractError(f"Invalid request_type={report.request_type!r}")
    if report.anchor_mode not in VALID_ANCHOR_MODES:
        raise TacticRLContractError(f"Invalid anchor_mode={report.anchor_mode!r}")

    _validate_finite_numbers(report.result_json, "result_json")
    _validate_no_monetary_keys(report.result_json, "result_json")

    if report.request_type in ("prematch", "halftime"):
        if report.match_id is None or report.season_id is None or report.acting_team_id is None:
            raise TacticRLContractError(f"{report.request_type} report requires match_id, season_id, acting_team_id")
        if report.request_type == "halftime" and report.anchor_mode == "EXACT_17X17_GRID":
            raise TacticRLContractError(
                "Gate F violation: a projected halftime grid CANNOT be labeled EXACT_17X17_GRID"
            )
        if report.decision_status in ("ABSTAIN", "DELIBERATE_HOLD", "NORMAL_MANAGEMENT", "UNAVAILABLE"):
            if report.result_json.get("recommended_adjustment") is not None:
                raise TacticRLContractError(
                    f"Gate F violation: {report.decision_status} report must have recommended_adjustment=None"
                )
            if report.result_json.get("tactical_uplift_pts") is not None:
                raise TacticRLContractError(
                    f"Gate F violation: {report.decision_status} report cannot display tactical_uplift_pts"
                )
        # Gate F: HOLD forecast is revoked in v3.1 and MUST stay empty `{}` (never numerical).
        hold_fc = report.result_json.get("hold_forecast")
        if hold_fc not in (None, {}):
            raise TacticRLContractError(
                f"Gate F violation: empty HOLD forecast cannot carry numerical values ({hold_fc!r})"
            )
        if report.decision_status == "ABSTAIN" and not report.result_json.get("abstain_reasons"):
            raise TacticRLContractError("ABSTAIN report requires >= 1 explicit abstain_reasons entry")
    elif report.request_type == "signing":
        if report.player_id is None or report.destination_team_id is None:
            raise TacticRLContractError("signing report requires player_id and destination_team_id")
        if report.anchor_mode != "UNAVAILABLE":
            raise TacticRLContractError("signing report must use anchor_mode='UNAVAILABLE'")
        if report.result_json.get("euro_conversion_policy") != EURO_CONVERSION_POLICY:
            raise TacticRLContractError(f"signing report must declare euro_conversion_policy={EURO_CONVERSION_POLICY!r}")
        dim_map = {d.dimension: d for d in report.dimensions}
        missing = [d for d in REQUIRED_SIGNING_DIMENSIONS if d not in dim_map]
        if missing:
            raise TacticRLContractError(f"signing report missing required dimensions: {missing}")
        # Revoked v3.1 signing capabilities MUST remain UNAVAILABLE with empty values.
        for revoked_dim in ("teammate_redistribution", "unlocked_plans", "adaptation_burden"):
            if dim_map[revoked_dim].status != "UNAVAILABLE" or dim_map[revoked_dim].metric_values:
                raise TacticRLContractError(
                    f"Gate F violation: {revoked_dim} is revoked in v3.1 and must be UNAVAILABLE with empty values"
                )

    for dim in report.dimensions:
        validate_dimension_payload(dim)


# ---------------------------------------------------------------------------
# 3. Three Separated Request Builders (Astra §14.1, §14.6)
# ---------------------------------------------------------------------------


def build_prematch_report(
    *,
    model_release_id: UUID,
    input_snapshot_id: UUID | None,
    cache_inputs: CacheIdentityInputs,
    anchor_grid_bytes: bytes | None,
    anchor_grid_shape: tuple[int, int] | None,
    repertoire_probs: Mapping[str, float] | None,
    repertoire_exposure: float = 0.0,
    m1_release_id: UUID | None = None,
    m2_release_id: UUID | None = None,
    report_id: UUID | None = None,
) -> DecisionReportPayload:
    """Build a strict prematch factual + repertoire report (v3.1 always ABSTAINs on intervention)."""
    if cache_inputs.request_type != "prematch":
        raise TacticRLContractError("cache_inputs.request_type must be 'prematch'")
    req_sha = compute_request_sha256(cache_inputs)
    cap_sha = cache_inputs.capability_manifest_sha256

    dims: list[DecisionDimensionPayload] = []
    if anchor_grid_bytes is None or anchor_grid_shape is None:
        # Astra §14.6: missing MatchNet issue -> UNAVAILABLE (NEVER uniform 33/33/33 fallback!).
        anchor_mode = "UNAVAILABLE"
        decision_status = "UNAVAILABLE"
        normal_fc: dict[str, float] = {}
        abstain_reasons = ["matchnet_anchor_issue_missing"]
        dims.append(
            DecisionDimensionPayload(
                dimension="factual_forecast",
                status="UNAVAILABLE",
                metric_values={},
                uncertainty={},
                support_counts={},
                reason_codes=("matchnet_anchor_issue_missing",),
                evidence_release_id=m2_release_id,
            )
        )
    else:
        decoded = ml_grid.decode_score_grid(
            anchor_grid_bytes,
            rows=int(anchor_grid_shape[0]),
            cols=int(anchor_grid_shape[1]),
        )
        grid = np.asarray(decoded, dtype=np.float64)
        anchor_mode = "EXACT_17X17_GRID" if grid.shape == (17, 17) else "WDL_MARGINAL_ONLY"
        decision_status = "ABSTAIN"
        normal_fc = summarize_scoreline_grid(grid, home_score_cur=0, away_score_cur=0)
        abstain_reasons = [
            "action_outcome_ll_gate_failed",
            "intervention_effect_not_identified",
        ]
        dims.append(
            DecisionDimensionPayload(
                dimension="factual_forecast",
                status="SUPPORTED",
                metric_values=normal_fc,
                uncertainty={"anchor_mode": anchor_mode},
                support_counts={"grid_dim": int(grid.shape[0])},
                reason_codes=(),
                evidence_release_id=m2_release_id,
            )
        )

    if repertoire_probs and sum(repertoire_probs.values()) > 0.0:
        tot = float(sum(repertoire_probs.values()))
        norm_rep = {str(k): float(v) / tot for k, v in repertoire_probs.items()}
        dims.append(
            DecisionDimensionPayload(
                dimension="club_repertoire",
                status="SUPPORTED",
                metric_values={
                    "buildup_given_pass": norm_rep,
                    "opponent_style_in_forecast": False,
                    "m_regimes": 3,
                },
                uncertainty={},
                support_counts={"effective_exposure": float(repertoire_exposure)},
                reason_codes=(),
                evidence_release_id=model_release_id,
            )
        )
    else:
        dims.append(
            DecisionDimensionPayload(
                dimension="club_repertoire",
                status="INSUFFICIENT_EVIDENCE",
                metric_values={},
                uncertainty={},
                support_counts={"effective_exposure": float(repertoire_exposure)},
                reason_codes=("club_repertoire_insufficient_exposure",),
                evidence_release_id=model_release_id,
            )
        )

    dims.append(
        DecisionDimensionPayload(
            dimension="tactical_intervention",
            status="ABSTAIN",
            metric_values={},
            uncertainty={"status": "NO_EFFICACY_ESTIMATE"},
            support_counts={},
            reason_codes=tuple(abstain_reasons),
            evidence_release_id=model_release_id,
        )
    )
    dims.append(
        DecisionDimensionPayload(
            dimension="hold_counterfactual",
            status="UNAVAILABLE",
            metric_values={},
            uncertainty={},
            support_counts={},
            reason_codes=("hold_counterfactual_unidentified",),
            evidence_release_id=model_release_id,
        )
    )

    result_json: dict[str, Any] = {
        "schema_version": TACTICRL_SCHEMA_VERSION,
        "request_type": "prematch",
        "decision_cutoff": cache_inputs.decision_cutoff,
        "decision_status": decision_status,
        "anchor_mode": anchor_mode,
        "normal_management_forecast": normal_fc,
        "hold_forecast": {},
        "recommended_adjustment": None,
        "abstain_reasons": abstain_reasons,
        "provenance": {
            "model_release_id": str(model_release_id),
            "m1_release_id": str(m1_release_id) if m1_release_id else None,
            "m2_release_id": str(m2_release_id) if m2_release_id else None,
            "anchor_issue_id": str(cache_inputs.anchor_issue_id) if cache_inputs.anchor_issue_id else None,
            "capability_manifest_sha256": cap_sha.hex(),
        },
    }
    input_sha = _canonical_sha256({
        "request_sha256": req_sha.hex(),
        "has_anchor": anchor_grid_bytes is not None,
        "has_repertoire": bool(repertoire_probs),
    })
    report_sha = _canonical_sha256(result_json)
    payload = DecisionReportPayload(
        report_id=report_id or uuid4(),
        request_type="prematch",
        model_release_id=model_release_id,
        capability_manifest_sha256=cap_sha,
        input_snapshot_id=input_snapshot_id,
        match_id=cache_inputs.match_id,
        season_id=cache_inputs.season_id,
        acting_team_id=cache_inputs.acting_team_id,
        player_id=None,
        destination_team_id=None,
        incumbent_player_id=None,
        decision_at=_normalize_ts(cache_inputs.decision_at),
        anchor_issue_id=cache_inputs.anchor_issue_id,
        anchor_mode=anchor_mode,
        event_revision=cache_inputs.event_revision,
        request_sha256=req_sha,
        input_sha256=input_sha,
        report_sha256=report_sha,
        decision_status=decision_status,
        schema_version=TACTICRL_SCHEMA_VERSION,
        result_json=result_json,
        dimensions=tuple(dims),
    )
    validate_decision_report(payload)
    return payload


def build_halftime_report(
    *,
    model_release_id: UUID,
    input_snapshot_id: UUID | None,
    cache_inputs: CacheIdentityInputs,
    home_score_ht: int,
    away_score_ht: int,
    first_half_consistent: bool,
    livewp_wdl: tuple[float, float, float] | None,
    base_remaining_grid: np.ndarray | None,
    repertoire_probs: Mapping[str, float] | None = None,
    repertoire_exposure: float = 0.0,
    m1_release_id: UUID | None = None,
    report_id: UUID | None = None,
) -> DecisionReportPayload:
    """Build a strict halftime factual + repertoire report with explicit HALFTIME_LIVEWP_PROJECTED_GRID mode."""
    if cache_inputs.request_type != "halftime":
        raise TacticRLContractError("cache_inputs.request_type must be 'halftime'")
    req_sha = compute_request_sha256(cache_inputs)
    cap_sha = cache_inputs.capability_manifest_sha256

    dims: list[DecisionDimensionPayload] = []
    if not first_half_consistent:
        anchor_mode = "UNAVAILABLE"
        decision_status = "UNAVAILABLE"
        normal_fc: dict[str, float] = {}
        abstain_reasons = ["inconsistent_first_half_state"]
        kl_proj = None
    elif livewp_wdl is None:
        anchor_mode = "UNAVAILABLE"
        decision_status = "UNAVAILABLE"
        normal_fc = {}
        abstain_reasons = ["livewp_arm4_anchor_missing"]
        kl_proj = None
    elif base_remaining_grid is None:
        p_h, p_d, p_a = (float(livewp_wdl[0]), float(livewp_wdl[1]), float(livewp_wdl[2]))
        if min(p_h, p_d, p_a) < 0.0 or not math.isclose(p_h + p_d + p_a, 1.0, abs_tol=1e-6):
            raise TacticRLContractError(f"Invalid LiveWP WDL probabilities: {livewp_wdl}")
        anchor_mode = "WDL_MARGINAL_ONLY"
        decision_status = "ABSTAIN"
        normal_fc = {
            "p_win": p_h,
            "p_draw": p_d,
            "p_loss": p_a,
            "exp_pts_home": 3.0 * p_h + p_d,
            "exp_pts_away": 3.0 * p_a + p_d,
        }
        abstain_reasons = ["action_outcome_ll_gate_failed", "intervention_effect_not_identified"]
        kl_proj = None
    else:
        proj_grid, kl_proj = project_remaining_grid_to_wdl_anchor(
            base_remaining_grid,
            livewp_wdl,
            home_score_cur=home_score_ht,
            away_score_cur=away_score_ht,
        )
        anchor_mode = "HALFTIME_LIVEWP_PROJECTED_GRID"
        decision_status = "ABSTAIN"
        normal_fc = summarize_scoreline_grid(
            proj_grid,
            home_score_cur=home_score_ht,
            away_score_cur=away_score_ht,
        )
        abstain_reasons = ["action_outcome_ll_gate_failed", "intervention_effect_not_identified"]

    if decision_status == "UNAVAILABLE":
        dims.append(
            DecisionDimensionPayload(
                dimension="factual_forecast",
                status="UNAVAILABLE",
                metric_values={},
                uncertainty={},
                support_counts={},
                reason_codes=tuple(abstain_reasons),
                evidence_release_id=m1_release_id,
            )
        )
    else:
        dims.append(
            DecisionDimensionPayload(
                dimension="factual_forecast",
                status="SUPPORTED",
                metric_values=normal_fc,
                uncertainty={
                    "anchor_mode": anchor_mode,
                    "projection_kl": kl_proj,
                },
                support_counts={
                    "home_score_ht": int(home_score_ht),
                    "away_score_ht": int(away_score_ht),
                },
                reason_codes=(),
                evidence_release_id=m1_release_id,
            )
        )

    if repertoire_probs and sum(repertoire_probs.values()) > 0.0 and decision_status != "UNAVAILABLE":
        tot = float(sum(repertoire_probs.values()))
        dims.append(
            DecisionDimensionPayload(
                dimension="club_repertoire",
                status="SUPPORTED",
                metric_values={
                    "buildup_given_pass": {str(k): float(v) / tot for k, v in repertoire_probs.items()},
                    "opponent_style_in_forecast": False,
                    "m_regimes": 3,
                },
                uncertainty={},
                support_counts={"effective_exposure": float(repertoire_exposure)},
                reason_codes=(),
                evidence_release_id=model_release_id,
            )
        )
    else:
        dims.append(
            DecisionDimensionPayload(
                dimension="club_repertoire",
                status="INSUFFICIENT_EVIDENCE" if decision_status != "UNAVAILABLE" else "UNAVAILABLE",
                metric_values={},
                uncertainty={},
                support_counts={"effective_exposure": float(repertoire_exposure)},
                reason_codes=("club_repertoire_unavailable_or_low_exposure",),
                evidence_release_id=model_release_id,
            )
        )

    dims.append(
        DecisionDimensionPayload(
            dimension="tactical_intervention",
            status="ABSTAIN",
            metric_values={},
            uncertainty={"status": "NO_EFFICACY_ESTIMATE"},
            support_counts={},
            reason_codes=tuple(abstain_reasons),
            evidence_release_id=model_release_id,
        )
    )
    dims.append(
        DecisionDimensionPayload(
            dimension="hold_counterfactual",
            status="UNAVAILABLE",
            metric_values={},
            uncertainty={},
            support_counts={},
            reason_codes=("hold_counterfactual_unidentified",),
            evidence_release_id=model_release_id,
        )
    )

    result_json: dict[str, Any] = {
        "schema_version": TACTICRL_SCHEMA_VERSION,
        "request_type": "halftime",
        "decision_cutoff": cache_inputs.decision_cutoff,
        "decision_status": decision_status,
        "anchor_mode": anchor_mode,
        "halftime_score": {"home": int(home_score_ht), "away": int(away_score_ht)},
        "normal_management_forecast": normal_fc,
        "hold_forecast": {},
        "recommended_adjustment": None,
        "abstain_reasons": abstain_reasons,
        "provenance": {
            "model_release_id": str(model_release_id),
            "m1_release_id": str(m1_release_id) if m1_release_id else None,
            "event_revision": cache_inputs.event_revision,
            "capability_manifest_sha256": cap_sha.hex(),
        },
    }
    input_sha = _canonical_sha256({
        "request_sha256": req_sha.hex(),
        "home_score_ht": int(home_score_ht),
        "away_score_ht": int(away_score_ht),
        "first_half_consistent": bool(first_half_consistent),
        "has_livewp": livewp_wdl is not None,
    })
    report_sha = _canonical_sha256(result_json)
    payload = DecisionReportPayload(
        report_id=report_id or uuid4(),
        request_type="halftime",
        model_release_id=model_release_id,
        capability_manifest_sha256=cap_sha,
        input_snapshot_id=input_snapshot_id,
        match_id=cache_inputs.match_id,
        season_id=cache_inputs.season_id,
        acting_team_id=cache_inputs.acting_team_id,
        player_id=None,
        destination_team_id=None,
        incumbent_player_id=None,
        decision_at=_normalize_ts(cache_inputs.decision_at),
        anchor_issue_id=cache_inputs.anchor_issue_id,
        anchor_mode=anchor_mode,
        event_revision=cache_inputs.event_revision,
        request_sha256=req_sha,
        input_sha256=input_sha,
        report_sha256=report_sha,
        decision_status=decision_status,
        schema_version=TACTICRL_SCHEMA_VERSION,
        result_json=result_json,
        dimensions=tuple(dims),
    )
    validate_decision_report(payload)
    return payload


def build_signing_report(
    *,
    model_release_id: UUID,
    input_snapshot_id: UUID | None,
    cache_inputs: CacheIdentityInputs,
    portable_profile: Mapping[str, Any] | None,
    destination_profile_available: bool,
    conditional_production: Mapping[str, float] | None,
    m1_state_overlap_cosine: float | None = None,
    m1_release_id: UUID | None = None,
    report_id: UUID | None = None,
) -> DecisionReportPayload:
    """Build a 5-dimension Virtual Signing report under signed v3.1 capability revocations.

    - `portable_quality`: SUPPORTED if pre-decision player profile exists, else INSUFFICIENT_EVIDENCE.
    - `immediate_fit`: EXPLORATORY conditional on >=180 mins (`shots_xg`, `prog_passes`, `def_actions`)
      plus optional descriptive M1 state overlap; becomes INSUFFICIENT_EVIDENCE with `{}` when
      destination profile is missing (while `portable_quality` survives — Astra §14.6!).
      NEVER synthesizes utilization or defaults missing minutes to 85%.
    - `teammate_redistribution`, `unlocked_plans`, `adaptation_burden`: ALWAYS UNAVAILABLE with `{}`.
    - ZERO monetary/euro fields anywhere; enforces `euro_conversion_policy`.
    """
    if cache_inputs.request_type != "signing":
        raise TacticRLContractError("cache_inputs.request_type must be 'signing'")
    req_sha = compute_request_sha256(cache_inputs)
    cap_sha = cache_inputs.capability_manifest_sha256

    dims: list[DecisionDimensionPayload] = []

    # 1. portable_quality
    if portable_profile and "portable_quality_score" in portable_profile:
        pq_vals = {
            k: portable_profile[k]
            for k in ("portable_quality_score", "portable_quality_percentile", "role_cohort", "observed_minutes")
            if k in portable_profile and portable_profile[k] is not None
        }
        dims.append(
            DecisionDimensionPayload(
                dimension="portable_quality",
                status="SUPPORTED",
                metric_values=pq_vals,
                uncertainty=dict(portable_profile.get("uncertainty", {})),
                support_counts={"observed_minutes": portable_profile.get("observed_minutes")},
                reason_codes=(),
                evidence_release_id=m1_release_id or model_release_id,
            )
        )
        pq_supported = True
    else:
        dims.append(
            DecisionDimensionPayload(
                dimension="portable_quality",
                status="INSUFFICIENT_EVIDENCE",
                metric_values={},
                uncertainty={},
                support_counts={},
                reason_codes=("missing_pre_decision_portable_profile",),
                evidence_release_id=m1_release_id or model_release_id,
            )
        )
        pq_supported = False

    # 2. immediate_fit (EXPLORATORY conditional production >=180m + optional descriptive M1 overlap)
    if not destination_profile_available:
        dims.append(
            DecisionDimensionPayload(
                dimension="immediate_fit",
                status="INSUFFICIENT_EVIDENCE",
                metric_values={},
                uncertainty={},
                support_counts={},
                reason_codes=("missing_destination_club_profile",),
                evidence_release_id=model_release_id,
            )
        )
        fit_status = "INSUFFICIENT_EVIDENCE"
    elif not conditional_production:
        dims.append(
            DecisionDimensionPayload(
                dimension="immediate_fit",
                status="INSUFFICIENT_EVIDENCE",
                metric_values={},
                uncertainty={},
                support_counts={},
                reason_codes=("missing_conditional_production_evidence",),
                evidence_release_id=model_release_id,
            )
        )
        fit_status = "INSUFFICIENT_EVIDENCE"
    else:
        fit_vals: dict[str, Any] = {
            "conditional_min_minutes": CONDITIONAL_PRODUCTION_MIN_MINUTES,
        }
        for key in ("pred_shots_xg_per_90", "pred_prog_passes_per_90", "pred_def_actions_per_90"):
            if key in conditional_production and conditional_production[key] is not None:
                fit_vals[key] = float(conditional_production[key])
        reason_codes: list[str] = ["conditional_on_ge_180_minutes_exploratory"]
        if m1_state_overlap_cosine is not None:
            fit_vals["m1_state_overlap_cosine"] = float(m1_state_overlap_cosine)
        else:
            reason_codes.append("m1_representation_missing_overlap_suppressed")
        dims.append(
            DecisionDimensionPayload(
                dimension="immediate_fit",
                status="EXPLORATORY",
                metric_values=fit_vals,
                uncertainty={"utilization_status": "UNAVAILABLE"},
                support_counts={"conditional_min_minutes": CONDITIONAL_PRODUCTION_MIN_MINUTES},
                reason_codes=tuple(reason_codes),
                evidence_release_id=model_release_id,
            )
        )
        fit_status = "EXPLORATORY"

    # 3-5. Revoked v3.1 dimensions: ALWAYS UNAVAILABLE with empty metric_values={}.
    for dim_name, reason in (
        ("teammate_redistribution", "redistribution_unidentified_v31"),
        ("unlocked_plans", "unlocked_plans_revoked_v31"),
        ("adaptation_burden", "opponent_adaptation_revoked_v31"),
    ):
        dims.append(
            DecisionDimensionPayload(
                dimension=dim_name,
                status="UNAVAILABLE",
                metric_values={},
                uncertainty={},
                support_counts={},
                reason_codes=(reason,),
                evidence_release_id=model_release_id,
            )
        )

    if pq_supported:
        decision_status = "SUPPORTED"
    elif fit_status == "EXPLORATORY":
        decision_status = "EXPLORATORY"
    else:
        decision_status = "INSUFFICIENT_EVIDENCE"

    result_json: dict[str, Any] = {
        "schema_version": TACTICRL_SCHEMA_VERSION,
        "request_type": "signing",
        "decision_cutoff": cache_inputs.decision_cutoff,
        "decision_status": decision_status,
        "euro_conversion_policy": EURO_CONVERSION_POLICY,
        "dimensions": {
            d.dimension: {
                "status": d.status,
                "metric_values": d.metric_values,
                "uncertainty": d.uncertainty,
                "support_counts": d.support_counts,
                "reason_codes": list(d.reason_codes),
            }
            for d in dims
        },
        "provenance": {
            "model_release_id": str(model_release_id),
            "m1_release_id": str(m1_release_id) if m1_release_id else None,
            "capability_manifest_sha256": cap_sha.hex(),
        },
    }
    input_sha = _canonical_sha256({
        "request_sha256": req_sha.hex(),
        "has_portable_profile": pq_supported,
        "destination_profile_available": bool(destination_profile_available),
        "has_m1_overlap": m1_state_overlap_cosine is not None,
    })
    report_sha = _canonical_sha256(result_json)
    payload = DecisionReportPayload(
        report_id=report_id or uuid4(),
        request_type="signing",
        model_release_id=model_release_id,
        capability_manifest_sha256=cap_sha,
        input_snapshot_id=input_snapshot_id,
        match_id=None,
        season_id=None,
        acting_team_id=None,
        player_id=cache_inputs.player_id,
        destination_team_id=cache_inputs.destination_team_id,
        incumbent_player_id=cache_inputs.incumbent_player_id,
        decision_at=_normalize_ts(cache_inputs.decision_at),
        anchor_issue_id=None,
        anchor_mode="UNAVAILABLE",
        event_revision=cache_inputs.event_revision,
        request_sha256=req_sha,
        input_sha256=input_sha,
        report_sha256=report_sha,
        decision_status=decision_status,
        schema_version=TACTICRL_SCHEMA_VERSION,
        result_json=result_json,
        dimensions=tuple(dims),
    )
    validate_decision_report(payload)
    return payload


# ---------------------------------------------------------------------------
# 4. Content-Addressed Persistence & Repertoire Storage (PostgreSQL ml_shadow)
# ---------------------------------------------------------------------------


def persist_decision_report(conn: Any, report: DecisionReportPayload) -> tuple[UUID, bool]:
    """Persist an immutable TacticRL decision report and its dimensions; returns `(report_id, inserted)`.

    On content-hash cache hit (`request_sha256` already present), does NOT rewrite or mutate
    the existing row (`ON CONFLICT (request_sha256) DO NOTHING`) and returns `(existing_id, False)`.
    """
    validate_decision_report(report)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ml_shadow.decision_reports (
                report_id,
                request_type,
                model_release_id,
                capability_manifest_sha256,
                input_snapshot_id,
                match_id,
                season_id,
                acting_team_id,
                player_id,
                destination_team_id,
                incumbent_player_id,
                decision_at,
                anchor_issue_id,
                anchor_mode,
                event_revision,
                request_sha256,
                input_sha256,
                report_sha256,
                decision_status,
                schema_version,
                result_json
            )
            VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb
            )
            ON CONFLICT (request_sha256) DO NOTHING
            RETURNING report_id
            """,
            (
                report.report_id,
                report.request_type,
                report.model_release_id,
                report.capability_manifest_sha256,
                report.input_snapshot_id,
                report.match_id,
                report.season_id,
                report.acting_team_id,
                report.player_id,
                report.destination_team_id,
                report.incumbent_player_id,
                report.decision_at,
                report.anchor_issue_id,
                report.anchor_mode,
                report.event_revision,
                report.request_sha256,
                report.input_sha256,
                report.report_sha256,
                report.decision_status,
                report.schema_version,
                json.dumps(report.result_json, sort_keys=True, allow_nan=False),
            ),
        )
        row = cur.fetchone()
        if row is None:
            cur.execute(
                "SELECT report_id FROM ml_shadow.decision_reports WHERE request_sha256 = %s",
                (report.request_sha256,),
            )
            existing = cur.fetchone()
            if existing is None:
                raise TacticRLContractError("Concurrent cache lookup failed for request_sha256")
            return UUID(str(existing[0])), False

        inserted_id = UUID(str(row[0]))
        for dim in report.dimensions:
            cur.execute(
                """
                INSERT INTO ml_shadow.decision_dimensions (
                    report_id,
                    dimension,
                    status,
                    metric_values,
                    uncertainty,
                    support_counts,
                    reason_codes,
                    evidence_release_id
                )
                VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s)
                ON CONFLICT (report_id, dimension) DO NOTHING
                """,
                (
                    inserted_id,
                    dim.dimension,
                    dim.status,
                    json.dumps(dim.metric_values, sort_keys=True, allow_nan=False),
                    json.dumps(dim.uncertainty, sort_keys=True, allow_nan=False),
                    json.dumps(dim.support_counts, sort_keys=True, allow_nan=False),
                    list(dim.reason_codes),
                    dim.evidence_release_id,
                ),
            )
    return inserted_id, True


def load_cached_decision_report(conn: Any, request_sha256: bytes) -> dict[str, Any] | None:
    """Lookup a cached TacticRL decision report by exact content-addressed `request_sha256`."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT report_id, request_type, anchor_mode, decision_status, schema_version, result_json
            FROM ml_shadow.decision_reports
            WHERE request_sha256 = %s
            """,
            (request_sha256,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return {
            "report_id": UUID(str(row[0])),
            "request_type": row[1],
            "anchor_mode": row[2],
            "decision_status": row[3],
            "schema_version": row[4],
            "result_json": row[5],
        }


def persist_repertoire_profile(
    conn: Any,
    *,
    release_id: UUID,
    snapshot_id: UUID,
    team_id: int,
    competition_scope: str,
    context_bucket: str,
    opportunity_type: str,
    probabilities: Mapping[str, float],
    effective_exposure: float,
    uncertainty: Mapping[str, Any] | None = None,
    opponent_style_in_forecast: bool = False,
) -> int:
    """Persist normalized M=3 conditional club repertoire rows (opponent style permanently disabled)."""
    if opponent_style_in_forecast:
        raise TacticRLContractError("opponent_style_in_forecast MUST be False in Vega-TacticRL v3.1")
    if effective_exposure < 0.0 or not math.isfinite(effective_exposure):
        raise TacticRLContractError("effective_exposure must be finite and >= 0")
    if not probabilities:
        raise TacticRLContractError("probabilities must be non-empty")
    vals = [float(v) for v in probabilities.values()]
    if any(not math.isfinite(v) or v < 0.0 for v in vals):
        raise TacticRLContractError("Repertoire probabilities must be finite and >= 0")
    total = sum(vals)
    if not math.isclose(total, 1.0, rel_tol=0.0, abs_tol=1e-6):
        raise TacticRLContractError(f"Repertoire probabilities must sum to 1.0, got {total}")

    unc_json = json.dumps(dict(uncertainty or {}), sort_keys=True, allow_nan=False)
    inserted = 0
    with conn.cursor() as cur:
        for choice_category, prob in probabilities.items():
            cur.execute(
                """
                INSERT INTO ml_shadow.repertoire_profiles (
                    release_id,
                    snapshot_id,
                    team_id,
                    competition_scope,
                    context_bucket,
                    opportunity_type,
                    choice_category,
                    conditional_probability,
                    effective_exposure,
                    uncertainty,
                    opponent_style_in_forecast
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, false)
                ON CONFLICT (
                    release_id, snapshot_id, team_id, competition_scope,
                    context_bucket, opportunity_type, choice_category
                ) DO NOTHING
                """,
                (
                    release_id,
                    snapshot_id,
                    int(team_id),
                    competition_scope,
                    context_bucket,
                    opportunity_type,
                    str(choice_category),
                    float(prob) / total,
                    float(effective_exposure),
                    unc_json,
                ),
            )
            inserted += cur.rowcount
    return inserted
