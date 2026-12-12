"""Score Vega v12 pure-A0 shadow challenger (§16, PR 22) & Scouting Evidence Profiles (§17, PR 19).

Implements Phase 3 PRs 19 & 22 from GPT-6.3 Astra's production integration architecture:
- Preserves exact production `Score Vega v11` as incumbent baseline (`own_11`) and builds
  independent challenger arms (`v11_incumbent`, `v12_a_lem`, `v12_b_pure_a0`, `v12_c_joint`,
  `v12_d_atomic_research`, `gk_v5_fisher`) inside `ml_shadow.player_ability_candidates`.
- Exact temporally cross-fitted innovation equation (Astra §16.2):
      e_{i,t} = Z_{i,t} - E_past[Z_{i,t} | own_11, exposure, role, coverage]
      own_12  = own_11 + gamma_r * R_{i,t} * s_r * e_{i,t}
  with smooth sufficient-statistic shrinkage `R_{i,t} = n_eff / (n_eff + k_role)` (eliminating
  the legacy 150-action cliff) and exact `0.0` innovation when evidence is missing/unsupported.
- Enforces pure-A0 provenance (no legacy A3 offsets or betting odds), zero M3 destination
  bonus in universal Score Vega (§16.3), and GK replacement (never double-counting!) of v11
  save evidence (§16.1).
- Multi-dimensional Scouting Evidence Profiles (`ml_shadow.scouting_profiles`) + separately
  dated observed market context (`ml_shadow.player_market_context`, strict `d-7` cutoff),
  prohibiting AI-generated recommended transfer fees (§17.2).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import math
import re
from typing import Any, Mapping, Sequence
from uuid import UUID

VALID_ABILITY_ARMS = frozenset({
    "v11_incumbent",
    "v12_a_lem",
    "v12_b_pure_a0",
    "v12_c_joint",
    "v12_d_atomic_research",
    "gk_v5_fisher",
})
VALUATION_CUTOFF_DAYS = 7

_FORBIDDEN_AI_FEE_KEY_RE = re.compile(
    r"(ai_fee|recommended_fee|fair_value_eur|predicted_value_eur|estimated_fee|transfer_price_pred)",
    re.IGNORECASE,
)


class ScoreV12ContractError(ValueError):
    """Raised when a Score Vega v12 challenger or Scouting Profile violates Astra §16-§17 invariants."""


def _require_utc(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        raise ScoreV12ContractError("Timestamps must be timezone-aware UTC")
    return ts.astimezone(timezone.utc)


def _require_finite(val: float, name: str) -> float:
    fv = float(val)
    if not math.isfinite(fv):
        raise ScoreV12ContractError(f"{name} must be finite, got {val!r}")
    return fv


def _reject_ai_fee_keys(obj: Any, path: str = "$") -> None:
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            ks = str(k)
            if _FORBIDDEN_AI_FEE_KEY_RE.search(ks):
                raise ScoreV12ContractError(f"Prohibited AI transfer fee field {ks!r} at {path}.{ks}")
            _reject_ai_fee_keys(v, f"{path}.{ks}")
    elif isinstance(obj, (list, tuple)):
        for i, item in enumerate(obj):
            _reject_ai_fee_keys(item, f"{path}[{i}]")


def compute_smooth_reliability(effective_exposure: float, prior_k: float = 120.0) -> float:
    """Continuous sufficient-statistic shrinkage weight R = n_eff / (n_eff + k) (no 150-action cliff)."""
    n_eff = _require_finite(effective_exposure, "effective_exposure")
    k = _require_finite(prior_k, "prior_k")
    if n_eff < 0.0:
        raise ScoreV12ContractError(f"effective_exposure must be >= 0, got {n_eff}")
    if k <= 0.0:
        raise ScoreV12ContractError(f"prior_k must be > 0, got {k}")
    if n_eff == 0.0:
        return 0.0
    return n_eff / (n_eff + k)


@dataclass(frozen=True)
class AbilityCandidateRow:
    season_id: int
    player_id: int
    arm: str
    role_group: str
    as_of: datetime
    own_11: float
    raw_signal_z: float | None
    expected_past_z: float | None
    innovation_e: float
    reliability_r: float
    scale_s: float
    gamma_r: float
    own_12: float
    uncertainty_sd: float
    effective_exposure: float
    is_pure_a0: bool
    gk_replaces_v11_save_evidence: bool
    has_m3_destination_bonus: bool
    fallback_reason: str | None
    component_weights: dict[str, float]


def compute_cross_fitted_score_v12(
    *,
    season_id: int,
    player_id: int,
    arm: str,
    role_group: str,
    as_of: datetime,
    own_11: float,
    raw_signal_z: float | None,
    expected_past_z: float | None,
    effective_exposure: float,
    uncertainty_sd: float,
    gamma_r: float,
    scale_s: float = 1.0,
    prior_k: float = 120.0,
    is_pure_a0: bool = True,
    gk_replaces_v11_save_evidence: bool = False,
    has_m3_destination_bonus: bool = False,
    component_weights: Mapping[str, float] | None = None,
) -> AbilityCandidateRow:
    """Compute one Score Vega v12 shadow challenger row under Astra §16.1-§16.3 contracts."""
    if arm not in VALID_ABILITY_ARMS:
        raise ScoreV12ContractError(f"Invalid arm={arm!r}; expected one of {sorted(VALID_ABILITY_ARMS)}")
    if not is_pure_a0:
        raise ScoreV12ContractError("Score Vega v12 strictly requires pure A0 inputs (legacy A3/odds prohibited)")
    if has_m3_destination_bonus:
        raise ScoreV12ContractError("Astra §16.3 violation: Model 3 cannot add destination bonus to universal Score Vega")
    if arm == "gk_v5_fisher":
        if role_group != "GK":
            raise ScoreV12ContractError("gk_v5_fisher arm is restricted strictly to role_group='GK'")
        if not gk_replaces_v11_save_evidence:
            raise ScoreV12ContractError(
                "Astra §16.1 violation: gk_v5_fisher must replace v11 save evidence rather than double-counting saves"
            )

    ts = _require_utc(as_of)
    o11 = _require_finite(own_11, "own_11")
    unc = _require_finite(uncertainty_sd, "uncertainty_sd")
    if unc < 0.0:
        raise ScoreV12ContractError("uncertainty_sd must be >= 0")
    s_r = _require_finite(scale_s, "scale_s")
    if s_r <= 0.0:
        raise ScoreV12ContractError("scale_s must be > 0")
    g_r = _require_finite(gamma_r, "gamma_r")
    n_eff = _require_finite(effective_exposure, "effective_exposure")
    if n_eff < 0.0:
        raise ScoreV12ContractError("effective_exposure must be >= 0")

    weights = {str(k): _require_finite(v, f"component_weights[{k}]") for k, v in (component_weights or {}).items()}

    if arm == "v11_incumbent":
        return AbilityCandidateRow(
            season_id=int(season_id),
            player_id=int(player_id),
            arm=arm,
            role_group=role_group,
            as_of=ts,
            own_11=o11,
            raw_signal_z=None,
            expected_past_z=None,
            innovation_e=0.0,
            reliability_r=0.0,
            scale_s=1.0,
            gamma_r=0.0,
            own_12=o11,
            uncertainty_sd=unc,
            effective_exposure=n_eff,
            is_pure_a0=True,
            gk_replaces_v11_save_evidence=False,
            has_m3_destination_bonus=False,
            fallback_reason=None,
            component_weights=weights,
        )

    # Missing/unsupported challenger evidence -> exact 0.0 innovation & exact v11 fallback parity!
    if raw_signal_z is None or expected_past_z is None or n_eff <= 0.0:
        reason = "zero_exposure" if n_eff <= 0.0 else "missing_challenger_signal"
        return AbilityCandidateRow(
            season_id=int(season_id),
            player_id=int(player_id),
            arm=arm,
            role_group=role_group,
            as_of=ts,
            own_11=o11,
            raw_signal_z=None if raw_signal_z is None else _require_finite(raw_signal_z, "raw_signal_z"),
            expected_past_z=None if expected_past_z is None else _require_finite(expected_past_z, "expected_past_z"),
            innovation_e=0.0,
            reliability_r=0.0,
            scale_s=s_r,
            gamma_r=g_r,
            own_12=o11,
            uncertainty_sd=unc,
            effective_exposure=n_eff,
            is_pure_a0=True,
            gk_replaces_v11_save_evidence=bool(gk_replaces_v11_save_evidence),
            has_m3_destination_bonus=False,
            fallback_reason=reason,
            component_weights=weights,
        )

    z = _require_finite(raw_signal_z, "raw_signal_z")
    ez = _require_finite(expected_past_z, "expected_past_z")
    innov = z - ez
    rel = compute_smooth_reliability(n_eff, prior_k=prior_k)
    o12 = o11 + g_r * rel * s_r * innov
    return AbilityCandidateRow(
        season_id=int(season_id),
        player_id=int(player_id),
        arm=arm,
        role_group=role_group,
        as_of=ts,
        own_11=o11,
        raw_signal_z=z,
        expected_past_z=ez,
        innovation_e=innov,
        reliability_r=rel,
        scale_s=s_r,
        gamma_r=g_r,
        own_12=o12,
        uncertainty_sd=unc,
        effective_exposure=n_eff,
        is_pure_a0=True,
        gk_replaces_v11_save_evidence=bool(gk_replaces_v11_save_evidence),
        has_m3_destination_bonus=False,
        fallback_reason=None,
        component_weights=weights,
    )


def persist_ability_candidates(
    conn: Any,
    *,
    release_id: UUID,
    snapshot_id: UUID,
    rows: Sequence[AbilityCandidateRow],
) -> int:
    """Append Score Vega v12 challenger rows into `ml_shadow.player_ability_candidates` (immutable no-op on conflict)."""
    inserted = 0
    with conn.cursor() as cur:
        for r in rows:
            cur.execute(
                """
                INSERT INTO ml_shadow.player_ability_candidates (
                    release_id, snapshot_id, season_id, player_id, arm, role_group, as_of,
                    own_11, raw_signal_z, expected_past_z, innovation_e, reliability_r,
                    scale_s, gamma_r, own_12, uncertainty_sd, effective_exposure,
                    is_pure_a0, gk_replaces_v11_save_evidence, has_m3_destination_bonus,
                    fallback_reason, component_weights
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s::jsonb
                )
                ON CONFLICT (release_id, snapshot_id, season_id, player_id, arm) DO NOTHING
                """,
                (
                    release_id,
                    snapshot_id,
                    r.season_id,
                    r.player_id,
                    r.arm,
                    r.role_group,
                    r.as_of,
                    r.own_11,
                    r.raw_signal_z,
                    r.expected_past_z,
                    r.innovation_e,
                    r.reliability_r,
                    r.scale_s,
                    r.gamma_r,
                    r.own_12,
                    r.uncertainty_sd,
                    r.effective_exposure,
                    r.is_pure_a0,
                    r.gk_replaces_v11_save_evidence,
                    r.has_m3_destination_bonus,
                    r.fallback_reason,
                    json.dumps(r.component_weights, sort_keys=True, allow_nan=False),
                ),
            )
            inserted += cur.rowcount
    return inserted


@dataclass(frozen=True)
class ScoutingProfileRow:
    season_id: int
    player_id: int
    role_group: str
    as_of: datetime
    ability_percentile: float | None
    ability_uncertainty_sd: float | None
    recent_minutes: float
    historical_minutes: float
    opp_adjusted_contribution: float | None
    atomic_receiving_contribution: float | None
    evidence_coverage: float
    availability_ratio: float | None
    age_years: float | None
    dimensions_json: dict[str, Any]


def persist_scouting_profiles(
    conn: Any,
    *,
    release_id: UUID,
    snapshot_id: UUID,
    profiles: Sequence[ScoutingProfileRow],
) -> int:
    """Append multi-dimensional scouting evidence profiles (prohibiting AI-generated transfer fees)."""
    inserted = 0
    with conn.cursor() as cur:
        for p in profiles:
            _reject_ai_fee_keys(p.dimensions_json, "dimensions_json")
            ts = _require_utc(p.as_of)
            cur.execute(
                """
                INSERT INTO ml_shadow.scouting_profiles (
                    release_id, snapshot_id, season_id, player_id, role_group, as_of,
                    ability_percentile, ability_uncertainty_sd, recent_minutes, historical_minutes,
                    opp_adjusted_contribution, atomic_receiving_contribution, evidence_coverage,
                    availability_ratio, age_years, dimensions_json, ai_recommended_fee_prohibited
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s::jsonb, true
                )
                ON CONFLICT (release_id, snapshot_id, season_id, player_id) DO NOTHING
                """,
                (
                    release_id,
                    snapshot_id,
                    int(p.season_id),
                    int(p.player_id),
                    p.role_group,
                    ts,
                    p.ability_percentile,
                    p.ability_uncertainty_sd,
                    float(p.recent_minutes),
                    float(p.historical_minutes),
                    p.opp_adjusted_contribution,
                    p.atomic_receiving_contribution,
                    float(p.evidence_coverage),
                    p.availability_ratio,
                    p.age_years,
                    json.dumps(p.dimensions_json, sort_keys=True, allow_nan=False),
                ),
            )
            inserted += cur.rowcount
    return inserted


@dataclass(frozen=True)
class PlayerMarketContextRow:
    player_id: int
    as_of_date: date
    valuation_as_of_date: date | None
    observed_market_value_eur: int | None
    contract_expires_on: date | None
    source_name: str
    source_coverage: float
    source_sha256: bytes


def persist_player_market_context(
    conn: Any,
    *,
    snapshot_id: UUID,
    records: Sequence[PlayerMarketContextRow],
) -> int:
    """Append separately dated observed market context rows enforcing the strict d-7 cutoff."""
    inserted = 0
    with conn.cursor() as cur:
        for rec in records:
            if rec.valuation_as_of_date is not None:
                cutoff = rec.as_of_date - timedelta(days=VALUATION_CUTOFF_DAYS)
                if rec.valuation_as_of_date > cutoff:
                    raise ScoreV12ContractError(
                        f"Gate B violation: valuation_as_of_date ({rec.valuation_as_of_date}) "
                        f"exceeds d-{VALUATION_CUTOFF_DAYS} cutoff ({cutoff})"
                    )
            if rec.observed_market_value_eur is not None and rec.observed_market_value_eur < 0:
                raise ScoreV12ContractError("observed_market_value_eur must be >= 0")
            cur.execute(
                """
                INSERT INTO ml_shadow.player_market_context (
                    snapshot_id, player_id, as_of_date, valuation_as_of_date,
                    observed_market_value_eur, contract_expires_on, source_name,
                    source_coverage, observed_only, source_sha256
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, true, %s)
                ON CONFLICT (snapshot_id, player_id, as_of_date, source_name) DO NOTHING
                """,
                (
                    snapshot_id,
                    int(rec.player_id),
                    rec.as_of_date,
                    rec.valuation_as_of_date,
                    rec.observed_market_value_eur,
                    rec.contract_expires_on,
                    rec.source_name,
                    float(rec.source_coverage),
                    rec.source_sha256,
                ),
            )
            inserted += cur.rowcount
    return inserted
