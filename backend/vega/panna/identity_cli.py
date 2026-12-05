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
