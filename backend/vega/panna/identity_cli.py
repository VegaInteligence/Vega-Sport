"""Operator & agent CLI helpers for `ops.identity_review`, historical club/player names,
retired provider `old_id`s, verified anchor replacement, and link quarantine (PN-104..PN-105).

All mutations execute atomically inside a single transaction, validate inputs and ownership
fail-closed before writing, follow strict universal lock order:
  1. `core.teams` / `core.players` / `core.matches` / `core.competitions` (`FOR NO KEY UPDATE`)
     + `core.entity_names`, `core.player_native_aliases`, `core.provider_ids`
  2. `ops.provider_links` (ascending `(entity_id, provider, provider_key)`)
  3. `ops.reep_links` (ascending `(entity_id, target_provider, target_key)`)
  4. `ops.identity_review`
  5. `ops.resource_versions`
Operator-authored names are stored with `source = 'other'` so daily `curated.py` syncs
(`source = 'vega'`) never overwrite or delete manual player or club aliases.
"""

from datetime import date, datetime
import re
from typing import Iterable

import psycopg
from psycopg import sql

from ..sources import normalize
from .reconcile import _parse_review_context

_VALID_REVIEW_ENTITY_TYPES = ("team", "player", "match", "competition")
_VALID_ALIAS_ENTITY_TYPES = ("team", "player")
_VALID_NAME_KINDS = ("official", "short", "alias", "historical", "source_spelling")
_VALID_REVIEW_STATUSES = ("pending", "linked", "created", "ignored", "all")
_VALID_ACTIONS = ("link", "create", "ignore")
_RE_SNAKE_REASON = re.compile(r"^[a-z_]{1,40}$")
_OPERATOR_NAME_SOURCE = "other"


def _valid_providers(conn) -> set[str]:
    row = conn.execute("SELECT enum_range(NULL::core.provider)::text[]").fetchone()
    return set(row[0] or ()) if row else set()


def _parse_iso_date(value: str | date | datetime | None, label: str) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise ValueError(f"Invalid {label} date (expected YYYY-MM-DD): {value!r}") from exc


def _validate_date_range(valid_from: date | None, valid_to: date | None) -> None:
    if valid_from is not None and valid_to is not None and valid_to < valid_from:
        raise ValueError(f"valid_to ({valid_to}) must be >= valid_from ({valid_from})")


def _parse_provider_key(spec: str, valid_providers: set[str]) -> tuple[str, str]:
    raw = (spec or "").strip()
    prov, sep, key = raw.partition(":")
    prov = prov.strip()
    key = key.strip()
    if not sep or not prov or not key:
        raise ValueError(f"Expected '<provider>:<key>', got {spec!r}")
    if prov not in valid_providers:
        raise ValueError(f"Unknown core.provider {prov!r} in {spec!r}")
    return prov, key


