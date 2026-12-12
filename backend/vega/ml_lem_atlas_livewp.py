"""Offline exact similarity neighbors for Tactical Atlas (PR 15) and LiveWP v2.1 Arm 4/5 engine (PR 16).

Implements Phase 2 / PRs 15-16 (GPT-6.3 Astra §13.5, §23, §24, §25 Gate C; signed `Vega-LEM v5.1`
`e510585` and `livewp_v2_1_serving.json`):
- Exact full-dimensional L2-normalized cosine nearest neighbors within compatible role cohorts
  (keyed strictly by canonical entity ID; separates goalkeepers from outfielders; never
  synthesizes missing similarity pairs from hashes or 2D t-SNE coordinates).
- Pure-NumPy LiveWP v2.1 checkpoint engine matching `Vega-Prediction` `livewp_v2.predict_live`
  to machine precision (zero SciPy dependency, zero PCA features):
  - Arm 1: tabular baseline (27 features)
  - Arm 4: primary challenger (43 features — tabular + exact telescoping D_t/T_t pressure/danger)
  - Arm 5: shadow-only (52 features — Arm 4 + delta-XI A0 frozen peek; never `primary_live`)
  - Default `serving_status = 'replay_only'` until live incremental feed parity is certified.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import UUID

import numpy as np

from . import ml_registry

LIVEWP_SCHEMA_VERSION = "5.1"
LIVEWP_ARM_DIMS: dict[str, int] = {"1": 27, "4": 43, "5": 52}
GK_ROLES = frozenset({"GK", "goalkeeper", "keeper"})


class LiveWpContractError(ValueError):
    """Raised when a LiveWP v2.1 serving artifact or checkpoint violates contract invariants."""


def _canonical_sha256(payload: Mapping[str, Any]) -> bytes:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).digest()


# ---------------------------------------------------------------------------
# 1. Offline Exact Similarity Neighbors for Tactical Atlas (PR 15)
# ---------------------------------------------------------------------------


def _role_cohort(role_group: str) -> str:
    return "goalkeeper" if role_group.strip() in GK_ROLES else "outfield"


def compute_exact_cosine_neighbors(
    items: Sequence[Mapping[str, Any]],
    *,
    top_k: int = 10,
    same_role_only: bool = True,
) -> dict[int, list[dict[str, Any]]]:
    """Compute exact full-dimensional cosine neighbors keyed by canonical `entity_id`.

    Each item must contain: `entity_id` (int), `role_group` (str), `vector` (1D sequence of finite floats),
    and optional `coverage_tier` (str). Strictly isolates goalkeepers from outfielders and skips
    zero-norm vectors without fabricating synthetic scores.
    """
    if top_k < 1:
        raise ValueError("top_k must be >= 1")
    if not items:
        return {}

    parsed: list[tuple[int, str, str, str, np.ndarray]] = []
    expected_dim: int | None = None
    seen_ids: set[int] = set()
    for it in items:
        eid = int(it["entity_id"])
        if eid in seen_ids:
            raise ValueError(f"Duplicate canonical entity_id in similarity pool: {eid}")
        seen_ids.add(eid)
        role = str(it["role_group"]).strip()
        if not role:
            raise ValueError(f"Missing role_group for entity_id={eid}")
        vec = np.asarray(it["vector"], dtype=np.float64)
        if vec.ndim != 1 or vec.size == 0 or not np.all(np.isfinite(vec)):
            raise ValueError(f"Invalid embedding/representation vector for entity_id={eid}")
        if expected_dim is None:
            expected_dim = int(vec.size)
        elif int(vec.size) != expected_dim:
            raise ValueError(f"Vector dimension mismatch for entity_id={eid}: {vec.size} != {expected_dim}")
        norm = float(np.linalg.norm(vec))
        if norm <= 1e-12:
            continue
        parsed.append((eid, role, _role_cohort(role), str(it.get("coverage_tier", "standard")).strip(), vec / norm))

    if not parsed:
        return {}

    mat = np.vstack([p[4] for p in parsed])
    sim_matrix = np.clip(mat @ mat.T, -1.0, 1.0)
    out: dict[int, list[dict[str, Any]]] = {}

    for i, (eid, role, cohort, cov_tier, _) in enumerate(parsed):
        candidates: list[tuple[float, int, bool, str]] = []
        for j, (other_id, other_role, other_cohort, other_cov, _) in enumerate(parsed):
            if i == j:
                continue
            # Never compare goalkeepers against outfield reference pools (Astra §22).
            if cohort != other_cohort:
                continue
            role_match = other_role == role
            if same_role_only and not role_match:
                continue
            candidates.append((float(sim_matrix[i, j]), other_id, role_match, other_cov))
        # Deterministic sort: highest cosine similarity first, tie-break by canonical entity_id ascending.
        candidates.sort(key=lambda x: (-x[0], x[1]))
        out[eid] = [
            {
                "neighbor_rank": rank,
                "neighbor_entity_id": other_id,
                "cosine_similarity": cos_sim,
                "role_compatible": role_match,
                "coverage_tier": other_cov or cov_tier,
            }
            for rank, (cos_sim, other_id, role_match, other_cov) in enumerate(candidates[:top_k], start=1)
        ]
    return out


def persist_similarity_neighbors(
    conn,
    *,
    release_id: UUID | str,
    snapshot_id: UUID | str,
    family: str,
    anchor_entity_kind: str,
    items: Sequence[Mapping[str, Any]],
    source_embedding_sha256: bytes | str,
    top_k: int = 10,
    same_role_only: bool = True,
) -> dict[str, Any]:
    """Compute and persist immutable exact cosine neighbors into `ml_shadow.similarity_neighbors`."""
    if family not in ("A", "B", "embedding_1024"):
        raise ValueError(f"Unsupported similarity family {family!r}")
    if anchor_entity_kind not in ("player", "club_role"):
        raise ValueError(f"Unsupported anchor_entity_kind {anchor_entity_kind!r}")
    rid = ml_registry.parse_uuid(release_id, field_name="release_id")
    sid = ml_registry.parse_uuid(snapshot_id, field_name="snapshot_id")
    emb_sha = ml_registry.parse_sha256(source_embedding_sha256, field_name="source_embedding_sha256")

    role_by_id = {int(it["entity_id"]): str(it["role_group"]).strip() for it in items}
    neighbors_map = compute_exact_cosine_neighbors(items, top_k=top_k, same_role_only=same_role_only)

    inserted = 0
    for anchor_id, nlist in sorted(neighbors_map.items()):
        role = role_by_id[anchor_id]
        for nb in nlist:
            res = conn.execute(
                """INSERT INTO ml_shadow.similarity_neighbors (
                     release_id, snapshot_id, family, anchor_entity_kind, anchor_entity_id,
                     role_group, neighbor_rank, neighbor_entity_id, cosine_similarity,
                     role_compatible, coverage_tier, source_embedding_sha256
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (
                     release_id, snapshot_id, family, anchor_entity_kind,
                     anchor_entity_id, role_group, neighbor_rank
                   ) DO NOTHING
                   RETURNING neighbor_rank""",
                (
                    rid,
                    sid,
                    family,
                    anchor_entity_kind,
                    anchor_id,
                    role,
                    int(nb["neighbor_rank"]),
                    int(nb["neighbor_entity_id"]),
                    float(nb["cosine_similarity"]),
                    bool(nb["role_compatible"]),
                    nb["coverage_tier"],
                    emb_sha,
                ),
            ).fetchone()
            if res is not None:
                inserted += 1
    return {"anchors_processed": len(neighbors_map), "neighbors_inserted": inserted}


# ---------------------------------------------------------------------------
# 2. LiveWP v2.1 Arm 4 (Primary) / Arm 5 (Shadow) Pure-NumPy Engine (PR 16)
# ---------------------------------------------------------------------------


def load_livewp_serving_bundle(
    path: Path | str,
    *,
    expected_sha256: bytes | str | None = None,
) -> dict[str, Any]:
    """Load and validate `livewp_v2_1_serving.json` (permanently rejecting PCA artifacts)."""
    fp = Path(path)
    if not fp.is_file():
        raise LiveWpContractError(f"LiveWP serving file not found: {fp}")
    if expected_sha256 is not None:
        try:
            ml_registry.verify_artifact_sha256(fp, expected_sha256)
        except ml_registry.GateAValidationError as exc:
            raise LiveWpContractError(str(exc)) from exc

    model = json.loads(fp.read_text(encoding="utf-8"))
    if str(model.get("schema_version", "")).strip() != LIVEWP_SCHEMA_VERSION:
        raise LiveWpContractError(
            f"Unsupported LiveWP schema_version={model.get('schema_version')!r}; expected {LIVEWP_SCHEMA_VERSION!r}"
        )
    if any("pca" in str(k).lower() for k in model.keys()):
        raise LiveWpContractError("PCA parameters are permanently banned from LiveWP v2.1 serving")
    arms = model.get("arms")
    if not isinstance(arms, dict):
        raise LiveWpContractError("LiveWP serving bundle missing 'arms'")
    for arm, expected_dim in LIVEWP_ARM_DIMS.items():
        if arm not in arms:
            raise LiveWpContractError(f"LiveWP serving bundle missing required arm {arm!r}")
        p = arms[arm]
        if len(p["mean"]) != expected_dim or len(p["scale"]) != expected_dim:
            raise LiveWpContractError(f"LiveWP arm {arm!r} dimension mismatch (expected {expected_dim})")
        if len(p["weights"]) != 2 or len(p["weights"][0]) != expected_dim or len(p["weights"][1]) != expected_dim:
            raise LiveWpContractError(f"LiveWP arm {arm!r} weights shape mismatch (expected 2x{expected_dim})")
    return model


def eval_expected_remaining_fraction(
    period_id: int,
    minute: float,
    surv: Mapping[str, Any],
    *,
    is_halftime: bool = False,
) -> tuple[float, float]:
    """Exact survival-table expected remaining time `(R_t_minutes, tau)` with kickoff pinning."""
    if period_id not in (1, 2):
        raise LiveWpContractError(f"LiveWP regulation period_id must be 1 or 2 (got {period_id!r})")
    m = float(minute)
    if is_halftime:
        r_t = float(surv["mean_t2_dur"])
    elif period_id == 1 and m <= 1e-6:
        r_t = float(surv["r0"])
    elif period_id == 1:
        e1 = float(np.interp(min(max(m, 0.0), 62.0), surv["m1_grid"], surv["rem1"]))
        r_t = e1 + float(surv["mean_t2_dur"])
    else:
        r_t = float(np.interp(min(max(m, 45.0), 112.0), surv["m2_grid"], surv["rem2"]))
    tau = min(max(r_t / max(1e-6, float(surv["r0"])), 0.0), 1.0)
    return r_t, tau


def dixon_coles_remaining_wp(
    *,
    mu_h: float,
    mu_a: float,
    lam_h_pre: float,
    lam_a_pre: float,
    rho: float,
    home_score: int,
    away_score: int,
    max_rem_goals: int = 10,
) -> tuple[float, float, float]:
    """Exact pure-NumPy final-score Dixon-Coles remaining-time Win Probability `(pH, pD, pA)`."""
    mh = min(max(float(mu_h), 0.0), 12.0)
    ma = min(max(float(mu_a), 0.0), 12.0)
    lh = min(max(float(lam_h_pre), 1e-4), 12.0)
    la = min(max(float(lam_a_pre), 1e-4), 12.0)
    rh = min(max(float(rho), -0.35), 0.35)
    sh, sa = int(home_score), int(away_score)
    if sh < 0 or sa < 0:
        raise LiveWpContractError("Scores must be nonnegative integers")

    k = max_rem_goals + 1
    g = np.arange(k, dtype=np.float64)
    log_fact = np.array([math.lgamma(x + 1.0) for x in range(k)], dtype=np.float64)

    ph = np.zeros(k, dtype=np.float64)
    pa = np.zeros(k, dtype=np.float64)
    if mh > 1e-12:
        ph = np.exp(g * math.log(mh) - mh - log_fact)
    else:
        ph[0] = 1.0
    if ma > 1e-12:
        pa = np.exp(g * math.log(ma) - ma - log_fact)
    else:
        pa[0] = 1.0

    mat = ph[:, None] * pa[None, :]
    if sh <= 1 and sa <= 1:
        if sh == 0 and sa == 0:
            mat[0, 0] *= max(1e-6, 1.0 - lh * la * rh)
        u10, v10 = 1 - sh, 0 - sa
        if 0 <= u10 < k and 0 <= v10 < k:
            mat[u10, v10] *= max(1e-6, 1.0 + la * rh)
        u01, v01 = 0 - sh, 1 - sa
        if 0 <= u01 < k and 0 <= v01 < k:
            mat[u01, v01] *= max(1e-6, 1.0 + lh * rh)
        u11, v11 = 1 - sh, 1 - sa
        if 0 <= u11 < k and 0 <= v11 < k:
            mat[u11, v11] *= max(1e-6, 1.0 - rh)

    tot = max(1e-15, float(np.sum(mat)))
    mat /= tot

    idx = np.arange(k, dtype=np.int32)
    final_d = (sh - sa) + (idx[:, None] - idx[None, :])
    p_h = float(np.sum(mat[final_d > 0]))
    p_d = float(np.sum(mat[final_d == 0]))
    p_a = float(np.sum(mat[final_d < 0]))
    probs = np.clip(np.array([p_h, p_d, p_a], dtype=np.float64), 1e-7, 1.0 - 1e-7)
    probs /= float(np.sum(probs))
    return float(probs[0]), float(probs[1]), float(probs[2])


def compute_first_half_state_digest(events: Sequence[Mapping[str, Any]]) -> bytes:
    """Compute deterministic SHA-256 strictly over `period_id == 1` events (Gate C 2H append invariance)."""
    p1 = [
        {
            "seq": int(ev["seq"]),
            "minute": float(ev.get("minute", 0.0)),
            "second": float(ev.get("second", 0.0)),
            "event_type": str(ev.get("event_type", "")),
            "team_id": ev.get("team_id"),
            "is_goal": bool(ev.get("is_goal", False)),
            "is_red": bool(ev.get("is_red", False)),
        }
        for ev in events
        if int(ev.get("period_id", 0)) == 1
    ]
    p1.sort(key=lambda e: (e["seq"], e["minute"], e["second"]))
    return _canonical_sha256({"period_1_events": p1})


def predict_livewp_checkpoint(
    *,
    model: Mapping[str, Any],
    arm: str,
    period_id: int,
    minute: float,
    home_score: int,
    away_score: int,
    red_cards_home: int,
    red_cards_away: int,
    lam_h_pre: float,
    lam_a_pre: float,
    rho: float,
    features: Sequence[float],
    is_halftime: bool = False,
) -> dict[str, float]:
    """Run exact LiveWP v2.1 rate-space inference for one checkpoint (Arm 1 / Arm 4 primary / Arm 5 shadow)."""
    if arm not in LIVEWP_ARM_DIMS:
        raise LiveWpContractError(f"Unsupported LiveWP arm {arm!r}; expected one of {sorted(LIVEWP_ARM_DIMS)}")
    x = np.asarray(features, dtype=np.float64)
    expected_dim = LIVEWP_ARM_DIMS[arm]
    if x.shape != (expected_dim,) or not np.all(np.isfinite(x)):
        raise LiveWpContractError(f"Arm {arm!r} requires {expected_dim} finite features (got shape {x.shape})")

    r_t, tau = eval_expected_remaining_fraction(period_id, minute, model["survival"], is_halftime=is_halftime)
    an = model["analytical"]
    sd = max(-2, min(2, int(home_score) - int(away_score)))
    lut = {-2: float(an["a_m2"]), -1: float(an["a_m1"]), 0: 0.0, 1: float(an["a_p1"]), 2: float(an["a_p2"])}
    rh = min(max(float(red_cards_home), 0.0), 2.0)
    ra = min(max(float(red_cards_away), 0.0), 2.0)

    base_h = float(lam_h_pre) * tau * math.exp(lut[sd] + float(an["delta_own"]) * rh + float(an["delta_opp"]) * ra)
    base_a = float(lam_a_pre) * tau * math.exp(lut[-sd] + float(an["delta_own"]) * ra + float(an["delta_opp"]) * rh)

    arm_p = model["arms"][arm]
    z = (x - np.asarray(arm_p["mean"], dtype=np.float64)) / np.asarray(arm_p["scale"], dtype=np.float64)
    w_h = np.asarray(arm_p["weights"][0], dtype=np.float64)
    w_a = np.asarray(arm_p["weights"][1], dtype=np.float64)

    gate = math.sqrt(min(max(tau * (1.0 - tau), 0.0), 0.25))
    eta_h = min(max(gate * float(z @ w_h), -2.5), 2.5)
    eta_a = min(max(gate * float(z @ w_a), -2.5), 2.5)
    rem_h = base_h * math.exp(eta_h)
    rem_a = base_a * math.exp(eta_a)

    p_h, p_d, p_a = dixon_coles_remaining_wp(
        mu_h=rem_h,
        mu_a=rem_a,
        lam_h_pre=lam_h_pre,
        lam_a_pre=lam_a_pre,
        rho=rho,
        home_score=home_score,
        away_score=away_score,
    )
    return {
        "remaining_minutes": r_t,
        "tau": tau,
        "remaining_home_rate": rem_h,
        "remaining_away_rate": rem_a,
        "p_home": p_h,
        "p_draw": p_d,
        "p_away": p_a,
    }


def persist_livewp_checkpoint(
    conn,
    *,
    release_id: UUID | str,
    season_id: int,
    match_id: int,
    arm: str,
    checkpoint_id: str,
    event_revision: int,
    period_id: int,
    checkpoint_at: datetime,
    requested_match_minute: float,
    last_event_seq: int,
    latest_event_received_at: datetime,
    input_state_sha256: bytes | str,
    home_score: int,
    away_score: int,
    red_cards_home: int,
    red_cards_away: int,
    active_xi_hash: bytes | str,
    prediction: Mapping[str, float],
    serving_status: str = "replay_only",
    prematch_issue_id: UUID | str | None = None,
    coverage_status: str = "ok",
    fallback_reason: str | None = None,
) -> dict[str, Any]:
    """Append an immutable LiveWP v2.1 checkpoint into `ml_shadow.live_probability_checkpoints`."""
    if arm == "5" and serving_status == "primary_live":
        raise LiveWpContractError("Arm 5 is permanently shadow/replay-only and cannot be persisted as primary_live")
    rid = ml_registry.parse_uuid(release_id, field_name="release_id")
    state_sha = ml_registry.parse_sha256(input_state_sha256, field_name="input_state_sha256")
    xi_sha = ml_registry.parse_sha256(active_xi_hash, field_name="active_xi_hash")
    pm_id = ml_registry.parse_uuid(prematch_issue_id, field_name="prematch_issue_id") if prematch_issue_id else None
    cp_ts = checkpoint_at.astimezone(timezone.utc) if checkpoint_at.tzinfo else checkpoint_at.replace(tzinfo=timezone.utc)
    ev_ts = (
        latest_event_received_at.astimezone(timezone.utc)
        if latest_event_received_at.tzinfo
        else latest_event_received_at.replace(tzinfo=timezone.utc)
    )

    res = conn.execute(
        """INSERT INTO ml_shadow.live_probability_checkpoints (
             release_id, season_id, match_id, arm, checkpoint_id, event_revision,
             serving_status, period_id, checkpoint_at, requested_match_minute,
             last_event_seq, latest_event_received_at, input_state_sha256,
             prematch_issue_id, home_score, away_score, red_cards_home, red_cards_away,
             active_xi_hash, p_home, p_draw, p_away, remaining_home_rate, remaining_away_rate,
             coverage_status, fallback_reason
           ) VALUES (
             %s, %s, %s, %s, %s, %s,
             %s, %s, %s, %s,
             %s, %s, %s,
             %s, %s, %s, %s, %s,
             %s, %s, %s, %s, %s, %s,
             %s, %s
           )
           ON CONFLICT (release_id, season_id, match_id, arm, checkpoint_id, event_revision)
           DO NOTHING
           RETURNING checkpoint_id""",
        (
            rid,
            int(season_id),
            int(match_id),
            arm,
            checkpoint_id.strip(),
            int(event_revision),
            serving_status,
            int(period_id),
            cp_ts,
            float(requested_match_minute),
            int(last_event_seq),
            ev_ts,
            state_sha,
            pm_id,
            int(home_score),
            int(away_score),
            int(red_cards_home),
            int(red_cards_away),
            xi_sha,
            float(prediction["p_home"]),
            float(prediction["p_draw"]),
            float(prediction["p_away"]),
            float(prediction["remaining_home_rate"]),
            float(prediction["remaining_away_rate"]),
            coverage_status,
            fallback_reason,
        ),
    ).fetchone()
    return {"inserted": res is not None, "checkpoint_id": checkpoint_id.strip(), "arm": arm, "serving_status": serving_status}
