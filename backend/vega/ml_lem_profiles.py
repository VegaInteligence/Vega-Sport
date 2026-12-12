"""Vega-LEM v5.1 frozen-prior GK Fisher-EB, distinct player contributions, and Family A/B representations.

Implements Phase 2 / PRs 13-14 (GPT-6.3 Astra §13.2-§13.4, §24; signed `Vega-LEM v5.1` `e510585`):
- Descriptive goalkeeper Fisher-EB match evidence and frozen-prior profiles (never refitting the
  population prior during incremental syncs; accounting explicitly for `unattributed_shots`).
- Distinct estimand ingestion for `atomic_a2_v5_1.parquet` under `metric_id = 'atomic_receiving_contribution'`
  with explicit `is_strict_asof = False` and `evidence_status = 'descriptive_research_only'`
  (individual receiving execution skill was withdrawn after permutation tests in `e510585`).
- Streamed Arrow ingestion for Family A (20 quarterly snapshots) and Family B (3 neural hazard
  snapshots from 2026-03-31+) with strict causality checks, anti-backdating on Family B, and
  exact leave-player-out club-role subtraction matching `verify51.py` smoothing constants.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import UUID

import numpy as np

from . import ml_lem_ingest, ml_registry

# Exact Vega-LEM v5.1 smoothing constants (programs/p01_vega_lem/v5/verify51.py:44-49).
REP_OCC_PRIOR_N = 50.0
REP_CHOICE_PRIOR_N = 50.0
REP_STATE_PSEUDO = 0.5
REP_STATE_PRIOR_N = 8.0
REP_EXEC_PRIOR_N = 30.0

FAMILY_B_MIN_DATE = date(2026, 3, 31)

OCC_COLS = tuple(f"occ_pc{i}" for i in range(16))
CHOICE_COLS = tuple(f"choice_{i}" for i in range(8))
STATE_COLS = tuple(f"state_prob_{i}" for i in range(16))
EXEC_COLS = tuple(f"q_exec_state_{i}" for i in range(16))

REP_REQUIRED_COLUMNS = (
    *OCC_COLS,
    *CHOICE_COLS,
    *STATE_COLS,
    *EXEC_COLS,
    "exec_per_100",
    "n_actions_prior",
    "posterior_se_bound",
    "entity_id",
    "role_group",
    "entity_type",
    "as_of_date",
    "as_of_utc",
    "latest_source_event_utc",
    "role_as_of",
    "encoder_train_end",
    "basis_fit_end",
    "baseline_fit_end",
    "encoder_version",
    "family",
    "schema_version",
    "coverage_status",
    "is_strict_asof",
)

ATOMIC_A2_REQUIRED_COLUMNS = (
    "split",
    "arm",
    "player_id",
    "position_group",
    "n_spadl_actions",
    "atomic_lem_vaep_raw_per_100",
    "atomic_lem_vaep_eb_per_100",
    "A2",
    "schema_version",
    "regime",
)

GK_MIN_SUFFICIENT_INFO = 1.5


def _canonical_sha256(payload: Mapping[str, Any]) -> bytes:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).digest()


def _parse_utc(val: Any, *, field_name: str) -> datetime:
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc) if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if val is None:
        raise ml_lem_ingest.LemAdmissionError(f"Missing required timestamp {field_name}")
    text = str(val).strip()
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _parse_date(val: Any) -> date | None:
    return ml_lem_ingest._parse_date(val)


# ---------------------------------------------------------------------------
# 1. Frozen-Prior Goalkeeper Fisher-EB Evidence & Profiles (Astra §13.2)
# ---------------------------------------------------------------------------


def compute_goalkeeper_match_evidence(
    shots: Sequence[Mapping[str, Any]],
    *,
    penalty_policy: str = "exclude_penalties",
) -> dict[int, dict[str, Any]]:
    """Aggregate completed on-target valid-gm102 shots into per-GK Fisher-score sufficient stats.

    Each shot dict provides: `goalkeeper_id` (int | None), `psxg` (float | None),
    `is_goal` (bool | int), `is_on_target` (bool), `has_valid_gm102` (bool), `is_penalty` (bool).
    Under `logit(p) = logit(s) + theta`, negative `theta` indicates more goals prevented than expected.
    """
    if penalty_policy not in ("exclude_penalties", "include_penalties"):
        raise ValueError(f"Invalid penalty_policy {penalty_policy!r}")

    by_gk: dict[int, dict[str, Any]] = {}
    unattributed = 0

    for sh in shots:
        if not sh.get("is_on_target") or not sh.get("has_valid_gm102"):
            continue
        if penalty_policy == "exclude_penalties" and sh.get("is_penalty"):
            continue
        psxg = sh.get("psxg")
        if psxg is None:
            continue
        s = float(psxg)
        if not math.isfinite(s) or not (0.0 <= s <= 1.0):
            raise ValueError(f"Invalid psxg value {psxg!r}")
        gk = sh.get("goalkeeper_id")
        if gk is None:
            unattributed += 1
            continue
        gk_id = int(gk)
        y = 1.0 if sh.get("is_goal") else 0.0
        info = s * (1.0 - s)
        acc = by_gk.setdefault(
            gk_id,
            {
                "eligible_shots": 0,
                "unattributed_shots": 0,
                "score_sum": 0.0,
                "fisher_information": 0.0,
                "score_variance": 0.0,
            },
        )
        acc["eligible_shots"] += 1
        acc["score_sum"] += y - s
        acc["fisher_information"] += info
        acc["score_variance"] += info

    for acc in by_gk.values():
        acc["unattributed_shots"] = unattributed
    return by_gk


def persist_goalkeeper_match_evidence(
    conn,
    *,
    release_id: UUID | str,
    season_id: int,
    match_id: int,
    shots: Sequence[Mapping[str, Any]],
    as_of: datetime,
    penalty_policy: str = "exclude_penalties",
) -> int:
    """Persist immutable per-match GK Fisher-EB evidence rows (idempotent ON CONFLICT DO NOTHING)."""
    rid = ml_registry.parse_uuid(release_id, field_name="release_id")
    as_of_utc = _parse_utc(as_of, field_name="as_of")
    agg = compute_goalkeeper_match_evidence(shots, penalty_policy=penalty_policy)
    inserted = 0
    for gk_id, stats in sorted(agg.items()):
        shash = _canonical_sha256({
            "release_id": str(rid),
            "season_id": int(season_id),
            "match_id": int(match_id),
            "goalkeeper_id": gk_id,
            "penalty_policy": penalty_policy,
            **stats,
        })
        res = conn.execute(
            """INSERT INTO ml_shadow.goalkeeper_match_evidence (
                 release_id, season_id, match_id, goalkeeper_id,
                 eligible_shots, unattributed_shots, penalty_policy,
                 score_sum, fisher_information, score_variance, as_of, source_hash
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (release_id, season_id, match_id, goalkeeper_id, penalty_policy)
               DO NOTHING
               RETURNING goalkeeper_id""",
            (
                rid,
                int(season_id),
                int(match_id),
                gk_id,
                int(stats["eligible_shots"]),
                int(stats["unattributed_shots"]),
                penalty_policy,
                float(stats["score_sum"]),
                float(stats["fisher_information"]),
                float(stats["score_variance"]),
                as_of_utc,
                shash,
            ),
        ).fetchone()
        if res is not None:
            inserted += 1
    return inserted


def shrink_goalkeeper_fisher_eb(
    *,
    score_sum: float,
    fisher_information: float,
    prior_precision: float,
    min_sufficient_info: float = GK_MIN_SUFFICIENT_INFO,
) -> dict[str, Any]:
    """Compute frozen-prior Empirical Bayes goalkeeper posterior without refitting the prior."""
    if prior_precision <= 0.0 or not math.isfinite(prior_precision):
        raise ValueError("prior_precision must be finite and > 0")
    info = max(0.0, float(fisher_information))
    s = float(score_sum)
    theta_raw = (s / info) if info > 0.0 else None
    denom = info + float(prior_precision)
    theta_eb = s / denom
    post_sd = 1.0 / math.sqrt(denom)
    if info <= 0.0:
        status = "unmeasured"
    elif info < min_sufficient_info:
        status = "low_information"
    else:
        status = "sufficient"
    return {
        "theta_raw": theta_raw,
        "theta_eb": theta_eb,
        "posterior_sd": post_sd,
        "coverage_status": status,
    }


def build_goalkeeper_profiles(
    conn,
    *,
    release_id: UUID | str,
    snapshot_id: UUID | str,
    universe: str,
    prior_id: str,
    prior_precision: float,
    as_of: datetime,
    penalty_policy: str = "exclude_penalties",
) -> dict[str, Any]:
    """Materialize frozen-prior goalkeeper profiles from `ml_shadow.goalkeeper_match_evidence` <= `as_of`."""
    rid = ml_registry.parse_uuid(release_id, field_name="release_id")
    sid = ml_registry.parse_uuid(snapshot_id, field_name="snapshot_id")
    cutoff = _parse_utc(as_of, field_name="as_of")

    rows = conn.execute(
        """SELECT goalkeeper_id,
                  SUM(eligible_shots)::integer AS shots,
                  SUM(score_sum)::double precision AS score_sum,
                  SUM(fisher_information)::double precision AS info
           FROM ml_shadow.goalkeeper_match_evidence
           WHERE release_id = %s
             AND penalty_policy = %s
             AND as_of <= %s
           GROUP BY goalkeeper_id
           ORDER BY goalkeeper_id""",
        (rid, penalty_policy, cutoff),
    ).fetchall()

    inserted = 0
    for gk_id, shots, score_sum, info in rows:
        eb = shrink_goalkeeper_fisher_eb(
            score_sum=float(score_sum),
            fisher_information=float(info),
            prior_precision=prior_precision,
        )
        res = conn.execute(
            """INSERT INTO ml_shadow.goalkeeper_profiles (
                 release_id, snapshot_id, player_id, universe, role,
                 eligible_shots, effective_information, theta_raw, theta_eb,
                 posterior_sd, prior_id, prior_precision, coverage_status
               ) VALUES (%s, %s, %s, %s, 'goalkeeper', %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (release_id, snapshot_id, player_id, universe) DO NOTHING
               RETURNING player_id""",
            (
                rid,
                sid,
                int(gk_id),
                universe,
                int(shots),
                float(info),
                eb["theta_raw"],
                eb["theta_eb"],
                eb["posterior_sd"],
                prior_id.strip(),
                float(prior_precision),
                eb["coverage_status"],
            ),
        ).fetchone()
        if res is not None:
            inserted += 1
    return {"goalkeepers_evaluated": len(rows), "profiles_inserted": inserted}


# ---------------------------------------------------------------------------
# 2. Distinct Player Contribution Estimands: Atomic A2 (Astra §13.3)
# ---------------------------------------------------------------------------


def ingest_atomic_a2_parquet(
    conn,
    *,
    release_id: UUID | str,
    snapshot_id: UUID | str,
    manifest: Mapping[str, Any],
    parquet_path: Path | str,
    provider: str = "opta",
    competition_scope: str = "v5_1_eval",
    batch_size: int = ml_lem_ingest.DEFAULT_BATCH_SIZE,
) -> dict[str, Any]:
    """Stream `atomic_a2_v5_1.parquet` into `ml_shadow.player_contributions` as descriptive receiving contribution."""
    rid = ml_registry.parse_uuid(release_id, field_name="release_id")
    sid = ml_registry.parse_uuid(snapshot_id, field_name="snapshot_id")

    meta = ml_lem_ingest.validate_v51_manifest(
        manifest,
        parquet_path,
        required_columns=ATOMIC_A2_REQUIRED_COLUMNS,
        require_chronological=False,
    )
    artifact_sha = meta["sha256"]
    artifact_name = meta["artifact_name"]

    rows_read = 0
    rows_inserted = 0
    exclusions = 0

    for cols in ml_lem_ingest.iter_parquet_column_batches(parquet_path, ATOMIC_A2_REQUIRED_COLUMNS, batch_size=batch_size):
        n = len(cols["player_id"])
        raw_pkeys = {ml_lem_ingest._clean_opt_key(cols["player_id"][i]) for i in range(n)}
        raw_pkeys.discard(None)
        player_map = ml_lem_ingest._resolve_provider_batch(conn, entity_type="player", provider=provider, keys=raw_pkeys)

        for i in range(n):
            rows_read += 1
            raw_pid = ml_lem_ingest._clean_opt_key(cols["player_id"][i])
            if not raw_pid:
                raise ml_lem_ingest.LemAdmissionError(f"Atomic A2 row {rows_read} missing player_id")
            if str(cols["schema_version"][i]).strip() != ml_lem_ingest.EXPECTED_SCHEMA_VERSION:
                raise ml_lem_ingest.LemAdmissionError(f"Atomic A2 row {rows_read} wrong schema_version")
            eb_val = float(cols["atomic_lem_vaep_eb_per_100"][i])
            a2_val = float(cols["A2"][i])
            if abs(a2_val - eb_val) > 1e-9:
                raise ml_lem_ingest.LemAdmissionError(
                    f"Atomic A2 invariant mismatch for player {raw_pid}: A2={a2_val} != atomic_lem_vaep_eb_per_100={eb_val}"
                )
            pid = player_map.get(raw_pid)
            if pid is None:
                res_ex = conn.execute(
                    """INSERT INTO ml_shadow.ingestion_exclusions (
                         release_id, artifact_name, source_key, exclusion_reason,
                         raw_entity_kind, raw_entity_key, source_artifact_sha256
                       ) VALUES (%s, %s, %s, 'UNRESOLVED_PLAYER_ID', 'player', %s, %s)
                       ON CONFLICT (release_id, artifact_name, source_key, exclusion_reason, raw_entity_kind, raw_entity_key)
                       DO NOTHING RETURNING exclusion_id""",
                    (rid, artifact_name, f"{cols['split'][i]}:{raw_pid}", raw_pid, artifact_sha),
                ).fetchone()
                if res_ex is not None:
                    exclusions += 1
                continue

            res = conn.execute(
                """INSERT INTO ml_shadow.player_contributions (
                     release_id, snapshot_id, player_id, club_spell_id, role_group, metric_id,
                     eligible_actions, eligible_minutes, raw_value, shrunken_value, posterior_se,
                     unit, denominator_kind, estimated_opportunity, conditional_execution_residual,
                     competition_scope, fixture_set_sha256, is_strict_asof, evidence_status
                   ) VALUES (
                     %s, %s, %s, %s, %s, 'atomic_receiving_contribution',
                     %s, NULL, %s, %s, NULL,
                     'per_100_actions', 'spadl_actions', NULL, NULL,
                     %s, %s, false, 'descriptive_research_only'
                   )
                   ON CONFLICT (release_id, snapshot_id, player_id, club_spell_id, role_group, metric_id)
                   DO NOTHING RETURNING player_id""",
                (
                    rid,
                    sid,
                    pid,
                    f"split:{cols['split'][i]}",
                    str(cols["position_group"][i] or "unknown").strip(),
                    int(cols["n_spadl_actions"][i]),
                    float(cols["atomic_lem_vaep_raw_per_100"][i]),
                    eb_val,
                    competition_scope,
                    artifact_sha,
                ),
            ).fetchone()
            if res is not None:
                rows_inserted += 1

    return {"rows_read": rows_read, "rows_inserted": rows_inserted, "exclusions_logged": exclusions}


# ---------------------------------------------------------------------------
# 3. Family A & B Representations + Leave-Player-Out Subtraction (Astra §13.4)
# ---------------------------------------------------------------------------


def compute_smoothed_representation_from_sufficient_stats(
    *,
    n_actions: float,
    occ_counts: Sequence[float],
    choice_sums: Sequence[float],
    exec_sums: Sequence[float],
) -> dict[str, Any] | None:
    """Apply exact Vega-LEM v5.1 smoothing formulas (`verify51.py:44-49`).

    Returns `None` when `n_actions <= 0` (never fabricates or substitutes a missing club profile).
    """
    n = float(n_actions)
    if n <= 0.0:
        return None
    occ = np.asarray(occ_counts, dtype=np.float64)
    choice = np.asarray(choice_sums, dtype=np.float64)
    ex = np.asarray(exec_sums, dtype=np.float64)
    if occ.shape != (16,) or choice.shape != (8,) or ex.shape != (16,):
        raise ValueError("Expected sufficient stats shapes occ=(16,), choice=(8,), exec=(16,)")

    return {
        "n_actions_prior": int(round(n)),
        "occupancy_vec": (occ / (n + REP_OCC_PRIOR_N)).tolist(),
        "choice_vec": (choice / (n + REP_CHOICE_PRIOR_N)).tolist(),
        "state_prob_vec": ((occ + REP_STATE_PSEUDO) / (n + REP_STATE_PRIOR_N)).tolist(),
        "exec_vec": (ex / (occ + REP_EXEC_PRIOR_N)).tolist(),
    }


def compute_leave_player_out_club_profile(
    *,
    club_stats: Mapping[str, Any],
    player_contrib: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Subtract a candidate player's raw sufficient stats from destination `(club, role)` BEFORE smoothing.

    Returns `None` if subtracting the player leaves zero club actions (never substitutes player tactics).
    """
    n_rem = float(club_stats["n"])
    occ_rem = np.asarray(club_stats["occ_counts"], dtype=np.float64).copy()
    ch_rem = np.asarray(club_stats["choice_sums"], dtype=np.float64).copy()
    ex_rem = np.asarray(club_stats["exec_sums"], dtype=np.float64).copy()

    if player_contrib is not None:
        n_rem -= float(player_contrib["n"])
        occ_rem -= np.asarray(player_contrib["occ_counts"], dtype=np.float64)
        ch_rem -= np.asarray(player_contrib["choice_sums"], dtype=np.float64)
        ex_rem -= np.asarray(player_contrib["exec_sums"], dtype=np.float64)

    if n_rem <= 0.0:
        return None
    occ_rem = np.maximum(0.0, occ_rem)
    return compute_smoothed_representation_from_sufficient_stats(
        n_actions=n_rem,
        occ_counts=occ_rem,
        choice_sums=ch_rem,
        exec_sums=ex_rem,
    )


def ingest_representation_snapshots_parquet(
    conn,
    *,
    release_id: UUID | str,
    manifest: Mapping[str, Any],
    parquet_path: Path | str,
    contribution_sha256: bytes | str,
    expected_family: str,
    provider: str = "opta",
    batch_size: int = ml_lem_ingest.DEFAULT_BATCH_SIZE,
) -> dict[str, Any]:
    """Stream Family A or Family B representation Parquet into `ml_shadow.representation_snapshots`.

    Enforces strict family separation, chronological cutoffs (`latest_source_event_utc <= as_of_utc`,
    `role_as_of <= as_of_date`, fit cutoffs `< as_of_date`), and anti-backdating for Family B.
    """
    if expected_family not in ("A", "B"):
        raise ml_lem_ingest.LemAdmissionError(f"Invalid expected_family {expected_family!r}")
    rid = ml_registry.parse_uuid(release_id, field_name="release_id")
    ml_registry.verify_release_permitted(conn, rid, "historical_asof")
    contrib_sha = ml_registry.parse_sha256(contribution_sha256, field_name="contribution_sha256")

    if str(manifest.get("family", "")).strip() != expected_family:
        raise ml_lem_ingest.LemAdmissionError(
            f"Manifest family {manifest.get('family')!r} != expected_family {expected_family!r}"
        )

    meta = ml_lem_ingest.validate_v51_manifest(
        manifest,
        parquet_path,
        required_columns=REP_REQUIRED_COLUMNS,
        require_chronological=True,
    )
    artifact_sha = meta["sha256"]
    artifact_name = meta["artifact_name"]

    rows_read = 0
    rows_inserted = 0
    exclusions = 0

    for cols in ml_lem_ingest.iter_parquet_column_batches(parquet_path, REP_REQUIRED_COLUMNS, batch_size=batch_size):
        n = len(cols["entity_id"])
        raw_players: set[str] = set()
        raw_teams: set[str] = set()
        for i in range(n):
            ek = ml_lem_ingest._clean_opt_key(cols["entity_id"][i])
            if not ek:
                continue
            et = str(cols["entity_type"][i]).strip()
            if et == "player":
                raw_players.add(ek)
            elif et == "club_role":
                raw_teams.add(ek)

        player_map = ml_lem_ingest._resolve_provider_batch(conn, entity_type="player", provider=provider, keys=raw_players)
        team_map = ml_lem_ingest._resolve_provider_batch(conn, entity_type="team", provider=provider, keys=raw_teams)

        for i in range(n):
            rows_read += 1
            fam = str(cols["family"][i]).strip()
            if fam != expected_family:
                raise ml_lem_ingest.LemAdmissionError(
                    f"Row {rows_read} mixes family={fam!r} inside expected family={expected_family!r}"
                )
            if not bool(cols["is_strict_asof"][i]):
                raise ml_lem_ingest.LemAdmissionError(f"Row {rows_read} has is_strict_asof=False")

            as_of_dt = _parse_date(cols["as_of_date"][i])
            as_of_utc = _parse_utc(cols["as_of_utc"][i], field_name="as_of_utc")
            latest_ev = _parse_utc(cols["latest_source_event_utc"][i], field_name="latest_source_event_utc")
            role_as_of = _parse_date(cols["role_as_of"][i])
            enc_end = _parse_date(cols["encoder_train_end"][i])
            basis_end = _parse_date(cols["basis_fit_end"][i])
            base_end = _parse_date(cols["baseline_fit_end"][i])

            if as_of_dt is None or role_as_of is None:
                raise ml_lem_ingest.LemAdmissionError(f"Row {rows_read} missing as_of_date or role_as_of")
            if expected_family == "B" and as_of_dt < FAMILY_B_MIN_DATE:
                raise ml_lem_ingest.LemAdmissionError(
                    f"Refusing to backdate Family B snapshot to {as_of_dt} (< {FAMILY_B_MIN_DATE})"
                )
            if latest_ev > as_of_utc:
                raise ml_lem_ingest.LemAdmissionError(
                    f"Row {rows_read} future event leak: {latest_ev.isoformat()} > {as_of_utc.isoformat()}"
                )
            if role_as_of > as_of_dt:
                raise ml_lem_ingest.LemAdmissionError(f"Row {rows_read} role_as_of {role_as_of} > as_of_date {as_of_dt}")
            for label, cut in (("encoder_train_end", enc_end), ("basis_fit_end", basis_end), ("baseline_fit_end", base_end)):
                if cut is not None and not (cut < as_of_dt):
                    raise ml_lem_ingest.LemAdmissionError(f"Row {rows_read} {label} ({cut}) >= as_of_date ({as_of_dt})")

            et = str(cols["entity_type"][i]).strip()
            raw_eid = ml_lem_ingest._clean_opt_key(cols["entity_id"][i])
            if et not in ("player", "club_role") or not raw_eid:
                raise ml_lem_ingest.LemAdmissionError(f"Row {rows_read} invalid entity_type={et!r} / entity_id={raw_eid!r}")

            internal_eid = player_map.get(raw_eid) if et == "player" else team_map.get(raw_eid)
            if internal_eid is None:
                res_ex = conn.execute(
                    """INSERT INTO ml_shadow.ingestion_exclusions (
                         release_id, artifact_name, source_key, exclusion_reason,
                         raw_entity_kind, raw_entity_key, source_artifact_sha256
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (release_id, artifact_name, source_key, exclusion_reason, raw_entity_kind, raw_entity_key)
                       DO NOTHING RETURNING exclusion_id""",
                    (
                        rid,
                        artifact_name,
                        f"{as_of_dt.isoformat()}:{et}:{raw_eid}:{cols['role_group'][i]}",
                        "UNRESOLVED_PLAYER_ID" if et == "player" else "UNRESOLVED_TEAM_ID",
                        "player" if et == "player" else "team",
                        raw_eid,
                        artifact_sha,
                    ),
                ).fetchone()
                if res_ex is not None:
                    exclusions += 1
                continue

            occ_vec = [float(cols[c][i]) for c in OCC_COLS]
            choice_vec = [float(cols[c][i]) for c in CHOICE_COLS]
            state_vec = [float(cols[c][i]) for c in STATE_COLS]
            exec_vec = [float(cols[c][i]) for c in EXEC_COLS]

            res = conn.execute(
                """INSERT INTO ml_shadow.representation_snapshots (
                     release_id, family, as_of_utc, entity_type, entity_id, role_group,
                     occupancy_vec, choice_vec, state_prob_vec, exec_vec,
                     exec_per_100, n_actions_prior, posterior_se_bound, coverage_status,
                     role_vintage, encoder_version, encoder_train_end, basis_fit_end,
                     baseline_fit_end, latest_source_event_utc, artifact_sha256, contribution_sha256
                   ) VALUES (
                     %s, %s, %s, %s, %s, %s,
                     %s, %s, %s, %s,
                     %s, %s, %s, %s,
                     %s, %s, %s, %s,
                     %s, %s, %s, %s
                   )
                   ON CONFLICT (release_id, family, as_of_utc, entity_type, entity_id, role_group)
                   DO NOTHING RETURNING entity_id""",
                (
                    rid,
                    expected_family,
                    as_of_utc,
                    et,
                    internal_eid,
                    str(cols["role_group"][i]).strip(),
                    occ_vec,
                    choice_vec,
                    state_vec,
                    exec_vec,
                    float(cols["exec_per_100"][i]),
                    int(cols["n_actions_prior"][i]),
                    float(cols["posterior_se_bound"][i]),
                    str(cols["coverage_status"][i]).strip(),
                    role_as_of,
                    str(cols["encoder_version"][i]).strip(),
                    enc_end,
                    basis_end,
                    base_end,
                    latest_ev,
                    artifact_sha,
                    contrib_sha,
                ),
            ).fetchone()
            if res is not None:
                rows_inserted += 1

    return {"rows_read": rows_read, "rows_inserted": rows_inserted, "exclusions_logged": exclusions}