def _dedupe_preserve(items: Iterable) -> list:
    out = []
    seen = set()
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _resolve_active_root(
    conn,
    entity_type: str,
    entity_id: int,
    *,
    lock: bool = False,
) -> tuple[int, str, bool]:
    """Return `(active_id, current_name, was_merged)` for a team/player, or verify existence for match/competition."""
    if not isinstance(entity_id, int) or isinstance(entity_id, bool) or entity_id <= 0:
        raise ValueError(f"target_id must be a positive integer, got {entity_id!r}")
    lock_clause = sql.SQL(" FOR NO KEY UPDATE") if lock else sql.SQL("")
    if entity_type in ("team", "player"):
        tbl = "teams" if entity_type == "team" else "players"
        seen: set[int] = set()
        cur = entity_id
        was_merged = False
        while cur not in seen:
            seen.add(cur)
            row = conn.execute(
                sql.SQL("SELECT name, merged_into FROM core.{t} WHERE id = %s").format(t=sql.Identifier(tbl))
                + lock_clause,
                (cur,),
            ).fetchone()
            if row is None:
                raise ValueError(f"{entity_type} id={entity_id} (hop {cur}) does not exist")
            name, merged_into = row
            if merged_into is None:
                return cur, name, was_merged
            was_merged = True
            cur = merged_into
        raise ValueError(f"Cycle detected in core.{tbl}.merged_into starting at id={entity_id}")
    if entity_type == "match":
        row = conn.execute(sql.SQL("SELECT id FROM core.matches WHERE id = %s") + lock_clause, (entity_id,)).fetchone()
        if row is None:
            raise ValueError(f"match id={entity_id} does not exist")
        return entity_id, f"match:{entity_id}", False
    if entity_type == "competition":
        row = conn.execute(
            sql.SQL("SELECT name FROM core.competitions WHERE id = %s") + lock_clause, (entity_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"competition id={entity_id} does not exist")
        return entity_id, row[0], False
    raise ValueError(f"Unsupported entity_type: {entity_type!r}")


def _check_entity_name_conflict(
    conn,
    entity_type: str,
    entity_id: int,
    name: str,
    kind: str,
    valid_from: date | None,
    valid_to: date | None,
) -> tuple[str, str, date | None, date | None]:
    """Validate name, normalized form, and merged date-range bounds against any existing row (P1-4)."""
    clean = (name or "").strip()
    if not clean:
        raise ValueError("Entity name must be non-empty")
    norm = normalize(clean)
    if not norm or norm != norm.lower():
        raise ValueError(f"Entity name {name!r} has empty normalized form")
    if kind not in _VALID_NAME_KINDS:
        raise ValueError(f"Invalid core.name_kind {kind!r}; expected one of {_VALID_NAME_KINDS}")
    _validate_date_range(valid_from, valid_to)
    ex = conn.execute(
        """SELECT kind::text, valid_from, valid_to
           FROM core.entity_names
           WHERE entity_type = %s AND entity_id = %s AND normalized = %s""",
        (entity_type, entity_id, norm),
    ).fetchone()
    if ex is None:
        return clean, kind, valid_from, valid_to
    ex_kind, ex_vf, ex_vt = ex
    eff_kind = kind if (ex_kind == "source_spelling" or kind == "historical") else ex_kind
    eff_vf = valid_from if valid_from is not None else ex_vf
    eff_vt = valid_to if valid_to is not None else ex_vt
    _validate_date_range(eff_vf, eff_vt)
    return clean, eff_kind, eff_vf, eff_vt


def _upsert_entity_name(
    conn,
    entity_type: str,
    entity_id: int,
    name: str,
    kind: str,
    *,
    valid_from: date | None = None,
    valid_to: date | None = None,
    source: str = _OPERATOR_NAME_SOURCE,
) -> tuple[bool, str, date | None, date | None]:
    clean, eff_kind, eff_vf, eff_vt = _check_entity_name_conflict(
        conn, entity_type, entity_id, name, kind, valid_from, valid_to
    )
    norm = normalize(clean)
    rc = conn.execute(
        """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, valid_from, valid_to, source)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (entity_type, entity_id, normalized) DO UPDATE
           SET name = EXCLUDED.name,
               kind = CASE
                 WHEN core.entity_names.kind = 'source_spelling' OR EXCLUDED.kind = 'historical' THEN EXCLUDED.kind
                 ELSE core.entity_names.kind
               END,
               valid_from = coalesce(EXCLUDED.valid_from, core.entity_names.valid_from),
               valid_to = coalesce(EXCLUDED.valid_to, core.entity_names.valid_to),
               source = CASE
                 WHEN core.entity_names.kind = 'source_spelling' THEN EXCLUDED.source
                 ELSE core.entity_names.source
               END,
               updated_at = now()
           WHERE core.entity_names.name IS DISTINCT FROM EXCLUDED.name
              OR core.entity_names.kind IS DISTINCT FROM (
                   CASE
                     WHEN core.entity_names.kind = 'source_spelling' OR EXCLUDED.kind = 'historical' THEN EXCLUDED.kind
                     ELSE core.entity_names.kind
                   END
                 )
              OR core.entity_names.valid_from IS DISTINCT FROM coalesce(EXCLUDED.valid_from, core.entity_names.valid_from)
              OR core.entity_names.valid_to IS DISTINCT FROM coalesce(EXCLUDED.valid_to, core.entity_names.valid_to)""",
        (entity_type, entity_id, clean, norm, kind, valid_from, valid_to, source),
    ).rowcount
    return bool(rc), eff_kind, eff_vf, eff_vt


def _bump_resource_version(conn, resource_kind: str, resource_id: int) -> None:
    conn.execute(
        """INSERT INTO ops.resource_versions(resource_kind, resource_id)
           VALUES (%s, %s)
           ON CONFLICT (resource_kind, resource_id) DO UPDATE
           SET version = ops.resource_versions.version + 1, updated_at = now()""",
        (resource_kind, resource_id),
    )


def _has_reep_links_table(conn) -> bool:
    return bool(conn.execute("SELECT to_regclass('ops.reep_links') IS NOT NULL").fetchone()[0])


def _has_player_native_aliases_table(conn) -> bool:
    return bool(conn.execute("SELECT to_regclass('core.player_native_aliases') IS NOT NULL").fetchone()[0])


def _ensure_player_native_alias(conn, active_id: int, had_cur_pitchapi: bool) -> None:
    """Preserve previously published native `p_v<id>` handle before promoting a PitchAPI key (P1-2)."""
    if not had_cur_pitchapi and _has_player_native_aliases_table(conn):
        conn.execute(
            "INSERT INTO core.player_native_aliases(player_id) VALUES (%s) ON CONFLICT DO NOTHING",
            (active_id,),
        )


def _apply_ops_links_phases(
    conn,
    entity_type: str,
    active_id: int,
    *,
    rebind_ops: list[tuple[str, str, int | None, bool, str]],
    quarantine_ops: list[tuple[str, str, str]],
) -> tuple[int, int]:
    """Apply all `ops.provider_links` updates FIRST, then all `ops.reep_links` updates (strict universal lock order P1-1).

    `rebind_ops`: list of `(provider, key, new_entity_id_or_None, is_current, reason)`
    `quarantine_ops`: list of `(provider, key, quarantine_reason)`
    Never un-quarantines existing `'quarantined'` rows.
    Returns `(reep_superseded_count, reep_quarantined_count)`.
    """
    for _prov, _key, _eid, _cur, rsn in rebind_ops:
        if not _RE_SNAKE_REASON.fullmatch(rsn):
            raise ValueError(f"Invalid ops.reep_links status_reason: {rsn!r}")
    for _prov, _key, rsn in quarantine_ops:
        if not _RE_SNAKE_REASON.fullmatch(rsn):
            raise ValueError(f"Invalid quarantine_reason: {rsn!r}")

    # Phase 2: ALL ops.provider_links locks & updates in one unified ascending (provider, key) pass (R2-P2-2)
    pl_rebind_map: dict[tuple[str, str], int] = {}
    rebind_map: dict[tuple[str, str], tuple[int | None, bool, str]] = {}
    for prov, key, new_eid, is_cur, reason in rebind_ops:
        rebind_map[(prov, key)] = (new_eid, is_cur, reason)
        if new_eid is not None:
            pl_rebind_map[(prov, key)] = new_eid

    q_map: dict[tuple[str, str], str] = {}
    for prov, key, q_reason in quarantine_ops:
        if (prov, key) in q_map and q_map[(prov, key)] != q_reason:
            raise ValueError(f"Conflicting quarantine_reason for ({prov}, {key})")
        q_map[(prov, key)] = q_reason

    for prov, key in sorted(set(pl_rebind_map) | set(q_map)):
        if (prov, key) in q_map:
            q_reason = q_map[(prov, key)]
            conn.execute(
                """INSERT INTO ops.provider_links(
                     entity_type, provider, provider_key, entity_id, rule, evidence,
                     quarantined_at, quarantine_reason)
                   VALUES (%s, %s, %s, %s, 'manual_quarantine', 0, now(), %s)
                   ON CONFLICT (entity_type, provider, provider_key) DO UPDATE
                   SET quarantined_at = coalesce(ops.provider_links.quarantined_at, now()),
                       quarantine_reason = EXCLUDED.quarantine_reason""",
                (entity_type, prov, key, active_id, q_reason),
            )
        else:
            new_eid = pl_rebind_map[(prov, key)]
            conn.execute(
                """UPDATE ops.provider_links
                   SET entity_id = %s
                   WHERE entity_type = %s AND provider = %s AND provider_key = %s
                     AND rule = 'reep_bridge' AND quarantined_at IS NULL
                     AND entity_id IS DISTINCT FROM %s""",
                (new_eid, entity_type, prov, key, new_eid),
            )

    # Phase 3: ALL ops.reep_links locks & updates in one unified ascending (target_provider, target_key) pass (R2-P2-2)
    if not _has_reep_links_table(conn):
        return 0, 0

    reep_superseded = 0
    reep_quarantined = 0

    for prov, key in sorted(set(rebind_map) | set(q_map)):
        if (prov, key) in q_map:
            # Transition directly to quarantined without double-counting as superseded (R2-P2-2)
            q_reason = q_map[(prov, key)]
            q_new_eid = rebind_map[(prov, key)][0] if (prov, key) in rebind_map else None
            if q_new_eid is not None:
                rc = conn.execute(
                    """UPDATE ops.reep_links
                       SET entity_id = %s,
                           status = 'quarantined',
                           status_reason = %s,
                           updated_at = now()
                       WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                    (q_new_eid, q_reason, entity_type, prov, key),
                ).rowcount
            else:
                rc = conn.execute(
                    """UPDATE ops.reep_links
                       SET status = 'quarantined',
                           status_reason = %s,
                           updated_at = now()
                       WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                    (q_reason, entity_type, prov, key),
                ).rowcount
            reep_quarantined += int(rc or 0)
            continue

        new_eid, is_cur, reason = rebind_map[(prov, key)]
        row = conn.execute(
            """SELECT entity_id, status
               FROM ops.reep_links
               WHERE entity_type = %s AND target_provider = %s AND target_key = %s
               FOR UPDATE""",
            (entity_type, prov, key),
        ).fetchone()
        if row is None:
            continue
        cur_eid, cur_status = row
        if cur_status == "quarantined":
            continue
        if new_eid is None or not is_cur:
            if cur_status == "active" or (new_eid is not None and cur_eid != new_eid):
                rc = conn.execute(
                    """UPDATE ops.reep_links
                       SET entity_id = %s,
                           status = 'superseded',
                           status_reason = %s,
                           updated_at = now()
                       WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                    (cur_eid if new_eid is None else new_eid, reason, entity_type, prov, key),
                ).rowcount
                if cur_status == "active":
                    reep_superseded += int(rc or 0)
        else:
            # Moving an active/superseded link to new_eid with is_current=True:
            # supersede any stale active link on new_eid for the same provider whose key is no longer current.
            other_active = conn.execute(
                """SELECT target_key
                   FROM ops.reep_links
                   WHERE entity_type = %s AND target_provider = %s AND entity_id = %s
                     AND status = 'active' AND target_key <> %s
                   ORDER BY target_key
                   FOR UPDATE""",
                (entity_type, prov, new_eid, key),
            ).fetchall()
            has_other_current_active = False
            for (ok_key,) in other_active:
                still_cur = conn.execute(
                    """SELECT 1 FROM core.provider_ids
                       WHERE entity_type = %s AND provider = %s AND provider_key = %s
                         AND entity_id = %s AND is_current""",
                    (entity_type, prov, ok_key, new_eid),
                ).fetchone()
                if still_cur:
                    has_other_current_active = True
                else:
                    rc = conn.execute(
                        """UPDATE ops.reep_links
                           SET status = 'superseded', status_reason = 'manual_key_retired', updated_at = now()
                           WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                        (entity_type, prov, ok_key),
                    ).rowcount
                    reep_superseded += int(rc or 0)
            if has_other_current_active:
                rc = conn.execute(
                    """UPDATE ops.reep_links
                       SET entity_id = %s, status = 'superseded', status_reason = %s, updated_at = now()
                       WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                    (new_eid, reason, entity_type, prov, key),
                ).rowcount
                if cur_status == "active":
                    reep_superseded += int(rc or 0)
            else:
                conn.execute(
                    """UPDATE ops.reep_links
                       SET entity_id = %s, updated_at = now()
                       WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                    (new_eid, entity_type, prov, key),
                )

    return reep_superseded, reep_quarantined


def list_identity_reviews(
    conn,
    *,
    entity_type: str | None = None,
    provider: str | None = None,
    reason: str | None = None,
    status: str = "pending",
    limit: int = 200,
) -> dict:
    """List `ops.identity_review` buffer items with filters and enriched candidate metadata (PN-104)."""
    if entity_type is not None and entity_type not in _VALID_REVIEW_ENTITY_TYPES:
        raise ValueError(f"Invalid entity_type {entity_type!r}; expected one of {_VALID_REVIEW_ENTITY_TYPES}")
    if status not in _VALID_REVIEW_STATUSES:
        raise ValueError(f"Invalid status {status!r}; expected one of {_VALID_REVIEW_STATUSES}")
    if limit <= 0 or limit > 1000:
        raise ValueError(f"limit must be between 1 and 1000, got {limit}")
    if provider is not None:
        valid_provs = _valid_providers(conn)
        if provider not in valid_provs:
            raise ValueError(f"Unknown core.provider {provider!r}")

    clauses = []
    params: list = []
    if status != "all":
        clauses.append("status = %s")
        params.append(status)
    if entity_type is not None:
        clauses.append("entity_type = %s")
        params.append(entity_type)
    if provider is not None:
        clauses.append("provider = %s")
        params.append(provider)
    if reason is not None:
        r_clean = reason.strip()
        if r_clean.endswith("*"):
            prefix = r_clean[:-1].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append("reason LIKE %s ESCAPE '\\'")
            params.append(prefix + "%")
        else:
            clauses.append("reason = %s")
            params.append(r_clean)

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    total_matching = int(
        conn.execute(f"SELECT count(*) FROM ops.identity_review {where_sql}", params).fetchone()[0] or 0
    )
    rows = conn.execute(
        f"""SELECT id, entity_type::text, provider::text, provider_key, provider_name,
                   candidate_entity_ids, reason, context, status, resolved_entity_id,
                   resolved_by, resolved_at, created_at
            FROM ops.identity_review
            {where_sql}
            ORDER BY id
            LIMIT %s""",
        [*params, limit],
    ).fetchall()

    team_cand_ids = sorted({cid for r in rows if r[1] == "team" for cid in (r[5] or ())})
    player_cand_ids = sorted({cid for r in rows if r[1] == "player" for cid in (r[5] or ())})

    team_details: dict[int, dict] = {}
    if team_cand_ids:
        for tid, name, country, is_nat, merged in conn.execute(
            "SELECT id, name, country_code, coalesce(is_national, false), merged_into FROM core.teams WHERE id = ANY(%s)",
            (team_cand_ids,),
        ):
            team_details[tid] = {
                "id": tid, "name": name, "country_code": country, "is_national": is_nat,
                "merged_into": merged, "provider_ids": [], "entity_names": [], "matches": 0,
            }
        for tid, prov, pk, is_cur in conn.execute(
            """SELECT entity_id, provider::text, provider_key, is_current
               FROM core.provider_ids
               WHERE entity_type = 'team' AND entity_id = ANY(%s)
               ORDER BY entity_id, provider, is_current DESC, provider_key""",
            (team_cand_ids,),
        ):
            if tid in team_details:
                team_details[tid]["provider_ids"].append(f"{prov}:{pk}" + ("" if is_cur else "(old)"))
        for tid, ename in conn.execute(
            "SELECT entity_id, name FROM core.entity_names WHERE entity_type = 'team' AND entity_id = ANY(%s) ORDER BY entity_id, kind, name",
            (team_cand_ids,),
        ):
            if tid in team_details:
                team_details[tid]["entity_names"].append(ename)
        for tid, cnt in conn.execute(
            """SELECT team_id, count(*) FROM (
                 SELECT home_team_id AS team_id FROM core.matches WHERE home_team_id = ANY(%s)
                 UNION ALL
                 SELECT away_team_id AS team_id FROM core.matches WHERE away_team_id = ANY(%s)
               ) t GROUP BY 1""",
            (team_cand_ids, team_cand_ids),
        ):
            if tid in team_details:
                team_details[tid]["matches"] = int(cnt)

    player_details: dict[int, dict] = {}
    if player_cand_ids:
        for pid, name, dob, country, merged in conn.execute(
            "SELECT id, name, birth_date, country_code, merged_into FROM core.players WHERE id = ANY(%s)",
            (player_cand_ids,),
        ):
            player_details[pid] = {
                "id": pid, "name": name, "birth_date": dob.isoformat() if dob else None,
                "country_code": country, "merged_into": merged,
                "provider_ids": [], "entity_names": [], "matches": 0,
            }
        for pid, prov, pk, is_cur in conn.execute(
            """SELECT entity_id, provider::text, provider_key, is_current
               FROM core.provider_ids
               WHERE entity_type = 'player' AND entity_id = ANY(%s)
               ORDER BY entity_id, provider, is_current DESC, provider_key""",
            (player_cand_ids,),
        ):
            if pid in player_details:
                player_details[pid]["provider_ids"].append(f"{prov}:{pk}" + ("" if is_cur else "(old)"))
        for pid, ename in conn.execute(
            "SELECT entity_id, name FROM core.entity_names WHERE entity_type = 'player' AND entity_id = ANY(%s) ORDER BY entity_id, kind, name",
            (player_cand_ids,),
        ):
            if pid in player_details:
                player_details[pid]["entity_names"].append(ename)
        for pid, cnt in conn.execute(
            "SELECT player_id, count(*) FROM core.player_match_stats WHERE player_id = ANY(%s) GROUP BY 1",
            (player_cand_ids,),
        ):
            if pid in player_details:
                player_details[pid]["matches"] = int(cnt)

    items = []
    for r in rows:
        rid, et, prov, pkey, pname, cands, rsn, ctx, st, res_id, res_by, res_at, created_at = r
        c_list = list(cands or ())
        if et == "team":
            c_details = [team_details[cid] for cid in c_list if cid in team_details]
        elif et == "player":
            c_details = [player_details[cid] for cid in c_list if cid in player_details]
        else:
            c_details = []
        items.append({
            "id": rid,
            "entity_type": et,
            "provider": prov,
            "provider_key": pkey,
            "provider_name": pname,
            "candidates": c_list,
            "candidate_details": c_details,
            "reason": rsn,
            "context": ctx,
            "status": st,
            "resolved_entity_id": res_id,
            "resolved_by": res_by,
            "resolved_at": res_at.isoformat() if res_at else None,
            "created_at": created_at.isoformat() if created_at else None,
        })

    return {
        "status": "ok",
        "filters": {
            "entity_type": entity_type,
            "provider": provider,
            "reason": reason,
            "status": status,
            "limit": limit,
        },
        "total_matching": total_matching,
        "returned": len(items),
        "reviews": items,
    }


def resolve_identity_review(
    conn,
    *,
    review_id: int | None = None,
    entity_type: str | None = None,
    provider: str | None = None,
    provider_key: str | None = None,
    action: str,
    target_id: int | None = None,
    record_historical_name: bool = False,
    valid_from: str | date | datetime | None = None,
    valid_to: str | date | datetime | None = None,
    retire_old_key: bool = False,
    resolved_by: str = "manual",
    force: bool = False,
    dry_run: bool = False,
) -> dict:
    """Atomically adjudicate and materialize one `ops.identity_review` item in universal lock order (PN-104)."""
    if action not in _VALID_ACTIONS:
        raise ValueError(f"Invalid action {action!r}; expected one of {_VALID_ACTIONS}")
    if review_id is None and not (entity_type and provider and provider_key):
        raise ValueError("Provide --review-id OR all of --entity-type, --provider, --provider-key")
    if review_id is not None and (entity_type or provider or provider_key):
        raise ValueError("Specify either --review-id OR (--entity-type, --provider, --provider-key), not both")
    if entity_type is not None and entity_type not in _VALID_REVIEW_ENTITY_TYPES:
        raise ValueError(f"Invalid entity_type {entity_type!r}; expected one of {_VALID_REVIEW_ENTITY_TYPES}")
    if action == "link" and (target_id is None or isinstance(target_id, bool) or target_id <= 0):
        raise ValueError("--action link requires a positive --target-id")
    if action != "link" and target_id is not None:
        raise ValueError(f"--target-id is only valid with --action link, not --action {action}")
    if record_historical_name and action != "link":
        raise ValueError("--record-historical-name is only valid with --action link")
    if retire_old_key and action != "link":
        raise ValueError("--retire-old-key is only valid with --action link")
    vf = _parse_iso_date(valid_from, "valid_from")
    vt = _parse_iso_date(valid_to, "valid_to")
    _validate_date_range(vf, vt)
    if (vf is not None or vt is not None) and not record_historical_name:
        raise ValueError("--valid-from / --valid-to require --record-historical-name")

    if provider is not None and provider not in _valid_providers(conn):
        raise ValueError(f"Unknown core.provider {provider!r}")

    def _fetch_review(*, lock: bool) -> tuple:
        lock_sql = " FOR UPDATE" if lock else ""
        if review_id is not None:
            row = conn.execute(
                f"""SELECT id, entity_type::text, provider::text, provider_key, provider_name,
                           context, status, resolved_entity_id
                    FROM ops.identity_review
                    WHERE id = %s{lock_sql}""",
                (review_id,),
            ).fetchone()
        else:
            row = conn.execute(
                f"""SELECT id, entity_type::text, provider::text, provider_key, provider_name,
                           context, status, resolved_entity_id
                    FROM ops.identity_review
                    WHERE entity_type = %s AND provider = %s AND provider_key = %s{lock_sql}""",
                (entity_type, provider, provider_key),
            ).fetchone()
        if row is None:
            raise ValueError("Matching ops.identity_review row not found")
        return row

    def _lock_and_verify_review(expected_rid: int, expected_et: str, expected_prov: str, expected_pkey: str) -> None:
        """Phase 4: Lock ops.identity_review AFTER Phases 1-3 and re-check status/key (R2-P2-1)."""
        locked = _fetch_review(lock=True)
        l_rid, l_et, l_prov, l_pkey, _l_pname, _l_ctx, l_status, l_resolved_id = locked
        if (l_rid, l_et, l_prov, l_pkey) != (expected_rid, expected_et, expected_prov, expected_pkey):
            raise ValueError(f"Concurrent identity change on review id={expected_rid}")
        if l_status != "pending" and not force:
            raise ValueError(
                f"Review id={l_rid} already has status={l_status!r} (resolved_entity_id={l_resolved_id}); pass --force to override"
            )

    def _run_body() -> dict:
        # Read unlocked upfront for fast-fail & dry-run parity; ops.identity_review is locked strictly in Phase 4 (R2-P2-1)!
        rid, et, prov, pkey, pname, ctx, cur_status, cur_resolved_id = _fetch_review(lock=False)
        if cur_status != "pending" and not force:
            raise ValueError(
                f"Review id={rid} already has status={cur_status!r} (resolved_entity_id={cur_resolved_id}); pass --force to override"
            )

        if action == "ignore":
            if not dry_run:
                _lock_and_verify_review(rid, et, prov, pkey)
                conn.execute(
                    """UPDATE ops.identity_review
                       SET status = 'ignored', resolved_entity_id = NULL,
                           resolved_by = %s, resolved_at = now(), updated_at = now()
                       WHERE id = %s""",
                    (resolved_by, rid),
                )
            return {
                "status": "ok", "dry_run": dry_run, "review_id": rid,
                "entity_type": et, "provider": prov, "provider_key": pkey,
                "action": "ignore", "resolved_entity_id": None, "key_mode": "ignored",
            }

        if action == "create":
            if et not in ("team", "player"):
                raise ValueError(f"--action create is only supported for team/player reviews, not {et!r}")
            existing = conn.execute(
                "SELECT entity_id FROM core.provider_ids WHERE entity_type = %s AND provider = %s AND provider_key = %s",
                (et, prov, pkey),
            ).fetchone()
            if existing is not None:
                raise ValueError(
                    f"Key ({et}, {prov}, {pkey}) is already bound to entity_id={existing[0]}; use --action link instead"
                )
            country_code = None
            if et == "team":
                _, parsed_country = _parse_review_context(ctx)
                if parsed_country:
                    ok_c = conn.execute("SELECT 1 FROM core.countries WHERE code = %s", (parsed_country,)).fetchone()
                    if ok_c:
                        country_code = parsed_country
            new_id = None
            if not dry_run:
                # Phase 1: core.{teams|players} + core.provider_ids
                if et == "team":
                    new_id = conn.execute(
                        "INSERT INTO core.teams(name, country_code) VALUES (%s, %s) RETURNING id",
                        (pname, country_code),
                    ).fetchone()[0]
                else:
                    new_id = conn.execute(
                        "INSERT INTO core.players(name) VALUES (%s) RETURNING id",
                        (pname,),
                    ).fetchone()[0]
                conn.execute(
                    """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                       VALUES (%s, %s, %s, %s, true)""",
                    (et, prov, pkey, new_id),
                )
                # Phase 4: lock & update ops.identity_review (rolls back Phase 1 if concurrently modified)
                _lock_and_verify_review(rid, et, prov, pkey)
                conn.execute(
                    """UPDATE ops.identity_review
                       SET status = 'created', resolved_entity_id = %s, resolved_by = %s,
                           resolved_at = now(), updated_at = now()
                       WHERE id = %s""",
                    (new_id, resolved_by, rid),
                )
                # Phase 5: ops.resource_versions
                _bump_resource_version(conn, et, new_id)
            return {
                "status": "ok", "dry_run": dry_run, "review_id": rid,
                "entity_type": et, "provider": prov, "provider_key": pkey,
                "provider_name": pname, "country_code": country_code,
                "action": "create", "resolved_entity_id": new_id, "key_mode": "created_current",
            }

        # action == "link": Phase 1a — lock target core.* row FIRST (universal lock order)
        active_id, active_name, was_merged = _resolve_active_root(
            conn, et, int(target_id), lock=(not dry_run)
        )
        if record_historical_name:
            if et not in ("team", "player"):
                raise ValueError(f"--record-historical-name is only valid for team/player, not {et!r}")
            # Validate name & date-range conflicts upfront in BOTH dry_run and live (P1-4, P2-3)
            _check_entity_name_conflict(conn, et, active_id, pname, "historical", vf, vt)

        existing_row = conn.execute(
            """SELECT entity_id, is_current
               FROM core.provider_ids
               WHERE entity_type = %s AND provider = %s AND provider_key = %s""",
            (et, prov, pkey),
        ).fetchone()
        ex_eid = None
        ex_is_cur = False
        if existing_row is not None:
            ex_eid, ex_is_cur = existing_row
            if et in ("team", "player"):
                ex_root, _, _ = _resolve_active_root(conn, et, ex_eid, lock=False)
            else:
                ex_root = ex_eid
            if ex_root != active_id:
                raise ValueError(
                    f"Key ({et}, {prov}, {pkey}) is already owned by different entity_id={ex_root} (raw {ex_eid}); refusing hijack"
                )

        # Check active_id's current keys for this provider (before mutation)
        cur_keys = [
            r[0]
            for r in conn.execute(
                """SELECT provider_key
                   FROM core.provider_ids
                   WHERE entity_type = %s AND provider = %s AND entity_id = %s AND is_current
                   ORDER BY provider_key""",
                (et, prov, active_id),
            ).fetchall()
        ]
        other_cur_keys = [k for k in cur_keys if k != pkey]
        had_cur_pitchapi = bool(
            et == "player"
            and prov == "pitchapi"
            and conn.execute(
                """SELECT 1 FROM core.provider_ids
                   WHERE entity_type = 'player' AND provider = 'pitchapi'
                     AND entity_id = %s AND is_current""",
                (active_id,),
            ).fetchone()
        )

        # Determine exact key transition (handling merged-loser-owned keys cleanly — P1-3!)
        if existing_row is not None and ex_eid == active_id:
            if ex_is_cur:
                key_mode = "already_bound"
            elif retire_old_key or not other_cur_keys:
                key_mode = "promoted_current"
            else:
                key_mode = "already_bound"
        elif existing_row is not None and ex_eid != active_id:
            # Key was stranded on a merged loser -> always repoint onto active_id!
            if other_cur_keys:
                key_mode = "promoted_current" if retire_old_key else "repointed_retired"
            else:
                key_mode = "promoted_current"
        elif other_cur_keys:
            key_mode = "promoted_current" if retire_old_key else "retired_alias"
        else:
            key_mode = "linked_current"

        historical_recorded = False
        reep_superseded = 0
        retired_keys_out = other_cur_keys if (key_mode == "promoted_current" and other_cur_keys) else []

        if not dry_run:
            ops_rebind: list[tuple[str, str, int | None, bool, str]] = []

            # Complete ALL core.* writes BEFORE any ops.provider_links / ops.reep_links writes (P1-1)!
            if key_mode in ("promoted_current", "linked_current") and et == "player" and prov == "pitchapi":
                _ensure_player_native_alias(conn, active_id, had_cur_pitchapi)

            if key_mode == "promoted_current":
                for old_k in other_cur_keys:
                    conn.execute(
                        """UPDATE core.provider_ids
                           SET is_current = false, updated_at = now()
                           WHERE entity_type = %s AND provider = %s AND provider_key = %s AND entity_id = %s""",
                        (et, prov, old_k, active_id),
                    )
                    ops_rebind.append((prov, old_k, active_id, False, "manual_key_retired"))
                if existing_row is not None:
                    conn.execute(
                        """UPDATE core.provider_ids
                           SET entity_id = %s, is_current = true, updated_at = now()
                           WHERE entity_type = %s AND provider = %s AND provider_key = %s""",
                        (active_id, et, prov, pkey),
                    )
                    if ex_eid != active_id:
                        ops_rebind.append((prov, pkey, active_id, True, "key_rebound"))
                else:
                    conn.execute(
                        """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                           VALUES (%s, %s, %s, %s, true)""",
                        (et, prov, pkey, active_id),
                    )
            elif key_mode == "repointed_retired":
                conn.execute(
                    """UPDATE core.provider_ids
                       SET entity_id = %s, is_current = false, updated_at = now()
                       WHERE entity_type = %s AND provider = %s AND provider_key = %s""",
                    (active_id, et, prov, pkey),
                )
                ops_rebind.append((prov, pkey, active_id, False, "manual_key_retired"))
            elif key_mode in ("linked_current", "retired_alias"):
                conn.execute(
                    """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (et, prov, pkey, active_id, key_mode == "linked_current"),
                )

            if record_historical_name:
                historical_recorded, _, _, _ = _upsert_entity_name(
                    conn, et, active_id, pname, "historical", valid_from=vf, valid_to=vt, source=_OPERATOR_NAME_SOURCE
                )

            # Phases 2 & 3: ops.provider_links -> ops.reep_links in strict universal lock order
            if ops_rebind:
                reep_superseded, _ = _apply_ops_links_phases(
                    conn, et, active_id, rebind_ops=ops_rebind, quarantine_ops=[]
                )

            # Phase 4: lock & update ops.identity_review strictly AFTER Phases 1-3 (R2-P2-1)
            _lock_and_verify_review(rid, et, prov, pkey)
            conn.execute(
                """UPDATE ops.identity_review
                   SET status = 'linked', resolved_entity_id = %s, resolved_by = %s,
                       resolved_at = now(), updated_at = now()
                   WHERE id = %s""",
                (active_id, resolved_by, rid),
            )
            # Phase 5: ops.resource_versions
            if et in ("team", "player", "match"):
                _bump_resource_version(conn, et, active_id)
            elif et == "competition":
                _bump_resource_version(conn, "home", 1)

        return {
            "status": "ok",
            "dry_run": dry_run,
            "review_id": rid,
            "entity_type": et,
            "provider": prov,
            "provider_key": pkey,
            "action": "link",
            "resolved_entity_id": active_id,
            "active_name": active_name,
            "resolved_from_merged_id": int(target_id) if was_merged else None,
            "key_mode": key_mode,
            "retired_keys": retired_keys_out,
            "reep_links_superseded": reep_superseded,
            "historical_name_recorded": historical_recorded if not dry_run else bool(record_historical_name),
        }

    if dry_run:
        return _run_body()
    with conn.transaction():
        return _run_body()


def manage_entity_alias(
    conn,
    *,
    entity_type: str,
    target_id: int,
    rename_to: str | None = None,
    add_names: Iterable[str] = (),
    name_kind: str = "historical",
    name_kinds: Iterable[str] | None = None,
    valid_from: str | date | datetime | None = None,
    valid_to: str | date | datetime | None = None,
    add_old_ids: Iterable[str] = (),
    set_provider_ids: Iterable[str] = (),
    replace_wrong_keys: Iterable[str] = (),
    reset_wikidata: bool = False,
    quarantine_links: Iterable[str] = (),
    quarantine_reason: str | None = None,
    dry_run: bool = False,
) -> dict:
    """Manage a club/player's current name, historical names, retired old_ids, verified anchors, and quarantine (PN-105)."""
    if entity_type not in _VALID_ALIAS_ENTITY_TYPES:
        raise ValueError(f"entity_type must be one of {_VALID_ALIAS_ENTITY_TYPES}, got {entity_type!r}")
    if name_kind not in _VALID_NAME_KINDS:
        raise ValueError(f"name_kind must be one of {_VALID_NAME_KINDS}, got {name_kind!r}")
    vf = _parse_iso_date(valid_from, "valid_from")
    vt = _parse_iso_date(valid_to, "valid_to")
    _validate_date_range(vf, vt)

    clean_rename = rename_to.strip() if rename_to is not None else None
    if rename_to is not None and not clean_rename:
        raise ValueError("--rename-to must be non-empty")

    raw_add_names = [n.strip() for n in (add_names or ()) if n is not None]
    for nm in raw_add_names:
        if not nm or not normalize(nm):
            raise ValueError(f"Invalid --add-name value: {nm!r}")

    # Pair --add-name and repeatable --name-kind cleanly (R2-P1-1)
    raw_kinds = list(name_kinds) if name_kinds is not None else None
    if raw_kinds is not None:
        for k in raw_kinds:
            if k not in _VALID_NAME_KINDS:
                raise ValueError(f"name_kind must be one of {_VALID_NAME_KINDS}, got {k!r}")
        if raw_kinds and not raw_add_names:
            raise ValueError("--name-kind requires --add-name")
    if not raw_add_names:
        add_name_pairs: list[tuple[str, str]] = []
    elif raw_kinds is None or len(raw_kinds) == 0:
        paired_raw = [(nm, name_kind) for nm in raw_add_names]
        add_name_pairs = _dedupe_preserve(paired_raw)
    elif len(raw_kinds) == 1:
        paired_raw = [(nm, raw_kinds[0]) for nm in raw_add_names]
        add_name_pairs = _dedupe_preserve(paired_raw)
    elif len(raw_kinds) == len(raw_add_names):
        paired_raw = list(zip(raw_add_names, raw_kinds))
        add_name_pairs = _dedupe_preserve(paired_raw)
    else:
        raise ValueError(
            f"--name-kind count ({len(raw_kinds)}) must be 1 or match --add-name count ({len(raw_add_names)})"
        )

    seen_norm_kinds: dict[str, str] = {}
    for nm, k in add_name_pairs:
        nn = normalize(nm)
        if nn in seen_norm_kinds and seen_norm_kinds[nn] != k:
            raise ValueError(f"Conflicting --name-kind values ({seen_norm_kinds[nn]!r} vs {k!r}) for normalized name {nn!r}")
        seen_norm_kinds[nn] = k

    valid_provs = _valid_providers(conn)
    old_id_pairs = _dedupe_preserve(_parse_provider_key(spec, valid_provs) for spec in (add_old_ids or ()))
    set_id_pairs = _dedupe_preserve(_parse_provider_key(spec, valid_provs) for spec in (set_provider_ids or ()))
    wrong_key_pairs = _dedupe_preserve(_parse_provider_key(spec, valid_provs) for spec in (replace_wrong_keys or ()))
    quarantine_pairs = _dedupe_preserve(_parse_provider_key(spec, valid_provs) for spec in (quarantine_links or ()))

    # Validate non-contradictory flag combinations (P0-1, P2-1)
    seen_set_provs: dict[str, str] = {}
    for prov, key in set_id_pairs:
        if prov in seen_set_provs and seen_set_provs[prov] != key:
            raise ValueError(f"Conflicting --set-provider-id entries for provider {prov!r}")
        seen_set_provs[prov] = key

    overlap_ws = set(wrong_key_pairs) & set(set_id_pairs)
    if overlap_ws:
        raise ValueError(f"Conflicting --replace-wrong-key and --set-provider-id for {sorted(overlap_ws)}")
    overlap_wo = set(wrong_key_pairs) & set(old_id_pairs)
    if overlap_wo:
        raise ValueError(f"Conflicting --replace-wrong-key and --add-old-id for {sorted(overlap_wo)}")
    overlap_so = set(set_id_pairs) & set(old_id_pairs)
    if overlap_so:
        raise ValueError(f"Conflicting --set-provider-id and --add-old-id for {sorted(overlap_so)}")

    if quarantine_pairs:
        if not quarantine_reason or not _RE_SNAKE_REASON.fullmatch(quarantine_reason):
            raise ValueError(
                f"--quarantine-link requires --quarantine-reason matching ^[a-z_]{{1,40}}$, got {quarantine_reason!r}"
            )
        # P0-1: Refuse quarantining any provider being promoted as valid in the same call
        # (entity-level quarantine views would hide the newly promoted key!).
        for q_prov, q_key in quarantine_pairs:
            if q_prov in seen_set_provs:
                raise ValueError(
                    f"Cannot combine --quarantine-link {q_prov}:{q_key} with --set-provider-id {q_prov}:{seen_set_provs[q_prov]} "
                    "(entity-level quarantine would hide the newly promoted key; use --replace-wrong-key instead)"
                )
    elif quarantine_reason is not None:
        raise ValueError("--quarantine-reason requires --quarantine-link")

    if reset_wikidata and entity_type != "team":
        raise ValueError("--reset-wikidata is only valid for --entity-type team")

    historical_add_count = sum(1 for _nm, k in add_name_pairs if k == "historical")
    if vf is not None or vt is not None:
        if not clean_rename and historical_add_count == 0:
            raise ValueError("--valid-from / --valid-to require --rename-to or --add-name with --name-kind historical")
        if historical_add_count > 1:
            raise ValueError(
                "--valid-from / --valid-to cannot be combined with multiple historical --add-name entries; split into separate calls"
            )
        if clean_rename and historical_add_count >= 1:
            raise ValueError(
                "--valid-from / --valid-to is ambiguous when combining --rename-to with a historical --add-name; split into separate calls"
            )

    if not any((clean_rename, add_name_pairs, old_id_pairs, set_id_pairs, wrong_key_pairs, reset_wikidata, quarantine_pairs)):
        raise ValueError("No operation requested; specify at least one mutation flag")

    def _run_body() -> dict:
        # Phase 1: Lock target core.{teams|players} row FIRST (universal lock order)
        active_id, cur_name, was_merged = _resolve_active_root(conn, entity_type, int(target_id), lock=(not dry_run))
        tbl = "teams" if entity_type == "team" else "players"

        # Pre-validate ALL entity_name date-range conflicts upfront (both dry_run and live — P1-4, P2-4)
        should_archive_prev = bool(
            clean_rename
            and clean_rename != cur_name
            and cur_name
            and normalize(cur_name)
            and normalize(cur_name) != normalize(clean_rename)
        )
        planned_prev_name = None
        if should_archive_prev:
            p_clean, p_kind, p_vf, p_vt = _check_entity_name_conflict(
                conn, entity_type, active_id, cur_name, "historical", vf, vt
            )
            planned_prev_name = (p_clean, p_kind, p_vf, p_vt)

        planned_add_names: list[tuple[str, str, date | None, date | None]] = []
        for nm, nm_kind in add_name_pairs:
            nm_vf = vf if nm_kind == "historical" else None
            nm_vt = vt if nm_kind == "historical" else None
            a_clean, a_kind, a_vf, a_vt = _check_entity_name_conflict(
                conn, entity_type, active_id, nm, nm_kind, nm_vf, nm_vt
            )
            planned_add_names.append((a_clean, a_kind, a_vf, a_vt))

        # Pre-validate ownership of every key in add_old_ids, set_provider_ids, replace_wrong_keys, AND quarantine_links!
        old_id_states: dict[tuple[str, str], tuple[int, bool] | None] = {}
        for prov, key in old_id_pairs:
            row = conn.execute(
                "SELECT entity_id, is_current FROM core.provider_ids WHERE entity_type = %s AND provider = %s AND provider_key = %s",
                (entity_type, prov, key),
            ).fetchone()
            if row is not None:
                owner_root, _, _ = _resolve_active_root(conn, entity_type, row[0], lock=False)
                if owner_root != active_id:
                    raise ValueError(
                        f"Key ({entity_type}, {prov}, {key}) is already owned by different entity_id={owner_root} (raw {row[0]})"
                    )
                if row[0] == active_id and row[1]:
                    raise ValueError(
                        f"Key ({entity_type}, {prov}, {key}) is already is_current=true on {entity_type} id={active_id}; cannot add as old_id"
                    )
            old_id_states[(prov, key)] = (row[0], bool(row[1])) if row is not None else None

        set_id_states: dict[tuple[str, str], tuple[int, bool] | None] = {}
        for prov, key in set_id_pairs:
            row = conn.execute(
                "SELECT entity_id, is_current FROM core.provider_ids WHERE entity_type = %s AND provider = %s AND provider_key = %s",
                (entity_type, prov, key),
            ).fetchone()
            if row is not None:
                owner_root, _, _ = _resolve_active_root(conn, entity_type, row[0], lock=False)
                if owner_root != active_id:
                    raise ValueError(
                        f"Key ({entity_type}, {prov}, {key}) is already owned by different entity_id={owner_root} (raw {row[0]})"
                    )
            set_id_states[(prov, key)] = (row[0], bool(row[1])) if row is not None else None

        wrong_keys_present: list[tuple[str, str]] = []
        for prov, key in wrong_key_pairs:
            row = conn.execute(
                "SELECT entity_id FROM core.provider_ids WHERE entity_type = %s AND provider = %s AND provider_key = %s",
                (entity_type, prov, key),
            ).fetchone()
            if row is not None:
                owner_root, _, _ = _resolve_active_root(conn, entity_type, row[0], lock=False)
                if owner_root != active_id:
                    raise ValueError(
                        f"Refusing --replace-wrong-key ({entity_type}, {prov}, {key}): owned by entity_id={owner_root}, not {active_id}"
                    )
                wrong_keys_present.append((prov, key))

        # P0-1: Strict ownership & existence verification for --quarantine-link across core.provider_ids,
        # ops.provider_links, and ops.reep_links!
        has_reep = _has_reep_links_table(conn)
        for prov, key in quarantine_pairs:
            found_owners: set[int] = set()
            r_pid = conn.execute(
                "SELECT entity_id FROM core.provider_ids WHERE entity_type = %s AND provider = %s AND provider_key = %s",
                (entity_type, prov, key),
            ).fetchone()
            if r_pid is not None:
                found_owners.add(_resolve_active_root(conn, entity_type, r_pid[0], lock=False)[0])
            r_pl = conn.execute(
                "SELECT entity_id FROM ops.provider_links WHERE entity_type = %s AND provider = %s AND provider_key = %s",
                (entity_type, prov, key),
            ).fetchone()
            if r_pl is not None:
                found_owners.add(_resolve_active_root(conn, entity_type, r_pl[0], lock=False)[0])
            if has_reep:
                r_rl = conn.execute(
                    "SELECT entity_id FROM ops.reep_links WHERE entity_type = %s AND target_provider = %s AND target_key = %s",
                    (entity_type, prov, key),
                ).fetchone()
                if r_rl is not None:
                    found_owners.add(_resolve_active_root(conn, entity_type, r_rl[0], lock=False)[0])
            if not found_owners:
                raise ValueError(
                    f"Refusing --quarantine-link ({entity_type}, {prov}, {key}): key not found on {entity_type} id={active_id}"
                )
            foreign = found_owners - {active_id}
            if foreign:
                raise ValueError(
                    f"Refusing --quarantine-link ({entity_type}, {prov}, {key}): owned by entity_id={sorted(foreign)}, not {active_id}"
                )

        # Snapshot pre-mutation PitchAPI state for player_native_aliases preservation (P1-2)
        had_cur_pitchapi = bool(
            entity_type == "player"
            and conn.execute(
                """SELECT 1 FROM core.provider_ids
                   WHERE entity_type = 'player' AND provider = 'pitchapi'
                     AND entity_id = %s AND is_current""",
                (active_id,),
            ).fetchone()
        )

        plan = {
            "status": "ok",
            "dry_run": dry_run,
            "entity_type": entity_type,
            "entity_id": active_id,
            "resolved_from_merged_id": int(target_id) if was_merged else None,
            "previous_name": cur_name,
            "renamed_to": clean_rename if (clean_rename and clean_rename != cur_name) else None,
            "names_added": [],
            "old_ids_added": [],
            "wrong_keys_removed": [],
            "provider_ids_set": [],
            "wikidata_reset": bool(reset_wikidata),
            "quarantined_links": [],
            "reep_links_superseded": 0,
            "reep_links_quarantined": 0,
        }

        if dry_run:
            if planned_prev_name is not None:
                p_clean, p_kind, p_vf, p_vt = planned_prev_name
                plan["names_added"].append({
                    "name": p_clean, "kind": p_kind,
                    "valid_from": p_vf.isoformat() if p_vf else None,
                    "valid_to": p_vt.isoformat() if p_vt else None,
                })
            for a_clean, a_kind, a_vf, a_vt in planned_add_names:
                plan["names_added"].append({
                    "name": a_clean, "kind": a_kind,
                    "valid_from": a_vf.isoformat() if a_vf else None,
                    "valid_to": a_vt.isoformat() if a_vt else None,
                })
            plan["old_ids_added"] = [
                f"{p}:{k}" for p, k in old_id_pairs
                if old_id_states[(p, k)] is None or old_id_states[(p, k)][0] != active_id
            ]
            plan["wrong_keys_removed"] = [f"{p}:{k}" for p, k in wrong_keys_present]
            plan["provider_ids_set"] = [f"{p}:{k}" for p, k in set_id_pairs]
            plan["quarantined_links"] = [f"{p}:{k}" for p, k in quarantine_pairs]
            return plan

        mutated = False
        ops_rebind: list[tuple[str, str, int | None, bool, str]] = []

        # === PHASE 1: ALL core.* mutations FIRST (strict universal lock order P1-1) ===

        # 1a) Rename current name -> archive old name as kind='historical' with valid_from & valid_to (P1-5, P2-4)
        if clean_rename and clean_rename != cur_name:
            if should_archive_prev:
                changed, eff_k, eff_vf, eff_vt = _upsert_entity_name(
                    conn, entity_type, active_id, cur_name, "historical",
                    valid_from=vf, valid_to=vt, source=_OPERATOR_NAME_SOURCE,
                )
                if changed:
                    plan["names_added"].append({
                        "name": cur_name, "kind": eff_k,
                        "valid_from": eff_vf.isoformat() if eff_vf else None,
                        "valid_to": eff_vt.isoformat() if eff_vt else None,
                    })
            conn.execute(
                sql.SQL("UPDATE core.{t} SET name = %s, updated_at = now() WHERE id = %s").format(t=sql.Identifier(tbl)),
                (clean_rename, active_id),
            )
            mutated = True

        # 1b) Explicit --add-name entries (dates apply strictly to kind='historical', source='other' P0-2, per-name kind R2-P1-1)
        for nm, nm_kind in add_name_pairs:
            nm_vf = vf if nm_kind == "historical" else None
            nm_vt = vt if nm_kind == "historical" else None
            changed, eff_k, eff_vf, eff_vt = _upsert_entity_name(
                conn, entity_type, active_id, nm, nm_kind,
                valid_from=nm_vf, valid_to=nm_vt, source=_OPERATOR_NAME_SOURCE,
            )
            if changed:
                mutated = True
                plan["names_added"].append({
                    "name": nm, "kind": eff_k,
                    "valid_from": eff_vf.isoformat() if eff_vf else None,
                    "valid_to": eff_vt.isoformat() if eff_vt else None,
                })

        # 1c) Remove verified wrong keys from core.provider_ids (sorted order)
        for prov, key in sorted(wrong_keys_present):
            rc = conn.execute(
                "DELETE FROM core.provider_ids WHERE entity_type = %s AND provider = %s AND provider_key = %s",
                (entity_type, prov, key),
            ).rowcount
            if rc:
                mutated = True
                plan["wrong_keys_removed"].append(f"{prov}:{key}")
                ops_rebind.append((prov, key, None, False, "manual_wrong_key_removed"))

        # 1d) Set/promote verified current provider IDs (sorted order, preserving player_native_aliases P1-2)
        for prov, key in sorted(set_id_pairs):
            if entity_type == "player" and prov == "pitchapi":
                _ensure_player_native_alias(conn, active_id, had_cur_pitchapi)
                had_cur_pitchapi = True
            demote_keys = [
                r[0]
                for r in conn.execute(
                    """SELECT provider_key FROM core.provider_ids
                       WHERE entity_type = %s AND provider = %s AND entity_id = %s
                         AND is_current AND provider_key <> %s
                       ORDER BY provider_key""",
                    (entity_type, prov, active_id, key),
                ).fetchall()
            ]
            for dk in demote_keys:
                conn.execute(
                    """UPDATE core.provider_ids SET is_current = false, updated_at = now()
                       WHERE entity_type = %s AND provider = %s AND provider_key = %s""",
                    (entity_type, prov, dk),
                )
                ops_rebind.append((prov, dk, active_id, False, "manual_key_retired"))
                mutated = True
            ex = conn.execute(
                "SELECT entity_id, is_current FROM core.provider_ids WHERE entity_type = %s AND provider = %s AND provider_key = %s",
                (entity_type, prov, key),
            ).fetchone()
            if ex is None:
                conn.execute(
                    """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                       VALUES (%s, %s, %s, %s, true)""",
                    (entity_type, prov, key, active_id),
                )
                mutated = True
            elif ex[0] != active_id or not ex[1]:
                conn.execute(
                    """UPDATE core.provider_ids SET entity_id = %s, is_current = true, updated_at = now()
                       WHERE entity_type = %s AND provider = %s AND provider_key = %s""",
                    (active_id, entity_type, prov, key),
                )
                if ex[0] != active_id:
                    ops_rebind.append((prov, key, active_id, True, "key_rebound"))
                mutated = True
            plan["provider_ids_set"].append(f"{prov}:{key}")

        # 1e) Add retired old_id entries (is_current=false; repoint if stranded on merged loser P1-3)
        for prov, key in sorted(old_id_pairs):
            ex = conn.execute(
                "SELECT entity_id, is_current FROM core.provider_ids WHERE entity_type = %s AND provider = %s AND provider_key = %s",
                (entity_type, prov, key),
            ).fetchone()
            if ex is None:
                conn.execute(
                    """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                       VALUES (%s, %s, %s, %s, false)""",
                    (entity_type, prov, key, active_id),
                )
                mutated = True
                plan["old_ids_added"].append(f"{prov}:{key}")
            elif ex[0] != active_id:
                conn.execute(
                    """UPDATE core.provider_ids SET entity_id = %s, is_current = false, updated_at = now()
                       WHERE entity_type = %s AND provider = %s AND provider_key = %s""",
                    (active_id, entity_type, prov, key),
                )
                ops_rebind.append((prov, key, active_id, False, "manual_key_retired"))
                mutated = True
                plan["old_ids_added"].append(f"{prov}:{key}")

        # 1f) Optional Wikidata metadata reset (founded_year + wikidata_fetched_at)
        if reset_wikidata:
            conn.execute(
                "UPDATE core.teams SET founded_year = NULL, wikidata_fetched_at = NULL, updated_at = now() WHERE id = %s",
                (active_id,),
            )
            mutated = True

        # === PHASES 2 & 3: ops.provider_links -> ops.reep_links in strict universal lock order ===
        q_ops = [(prov, key, quarantine_reason) for prov, key in quarantine_pairs] if quarantine_pairs else []
        if ops_rebind or q_ops:
            reep_sup, reep_q = _apply_ops_links_phases(
                conn, entity_type, active_id, rebind_ops=ops_rebind, quarantine_ops=q_ops
            )
            plan["reep_links_superseded"] = reep_sup
            plan["reep_links_quarantined"] = reep_q
            if q_ops:
                plan["quarantined_links"] = [f"{p}:{k}" for p, k, _ in sorted(set(q_ops))]
                mutated = True

        # === PHASE 5: ops.resource_versions last ===
        if mutated:
            _bump_resource_version(conn, entity_type, active_id)

        return plan

    if dry_run:
        return _run_body()
    with conn.transaction():
        return _run_body()


def unhijack_team(
    conn,
    *,
    canon_id: int,
    dup_id: int,
    canon_name: str | None = None,
    detached_name: str | None = None,
    calc_conn=None,
    dry_run: bool = False,
) -> dict:
    """Repair an explicit homonym club hijack (PN-108): isolate amateur Opta matches/keys & merge Opta dup into canon.

    Strict lock order inside Beat 1 (`core`):
      1. `core.teams` (sorted ascending `id` `FOR NO KEY UPDATE`) + all `core.*` mutations
      2. `ops.provider_links` (sorted ascending `(provider, provider_key)`)
      3. `ops.reep_links` (`team_unhijacked` then `team_merged`)
      4. `ops.dirty_scopes` (`dup_id` cleanup) + `ops.resource_versions`
    Beat 2 (post-commit on `calc_conn or conn`):
      - `purge_merged_team_agg` for `[dup_id]` + PK-ordered `agg.team_elo` delete for isolated amateur matches
      - Post-purge `ops.dirty_scopes` queueing for touched editions (`season_id >= 2025`)
    """
    from collections import defaultdict
    from .ownership import (
        _chunked as _agg_chunked,
        _delete_agg_pk_ordered,
        _load_agg_table_pks,
        _run_agg_tx_with_retry,
    )
    from .reconcile import (
        _rebind_provider_ids,
        _repoint_team_on_matches,
        purge_merged_team_agg,
    )
    from .reep import rebind_reep_link_key, rebind_reep_links_on_merge

    c_id = int(canon_id)
    d_id = int(dup_id)
    if c_id <= 0 or d_id <= 0:
        raise ValueError("--canon-id and --dup-id must be positive integers")
    if c_id == d_id:
        raise ValueError("--canon-id and --dup-id must be distinct team IDs")

    clean_canon_name = canon_name.strip() if canon_name is not None else None
    if canon_name is not None and (not clean_canon_name or not normalize(clean_canon_name)):
        raise ValueError("--canon-name must be a valid non-empty name")
    clean_detached_name = detached_name.strip() if detached_name is not None else None
    if detached_name is not None and (not clean_detached_name or not normalize(clean_detached_name)):
        raise ValueError("--detached-name must be a valid non-empty name")

    def _run_beat1() -> tuple[dict, list[tuple[int, int]], set[int]]:
        lock_sql = " FOR NO KEY UPDATE" if not dry_run else ""
        t_rows = conn.execute(
            f"""SELECT id, name, country_code, coalesce(is_national, false), merged_into
                FROM core.teams
                WHERE id = ANY(%s)
                ORDER BY id{lock_sql}""",
            ([min(c_id, d_id), max(c_id, d_id)],),
        ).fetchall()
        by_id = {int(r[0]): r for r in t_rows}
        if c_id not in by_id:
            raise ValueError(f"Canonical team id={c_id} not found")
        if d_id not in by_id:
            raise ValueError(f"Duplicate team id={d_id} not found")

        _, old_canon_name, canon_country, canon_is_nat, canon_merged = by_id[c_id]
        _, dup_name, dup_country, _dup_is_nat, dup_merged = by_id[d_id]
        if canon_merged is not None:
            raise ValueError(f"Canonical team id={c_id} is already merged into {canon_merged}; pass the active root")
        if dup_merged is not None:
            raise ValueError(f"Duplicate team id={d_id} is already merged into {dup_merged}")

        # Fail closed if dup holds a current pitchapi key (never merge two distinct PitchAPI clubs)
        dup_pitch = conn.execute(
            """SELECT provider_key FROM core.provider_ids
               WHERE entity_type = 'team' AND provider = 'pitchapi' AND entity_id = %s AND is_current""",
            (d_id,),
        ).fetchone()
        if dup_pitch is not None:
            raise ValueError(
                f"Refusing unhijack: dup team id={d_id} holds active pitchapi key {dup_pitch[0]!r}"
            )

        # Fail closed if canon and dup ever played head-to-head
        h2h = conn.execute(
            """SELECT id FROM core.matches
               WHERE (home_team_id = %s AND away_team_id = %s)
                  OR (home_team_id = %s AND away_team_id = %s)
               LIMIT 1""",
            (c_id, d_id, d_id, c_id),
        ).fetchone()
        if h2h is not None:
            raise ValueError(
                f"Refusing unhijack: teams {c_id} and {d_id} played head-to-head in match id={h2h[0]}"
            )

        # Both teams MUST hold distinct current opta keys
        canon_opta = conn.execute(
            """SELECT provider_key FROM core.provider_ids
               WHERE entity_type = 'team' AND provider = 'opta' AND entity_id = %s AND is_current""",
            (c_id,),
        ).fetchone()
        dup_opta = conn.execute(
            """SELECT provider_key FROM core.provider_ids
               WHERE entity_type = 'team' AND provider = 'opta' AND entity_id = %s AND is_current""",
            (d_id,),
        ).fetchone()
        if canon_opta is None or dup_opta is None:
            raise ValueError(
                f"Both canon id={c_id} and dup id={d_id} must hold current opta keys "
                f"(found canon={canon_opta[0] if canon_opta else None!r}, dup={dup_opta[0] if dup_opta else None!r})"
            )
        if canon_opta[0] == dup_opta[0]:
            raise ValueError(f"Teams {c_id} and {d_id} share identical opta key {canon_opta[0]!r}")

        # Detach opta always; also detach fbref when BOTH teams hold distinct current fbref keys
        detach_provs: list[str] = ["opta"]
        canon_fbref = conn.execute(
            """SELECT provider_key FROM core.provider_ids
               WHERE entity_type = 'team' AND provider = 'fbref' AND entity_id = %s AND is_current""",
            (c_id,),
        ).fetchone()
        dup_fbref = conn.execute(
            """SELECT provider_key FROM core.provider_ids
               WHERE entity_type = 'team' AND provider = 'fbref' AND entity_id = %s AND is_current""",
            (d_id,),
        ).fetchone()
        if canon_fbref is not None and dup_fbref is not None and canon_fbref[0] != dup_fbref[0]:
            detach_provs.append("fbref")

        # Identify amateur Opta-only matches (>= 2021, source='opta', no pitchapi key) on canon_id
        amateur_rows = conn.execute(
            """SELECT m.id, m.season_id, m.competition_season_id
               FROM core.matches m
               WHERE m.season_id >= 2021
                 AND (m.home_team_id = %s OR m.away_team_id = %s)
                 AND m.source = 'opta'
                 AND NOT EXISTS (
                   SELECT 1 FROM core.provider_ids pa
                   WHERE pa.entity_type = 'match' AND pa.provider = 'pitchapi' AND pa.entity_id = m.id
                 )
               ORDER BY m.season_id, m.id""",
            (c_id, c_id),
        ).fetchall()

        dup_match_rows = conn.execute(
            """SELECT id, season_id, competition_season_id
               FROM core.matches
               WHERE home_team_id = %s OR away_team_id = %s
               ORDER BY season_id, id""",
            (d_id, d_id),
        ).fetchall()

        restored_name = clean_canon_name or dup_name or old_canon_name
        am_name = clean_detached_name or old_canon_name or f"Detached {canon_opta[0]}"
        if not restored_name:
            raise ValueError("Unable to determine restored canonical team name")

        plan = {
            "status": "ok",
            "dry_run": dry_run,
            "canon_id": c_id,
            "dup_id": d_id,
            "previous_canon_name": old_canon_name,
            "restored_canon_name": restored_name,
            "detached_amateur_name": am_name,
            "detached_team_id": None,
            "detached_providers": sorted(detach_provs),
            "detached_keys": [f"opta:{canon_opta[0]}"] + ([f"fbref:{canon_fbref[0]}"] if "fbref" in detach_provs else []),
            "promoted_keys_from_dup": [f"opta:{dup_opta[0]}"] + ([f"fbref:{dup_fbref[0]}"] if "fbref" in detach_provs else []),
            "amateur_opta_matches_to_isolate": len(amateur_rows),
            "dup_matches_to_move": len(dup_match_rows),
            "agg_rows_deleted": 0,
            "agg_status": "dry_run" if dry_run else "pending",
        }
        if dry_run:
            return plan, [], set()

        # === PHASE 1: ALL core.* mutations FIRST (strict universal lock order) ===
        touched_editions: set[int] = set()
        isolated_amateur_mids: list[tuple[int, int]] = []

        # 1a) Create clean detached amateur team row and move detached provider keys + amateur Opta matches
        amateur_tid = int(
            conn.execute(
                "INSERT INTO core.teams(name, country_code, is_national) VALUES (%s, %s, %s) RETURNING id",
                (am_name, canon_country, canon_is_nat),
            ).fetchone()[0]
        )
        plan["detached_team_id"] = amateur_tid

        moved_detached_keys: list[tuple[str, str]] = []
        for prov in sorted(detach_provs):
            rows_mv = conn.execute(
                """UPDATE core.provider_ids
                   SET entity_id = %s, updated_at = now()
                   WHERE entity_type = 'team' AND provider = %s AND entity_id = %s AND is_current
                   RETURNING provider_key""",
                (amateur_tid, prov, c_id),
            ).fetchall()
            for (k_mv,) in rows_mv:
                moved_detached_keys.append((prov, str(k_mv)))

        if amateur_rows:
            am_by_season: dict[int, list[int]] = defaultdict(list)
            am_editions: set[int] = set()
            for mid, sid, ed_id in amateur_rows:
                am_by_season[int(sid)].append(int(mid))
                isolated_amateur_mids.append((int(sid), int(mid)))
                if ed_id:
                    am_editions.add(int(ed_id))
                    if int(sid) >= 2025:
                        touched_editions.add(int(ed_id))
            _repoint_team_on_matches(conn, c_id, amateur_tid, am_by_season)
            for ed_id in sorted(am_editions):
                conn.execute(
                    "INSERT INTO core.team_seasons(team_id, competition_season_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (amateur_tid, ed_id),
                )
                if not conn.execute(
                    "SELECT 1 FROM core.matches WHERE competition_season_id = %s AND %s IN (home_team_id, away_team_id) LIMIT 1",
                    (ed_id, c_id),
                ).fetchone():
                    conn.execute(
                        "DELETE FROM core.team_seasons WHERE team_id = %s AND competition_season_id = %s",
                        (c_id, ed_id),
                    )

        # Clean stale hijacker name on canon_id (exact case-insensitive match so shared aliases like 'Amiens' survive!)
        if old_canon_name and old_canon_name.strip().lower() != restored_name.strip().lower():
            old_low = old_canon_name.strip().lower()
            conn.execute(
                """DELETE FROM core.entity_names
                   WHERE entity_type = 'team' AND entity_id = %s
                     AND (lower(trim(name)) = %s OR normalized = %s)""",
                (c_id, old_low, old_low),
            )
        if am_name and am_name.strip():
            conn.execute(
                """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                   VALUES ('team', %s, %s, lower(%s), 'official', 'opta')
                   ON CONFLICT DO NOTHING""",
                (amateur_tid, am_name, am_name),
            )

        # 1b) Restore canonical team name/country & collect dup's provider keys before moving
        dup_all_keys = [
            (str(r[0]), str(r[1]))
            for r in conn.execute(
                """SELECT provider::text, provider_key
                   FROM core.provider_ids
                   WHERE entity_type = 'team' AND entity_id = %s
                   ORDER BY provider, provider_key""",
                (d_id,),
            ).fetchall()
        ]
        conn.execute(
            """UPDATE core.teams
               SET name = %s,
                   country_code = coalesce(country_code, %s),
                   updated_at = now()
               WHERE id = %s""",
            (restored_name, dup_country, c_id),
        )
        if restored_name and restored_name.strip():
            conn.execute(
                """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                   VALUES ('team', %s, %s, lower(%s), 'official', 'opta')
                   ON CONFLICT DO NOTHING""",
                (c_id, restored_name, restored_name),
            )

        _rebind_provider_ids(conn, "team", d_id, c_id)
        conn.execute(
            """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
               SELECT 'team', %s, name, normalized, kind, source
               FROM core.entity_names WHERE entity_type = 'team' AND entity_id = %s
               ON CONFLICT DO NOTHING""",
            (c_id, d_id),
        )
        conn.execute(
            "DELETE FROM core.entity_names WHERE entity_type = 'team' AND entity_id = %s",
            (d_id,),
        )

        # 1c) Move dup's matches (all 25 per-match child tables) & non-match team tables to canon_id
        if dup_match_rows:
            dup_by_season: dict[int, list[int]] = defaultdict(list)
            for mid, sid, ed_id in dup_match_rows:
                dup_by_season[int(sid)].append(int(mid))
                if ed_id and int(sid) >= 2025:
                    touched_editions.add(int(ed_id))
            _repoint_team_on_matches(conn, d_id, c_id, dup_by_season)

        conn.execute(
            """INSERT INTO core.team_seasons(team_id, competition_season_id)
               SELECT %s, competition_season_id FROM core.team_seasons WHERE team_id = %s
               ON CONFLICT DO NOTHING""",
            (c_id, d_id),
        )
        conn.execute("DELETE FROM core.team_seasons WHERE team_id = %s", (d_id,))

        conn.execute(
            """DELETE FROM core.standings_official d
               WHERE d.team_id = %s
                 AND EXISTS (
                   SELECT 1 FROM core.standings_official c
                   WHERE c.competition_season_id = d.competition_season_id
                     AND c.stage IS NOT DISTINCT FROM d.stage
                     AND c.group_name IS NOT DISTINCT FROM d.group_name
                     AND c.team_id = %s AND c.source = d.source
                 )""",
            (d_id, c_id),
        )
        conn.execute("UPDATE core.standings_official SET team_id = %s WHERE team_id = %s", (c_id, d_id))

        conn.execute("UPDATE core.league_player_seasons SET team_id = %s WHERE team_id = %s", (c_id, d_id))
        conn.execute("UPDATE core.player_market_values SET team_id = %s WHERE team_id = %s", (c_id, d_id))
        conn.execute("UPDATE core.player_transfers SET from_team_id = %s WHERE from_team_id = %s", (c_id, d_id))
        conn.execute("UPDATE core.player_transfers SET to_team_id = %s WHERE to_team_id = %s", (c_id, d_id))

        for tbl, key_cols in (
            ("player_career_seasons", ("player_id", "season_label", "competition_name")),
            ("player_contracts", ("player_id", "start_date")),
            ("player_national_caps", ("player_id", "as_of")),
            ("ranking_rows", ("edition_id",)),
            ("team_coach_tenures", ("coach_id", "start_date")),
        ):
            cond = sql.SQL(" AND ").join(
                sql.SQL("c.{col} = d.{col}").format(col=sql.Identifier(col))
                for col in key_cols
            )
            conn.execute(
                sql.SQL(
                    """DELETE FROM core.{t} d
                       WHERE d.team_id = %s
                         AND EXISTS (SELECT 1 FROM core.{t} c WHERE c.team_id = %s AND {cond})"""
                ).format(t=sql.Identifier(tbl), cond=cond),
                (d_id, c_id),
            )
            conn.execute(
                sql.SQL("UPDATE core.{t} SET team_id = %s WHERE team_id = %s").format(t=sql.Identifier(tbl)),
                (c_id, d_id),
            )

        # Mark dup merged_into = canon (flattening chains, never DELETE core.teams)
        conn.execute(
            "UPDATE core.teams SET merged_into = %s, updated_at = now() WHERE id = %s OR merged_into = %s",
            (c_id, d_id, d_id),
        )

        # === PHASE 2: ALL ops.provider_links locks & updates BEFORE ops.reep_links (ascending key order) ===
        pl_updates: dict[tuple[str, str], int] = {}
        for prov, key in moved_detached_keys:
            pl_updates[(prov, key)] = amateur_tid
        for prov, key in dup_all_keys:
            pl_updates[(prov, key)] = c_id
        # Pre-lock any remaining reep_bridge ops.provider_links rows on dup_id (incl. quarantined) before Phase 3
        extra_dup_pl = [
            (str(r[0]), str(r[1]))
            for r in conn.execute(
                """SELECT provider::text, provider_key
                   FROM ops.provider_links
                   WHERE entity_type = 'team' AND entity_id = %s AND rule = 'reep_bridge'
                   ORDER BY provider::text, provider_key""",
                (d_id,),
            ).fetchall()
        ]
        all_pl_keys = sorted(set(pl_updates) | set(extra_dup_pl))
        for prov, key in all_pl_keys:
            if (prov, key) in pl_updates:
                new_eid = pl_updates[(prov, key)]
                conn.execute(
                    """UPDATE ops.provider_links
                       SET entity_id = %s
                       WHERE entity_type = 'team' AND provider = %s AND provider_key = %s
                         AND rule = 'reep_bridge' AND quarantined_at IS NULL
                         AND entity_id IS DISTINCT FROM %s""",
                    (new_eid, prov, key, new_eid),
                )
            else:
                conn.execute(
                    """SELECT 1 FROM ops.provider_links
                       WHERE entity_type = 'team' AND provider = %s AND provider_key = %s
                       FOR UPDATE""",
                    (prov, key),
                )

        # === PHASE 3: ops.reep_links updates ===
        if _has_reep_links_table(conn):
            for prov, key in sorted(moved_detached_keys):
                rebind_reep_link_key(
                    conn, "team", prov, key, amateur_tid, is_current=True, reason="team_unhijacked",
                )
            rebind_reep_links_on_merge(conn, "team", d_id, c_id, reason="team_merged")

        # === PHASE 4: ops.dirty_scopes (dup cleanup) & ops.resource_versions ===
        conn.execute("DELETE FROM ops.dirty_scopes WHERE team_id = %s", (d_id,))
        for tid_v in sorted({c_id, amateur_tid}):
            _bump_resource_version(conn, "team", tid_v)

        return plan, isolated_amateur_mids, touched_editions

    if dry_run:
        plan, _, _ = _run_beat1()
        return plan

    with conn.transaction():
        plan, isolated_amateur_mids, touched_editions = _run_beat1()

    # === BEAT 2 (agg): self-healing PK-ordered purge of merged dup + isolated amateur team_elo ===
    agg_target = calc_conn if calc_conn is not None else conn
    agg_ok = True
    t_agg_rep = purge_merged_team_agg(
        conn, agg_target, team_ids=[d_id], dry_run=False, rebuild_historical=False,
    )
    plan["agg_rows_deleted"] += int(t_agg_rep.get("rows_deleted", 0))
    if t_agg_rep.get("status") != "ok":
        agg_ok = False

    elo_pk = _load_agg_table_pks(agg_target).get("team_elo")

    def _do_del_dup_elo(pk=elo_pk):
        return _delete_agg_pk_ordered(
            agg_target,
            sql.Identifier("agg"),
            sql.Identifier("team_elo"),
            "e",
            pk,
            sql.SQL("e.team_id = %s"),
            (d_id,),
        )

    ok_dup_elo, del_dup_elo = _run_agg_tx_with_retry(agg_target, _do_del_dup_elo, label="unhijack_dup_team_elo")
    plan["agg_rows_deleted"] += int(del_dup_elo or 0)
    if not ok_dup_elo:
        agg_ok = False

    if isolated_amateur_mids:
        for am_chunk in _agg_chunked(sorted(isolated_amateur_mids), 200):
            a_sids = [x[0] for x in am_chunk]
            a_mids = [x[1] for x in am_chunk]

            def _do_del_elo(pk=elo_pk, s_=a_sids, m_=a_mids):
                return _delete_agg_pk_ordered(
                    agg_target,
                    sql.Identifier("agg"),
                    sql.Identifier("team_elo"),
                    "e",
                    pk,
                    sql.SQL("(e.season_id, e.match_id) IN (SELECT * FROM unnest(%s::smallint[], %s::integer[]))"),
                    (s_, m_),
                )

            ok_elo, del_elo = _run_agg_tx_with_retry(agg_target, _do_del_elo, label="unhijack_isolated_amateur_elo")
            plan["agg_rows_deleted"] += int(del_elo or 0)
            if not ok_elo:
                agg_ok = False

    plan["agg_status"] = "ok" if agg_ok else "incomplete"
    if not agg_ok:
        plan["status"] = "incomplete"

    # Enqueue dirty_scopes strictly AFTER Beat-2 agg purge succeeds (PN-98)
    if agg_ok and touched_editions:
        with conn.transaction():
            conn.execute(
                """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
                   SELECT 'competition_season'::ops.scope_kind, NULL::integer, NULL::integer, e
                   FROM unnest(%s::integer[]) AS e
                   ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
                   SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
                (sorted(touched_editions),),
            )
            for ed_id in sorted(touched_editions):
                _bump_resource_version(conn, "competition_season", ed_id)
            _bump_resource_version(conn, "home", 1)

    return plan


# =============================================================================
# PN-109 & PN-110: Explicit allowlisted match pair repair & team-key rotation
# =============================================================================

_MATCH_REC_SELECT = """
    SELECT id, season_id, competition_season_id, match_date,
           home_team_id, away_team_id, home_score, away_score,
           status::text, round_id, first_finished_at,
           home_score_ht, away_score_ht, leg,
           home_score_90, away_score_90, home_score_et, away_score_et,
           home_penalty_score, away_penalty_score,
           kickoff_at, source::text
    FROM core.matches
"""

# Score-phase indices in _MATCH_REC_SELECT: FT (6,7), HT (11,12), 90 (14,15), ET (16,17), penalties (18,19).
_SCORE_PHASE_INDICES = (6, 7, 11, 12, 14, 15, 16, 17, 18, 19)


def parse_match_pair_specs(specs: Iterable[str | tuple[int, int]]) -> list[tuple[int, int]]:
    """Parse & validate explicit `<dup_mid>:<canon_mid>` pair specs (PN-109).

    Fail closed on empty lists, malformed values, non-positive IDs, self-pairs, duplicate losers,
    duplicate keepers (1-to-1 explicit pairs), or chained/cyclic pairs.
    """
    out: list[tuple[int, int]] = []
    seen_dups: set[int] = set()
    seen_canons: set[int] = set()
    for item in specs or ():
        if isinstance(item, tuple) and len(item) == 2:
            d_raw, c_raw = item
            if isinstance(d_raw, bool) or isinstance(c_raw, bool):
                raise ValueError(f"Match pair IDs must be positive integers, got {item!r}")
            try:
                d_mid, c_mid = int(d_raw), int(c_raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Match pair IDs must be positive integers, got {item!r}") from exc
        else:
            raw = str(item or "").strip()
            left, sep, right = raw.partition(":")
            if not sep or ":" in right:
                raise ValueError(f"Expected '<dup_mid>:<canon_mid>', got {item!r}")
            try:
                d_mid, c_mid = int(left.strip()), int(right.strip())
            except ValueError as exc:
                raise ValueError(f"Expected integer '<dup_mid>:<canon_mid>', got {item!r}") from exc
        if d_mid <= 0 or c_mid <= 0:
            raise ValueError(f"Match pair IDs must be positive integers, got {d_mid}:{c_mid}")
        if d_mid == c_mid:
            raise ValueError(f"Self-pair is not allowed: {d_mid}:{c_mid}")
        if d_mid in seen_dups:
            raise ValueError(f"Duplicate loser match_id={d_mid} in pair list")
        if c_mid in seen_canons:
            raise ValueError(f"Duplicate canonical match_id={c_mid} in pair list (explicit pairs must be 1-to-1)")
        seen_dups.add(d_mid)
        seen_canons.add(c_mid)
        out.append((d_mid, c_mid))
    if not out:
        raise ValueError("At least one --pair <dup_mid>:<canon_mid> is required")
    overlap = seen_dups & seen_canons
    if overlap:
        raise ValueError(f"Chained/cyclic pair IDs not allowed (appear as both loser and keeper): {sorted(overlap)}")
    return out


def _score_phases_compatible(rec_a: tuple, rec_b: tuple) -> bool:
    """Return True iff every non-NULL score phase (FT, HT, 90, ET, penalties) & leg agrees."""
    for idx in (6, 7, 11, 12, 13, 14, 15, 16, 17, 18, 19):
        va, vb = rec_a[idx], rec_b[idx]
        if va is not None and vb is not None and va != vb:
            return False
    return True


def _has_any_score_phase(r: tuple) -> bool:
    return any(r[idx] is not None for idx in _SCORE_PHASE_INDICES if idx < len(r))


def choose_rotation_overlap_keeper(
    c_rec: tuple,
    d_rec: tuple,
    *,
    played_fact_mids: set[int],
    promote_dup_key: bool = True,
) -> tuple[tuple, tuple, str]:
    """Deterministically pick `(loser_rec, keeper_rec, rule)` for an overlapping 1-to-1 fixture slot
    during same-provider team-key rotation (PN-110).

    - Played fixture (including ANY populated score phase: FT/HT/90/ET/penalties) ALWAYS beats an
      unplayed scoreless ghost (`not_started`/`postponed`/`canceled`, all score phases NULL, 0 played facts).
    - When both are unplayed scoreless ghosts, `promote_dup_key=True` keeps `d_rec` (live promoted key);
      `promote_dup_key=False` keeps `c_rec`.
    - When both are played, fail closed unless both are `finished` on the exact same date with compatible scores
      and kickoffs within 2 hours (matching `_execute_match_merges` `pitch_same_day_result`).
    """
    unplayed_ghost_statuses = {"not_started", "postponed", "canceled"}
    played_statuses = {"finished", "in_play", "awarded", "suspended"}

    def _is_played(r: tuple) -> bool:
        return (
            r[8] in played_statuses
            or _has_any_score_phase(r)
            or r[10] is not None
            or r[0] in played_fact_mids
        )

    def _is_unplayed_ghost(r: tuple) -> bool:
        return (
            r[8] in unplayed_ghost_statuses
            and not _has_any_score_phase(r)
            and r[10] is None
            and r[0] not in played_fact_mids
        )

    c_played, d_played = _is_played(c_rec), _is_played(d_rec)
    c_ghost, d_ghost = _is_unplayed_ghost(c_rec), _is_unplayed_ghost(d_rec)

    if c_played and d_played:
        c_ko = c_rec[20] if len(c_rec) > 20 else None
        d_ko = d_rec[20] if len(d_rec) > 20 else None
        ko_ok = (c_ko is None or d_ko is None or abs((c_ko - d_ko).total_seconds()) <= 7200)
        if (
            c_rec[8] == "finished"
            and d_rec[8] == "finished"
            and c_rec[3] is not None
            and d_rec[3] is not None
            and c_rec[3] == d_rec[3]
            and c_rec[6] is not None
            and c_rec[7] is not None
            and (c_rec[6], c_rec[7]) == (d_rec[6], d_rec[7])
            and _score_phases_compatible(c_rec, d_rec)
            and ko_ok
        ):
            return (c_rec, d_rec, "pitch_same_day_result") if promote_dup_key else (d_rec, c_rec, "pitch_same_day_result")
        raise ValueError(
            f"CONFLICTING_OVERLAPPING_PLAYED_FIXTURES: canon match={c_rec[0]} "
            f"({c_rec[3]}, {c_rec[8]}, {c_rec[6]}-{c_rec[7]}) vs dup match={d_rec[0]} "
            f"({d_rec[3]}, {d_rec[8]}, {d_rec[6]}-{d_rec[7]})"
        )
    if d_played and c_ghost:
        return c_rec, d_rec, "team_rotation_ghost"
    if c_played and d_ghost:
        return d_rec, c_rec, "team_rotation_ghost"
    if c_ghost and d_ghost:
        return (c_rec, d_rec, "team_rotation_ghost") if promote_dup_key else (d_rec, c_rec, "team_rotation_ghost")
    raise ValueError(
        f"AMBIGUOUS_OVERLAPPING_FIXTURE_STATE: canon match={c_rec[0]} ({c_rec[8]}) vs dup match={d_rec[0]} ({d_rec[8]})"
    )


def _pick_agg_reader(conn, calc_conn):
    """Return a connection that can SELECT from `agg.*` without opening `_LazyCalcConn` when `conn` can already read it."""
    try:
        has_usage = bool(conn.execute("SELECT has_schema_privilege(current_user, 'agg', 'USAGE')").fetchone()[0])
        if has_usage:
            has_tbl = bool(conn.execute("SELECT to_regclass('agg.player_match_grades') IS NOT NULL").fetchone()[0])
            if not has_tbl or bool(
                conn.execute("SELECT has_table_privilege(current_user, 'agg.player_match_grades', 'SELECT')").fetchone()[0]
            ):
                return conn
    except Exception:
        pass
    return calc_conn


def _preflight_match_merge_pairs(
    conn,
    agg_reader,
    merge_pairs: list[tuple[int, int, int, str, tuple, tuple]],
    *,
    allow_loser_forecasts: bool = False,
    team_id_remap: tuple[int, int] | None = None,
) -> list[dict]:
    """Inspect every proposed `(d_mid, c_mid, sid, rule, d_rec, c_rec)` pair for protected matches, archive/cup
    editions, round conflicts, FK payload conflicts, retained forecast logs, and published grade/round_teams
    conflicts BEFORE any write (PN-109 / PN-110).
    """
    from .reconcile import (
        _PITCH_DUP_COALESCIBLE_TABLES,
        _PRE_MATCH_GHOST_TABLES,
        _SAME_DAY_KNOCKOUT_ROUND_RE,
        _find_fk_table_conflict,
        _find_played_fact_mids,
        _load_core_match_table_cols,
        _starters_match_both_teams,
    )
    from ..open_matchday_restore import IDS as _OMD_PROTECTED_IDS

    if not merge_pairs:
        return []

    core_table_cols = _load_core_match_table_cols(conn)
    all_mids = sorted({m for d, c, *_ in merge_pairs for m in (d, c)})
    all_eds = sorted({ed for *_, dr, cr in merge_pairs for ed in (dr[2], cr[2]) if ed is not None})
    ed_keys = (
        {
            int(r[0]): (r[1], r[2])
            for r in conn.execute(
                "SELECT id, archive_key, cup_key FROM core.competition_seasons WHERE id = ANY(%s)",
                (all_eds,),
            ).fetchall()
        }
        if all_eds
        else {}
    )
    match_sources = {
        int(r[0]): str(r[1])
        for r in conn.execute("SELECT id, source::text FROM core.matches WHERE id = ANY(%s)", (all_mids,)).fetchall()
    }
    omd_or_attest = (
        {int(r[0]) for r in conn.execute("SELECT DISTINCT match_id FROM core.team_side_corrections WHERE match_id = ANY(%s)", (all_mids,))}
        | {int(r[0]) for r in conn.execute("SELECT DISTINCT match_id FROM core.archive_match_attestations WHERE match_id = ANY(%s)", (all_mids,))}
        | (set(_OMD_PROTECTED_IDS) & set(all_mids))
    )
    score_sel = {
        int(r[0])
        for r in conn.execute("SELECT DISTINCT match_id FROM core.match_score_selections WHERE match_id = ANY(%s)", (all_mids,))
    }

    keys_by_mid: dict[int, list[dict]] = {}
    for mid, prov, pkey, is_cur in conn.execute(
        """SELECT entity_id, provider::text, provider_key, is_current
           FROM core.provider_ids
           WHERE entity_type = 'match' AND entity_id = ANY(%s)
           ORDER BY entity_id, provider, is_current DESC, provider_key""",
        (all_mids,),
    ).fetchall():
        keys_by_mid.setdefault(int(mid), []).append({"provider": prov, "key": pkey, "is_current": bool(is_cur)})

    team_ids = sorted({t for *_, dr, cr in merge_pairs for t in (dr[4], dr[5], cr[4], cr[5]) if t is not None})
    team_names = dict(
        conn.execute("SELECT id, name FROM core.teams WHERE id = ANY(%s)", (team_ids,)).fetchall()
    ) if team_ids else {}

    same_day_probe = sorted({
        (int(sid), int(m))
        for d_mid, c_mid, sid, rule, _dr, _cr in merge_pairs
        if rule == "pitch_same_day_result"
        for m in (d_mid, c_mid)
    })
    same_day_facts = _find_played_fact_mids(conn, same_day_probe) if same_day_probe else set()

    agg_inspected = agg_reader is not None
    forecast_mids: set[int] = set()
    lineup_forecast_mids: set[tuple[int, int]] = set()
    agg_tables: set[str] = set()
    if agg_inspected:
        agg_tables = {
            r[0]
            for r in agg_reader.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'agg' AND table_type = 'BASE TABLE'"
            ).fetchall()
        }
        if "match_forecast_log" in agg_tables:
            forecast_mids = {
                int(r[0])
                for r in agg_reader.execute(
                    "SELECT match_id FROM agg.match_forecast_log WHERE match_id = ANY(%s)",
                    (all_mids,),
                ).fetchall()
            }
        if "match_lineup_forecasts" in agg_tables:
            lineup_forecast_mids = {
                (int(r[0]), int(r[1]))
                for r in agg_reader.execute(
                    "SELECT season_id, match_id FROM agg.match_lineup_forecasts WHERE match_id = ANY(%s)",
                    (all_mids,),
                ).fetchall()
            }

    reports: list[dict] = []
    for d_mid, c_mid, sid, rule, d_rec, c_rec in merge_pairs:
        if rule == "pitch_same_day_result":
            skip_tables = _PITCH_DUP_COALESCIBLE_TABLES
        elif rule == "team_rotation_ghost":
            skip_tables = _PRE_MATCH_GHOST_TABLES
        else:
            skip_tables = frozenset()
        fk_conflict = _find_fk_table_conflict(
            conn,
            sid,
            d_mid,
            c_mid,
            core_table_cols=core_table_cols,
            skip_tables=skip_tables,
            team_id_remap=team_id_remap,
        )
        loser_flog = d_mid in forecast_mids
        keeper_flog = c_mid in forecast_mids
        loser_lf = (sid, d_mid) in lineup_forecast_mids
        keeper_lf = (sid, c_mid) in lineup_forecast_mids

        first_z_conflict = False
        round_team_conflict = False
        if agg_inspected:
            if "player_match_grades" in agg_tables:
                first_z_conflict = bool(
                    agg_reader.execute(
                        """SELECT EXISTS (
                             SELECT 1 FROM agg.player_match_grades d
                             JOIN agg.player_match_grades c
                               ON c.season_id = d.season_id AND c.player_id = d.player_id AND c.match_id = %s
                             WHERE d.season_id = %s AND d.match_id = %s
                               AND c.first_z IS NOT NULL AND d.first_z IS NOT NULL
                               AND c.first_z <> d.first_z
                           )""",
                        (c_mid, sid, d_mid),
                    ).fetchone()[0]
                )
            if "round_teams" in agg_tables:
                round_team_conflict = bool(
                    agg_reader.execute(
                        """SELECT EXISTS (
                             SELECT 1 FROM agg.round_teams d
                             JOIN agg.round_teams c
                               ON c.competition_season_id = d.competition_season_id
                              AND c.round_key = d.round_key
                              AND c.player_id = d.player_id
                              AND c.match_id = %s
                             WHERE d.match_id = %s
                           )""",
                        (c_mid, d_mid),
                    ).fetchone()[0]
                )

        d_ed_ak_ck = ed_keys.get(d_rec[2]) if d_rec[2] is not None else None
        c_ed_ak_ck = ed_keys.get(c_rec[2]) if c_rec[2] is not None else None
        d_src = match_sources.get(d_mid)
        c_src = match_sources.get(c_mid)
        archive_or_cup_blocked = (
            d_src in ("open_matchday", "archive")
            or c_src in ("open_matchday", "archive")
            or (d_ed_ak_ck is not None and (d_ed_ak_ck[0] is not None or d_ed_ak_ck[1] is not None))
            or (c_ed_ak_ck is not None and (c_ed_ak_ck[0] is not None or c_ed_ak_ck[1] is not None))
        )

        same_day_blocked = None
        if rule == "pitch_same_day_result":
            d_ko = d_rec[20] if len(d_rec) > 20 else None
            c_ko = c_rec[20] if len(c_rec) > 20 else None
            if d_ko is not None and c_ko is not None and abs((d_ko - c_ko).total_seconds()) > 7200:
                same_day_blocked = "CONFLICTING_SAME_DAY_KICKOFF"
            elif d_rec[9] is not None and c_rec[9] is not None and d_rec[9] != c_rec[9]:
                r_info = conn.execute(
                    "SELECT stage::text, name FROM core.rounds WHERE id = ANY(%s)",
                    ([d_rec[9], c_rec[9]],),
                ).fetchall()
                if len(r_info) < 2 or any(
                    stg != "regular" or _SAME_DAY_KNOCKOUT_ROUND_RE.search(rname or "")
                    for stg, rname in r_info
                ):
                    same_day_blocked = "CONFLICTING_SAME_DAY_KNOCKOUT_ROUND"
            elif d_mid in same_day_facts and c_mid in same_day_facts:
                # Note: during pre-repoint team rotation, normalize dup/canon sides via caller's team IDs
                s_d = set(
                    conn.execute(
                        "SELECT team_id, player_id FROM core.lineup_players WHERE season_id=%s AND match_id=%s AND is_starter IS TRUE AND team_id IS NOT NULL",
                        (sid, d_mid),
                    ).fetchall()
                )
                s_c = set(
                    conn.execute(
                        "SELECT team_id, player_id FROM core.lineup_players WHERE season_id=%s AND match_id=%s AND is_starter IS TRUE AND team_id IS NOT NULL",
                        (sid, c_mid),
                    ).fetchall()
                )
                # Map d_rec's team IDs onto c_rec's team IDs when preflighting pre-repoint rotation pairs
                t_map = {d_rec[4]: c_rec[4], d_rec[5]: c_rec[5]}
                s_d_norm = {(t_map.get(t, t), p) for t, p in s_d}
                if not _starters_match_both_teams(s_d_norm, s_c, c_rec[4], c_rec[5]):
                    same_day_blocked = "CONFLICTING_SAME_DAY_STARTERS"

        blocked_reason = None
        if d_mid in omd_or_attest or c_mid in omd_or_attest:
            blocked_reason = "PROTECTED_ARCHIVE_OR_CORRECTION"
        elif archive_or_cup_blocked:
            blocked_reason = "PROTECTED_ARCHIVE_OR_CUP_EDITION"
        elif d_mid in score_sel:
            blocked_reason = "PROTECTED_MATCH_SCORE_SELECTION"
        elif rule == "explicit_match_pair" and d_rec[9] is not None and c_rec[9] is not None and d_rec[9] != c_rec[9]:
            blocked_reason = "CONFLICTING_ROUND_ID"
        elif same_day_blocked is not None:
            blocked_reason = same_day_blocked
        elif fk_conflict is not None:
            blocked_reason = f"CONFLICTING_{fk_conflict.upper()}_PAYLOAD"
        elif not agg_inspected:
            blocked_reason = "AGG_NOT_INSPECTED"
        elif round_team_conflict:
            blocked_reason = "CONFLICTING_ROUND_TEAM_SELECTION"
        elif first_z_conflict and rule != "pitch_same_day_result":
            blocked_reason = "CONFLICTING_PUBLISHED_FIRST_GRADE"
        elif loser_flog and not allow_loser_forecasts:
            blocked_reason = "DUAL_PUBLISHED_FORECAST_LOG" if keeper_flog else "LOSER_RETAINED_FORECAST_LOG"
        elif loser_lf and not allow_loser_forecasts:
            blocked_reason = "DUAL_LINEUP_FORECAST" if keeper_lf else "LOSER_RETAINED_LINEUP_FORECAST"

        reports.append({
            "dup_mid": d_mid,
            "canon_mid": c_mid,
            "season_id": sid,
            "competition_season_id": c_rec[2],
            "rule": rule,
            "dup_date": str(d_rec[3]) if d_rec[3] is not None else None,
            "canon_date": str(c_rec[3]) if c_rec[3] is not None else None,
            "home_team": team_names.get(c_rec[4]),
            "away_team": team_names.get(c_rec[5]),
            "dup_status": d_rec[8],
            "canon_status": c_rec[8],
            "dup_score": [d_rec[6], d_rec[7]],
            "dup_ht": [d_rec[11], d_rec[12]],
            "canon_score": [c_rec[6], c_rec[7]],
            "canon_ht": [c_rec[11], c_rec[12]],
            "dup_keys": keys_by_mid.get(d_mid, []),
            "canon_keys": keys_by_mid.get(c_mid, []),
            "fk_conflict": fk_conflict,
            "agg_inspected": agg_inspected,
            "loser_forecast_log": loser_flog,
            "keeper_forecast_log": keeper_flog,
            "loser_lineup_forecast": loser_lf,
            "keeper_lineup_forecast": keeper_lf,
            "blocked_reason": blocked_reason,
            "would_merge": blocked_reason is None,
        })
    return reports


def _require_autocommit_core_conn(conn, mode_label: str) -> None:
    """Require an idle autocommit core connection before apply mutations so Beat 1+2 commits before Beat 3 agg cleanup."""
    if hasattr(conn, "autocommit") and not conn.autocommit:
        raise RuntimeError(
            f"AUTOCOMMIT_CORE_CONN_REQUIRED ({mode_label}): apply requires an autocommit core connection "
            "so core changes commit before separate calc_conn aggregate cleanup"
        )
    if (
        hasattr(conn, "info")
        and conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE
    ):
        raise RuntimeError(
            f"IDLE_CORE_CONN_REQUIRED ({mode_label}): core connection must be idle before apply"
        )


def _copy_loser_forecasts_prelock(
    agg_target,
    pairs: list[tuple[int, int, int]],
    *,
    core_conn=None,
) -> tuple[dict[str, int], list[tuple[int, int]], list[tuple[int, int]]]:
    """Non-destructively copy retained loser forecast rows onto keepers on `agg_target` BEFORE `conn` acquires
    `FOR UPDATE` on `core.matches` (PN-109 / PN-110).

    Uses `INSERT ... SELECT ... ON CONFLICT (match_id) DO NOTHING` and returns `(stats, copied_flog, copied_lf)`
    tracking ONLY newly inserted copies so the caller can compensating-delete any copy whose pair was skipped or
    rolled back without touching pre-existing keeper forecasts.
    """
    stats = {
        "forecast_log_copied": 0,
        "forecast_log_already_on_keeper": 0,
        "lineup_forecasts_copied": 0,
        "lineup_forecasts_already_on_keeper": 0,
    }
    copied_flog: list[tuple[int, int]] = []
    copied_lf: list[tuple[int, int]] = []
    if not pairs or agg_target is None:
        return stats, copied_flog, copied_lf
    cols_by_table: dict[str, list[str]] = {}
    for tname, cname in agg_target.execute(
        """SELECT table_name, column_name
           FROM information_schema.columns
           WHERE table_schema = 'agg'
             AND table_name IN ('match_forecast_log', 'match_lineup_forecasts')
           ORDER BY table_name, ordinal_position"""
    ).fetchall():
        cols_by_table.setdefault(str(tname), []).append(str(cname))
    if not cols_by_table:
        return stats, copied_flog, copied_lf

    ordered = sorted({(int(d), int(c), int(s)) for d, c, s in pairs}, key=lambda x: (x[2], x[0]))
    with agg_target.transaction():
        for tbl, stat_prefix, copied_list in (
            ("match_forecast_log", "forecast_log", copied_flog),
            ("match_lineup_forecasts", "lineup_forecasts", copied_lf),
        ):
            all_cols = cols_by_table.get(tbl)
            if not all_cols or "match_id" not in all_cols:
                continue
            other_cols = [c for c in all_cols if c != "match_id"]
            ins_cols = sql.SQL(", ").join(sql.Identifier(c) for c in ("match_id", *other_cols))
            sel_cols = sql.SQL(", ").join(sql.Identifier(c) for c in other_cols)
            for d_mid, c_mid, sid in ordered:
                has_d = bool(
                    agg_target.execute(
                        sql.SQL("SELECT 1 FROM agg.{t} WHERE match_id = %s AND season_id = %s").format(
                            t=sql.Identifier(tbl)
                        ),
                        (d_mid, sid),
                    ).fetchone()
                )
                if not has_d:
                    continue
                rc = agg_target.execute(
                    sql.SQL(
                        """INSERT INTO agg.{t} ({ins_cols})
                           SELECT %s, {sel_cols}
                           FROM agg.{t}
                           WHERE match_id = %s AND season_id = %s
                           ON CONFLICT (match_id) DO NOTHING"""
                    ).format(t=sql.Identifier(tbl), ins_cols=ins_cols, sel_cols=sel_cols),
                    (c_mid, d_mid, sid),
                ).rowcount or 0
                if rc > 0:
                    stats[f"{stat_prefix}_copied"] += rc
                    copied_list.append((sid, c_mid))
                else:
                    stats[f"{stat_prefix}_already_on_keeper"] += 1
    if (
        agg_target is not core_conn
        and hasattr(agg_target, "info")
        and agg_target.info.transaction_status != psycopg.pq.TransactionStatus.IDLE
    ):
        agg_target.commit()
    return stats, copied_flog, copied_lf


def _rollback_unmerged_copied_forecasts(
    agg_target,
    copied_flog: list[tuple[int, int]],
    copied_lf: list[tuple[int, int]],
    merged_keepers: set[int],
    *,
    core_conn=None,
) -> None:
    """Compensating-delete ONLY forecast copies newly inserted by `_copy_loser_forecasts_prelock` for unmerged keepers."""
    unmerged_flog = [(s, c) for s, c in copied_flog if c not in merged_keepers]
    unmerged_lf = [(s, c) for s, c in copied_lf if c not in merged_keepers]
    if not (unmerged_flog or unmerged_lf) or agg_target is None:
        return
    with agg_target.transaction():
        for sid, c_mid in unmerged_flog:
            agg_target.execute(
                "DELETE FROM agg.match_forecast_log WHERE match_id = %s AND season_id = %s",
                (c_mid, sid),
            )
        for sid, c_mid in unmerged_lf:
            agg_target.execute(
                "DELETE FROM agg.match_lineup_forecasts WHERE match_id = %s AND season_id = %s",
                (c_mid, sid),
            )
    if (
        agg_target is not core_conn
        and hasattr(agg_target, "info")
        and agg_target.info.transaction_status != psycopg.pq.TransactionStatus.IDLE
    ):
        agg_target.commit()


def _close_identity_reviews(
    cur,
    *,
    entity_type: str,
    reason: str,
    resolved_entity_id: int,
    provider: str | None = None,
    provider_keys: list[str] | None = None,
    exact_candidate_pair: list[int] | None = None,
) -> int:
    """Close pending `ops.identity_review` rows resolved by a deterministic repair (GH #418 / Reep unblock).

    Matches ONLY provider-qualified keys or exact unordered candidate pairs so unrelated pending reviews
    sharing one endpoint are NEVER closed by mistake.
    """
    if not cur.execute("SELECT to_regclass('ops.identity_review') IS NOT NULL").fetchone()[0]:
        return 0
    closed = 0
    if provider and provider_keys:
        rc = cur.execute(
            """UPDATE ops.identity_review
               SET status = 'linked',
                   resolved_entity_id = %s,
                   resolved_at = now(),
                   updated_at = now()
               WHERE entity_type = %s
                 AND provider = %s
                 AND reason = %s
                 AND status = 'pending'
                 AND provider_key = ANY(%s)""",
            (resolved_entity_id, entity_type, provider, reason, sorted(set(provider_keys))),
        ).rowcount or 0
        closed += rc
    if exact_candidate_pair:
        exact_sorted = sorted(set(int(x) for x in exact_candidate_pair))
        rc = cur.execute(
            """UPDATE ops.identity_review
               SET status = 'linked',
                   resolved_entity_id = %s,
                   resolved_at = now(),
                   updated_at = now()
               WHERE entity_type = %s
                 AND reason = %s
                 AND status = 'pending'
                 AND (
                   SELECT array_agg(x ORDER BY x) FROM unnest(candidate_entity_ids) AS x
                 ) = %s::integer[]""",
            (resolved_entity_id, entity_type, reason, exact_sorted),
        ).rowcount or 0
        closed += rc
    return closed


def _rekey_and_purge_rotated_team_agg(conn, agg_target, d_id: int, c_id: int) -> dict:
    """Beat 3 aggregate consolidation after team-key rotation (PN-110).

    1. Runs `purge_merged_team_agg` on `d_id`.
    2. Rekeys retained surviving-match/player `agg.*` rows (`d_id -> c_id`, preserving `first_z` grades & awards).
    3. Purges rebuildable team-keyed `agg.*` rows for `d_id` in PK order.
    4. Audits EVERY `agg.*` base table with a team reference column (`team_id`, `latest_team_id`, `similar_team_id`)
       so `agg_status="ok"` is returned ONLY when ZERO residual `d_id` references remain.
    """
    from .ownership import (
        _delete_agg_pk_ordered,
        _load_agg_table_pks,
        _run_agg_tx_with_retry,
    )
    from .reconcile import purge_merged_team_agg

    agg_ok = True
    rows_deleted = 0
    rows_rekeyed = 0

    t_agg_rep = purge_merged_team_agg(
        conn, agg_target, team_ids=[d_id], dry_run=False, rebuild_historical=False,
    )
    rows_deleted += int(t_agg_rep.get("rows_deleted", 0))
    if t_agg_rep.get("status") != "ok":
        agg_ok = False

    agg_pks = _load_agg_table_pks(agg_target)
    existing_cols: dict[str, set[str]] = {}
    for tname, cname in agg_target.execute(
        """SELECT c.table_name, c.column_name
           FROM information_schema.columns c
           JOIN information_schema.tables t
             ON t.table_schema = c.table_schema AND t.table_name = c.table_name
           WHERE c.table_schema = 'agg' AND t.table_type = 'BASE TABLE'"""
    ).fetchall():
        existing_cols.setdefault(str(tname), set()).add(str(cname))

    # Retained surviving-match / player tables: rekey team reference from d_id -> c_id (conflict-safe if col in PK).
    rekey_specs = (
        ("player_match_grades", "team_id"),
        ("round_teams", "team_id"),
        ("round_season_race", "team_id"),
        ("player_power_matches", "team_id"),
        ("player_power", "team_id"),
        ("player_list_editions", "latest_team_id"),
        ("player_season_stats", "team_id"),
        ("player_award", "team_id"),
        ("player_award_honours", "team_id"),
        ("player_award_ranking", "team_id"),
        ("player_breakouts", "team_id"),
        ("player_level", "team_id"),
        ("player_level_cells", "team_id"),
        ("player_team_fit", "team_id"),
        ("player_returns", "team_id"),
    )
    for tbl, col in rekey_specs:
        if tbl not in existing_cols or col not in existing_cols[tbl]:
            continue
        pk_cols = agg_pks.get(tbl) or ()
        if col in pk_cols:
            other_pk = [k for k in pk_cols if k != col]

            def _do_rekey_pk(t_name=tbl, c_name=col, opk=other_pk):
                with agg_target.transaction():
                    del_cnt = 0
                    if opk:
                        cond = sql.SQL(" AND ").join(
                            sql.SQL("c.{k} = d.{k}").format(k=sql.Identifier(k)) for k in opk
                        )
                        del_cnt = agg_target.execute(
                            sql.SQL(
                                """DELETE FROM agg.{t} d
                                   WHERE d.{c} = %s
                                     AND EXISTS (SELECT 1 FROM agg.{t} c WHERE c.{c} = %s AND {cond})"""
                            ).format(t=sql.Identifier(t_name), c=sql.Identifier(c_name), cond=cond),
                            (d_id, c_id),
                        ).rowcount or 0
                    upd_cnt = agg_target.execute(
                        sql.SQL("UPDATE agg.{t} SET {c} = %s WHERE {c} = %s").format(
                            t=sql.Identifier(t_name), c=sql.Identifier(c_name)
                        ),
                        (c_id, d_id),
                    ).rowcount or 0
                    return (del_cnt, upd_cnt)

            ok, res = _run_agg_tx_with_retry(agg_target, _do_rekey_pk, label=f"rotate_team_key_rekey:{tbl}")
            if not ok:
                agg_ok = False
            elif res:
                rows_deleted += int(res[0])
                rows_rekeyed += int(res[1])
        else:
            def _do_rekey_nonpk(t_name=tbl, c_name=col):
                with agg_target.transaction():
                    return agg_target.execute(
                        sql.SQL("UPDATE agg.{t} SET {c} = %s WHERE {c} = %s").format(
                            t=sql.Identifier(t_name), c=sql.Identifier(c_name)
                        ),
                        (c_id, d_id),
                    ).rowcount or 0

            ok, cnt = _run_agg_tx_with_retry(agg_target, _do_rekey_nonpk, label=f"rotate_team_key_rekey:{tbl}")
            if not ok:
                agg_ok = False
            else:
                rows_rekeyed += int(cnt or 0)

    # Rebuildable team-keyed agg tables: delete merged dup_id rows in PK order.
    purge_tables = (
        "team_elo",
        "team_power",
        "lineup_usuals",
        "team_season_style",
        "team_game_states",
        "team_levels",
        "team_squad_profile",
        "season_projections",
        "season_projection_places",
        "cup_stage_odds",
        "club_season_directory",
        "edition_table_form",
        "player_list_teams",
        "match_probable_lineups",
        "match_probable_lineup_players",
    )
    for tbl in purge_tables:
        if tbl not in existing_cols or "team_id" not in existing_cols[tbl]:
            continue
        pk_cols = agg_pks.get(tbl)

        def _do_purge(t_name=tbl, pk=pk_cols):
            return _delete_agg_pk_ordered(
                agg_target,
                sql.Identifier("agg"),
                sql.Identifier(t_name),
                "a",
                pk,
                sql.SQL("a.team_id = %s"),
                (d_id,),
            )

        ok, cnt = _run_agg_tx_with_retry(agg_target, _do_purge, label=f"rotate_team_key_purge:{tbl}")
        if not ok:
            agg_ok = False
        else:
            rows_deleted += int(cnt or 0)

    # Final audit across EVERY agg.* base table with a team reference column
    residual_tables: list[str] = []
    for tbl, cols in sorted(existing_cols.items()):
        for col in ("team_id", "latest_team_id", "similar_team_id"):
            if col not in cols:
                continue
            has_res = bool(
                agg_target.execute(
                    sql.SQL("SELECT EXISTS (SELECT 1 FROM agg.{t} WHERE {c} = %s)").format(
                        t=sql.Identifier(tbl), c=sql.Identifier(col)
                    ),
                    (d_id,),
                ).fetchone()[0]
            )
            if has_res:
                residual_tables.append(f"{tbl}.{col}")
                agg_ok = False

    return {
        "ok": agg_ok,
        "rows_deleted": rows_deleted,
        "rows_rekeyed": rows_rekeyed,
        "residual_agg_tables": residual_tables,
    }


def repair_match_pairs(
    conn,
    *,
    pairs: Iterable[str | tuple[int, int]],
    allow_same_provider: bool = False,
    allow_loser_forecasts: bool = False,
    adopt_opta_date: bool = True,
    calc_conn=None,
    dry_run: bool = False,
) -> dict:
    """Explicit allowlisted duplicate match pair merger (`--mode repair-match-pairs`, PN-109).

    Fail-closed on invalid/inverted/mismatched/conflicting pairs. Delegates atomic core merge,
    provider_ids rebinding, core.match_redirects, and Beat-2 agg cleanup to `_execute_match_merges`.
    """
    from .reconcile import _can_delete_agg, _drain_fixture_agg_pending, _execute_match_merges

    parsed_pairs = parse_match_pair_specs(pairs)
    got_lock = False
    if not dry_run:
        _require_autocommit_core_conn(conn, "repair-match-pairs")
        got_lock = bool(
            conn.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0]
        )
        if not got_lock:
            return {"status": "locked", "dry_run": False, "pairs_found": len(parsed_pairs), "matches_merged": 0}
    try:
        agg_target = calc_conn or conn
        if not dry_run:
            if not _can_delete_agg(agg_target, require_grade_write=True):
                raise RuntimeError("CALC_CONN_REQUIRED_FOR_AGG_CLEANUP: pass --calc-database-url / V2_CALC_DATABASE_URL")
            if not conn.execute("SELECT to_regclass('core.match_redirects') IS NOT NULL").fetchone()[0]:
                raise RuntimeError("MIGRATION_195_REQUIRED: core.match_redirects must exist before merging matches")

        all_mids = sorted({m for d, c in parsed_pairs for m in (d, c)})
        rows = conn.execute(f"{_MATCH_REC_SELECT} WHERE id = ANY(%s)", (all_mids,)).fetchall()
        by_mid = {int(r[0]): r for r in rows}

        # Support safe retry after a previous incomplete agg drain: accept a missing loser ONLY if
        # core.match_redirects already maps it directly to the requested surviving keeper!
        missing_dups = [d for d, _c in parsed_pairs if d not in by_mid]
        existing_redirects: dict[int, int] = {}
        if missing_dups and conn.execute("SELECT to_regclass('core.match_redirects') IS NOT NULL").fetchone()[0]:
            existing_redirects = {
                int(r[0]): int(r[1])
                for r in conn.execute(
                    "SELECT old_match_id, match_id FROM core.match_redirects WHERE old_match_id = ANY(%s)",
                    (missing_dups,),
                ).fetchall()
            }

        team_ids = sorted({t for r in rows for t in (r[4], r[5]) if t is not None})
        team_root: dict[int, int] = {}
        if team_ids:
            for tid, merged_into in conn.execute(
                "SELECT id, merged_into FROM core.teams WHERE id = ANY(%s)", (team_ids,)
            ).fetchall():
                team_root[int(tid)] = int(merged_into) if merged_into is not None else int(tid)

        cur_provs_by_mid: dict[int, set[str]] = {m: set() for m in all_mids}
        for mid, prov in conn.execute(
            """SELECT entity_id, provider::text
               FROM core.provider_ids
               WHERE entity_type = 'match' AND entity_id = ANY(%s) AND is_current""",
            (all_mids,),
        ).fetchall():
            cur_provs_by_mid[int(mid)].add(str(prov))

        unplayed_statuses = {"not_started", "postponed"}
        merge_pairs: list[tuple[int, int, int, str, tuple, tuple]] = []
        already_redirected_pairs: list[tuple[int, int]] = []
        for d_mid, c_mid in parsed_pairs:
            if c_mid not in by_mid:
                raise ValueError(f"Canonical match id={c_mid} not found")
            if d_mid not in by_mid:
                if not dry_run and existing_redirects.get(d_mid) == c_mid:
                    already_redirected_pairs.append((d_mid, c_mid))
                    continue
                raise ValueError(f"Loser match id={d_mid} not found")
            d_rec, c_rec = by_mid[d_mid], by_mid[c_mid]
            if d_rec[1] != c_rec[1]:
                raise ValueError(f"Cross-season pair refused: dup {d_mid} (season={d_rec[1]}) vs canon {c_mid} (season={c_rec[1]})")
            if d_rec[2] != c_rec[2]:
                raise ValueError(f"Cross-edition pair refused: dup {d_mid} (ed={d_rec[2]}) vs canon {c_mid} (ed={c_rec[2]})")
            d_ht = team_root.get(d_rec[4], d_rec[4])
            d_at = team_root.get(d_rec[5], d_rec[5])
            c_ht = team_root.get(c_rec[4], c_rec[4])
            c_at = team_root.get(c_rec[5], c_rec[5])
            if (d_ht, d_at) != (c_ht, c_at):
                raise ValueError(
                    f"Team mismatch refused: dup {d_mid} ({d_ht} vs {d_at}) != canon {c_mid} ({c_ht} vs {c_at})"
                )
            if not _score_phases_compatible(d_rec, c_rec):
                raise ValueError(f"Score-phase conflict refused on pair {d_mid}:{c_mid}")
            if d_rec[9] is not None and c_rec[9] is not None and d_rec[9] != c_rec[9]:
                raise ValueError(f"Round mismatch refused on pair {d_mid}:{c_mid} (round {d_rec[9]} vs {c_rec[9]})")
            if d_rec[3] is None or c_rec[3] is None:
                raise ValueError(f"Missing match_date on pair {d_mid}:{c_mid}")
            dd = abs((d_rec[3] - c_rec[3]).days)
            same_scores = (
                d_rec[6] is not None
                and d_rec[7] is not None
                and (d_rec[6], d_rec[7]) == (c_rec[6], c_rec[7])
            )
            both_unplayed = d_rec[8] in unplayed_statuses and c_rec[8] in unplayed_statuses
            if not (dd <= 2 or (same_scores and dd <= 14) or (both_unplayed and dd <= 21)):
                raise ValueError(
                    f"Date delta too wide ({dd}d) on pair {d_mid}:{c_mid} ({d_rec[3]} vs {c_rec[3]})"
                )
            d_provs = cur_provs_by_mid.get(d_mid, set())
            c_provs = cur_provs_by_mid.get(c_mid, set())
            if not allow_same_provider:
                if "opta" not in d_provs or "pitchapi" in d_provs:
                    raise ValueError(
                        f"Pair {d_mid}:{c_mid} refused: dup {d_mid} must be Opta-only (providers={sorted(d_provs)}); "
                        "check pair order <dup>:<canon> or pass --allow-same-provider"
                    )
                if "pitchapi" not in c_provs or "opta" in c_provs:
                    raise ValueError(
                        f"Pair {d_mid}:{c_mid} refused: canon {c_mid} must be PitchAPI-only (providers={sorted(c_provs)}); "
                        "check pair order <dup>:<canon> or pass --allow-same-provider"
                    )
            merge_pairs.append((d_mid, c_mid, int(c_rec[1]), "explicit_match_pair", d_rec, c_rec))

        agg_reader = _pick_agg_reader(conn, calc_conn) if dry_run else agg_target
        pair_reports = _preflight_match_merge_pairs(
            conn, agg_reader, merge_pairs, allow_loser_forecasts=allow_loser_forecasts
        )
        blocked = [r for r in pair_reports if r["blocked_reason"] is not None]
        plan = {
            "status": "ok",
            "dry_run": dry_run,
            "agg_inspected": agg_reader is not None,
            "pairs_found": len(merge_pairs),
            "blocked_count": len(blocked),
            "matches_merged": 0,
            "agg_rows_deleted": 0,
            "agg_status": "dry_run" if dry_run else "pending",
            "reviews_closed": 0,
            "forecasts_reconciled": {
                "forecast_log_copied": 0,
                "forecast_log_already_on_keeper": 0,
                "lineup_forecasts_copied": 0,
                "lineup_forecasts_already_on_keeper": 0,
            },
            "pairs": pair_reports,
        }
        if dry_run:
            return plan
        if blocked:
            reasons = ", ".join(f"{r['dup_mid']}:{r['canon_mid']}={r['blocked_reason']}" for r in blocked)
            raise ValueError(f"Refusing repair-match-pairs; blocked pairs: {reasons}")

        drain_summary: dict = {"agg_rows_deleted": 0}
        _drain_fixture_agg_pending(conn, agg_target, drain_summary)
        if drain_summary.get("status") == "incomplete":
            plan["agg_status"] = "incomplete"
            plan["status"] = "incomplete"
            return plan

        copied_flog: list[tuple[int, int]] = []
        copied_lf: list[tuple[int, int]] = []
        if allow_loser_forecasts and merge_pairs:
            fc_stats, copied_flog, copied_lf = _copy_loser_forecasts_prelock(
                agg_target,
                [(d, c, s) for d, c, s, *_ in merge_pairs],
                core_conn=conn,
            )
            plan["forecasts_reconciled"] = fc_stats
        governed_ht_mids = {
            int(r[0])
            for r in conn.execute(
                "SELECT match_id FROM core.match_score_selections WHERE score_phase = 'half_time' AND match_id = ANY(%s)",
                (all_mids,),
            ).fetchall()
        }
        touched_matches: set[int] = set()
        touched_editions: set[int] = set()
        touched_teams: set[int] = set()
        try:
            merged_count = _execute_match_merges(
                conn,
                agg_target,
                merge_pairs,
                governed_ht_mids,
                touched_matches,
                touched_editions,
                touched_teams,
                drain_summary,
                adopt_opta_date=bool(adopt_opta_date and not allow_same_provider),
                allow_loser_forecasts=allow_loser_forecasts,
                require_opta_to_pitchapi=not allow_same_provider,
            )
        except BaseException:
            _rollback_unmerged_copied_forecasts(agg_target, copied_flog, copied_lf, set(), core_conn=conn)
            raise
        if copied_flog or copied_lf:
            _rollback_unmerged_copied_forecasts(agg_target, copied_flog, copied_lf, touched_matches, core_conn=conn)
        plan["matches_merged"] = int(merged_count)
        plan["already_redirected"] = len(already_redirected_pairs)
        plan["agg_rows_deleted"] = int(drain_summary.get("agg_rows_deleted", 0))
        agg_ok = drain_summary.get("status") != "incomplete"
        plan["agg_status"] = "ok" if agg_ok else "incomplete"
        resolved_pairs = [
            (d_mid, c_mid)
            for d_mid, c_mid, _sid, _rule, _dr, _cr in merge_pairs
            if c_mid in touched_matches
        ] + already_redirected_pairs
        if resolved_pairs:
            closed_cnt = 0
            with conn.transaction():
                for d_mid, c_mid in resolved_pairs:
                    closed_cnt += _close_identity_reviews(
                        conn,
                        entity_type="match",
                        reason="CROSS_PROVIDER_DUPLICATE_MATCH",
                        resolved_entity_id=c_mid,
                        exact_candidate_pair=[d_mid, c_mid],
                    )
            plan["reviews_closed"] = closed_cnt
        if not agg_ok or merged_count != len(merge_pairs):
            plan["status"] = "incomplete"
        return plan
    finally:
        if got_lock:
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")
            except Exception:
                pass


def rotate_team_key(
    conn,
    *,
    canon_id: int,
    dup_id: int,
    provider: str = "pitchapi",
    promote_dup_key: bool = True,
    canon_name: str | None = None,
    allow_loser_forecasts: bool = False,
    calc_conn=None,
    dry_run: bool = False,
) -> dict:
    """Repair a reviewed same-provider mid-season team-key split (`--mode rotate-team-key`, PN-110).

    Example: Serie B Italia `LR Vicenza` (`canon_id=813`, `pitchapi:t_3ve04n`) split mid-season onto
    `Vicenza` (`dup_id=13539`, `pitchapi:t_0oRsTk`) with 27 1-to-1 overlapping fixtures.

    Two-phase atomic architecture (guarded by `vega_v2_panna_sync` session advisory lock):
      - Preflight (BEFORE any write): verify active teams, distinct current `provider` keys, zero H2H,
        same `is_national`/country, strict 1-to-1 overlapping fixtures (ignoring pre-match h2h/forecast
        lineups on unplayed ghosts), and all-or-nothing match merge safety.
      - Atomic Core Transaction (Beat 1 + Beat 2 in ONE `conn` tx, matching Store lock order
        `fixture_ed` -> `core.matches` -> `core.teams` -> `ops.provider_links` -> `ops.reep_links`):
          re-verify state under lock -> repoint `dup_id -> canon_id` on all `dup_id` matches ->
          two-step `core.provider_ids` key rotation preserving retired key as `is_current=false` ->
          date-preserving `core.entity_names` merge -> `as_of`-aware `core.standings_official` merge ->
          non-NULL coalescing non-match team table merge -> mark `dup_id.merged_into = canon_id` ->
          close pending `SAME_PROVIDER_TEAM_SPLIT` reviews -> consolidate ALL overlapping 1-to-1 fixtures
          via `_execute_match_merges(..., in_existing_tx=True)` (rolling back the entire transaction if
          `merged_ov != len(overlap_specs)`!).
      - Post-Commit Beat 3 (`agg_target` + `conn`, safely retryable if `dup_id.merged_into == canon_id`
        with 0 remaining `dup_id` matches): drain `_fixture_agg_pending`, rekey retained surviving-match
        grades/awards/rollups (`team_id: d_id -> c_id`, preserving `first_z`), purge rebuildable `d_id`
        agg tables, audit 0 residual `d_id` references across all `agg.*`, and enqueue `ops.dirty_scopes`.
    """
    from collections import defaultdict
    from .reconcile import (
        _can_delete_agg,
        _drain_fixture_agg_pending,
        _execute_match_merges,
        _find_played_fact_mids,
        _rebind_provider_ids,
        _repoint_team_on_matches,
        filter_safe_rebuild_editions,
    )
    from .reep import rebind_reep_link_key, rebind_reep_links_on_merge

    c_id = int(canon_id)
    d_id = int(dup_id)
    if c_id <= 0 or d_id <= 0:
        raise ValueError("--canon-id and --dup-id must be positive integers")
    if c_id == d_id:
        raise ValueError("--canon-id and --dup-id must be distinct team IDs")
    valid_provs = _valid_providers(conn)
    prov = (provider or "pitchapi").strip()
    if prov not in valid_provs:
        raise ValueError(f"Unknown core.provider: {prov!r}")
    clean_canon_name = canon_name.strip() if canon_name is not None else None
    if canon_name is not None and (not clean_canon_name or not normalize(clean_canon_name)):
        raise ValueError("--canon-name must be a valid non-empty name")

    got_lock = False
    if not dry_run:
        _require_autocommit_core_conn(conn, "rotate-team-key")
        got_lock = bool(
            conn.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0]
        )
        if not got_lock:
            return {"status": "locked", "dry_run": False, "canon_id": c_id, "dup_id": d_id}

    try:
        agg_target = calc_conn or conn
        if not dry_run:
            if not _can_delete_agg(agg_target, require_grade_write=True):
                raise RuntimeError("CALC_CONN_REQUIRED_FOR_AGG_CLEANUP: pass --calc-database-url / V2_CALC_DATABASE_URL")
            if not conn.execute("SELECT to_regclass('core.match_redirects') IS NOT NULL").fetchone()[0]:
                raise RuntimeError("MIGRATION_195_REQUIRED: core.match_redirects must exist before rotating team keys")

        t_rows = conn.execute(
            """SELECT id, name, country_code, coalesce(is_national, false), merged_into
               FROM core.teams
               WHERE id = ANY(%s)
               ORDER BY id""",
            ([min(c_id, d_id), max(c_id, d_id)],),
        ).fetchall()
        by_tid = {int(r[0]): r for r in t_rows}
        if c_id not in by_tid:
            raise ValueError(f"Canonical team id={c_id} not found")
        if d_id not in by_tid:
            raise ValueError(f"Duplicate team id={d_id} not found")
        _, old_canon_name, c_country, c_is_nat, c_merged = by_tid[c_id]
        _, dup_name, d_country, d_is_nat, d_merged = by_tid[d_id]
        if c_merged is not None:
            raise ValueError(f"Canonical team id={c_id} is already merged into {c_merged}; pass the active root")

        # Post-commit Beat-3 recovery path: if core tx already merged dup_id -> canon_id with 0 remaining dup matches,
        # allow re-running rotate-team-key to cleanly drain pending agg journals and finish Beat 3 cleanup!
        if d_merged == c_id and not dry_run:
            rem_dup_m = conn.execute(
                "SELECT count(*) FROM core.matches WHERE home_team_id = %s OR away_team_id = %s",
                (d_id, d_id),
            ).fetchone()[0]
            if rem_dup_m == 0:
                drain_summary: dict = {"agg_rows_deleted": 0}
                _drain_fixture_agg_pending(conn, agg_target, drain_summary)
                drain_ok = drain_summary.get("status") != "incomplete"
                agg_res = _rekey_and_purge_rotated_team_agg(conn, agg_target, d_id, c_id)
                agg_ok = drain_ok and agg_res["ok"]
                ed_rows = [
                    int(r[0])
                    for r in conn.execute(
                        """SELECT DISTINCT competition_season_id FROM core.matches
                           WHERE (home_team_id = %s OR away_team_id = %s)
                             AND season_id >= 2025 AND competition_season_id IS NOT NULL""",
                        (c_id, c_id),
                    ).fetchall()
                ]
                if agg_ok and ed_rows:
                    safe_ed_rows = filter_safe_rebuild_editions(agg_target, sorted(ed_rows), agg_conn=agg_target)
                    with conn.transaction():
                        if safe_ed_rows:
                            conn.execute(
                                """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
                                   SELECT 'competition_season'::ops.scope_kind, NULL::integer, NULL::integer, e
                                   FROM unnest(%s::integer[]) AS e
                                   ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
                                   SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
                                (sorted(safe_ed_rows),),
                            )
                        for ed_id in sorted(ed_rows):
                            _bump_resource_version(conn, "competition_season", ed_id)
                        _bump_resource_version(conn, "home", 1)
                return {
                    "status": "ok" if agg_ok else "incomplete",
                    "resumed_agg_cleanup": True,
                    "dry_run": False,
                    "canon_id": c_id,
                    "dup_id": d_id,
                    "provider": prov,
                    "agg_rows_deleted": int(drain_summary.get("agg_rows_deleted", 0)) + agg_res["rows_deleted"],
                    "agg_rows_rekeyed": agg_res["rows_rekeyed"],
                    "residual_agg_tables": agg_res["residual_agg_tables"],
                    "agg_status": "ok" if agg_ok else "incomplete",
                }
        if d_merged is not None:
            raise ValueError(f"Duplicate team id={d_id} is already merged into {d_merged}")
        if bool(c_is_nat) != bool(d_is_nat):
            raise ValueError(f"Refusing team rotation: is_national mismatch ({c_is_nat} vs {d_is_nat})")
        if c_country and d_country and c_country != d_country:
            raise ValueError(f"Refusing team rotation: country_code mismatch ({c_country!r} vs {d_country!r})")

        h2h = conn.execute(
            """SELECT id FROM core.matches
               WHERE (home_team_id = %s AND away_team_id = %s)
                  OR (home_team_id = %s AND away_team_id = %s)
               LIMIT 1""",
            (c_id, d_id, d_id, c_id),
        ).fetchone()
        if h2h is not None:
            raise ValueError(f"Refusing team rotation: teams {c_id} and {d_id} played head-to-head in match id={h2h[0]}")

        canon_pk = conn.execute(
            """SELECT provider_key FROM core.provider_ids
               WHERE entity_type = 'team' AND provider = %s AND entity_id = %s AND is_current""",
            (prov, c_id),
        ).fetchone()
        dup_pk = conn.execute(
            """SELECT provider_key FROM core.provider_ids
               WHERE entity_type = 'team' AND provider = %s AND entity_id = %s AND is_current""",
            (prov, d_id),
        ).fetchone()
        if canon_pk is None or dup_pk is None:
            raise ValueError(
                f"Both canon id={c_id} and dup id={d_id} must hold current {prov} keys "
                f"(found canon={canon_pk[0] if canon_pk else None!r}, dup={dup_pk[0] if dup_pk else None!r})"
            )
        canon_key, dup_key = str(canon_pk[0]), str(dup_pk[0])
        if canon_key == dup_key:
            raise ValueError(f"Teams {c_id} and {d_id} share identical {prov} key {canon_key!r}")

        # Inspect ALL matches on both teams and classify 1-to-1 overlapping slots per (edition, side, canon_opp)
        both_matches = conn.execute(
            f"{_MATCH_REC_SELECT} WHERE home_team_id IN (%s, %s) OR away_team_id IN (%s, %s) ORDER BY season_id, id",
            (c_id, d_id, c_id, d_id),
        ).fetchall()
        ts_eds = {
            int(r[0])
            for r in conn.execute(
                "SELECT DISTINCT competition_season_id FROM core.team_seasons WHERE team_id = ANY(%s)",
                ([c_id, d_id],),
            ).fetchall()
        }
        opp_tids = sorted({
            int(t) for r in both_matches for t in (r[4], r[5]) if t is not None and int(t) not in (c_id, d_id)
        })
        opp_root: dict[int, int] = {}
        if opp_tids:
            for tid, m_into in conn.execute(
                "SELECT id, merged_into FROM core.teams WHERE id = ANY(%s)", (opp_tids,)
            ).fetchall():
                opp_root[int(tid)] = int(m_into) if m_into is not None else int(tid)

        c_slots: dict[tuple[int, str, int], list[tuple]] = defaultdict(list)
        d_slots: dict[tuple[int, str, int], list[tuple]] = defaultdict(list)
        dup_match_rows: list[tuple[int, int, int | None]] = []
        planned_match_identity: dict[int, tuple] = {}
        all_lock_ed_ids: set[int] = set(ts_eds)
        for r in both_matches:
            planned_match_identity[int(r[0])] = (int(r[1]), r[2], r[4], r[5], r[3])
            ed_id = r[2]
            if ed_id is not None:
                all_lock_ed_ids.add(int(ed_id))
            if r[4] == d_id or r[5] == d_id:
                dup_match_rows.append((int(r[0]), int(r[1]), int(ed_id) if ed_id is not None else None))
            if ed_id is None:
                continue
            if r[4] == c_id and r[5] is not None:
                c_slots[(int(ed_id), "H", opp_root.get(int(r[5]), int(r[5])))].append(r)
            elif r[5] == c_id and r[4] is not None:
                c_slots[(int(ed_id), "A", opp_root.get(int(r[4]), int(r[4])))].append(r)
            elif r[4] == d_id and r[5] is not None:
                d_slots[(int(ed_id), "H", opp_root.get(int(r[5]), int(r[5])))].append(r)
            elif r[5] == d_id and r[4] is not None:
                d_slots[(int(ed_id), "A", opp_root.get(int(r[4]), int(r[4])))].append(r)

        shared_slots = sorted(set(c_slots) & set(d_slots))
        probe_sid_mids: list[tuple[int, int]] = []
        for slot in shared_slots:
            if len(c_slots[slot]) != 1 or len(d_slots[slot]) != 1:
                raise ValueError(
                    f"AMBIGUOUS_OVERLAPPING_FIXTURES on slot {slot}: "
                    f"canon={[r[0] for r in c_slots[slot]]}, dup={[r[0] for r in d_slots[slot]]}"
                )
            probe_sid_mids.append((int(c_slots[slot][0][1]), int(c_slots[slot][0][0])))
            probe_sid_mids.append((int(d_slots[slot][0][1]), int(d_slots[slot][0][0])))

        # Ignore pre-match h2h & forecast lineups when distinguishing unplayed rotation ghosts from played matches!
        played_fact_mids = (
            _find_played_fact_mids(conn, probe_sid_mids, ignore_pre_match=True) if probe_sid_mids else set()
        )
        overlap_specs: list[tuple[int, int, int, str, tuple, tuple]] = []
        max_date_diff = 0
        for slot in shared_slots:
            c_rec = c_slots[slot][0]
            d_rec = d_slots[slot][0]
            loser_rec, keeper_rec, rule = choose_rotation_overlap_keeper(
                c_rec, d_rec, played_fact_mids=played_fact_mids, promote_dup_key=promote_dup_key
            )
            if loser_rec[1] != keeper_rec[1]:
                raise ValueError(f"Cross-season overlap refused on slot {slot}: {loser_rec[0]} vs {keeper_rec[0]}")
            if loser_rec[3] is not None and keeper_rec[3] is not None:
                max_date_diff = max(max_date_diff, abs((loser_rec[3] - keeper_rec[3]).days))
            overlap_specs.append((int(loser_rec[0]), int(keeper_rec[0]), int(keeper_rec[1]), rule, loser_rec, keeper_rec))

        agg_reader = _pick_agg_reader(conn, calc_conn) if dry_run else agg_target
        overlap_reports = _preflight_match_merge_pairs(
            conn,
            agg_reader,
            overlap_specs,
            allow_loser_forecasts=allow_loser_forecasts,
            team_id_remap=(d_id, c_id),
        )
        blocked = [r for r in overlap_reports if r["blocked_reason"] is not None]
        final_canon_name = clean_canon_name or old_canon_name or dup_name
        promoted_key = f"{prov}:{dup_key}" if promote_dup_key else f"{prov}:{canon_key}"
        retired_key = f"{prov}:{canon_key}" if promote_dup_key else f"{prov}:{dup_key}"

        plan = {
            "status": "ok",
            "dry_run": dry_run,
            "agg_inspected": agg_reader is not None,
            "canon_id": c_id,
            "dup_id": d_id,
            "provider": prov,
            "canon_name": final_canon_name,
            "dup_name": dup_name,
            "promoted_key": promoted_key,
            "retired_key": retired_key,
            "dup_matches_total": len(dup_match_rows),
            "overlapping_fixtures_found": len(overlap_specs),
            "overlapping_fixtures_blocked": len(blocked),
            "overlapping_fixtures_merged": 0,
            "max_overlap_date_diff_days": max_date_diff,
            "agg_rows_deleted": 0,
            "agg_rows_rekeyed": 0,
            "residual_agg_tables": [],
            "reviews_closed": 0,
            "agg_status": "dry_run" if dry_run else "pending",
            "forecasts_reconciled": {
                "forecast_log_copied": 0,
                "forecast_log_already_on_keeper": 0,
                "lineup_forecasts_copied": 0,
                "lineup_forecasts_already_on_keeper": 0,
            },
            "overlapping_sample": overlap_reports[:40],
        }
        if dry_run:
            return plan
        if blocked:
            reasons = ", ".join(f"{r['dup_mid']}:{r['canon_mid']}={r['blocked_reason']}" for r in blocked[:10])
            raise ValueError(f"Refusing rotate-team-key before write; blocked overlapping fixtures: {reasons}")

        # Drain any prior pending fixture agg journal BEFORE mutating anything; abort cleanly if incomplete!
        drain_summary: dict = {"agg_rows_deleted": 0}
        _drain_fixture_agg_pending(conn, agg_target, drain_summary)
        if drain_summary.get("status") == "incomplete":
            plan["agg_status"] = "incomplete"
            plan["status"] = "incomplete"
            return plan

        # Non-destructively copy retained loser forecasts onto keepers BEFORE core locks!
        copied_flog_rot: list[tuple[int, int]] = []
        copied_lf_rot: list[tuple[int, int]] = []
        if allow_loser_forecasts and overlap_specs:
            fc_stats, copied_flog_rot, copied_lf_rot = _copy_loser_forecasts_prelock(
                agg_target,
                [(d, c, s) for d, c, s, *_ in overlap_specs],
                core_conn=conn,
            )
            plan["forecasts_reconciled"] = fc_stats

        # === SINGLE ATOMIC CORE TRANSACTION (Beat 1 + Beat 2 together!) ===
        # Lock order matches Store.save_matches & _execute_match_merges:
        #   1. sorted fixture_ed advisory xact locks
        #   2. core.matches (ascending id FOR UPDATE)
        #   3. core.teams (ascending id FOR NO KEY UPDATE)
        #   4. ops.provider_links (ascending provider, provider_key)
        #   5. ops.reep_links
        touched_editions: set[int] = set()
        merged_ov = 0
        reviews_closed = 0
        sorted_lock_eds = sorted(all_lock_ed_ids)
        try:
            with conn.transaction():
                conn.execute("SET LOCAL lock_timeout = '10s'")
                if sorted_lock_eds:
                    conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended('fixture_ed:' || e::text, 0)) FROM unnest(%s::integer[]) AS e",
                        (sorted_lock_eds,),
                    )
                # Lock ALL matches touching c_id or d_id in ascending ID order BEFORE locking core.teams!
                locked_m_rows = conn.execute(
                    """SELECT id, season_id, competition_season_id, home_team_id, away_team_id, match_date
                       FROM core.matches
                       WHERE home_team_id IN (%s, %s) OR away_team_id IN (%s, %s)
                       ORDER BY id
                       FOR UPDATE""",
                    (c_id, d_id, c_id, d_id),
                ).fetchall()
                locked_identity = {int(r[0]): (int(r[1]), r[2], r[3], r[4], r[5]) for r in locked_m_rows}
                locked_m_eds = {int(r[2]) for r in locked_m_rows if r[2] is not None}
                if locked_identity != planned_match_identity or not locked_m_eds.issubset(all_lock_ed_ids):
                    raise RuntimeError(
                        "CONCURRENT_FIXTURE_CHANGE_RETRY: affected match set or fixture identity changed before locks were acquired; re-run command"
                    )
                if any(
                    (r[3] == c_id and r[4] == d_id) or (r[3] == d_id and r[4] == c_id)
                    for r in locked_m_rows
                ):
                    raise ValueError(f"Concurrent head-to-head match detected between teams {c_id} and {d_id}")

                locked_teams = conn.execute(
                    """SELECT id, merged_into FROM core.teams
                       WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE""",
                    ([min(c_id, d_id), max(c_id, d_id)],),
                ).fetchall()
                if len(locked_teams) != 2 or any(r[1] is not None for r in locked_teams):
                    raise ValueError(f"Concurrent merge detected on teams {c_id}/{d_id}")

                lk_canon_pk = conn.execute(
                    """SELECT provider_key FROM core.provider_ids
                       WHERE entity_type = 'team' AND provider = %s AND entity_id = %s AND is_current""",
                    (prov, c_id),
                ).fetchone()
                lk_dup_pk = conn.execute(
                    """SELECT provider_key FROM core.provider_ids
                       WHERE entity_type = 'team' AND provider = %s AND entity_id = %s AND is_current""",
                    (prov, d_id),
                ).fetchone()
                if (not lk_canon_pk or str(lk_canon_pk[0]) != canon_key) or (not lk_dup_pk or str(lk_dup_pk[0]) != dup_key):
                    raise RuntimeError("CONCURRENT_PROVIDER_KEY_CHANGE_RETRY: team provider keys changed before lock")

                # 1a) Repoint ALL dup_id matches (including overlapping fixtures & historical archive matches) -> canon_id
                live_dup_match_rows = [
                    (int(r[0]), int(r[1]), int(r[2]) if r[2] is not None else None)
                    for r in locked_m_rows
                    if r[3] == d_id or r[4] == d_id
                ]
                if live_dup_match_rows:
                    dup_by_season: dict[int, list[int]] = defaultdict(list)
                    for mid, sid, ed_id in live_dup_match_rows:
                        dup_by_season[sid].append(mid)
                        if ed_id and sid >= 2025:
                            touched_editions.add(ed_id)
                    _repoint_team_on_matches(conn, d_id, c_id, dup_by_season)
                for _d, _c, sid, _r, _dr, cr in overlap_specs:
                    if cr[2] is not None and sid >= 2025:
                        touched_editions.add(int(cr[2]))

                # 1b) Collect dup keys before rebinding, then perform two-step provider_ids rotation
                dup_all_keys = [
                    (str(r[0]), str(r[1]))
                    for r in conn.execute(
                        """SELECT provider::text, provider_key
                           FROM core.provider_ids
                           WHERE entity_type = 'team' AND entity_id = %s
                           ORDER BY provider, provider_key""",
                        (d_id,),
                    ).fetchall()
                ]
                if promote_dup_key:
                    # Demote canon's old provider key FIRST (keeping it as is_current=false historical alias!)
                    conn.execute(
                        """UPDATE core.provider_ids
                           SET is_current = false, updated_at = now()
                           WHERE entity_type = 'team' AND provider = %s AND entity_id = %s AND is_current""",
                        (prov, c_id),
                    )
                _rebind_provider_ids(conn, "team", d_id, c_id)

                # 1c) Preserve canon display name (or apply --canon-name) & merge entity_names WITH valid_from/valid_to
                if clean_canon_name and clean_canon_name != old_canon_name:
                    conn.execute(
                        "UPDATE core.teams SET name = %s, country_code = coalesce(country_code, %s), updated_at = now() WHERE id = %s",
                        (clean_canon_name, d_country, c_id),
                    )
                    _upsert_entity_name(conn, "team", c_id, clean_canon_name, "official", source=_OPERATOR_NAME_SOURCE)
                elif d_country and not c_country:
                    conn.execute(
                        "UPDATE core.teams SET country_code = %s, updated_at = now() WHERE id = %s",
                        (d_country, c_id),
                    )
                if dup_name and dup_name.strip() and dup_name.strip().lower() != (final_canon_name or "").strip().lower():
                    conn.execute(
                        """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                           VALUES ('team', %s, %s, %s, 'alias', %s)
                           ON CONFLICT DO NOTHING""",
                        (c_id, dup_name.strip(), normalize(dup_name.strip()) or dup_name.strip().lower(), _OPERATOR_NAME_SOURCE),
                    )
                # Move non-colliding entity_names rows intact (preserving valid_from, valid_to, kind, source!)
                conn.execute(
                    """UPDATE core.entity_names d
                       SET entity_id = %s, updated_at = now()
                       WHERE d.entity_type = 'team' AND d.entity_id = %s
                         AND NOT EXISTS (
                           SELECT 1 FROM core.entity_names c
                           WHERE c.entity_type = 'team' AND c.entity_id = %s AND c.normalized = d.normalized
                         )""",
                    (c_id, d_id, c_id),
                )
                # Merge any colliding normalized names while preserving dated intervals & higher-precedence kind/source
                for nm, norm_val, knd, vf, vt, src in conn.execute(
                    """SELECT name, normalized, kind::text, valid_from, valid_to, source::text
                       FROM core.entity_names
                       WHERE entity_type = 'team' AND entity_id = %s""",
                    (d_id,),
                ).fetchall():
                    ex_c = conn.execute(
                        """SELECT valid_from, valid_to FROM core.entity_names
                           WHERE entity_type = 'team' AND entity_id = %s AND normalized = %s""",
                        (c_id, norm_val),
                    ).fetchone()
                    eff_vf = min(ex_c[0], vf) if (ex_c and ex_c[0] and vf) else (vf or (ex_c[0] if ex_c else None))
                    eff_vt = max(ex_c[1], vt) if (ex_c and ex_c[1] and vt) else (vt or (ex_c[1] if ex_c else None))
                    _upsert_entity_name(conn, "team", c_id, nm, knd, valid_from=eff_vf, valid_to=eff_vt, source=src)
                conn.execute("DELETE FROM core.entity_names WHERE entity_type = 'team' AND entity_id = %s", (d_id,))

                # 1d) Move non-match team tables from dup_id -> canon_id with as_of comparison & payload coalescing
                conn.execute(
                    """INSERT INTO core.team_seasons(team_id, competition_season_id)
                       SELECT %s, competition_season_id FROM core.team_seasons WHERE team_id = %s
                       ON CONFLICT DO NOTHING""",
                    (c_id, d_id),
                )
                conn.execute("DELETE FROM core.team_seasons WHERE team_id = %s", (d_id,))

                # core.standings_official: compare as_of on collisions (keep newer; fail closed on equal as_of conflict!)
                st_collisions = conn.execute(
                    """SELECT d.id, c.id, d.as_of, c.as_of,
                              (d.position, d.played, d.won, d.drawn, d.lost, d.goals_for, d.goals_against, d.points),
                              (c.position, c.played, c.won, c.drawn, c.lost, c.goals_for, c.goals_against, c.points)
                       FROM core.standings_official d
                       JOIN core.standings_official c
                         ON c.competition_season_id = d.competition_season_id
                        AND c.stage IS NOT DISTINCT FROM d.stage
                        AND c.group_name IS NOT DISTINCT FROM d.group_name
                        AND c.source = d.source
                        AND c.team_id = %s
                       WHERE d.team_id = %s""",
                    (c_id, d_id),
                ).fetchall()
                for d_sid_row, c_sid_row, d_asof, c_asof, d_pay, c_pay in st_collisions:
                    if d_asof is not None and (c_asof is None or d_asof > c_asof):
                        conn.execute("DELETE FROM core.standings_official WHERE id = %s", (c_sid_row,))
                    elif c_asof is not None and (d_asof is None or c_asof > d_asof):
                        conn.execute("DELETE FROM core.standings_official WHERE id = %s", (d_sid_row,))
                    elif d_pay != c_pay:
                        raise ValueError(
                            f"CONFLICTING_STANDINGS_OFFICIAL_AT_SAME_AS_OF: dup row={d_sid_row} vs canon row={c_sid_row}"
                        )
                    else:
                        conn.execute("DELETE FROM core.standings_official WHERE id = %s", (d_sid_row,))
                conn.execute("UPDATE core.standings_official SET team_id = %s WHERE team_id = %s", (c_id, d_id))
                conn.execute("UPDATE core.league_player_seasons SET team_id = %s WHERE team_id = %s", (c_id, d_id))
                conn.execute("UPDATE core.player_market_values SET team_id = %s WHERE team_id = %s", (c_id, d_id))
                conn.execute("UPDATE core.player_transfers SET from_team_id = %s WHERE from_team_id = %s", (c_id, d_id))
                conn.execute("UPDATE core.player_transfers SET to_team_id = %s WHERE to_team_id = %s", (c_id, d_id))

                # Transfer compatible ranking child rows (core.ranking_season_points & core.ranking_row_seasons)
                # onto canon's (edition_id, row_no) BEFORE deleting colliding dup ranking_rows (ON DELETE CASCADE!).
                if conn.execute("SELECT to_regclass('core.ranking_season_points') IS NOT NULL").fetchone()[0]:
                    conn.execute(
                        """INSERT INTO core.ranking_season_points(
                             edition_id, row_no, season_year, points, association_points, teams_still_playing
                           )
                           SELECT c.edition_id, c.row_no, sp.season_year,
                                  sp.points, sp.association_points, sp.teams_still_playing
                           FROM core.ranking_rows d
                           JOIN core.ranking_rows c
                             ON c.edition_id = d.edition_id AND c.team_id = %s
                           JOIN core.ranking_season_points sp
                             ON sp.edition_id = d.edition_id AND sp.row_no = d.row_no
                           WHERE d.team_id = %s
                           ON CONFLICT (edition_id, row_no, season_year) DO UPDATE
                           SET points = coalesce(core.ranking_season_points.points, EXCLUDED.points),
                               association_points = coalesce(core.ranking_season_points.association_points, EXCLUDED.association_points),
                               teams_still_playing = coalesce(core.ranking_season_points.teams_still_playing, EXCLUDED.teams_still_playing)""",
                        (c_id, d_id),
                    )
                if conn.execute("SELECT to_regclass('core.ranking_row_seasons') IS NOT NULL").fetchone()[0]:
                    conn.execute(
                        """INSERT INTO core.ranking_row_seasons(edition_id, row_no, season_id, points)
                           SELECT c.edition_id, c.row_no, rs.season_id, rs.points
                           FROM core.ranking_rows d
                           JOIN core.ranking_rows c
                             ON c.edition_id = d.edition_id AND c.team_id = %s
                           JOIN core.ranking_row_seasons rs
                             ON rs.edition_id = d.edition_id AND rs.row_no = d.row_no
                           WHERE d.team_id = %s
                           ON CONFLICT (edition_id, row_no, season_id) DO UPDATE
                           SET points = coalesce(core.ranking_row_seasons.points, EXCLUDED.points),
                               updated_at = now()""",
                        (c_id, d_id),
                    )

                # Coalesce compatible non-NULL columns from dup into canon before deleting duplicate non-match rows
                for tbl, key_cols, coalesce_cols in (
                    ("player_career_seasons", ("player_id", "season_label", "competition_name"), ("appearances", "goals")),
                    ("player_contracts", ("player_id", "start_date"), ("end_date", "release_clause_eur", "agent")),
                    ("player_national_caps", ("player_id", "as_of"), ("caps", "goals", "debut_date")),
                    ("ranking_rows", ("edition_id",), ("position", "previous_position", "points")),
                    ("team_coach_tenures", ("coach_id", "start_date"), ("end_date",)),
                ):
                    cond = sql.SQL(" AND ").join(
                        sql.SQL("c.{col} = d.{col}").format(col=sql.Identifier(col)) for col in key_cols
                    )
                    if coalesce_cols:
                        set_clauses = sql.SQL(", ").join(
                            sql.SQL("{col} = coalesce(c.{col}, d.{col})").format(col=sql.Identifier(col))
                            for col in coalesce_cols
                        )
                        conn.execute(
                            sql.SQL(
                                """UPDATE core.{t} c
                                   SET {sets}, updated_at = now()
                                   FROM core.{t} d
                                   WHERE c.team_id = %s AND d.team_id = %s AND {cond}"""
                            ).format(t=sql.Identifier(tbl), sets=set_clauses, cond=cond),
                            (c_id, d_id),
                        )
                    conn.execute(
                        sql.SQL(
                            """DELETE FROM core.{t} d
                               WHERE d.team_id = %s
                                 AND EXISTS (SELECT 1 FROM core.{t} c WHERE c.team_id = %s AND {cond})"""
                        ).format(t=sql.Identifier(tbl), cond=cond),
                        (d_id, c_id),
                    )
                    conn.execute(
                        sql.SQL("UPDATE core.{t} SET team_id = %s WHERE team_id = %s").format(t=sql.Identifier(tbl)),
                        (c_id, d_id),
                    )

                # Mark dup merged_into = canon_id (flatten chains, never DELETE core.teams)
                conn.execute(
                    "UPDATE core.teams SET merged_into = %s, updated_at = now() WHERE id = %s OR merged_into = %s",
                    (c_id, d_id, d_id),
                )

                # 1e) ALL ops.provider_links locks & updates (incl. extra_dup_pl!) BEFORE ops.reep_links (ascending key order)
                dup_key_set = set(dup_all_keys)
                extra_dup_pl = [
                    (str(r[0]), str(r[1]))
                    for r in conn.execute(
                        """SELECT provider::text, provider_key
                           FROM ops.provider_links
                           WHERE entity_type = 'team' AND entity_id = %s AND rule = 'reep_bridge'
                           ORDER BY provider::text, provider_key""",
                        (d_id,),
                    ).fetchall()
                ]
                pl_keys = sorted(
                    dup_key_set
                    | set(extra_dup_pl)
                    | ({(prov, canon_key)} if promote_dup_key else set())
                )
                for p_item, k_item in pl_keys:
                    if (p_item, k_item) in dup_key_set:
                        conn.execute(
                            """UPDATE ops.provider_links
                               SET entity_id = %s
                               WHERE entity_type = 'team' AND provider = %s AND provider_key = %s
                                 AND rule = 'reep_bridge' AND quarantined_at IS NULL
                                 AND entity_id IS DISTINCT FROM %s""",
                            (c_id, p_item, k_item, c_id),
                        )
                    else:
                        conn.execute(
                            """SELECT 1 FROM ops.provider_links
                               WHERE entity_type = 'team' AND provider = %s AND provider_key = %s
                               FOR UPDATE""",
                            (p_item, k_item),
                        )
                if _has_reep_links_table(conn):
                    if promote_dup_key:
                        rebind_reep_link_key(
                            conn, "team", prov, canon_key, c_id, is_current=False, reason="team_key_rotated",
                        )
                    rebind_reep_links_on_merge(conn, "team", d_id, c_id, reason="team_key_rotated")

                # Close pending SAME_PROVIDER_TEAM_SPLIT reviews strictly for this provider/pair so Reep is unblocked!
                reviews_closed = _close_identity_reviews(
                    conn,
                    entity_type="team",
                    reason="SAME_PROVIDER_TEAM_SPLIT",
                    resolved_entity_id=c_id,
                    provider=prov,
                    provider_keys=[canon_key, dup_key],
                    exact_candidate_pair=[c_id, d_id],
                )
                conn.execute("DELETE FROM ops.dirty_scopes WHERE team_id = %s", (d_id,))
                _bump_resource_version(conn, "team", c_id)

                # === BEAT 2 INSIDE THE SAME ATOMIC TRANSACTION: consolidate ALL 1-to-1 overlapping fixtures ===
                if overlap_specs:
                    ov_mids = sorted({m for d, c, *_ in overlap_specs for m in (d, c)})
                    post_rows = {
                        int(r[0]): r
                        for r in conn.execute(f"{_MATCH_REC_SELECT} WHERE id = ANY(%s)", (ov_mids,)).fetchall()
                    }
                    post_merge_pairs = [
                        (d_mid, c_mid, sid, rule, post_rows[d_mid], post_rows[c_mid])
                        for d_mid, c_mid, sid, rule, _dr, _cr in overlap_specs
                        if d_mid in post_rows and c_mid in post_rows
                    ]
                    governed_ht_mids = {
                        int(r[0])
                        for r in conn.execute(
                            "SELECT match_id FROM core.match_score_selections WHERE score_phase = 'half_time' AND match_id = ANY(%s)",
                            (ov_mids,),
                        ).fetchall()
                    }
                    touched_matches: set[int] = set()
                    touched_teams: set[int] = set()
                    merged_ov = _execute_match_merges(
                        conn,
                        agg_target,
                        post_merge_pairs,
                        governed_ht_mids,
                        touched_matches,
                        touched_editions,
                        touched_teams,
                        drain_summary,
                        adopt_opta_date=False,
                        in_existing_tx=True,
                        allow_loser_forecasts=allow_loser_forecasts,
                    )
                    if merged_ov != len(overlap_specs):
                        raise RuntimeError(
                            f"ATOMIC_OVERLAP_MERGE_INCOMPLETE: expected {len(overlap_specs)} overlapping fixture merges, "
                            f"got {merged_ov}; rolling back team rotation atomically"
                        )
        except BaseException:
            _rollback_unmerged_copied_forecasts(agg_target, copied_flog_rot, copied_lf_rot, set(), core_conn=conn)
            raise

        plan["overlapping_fixtures_merged"] = int(merged_ov)
        plan["reviews_closed"] = int(reviews_closed)

        # === BEAT 3 (POST-COMMIT): Drain _fixture_agg_pending + rekey/purge ALL team agg.* + residual audit ===
        _drain_fixture_agg_pending(conn, agg_target, drain_summary)
        drain_ok = drain_summary.get("status") != "incomplete"
        plan["agg_rows_deleted"] += int(drain_summary.get("agg_rows_deleted", 0))

        agg_res = _rekey_and_purge_rotated_team_agg(conn, agg_target, d_id, c_id)
        plan["agg_rows_deleted"] += agg_res["rows_deleted"]
        plan["agg_rows_rekeyed"] = agg_res["rows_rekeyed"]
        plan["residual_agg_tables"] = agg_res["residual_agg_tables"]
        agg_ok = drain_ok and agg_res["ok"]

        plan["agg_status"] = "ok" if agg_ok else "incomplete"
        if not agg_ok:
            plan["status"] = "incomplete"

        if agg_ok and touched_editions:
            safe_rebuild_eds = filter_safe_rebuild_editions(agg_target, sorted(touched_editions), agg_conn=agg_target)
            with conn.transaction():
                if safe_rebuild_eds:
                    conn.execute(
                        """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
                           SELECT 'competition_season'::ops.scope_kind, NULL::integer, NULL::integer, e
                           FROM unnest(%s::integer[]) AS e
                           ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
                           SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
                        (sorted(safe_rebuild_eds),),
                    )
                for ed_id in sorted(touched_editions):
                    _bump_resource_version(conn, "competition_season", ed_id)
                _bump_resource_version(conn, "home", 1)

        return plan
    finally:
        if got_lock:
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")
            except Exception:
                pass
