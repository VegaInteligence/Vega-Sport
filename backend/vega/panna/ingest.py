"""Streaming Parquet -> PostgreSQL COPY loaders for PannaData blocs A, B, C, and D."""

from collections import Counter, defaultdict
from datetime import timedelta
import json
import os
from pathlib import Path
import re
import tempfile
import uuid

from psycopg import sql
import pyarrow.parquet as pq

from ..sources import normalize
from .catalog import (
    OPTA_GK_ZERO_COLS,
    OPTA_OUTFIELD_ZERO_COLS,
    OPTA_PLAYER_STATS_HEADER,
    OPTA_POSITION_ID,
    OPTA_SUB_POSITION_ID,
    OPTA_TO_PLAYER_STATS,
    camel_to_snake,
    infer_opta_shot_period,
    normalize_country_code,
    normalize_opta_own_goal_teams,
    normalize_opta_shot_coords,
    opta_position_id,
    parse_date,
    resolve_season_id,
    safe_bigint,
    safe_int,
    safe_real,
    safe_smallint,
    safe_str,
)
from .reconcile import (
    _in_transaction,
    _name_keys,
    _names_compatible,
    _player_names_compatible,
    _run_tx_with_retry,
    ensure_season,
    record_review,
    reconcile_competitions,
    reconcile_matches,
    reconcile_players_for_appearances,
    reconcile_players_from_bios,
    reconcile_players_from_bios_chunked,
    reconcile_teams,
)

BATCH_SIZE = 50_000


def _table_columns(conn, schema: str, table: str) -> list[str]:
    return [
        r[0]
        for r in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position",
            (schema, table),
        )
    ]


def _copy_upsert(
    conn,
    target_table: str,
    cols: list[str],
    rows: list[tuple],
    conflict_cols: list[str],
    *,
    coalesce_update: bool = False,
    preserve_cols: set[str] | frozenset[str] | None = None,
    return_rowcount: bool = False,
    returning_col: str | None = None,
    changed_out: set | None = None,
) -> int:
    """Fast bulk upsert using a transaction-local TEMP staging table and psycopg3 COPY."""
    if not rows:
        return 0
    stage = "_panna_stage"
    preserve = preserve_cols or frozenset()
    col_ids = sql.SQL(", ").join(map(sql.Identifier, cols))
    conn.execute(sql.SQL("DROP TABLE IF EXISTS pg_temp.{}").format(sql.Identifier(stage)))
    conn.execute(
        sql.SQL("CREATE TEMP TABLE {} (LIKE core.{} INCLUDING DEFAULTS, _stage_ord integer NOT NULL) ON COMMIT DROP").format(
            sql.Identifier(stage), sql.Identifier(target_table)
        )
    )
    copy_cols = sql.SQL(", ").join([*map(sql.Identifier, cols), sql.Identifier("_stage_ord")])
    with conn.cursor() as cur:
        with cur.copy(
            sql.SQL("COPY pg_temp.{} ({}) FROM STDIN").format(sql.Identifier(stage), copy_cols)
        ) as copy:
            for ord_i, r in enumerate(rows, start=1):
                copy.write_row((*r, ord_i))
    update_cols = [c for c in cols if c not in conflict_cols]
    if update_cols:
        exprs = []
        target_refs = []
        value_refs = []
        for c in update_cols:
            t_col = sql.SQL("core.{t}.{c}").format(t=sql.Identifier(target_table), c=sql.Identifier(c))
            if c in preserve:
                v_expr = sql.SQL("coalesce(core.{t}.{c}, EXCLUDED.{c})").format(
                    c=sql.Identifier(c), t=sql.Identifier(target_table)
                )
            elif coalesce_update:
                v_expr = sql.SQL("coalesce(EXCLUDED.{c}, core.{t}.{c})").format(
                    c=sql.Identifier(c), t=sql.Identifier(target_table)
                )
            else:
                v_expr = sql.SQL("EXCLUDED.{c}").format(c=sql.Identifier(c))
            exprs.append(sql.SQL("{c} = {v}").format(c=sql.Identifier(c), v=v_expr))
            target_refs.append(t_col)
            value_refs.append(v_expr)
        action = sql.SQL("DO UPDATE SET {sets} WHERE ({lhs}) IS DISTINCT FROM ({rhs})").format(
            sets=sql.SQL(", ").join(exprs),
            lhs=sql.SQL(", ").join(target_refs),
            rhs=sql.SQL(", ").join(value_refs),
        )
    else:
        action = sql.SQL("DO NOTHING")
    # PN-83 / F17: Deterministic DISTINCT ON keeping LAST input row via _stage_ord DESC!
    conflict_ids = sql.SQL(", ").join(map(sql.Identifier, conflict_cols))
    ret_sql = (
        sql.SQL(" RETURNING {rc}").format(rc=sql.Identifier(returning_col))
        if returning_col
        else sql.SQL("")
    )
    res = conn.execute(
        sql.SQL(
            """INSERT INTO core.{t} ({cols})
               SELECT DISTINCT ON ({ck}) {cols} FROM pg_temp.{s} ORDER BY {ck}, _stage_ord DESC
               ON CONFLICT ({ck}) {action}{ret}"""
        ).format(
            t=sql.Identifier(target_table),
            cols=col_ids,
            ck=conflict_ids,
            s=sql.Identifier(stage),
            action=action,
            ret=ret_sql,
        )
    )
    if returning_col:
        ret_vals = [r[0] for r in res.fetchall() if r[0] is not None]
        if changed_out is not None:
            changed_out.update(ret_vals)
        return len(ret_vals) if return_rowcount else len(rows)
    return int(res.rowcount or 0) if return_rowcount else len(rows)


def _opta_match_map_with_status(conn) -> tuple[dict[str, tuple[int, int]], set[str]]:
    out: dict[str, tuple[int, int]] = {}
    retired: set[str] = set()
    for pkey, mid, sid, is_cur in conn.execute(
        """SELECT p.provider_key, m.id, m.season_id, p.is_current
           FROM core.provider_ids p
           JOIN core.matches m ON m.id = p.entity_id
           WHERE p.entity_type='match' AND p.provider='opta'
           ORDER BY p.is_current DESC, p.updated_at DESC"""
    ):
        if pkey not in out:
            out[pkey] = (mid, sid)
            if not is_cur:
                retired.add(pkey)
    return out, retired


def _opta_match_map(conn) -> dict[str, tuple[int, int]]:
    out, _retired = _opta_match_map_with_status(conn)
    return out


def _opta_effective_match_map(conn) -> dict[str, tuple[int, int]]:
    """Return ONLY active (is_current=true) Opta match keys for daily write-capable loaders (PN-52).

    Prevents retired/superseded Opta match keys (from Opta-vs-Opta, PitchAPI+Opta merges, or detached keys)
    from re-inserting duplicate lineups, stats, xmetrics, or shot aggregates.
    """
    match_map, retired = _opta_match_map_with_status(conn)
    return {k: v for k, v in match_map.items() if k not in retired}


def _lock_and_verify_current_opta_matches(conn, pairs: set[tuple[str, int]]) -> set[tuple[str, int]]:
    """Lock target `core.matches` rows in sorted ID order (`FOR NO KEY UPDATE`) and return ONLY the exact
    `(opta_match_key, vega_match_id)` pairs that remain `is_current=true` under the lock (R2-P1).
    """
    if not pairs:
        return set()
    ordered = sorted(pairs)
    mids = sorted({vmid for _omid, vmid in ordered})
    conn.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (mids,))
    return {
        (r[0], int(r[1]))
        for r in conn.execute(
            """SELECT u.omid, u.vmid
               FROM unnest(%s::text[], %s::integer[]) AS u(omid, vmid)
               WHERE EXISTS (
                 SELECT 1 FROM core.provider_ids pi
                 WHERE pi.entity_type = 'match' AND pi.provider = 'opta'
                   AND pi.provider_key = u.omid AND pi.entity_id = u.vmid AND pi.is_current
               )""",
            ([omid for omid, _vmid in ordered], [vmid for _omid, vmid in ordered]),
        ).fetchall()
    }


def _opta_team_map(conn) -> dict[str, int]:
    from .reep import load_quarantined_reep_keys

    quarantined = load_quarantined_reep_keys(conn, "team", "opta")
    merged = dict(conn.execute("SELECT id, merged_into FROM core.teams WHERE merged_into IS NOT NULL").fetchall())
    out: dict[str, int] = {}
    for pkey, tid in conn.execute(
        """SELECT provider_key, entity_id
           FROM core.provider_ids
           WHERE entity_type='team' AND provider='opta'
           ORDER BY is_current DESC, updated_at DESC"""
    ):
        if pkey in quarantined:
            continue
        if pkey not in out:
            seen = set()
            while tid in merged and tid not in seen:
                seen.add(tid)
                tid = merged[tid]
            out[pkey] = tid
    return out


def _opta_player_map(conn) -> dict[str, int]:
    from .reep import load_quarantined_reep_keys

    quarantined = load_quarantined_reep_keys(conn, "player", "opta")
    merged = dict(conn.execute("SELECT id, merged_into FROM core.players WHERE merged_into IS NOT NULL").fetchall())
    out: dict[str, int] = {}
    for pkey, pid in conn.execute(
        """SELECT provider_key, entity_id
           FROM core.provider_ids
           WHERE entity_type='player' AND provider='opta'
           ORDER BY is_current DESC, updated_at DESC"""
    ):
        if pkey in quarantined:
            continue
        if pkey not in out:
            seen = set()
            while pid in merged and pid not in seen:
                seen.add(pid)
                pid = merged[pid]
            out[pkey] = pid
    return out


def _mark_family_opta(conn, match_season_pairs: set[tuple[int, int]], families: tuple[str, ...]):
    if not match_season_pairs:
        return
    mids = sorted({m for m, _ in match_season_pairs})
    for fam in families:
        conn.execute(
            sql.SQL("UPDATE core.match_coverage SET {} = 'ok', updated_at = now() WHERE match_id = ANY(%s)").format(
                sql.Identifier(fam)
            ),
            (mids,),
        )
        conn.execute(
            """INSERT INTO ops.family_provenance(match_id, family, provider, updated_at)
               SELECT m, %s::ops.fetch_family, 'opta'::core.provider, now() FROM unnest(%s::integer[]) AS m
               ON CONFLICT (match_id, family) DO UPDATE SET provider='opta', updated_at=now()""",
            (fam, mids),
        )
        # PN-83 / P1-11: Clear PitchAPI's stale ops.family_state.fingerprint on Opta takeover so a future
        # PitchAPI rollback/re-ingest always detects the change and rewrites rows cleanly.
        conn.execute(
            """UPDATE ops.family_state
               SET fingerprint = NULL, updated_at = now()
               WHERE match_id = ANY(%s) AND family = %s::ops.fetch_family AND fingerprint IS NOT NULL""",
            (mids, fam),
        )


def _bulk_delete_by_season_match(conn, table: str, pairs: list[tuple[int, int]]):
    by_sid: dict[int, list[int]] = defaultdict(list)
    for sid, vmid in pairs:
        by_sid[sid].append(vmid)
    for sid, mids in by_sid.items():
        conn.execute(
            sql.SQL("DELETE FROM core.{} WHERE season_id=%s AND match_id = ANY(%s)").format(sql.Identifier(table)),
            (sid, mids),
        )


_PARTITIONED_MATCH_TABLES = frozenset({"match_actions", "opta_shot_aggregates", "opta_player_xmetrics"})


def _settled_historical_matches(conn, recent_days: int | None, *, sync_started_at=None) -> set[int]:
    """Return finished match IDs older than `recent_days` and untouched since `sync_started_at`."""
    if not recent_days or int(recent_days) <= 0:
        return set()
    if sync_started_at is not None:
        rows = conn.execute(
            """SELECT id FROM core.matches
               WHERE status = 'finished'
                 AND match_date IS NOT NULL
                 AND match_date < current_date - (%s::integer)
                 AND (updated_at IS NULL OR updated_at < %s)""",
            (int(recent_days), sync_started_at),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT id FROM core.matches
               WHERE status = 'finished'
                 AND match_date IS NOT NULL
                 AND match_date < current_date - (%s::integer)""",
            (int(recent_days),),
        ).fetchall()
    return {int(r[0]) for r in rows}


def _settled_skip_mids_by_provenance(
    conn,
    recent_days: int | None,
    family: str,
    *,
    sync_started_at=None,
) -> set[int]:
    """Return finished historical match IDs that ALREADY carry Opta provenance for `family`."""
    if not recent_days or int(recent_days) <= 0:
        return set()
    if sync_started_at is not None:
        rows = conn.execute(
            """SELECT m.id
               FROM core.matches m
               JOIN ops.family_provenance fp
                 ON fp.match_id = m.id
                AND fp.family = %s::ops.fetch_family
                AND fp.provider = 'opta'::core.provider
               WHERE m.status = 'finished'
                 AND m.match_date IS NOT NULL
                 AND m.match_date < current_date - (%s::integer)
                 AND (m.updated_at IS NULL OR m.updated_at < %s)""",
            (family, int(recent_days), sync_started_at),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT m.id
               FROM core.matches m
               JOIN ops.family_provenance fp
                 ON fp.match_id = m.id
                AND fp.family = %s::ops.fetch_family
                AND fp.provider = 'opta'::core.provider
               WHERE m.status = 'finished'
                 AND m.match_date IS NOT NULL
                 AND m.match_date < current_date - (%s::integer)""",
            (family, int(recent_days)),
        ).fetchall()
    return {int(r[0]) for r in rows}


def _mark_present_in_partitioned_table(
    conn,
    table: str,
    unseen_by_sid: dict[int, set[int]],
    checked_present: dict[int, bool],
) -> None:
    """Probe partitioned PK (season_id, match_id) via EXISTS LIMIT 1 and cache presence per match_id."""
    if table not in _PARTITIONED_MATCH_TABLES:
        raise ValueError(f"unsupported partitioned match table: {table}")
    q = sql.SQL(
        """SELECT u.mid
           FROM unnest(%s::integer[]) AS u(mid)
           WHERE EXISTS (
             SELECT 1 FROM core.{tbl} t
             WHERE t.season_id = %s::smallint AND t.match_id = u.mid
             LIMIT 1
           )"""
    ).format(tbl=sql.Identifier(table))
    for sid, mids in unseen_by_sid.items():
        mid_list = sorted(mids)
        if not mid_list:
            continue
        present = {int(r[0]) for r in conn.execute(q, (mid_list, int(sid))).fetchall()}
        for mid in mid_list:
            checked_present[mid] = mid in present


def _probe_batch_settled_presence(
    conn,
    table: str,
    raw_match_ids,
    match_map: dict[str, tuple[int, int]],
    candidate_settled: set[int],
    checked_present: dict[int, bool],
) -> None:
    if not candidate_settled:
        return
    unseen_by_sid: dict[int, set[int]] = defaultdict(set)
    for raw in raw_match_ids:
        omid = safe_str(raw)
        if not omid:
            continue
        entry = match_map.get(omid)
        if entry is None:
            continue
        vmid, sid = entry
        if vmid in candidate_settled and vmid not in checked_present:
            unseen_by_sid[sid].add(vmid)
    if unseen_by_sid:
        _mark_present_in_partitioned_table(conn, table, unseen_by_sid, checked_present)


def _resolve_coach(conn, raw_official: str | None, cache: dict[str, int]) -> int | None:
    if not raw_official:
        return None
    name = None
    if raw_official.startswith("{") or raw_official.startswith("["):
        try:
            obj = json.loads(raw_official)
            if isinstance(obj, dict):
                name = safe_str(obj.get("name") or obj.get("matchName") or obj.get("firstName"))
            elif isinstance(obj, list):
                for item in obj:
                    if isinstance(item, dict) and str(item.get("type", "")).lower() in ("manager", "coach", "head coach", ""):
                        name = safe_str(item.get("name") or item.get("matchName"))
                        if name:
                            break
        except ValueError:
            name = None
    else:
        name = safe_str(raw_official)
    if not name:
        return None
    key = normalize(name)
    if key in cache:
        return cache[key]
    row = conn.execute("SELECT id FROM core.coaches WHERE lower(name)=lower(%s) LIMIT 1", (name,)).fetchone()
    cid = row[0] if row else conn.execute("INSERT INTO core.coaches(name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]
    cache[key] = cid
    return cid


# ---------------------------------------------------------------------------
# BLOC A: Fixtures, Players Bio, Squads
# ---------------------------------------------------------------------------

def load_fixtures(
    conn,
    path: Path,
    country_cache: set[str],
    season_cache: set[int],
    *,
    dry_run: bool = False,
    reep_index=None,
) -> tuple[int, int, dict]:
    pf = pq.ParquetFile(path)
    eligible = []
    total_rows = 0
    for batch in pf.iter_batches(batch_size=BATCH_SIZE):
        cols = batch.to_pydict()
        n = batch.num_rows
        total_rows += n
        for i in range(n):
            mid = safe_str(cols["match_id"][i])
            if not mid:
                continue
            comp = safe_str(cols["competition"][i]) if "competition" in cols else None
            season_raw = safe_str(cols["season"][i]) if "season" in cols else None
            mday = parse_date(cols["match_date"][i]) if "match_date" in cols else None
            sid = resolve_season_id(comp, season_raw, mday)
            if sid is None:
                continue
            eligible.append({
                "match_id": mid,
                "season_id": sid,
                "season_raw": season_raw,
                "competition": comp,
                "match_date": mday,
                "match_status": safe_str(cols["match_status"][i]) if "match_status" in cols else None,
                "home_team": safe_str(cols["home_team"][i]) if "home_team" in cols else None,
                "away_team": safe_str(cols["away_team"][i]) if "away_team" in cols else None,
                "home_team_id": safe_str(cols["home_team_id"][i]) if "home_team_id" in cols else None,
                "away_team_id": safe_str(cols["away_team_id"][i]) if "away_team_id" in cols else None,
                "home_score": safe_smallint(cols["home_score"][i]) if "home_score" in cols else None,
                "away_score": safe_smallint(cols["away_score"][i]) if "away_score" in cols else None,
                "home_score_ht": safe_smallint(cols["home_score_ht"][i]) if "home_score_ht" in cols else None,
                "away_score_ht": safe_smallint(cols["away_score_ht"][i]) if "away_score_ht" in cols else None,
                "venue_id": safe_str(cols["venue_id"][i]) if "venue_id" in cols else None,
                "venue_name": safe_str(cols["venue_name"][i]) if "venue_name" in cols else None,
                "venue_latitude": safe_real(cols["venue_latitude"][i]) if "venue_latitude" in cols else None,
                "venue_longitude": safe_real(cols["venue_longitude"][i]) if "venue_longitude" in cols else None,
                "venue_neutral": bool(cols["venue_neutral"][i]) if "venue_neutral" in cols and cols["venue_neutral"][i] is not None else False,
                "referee_id": safe_str(cols["referee_id"][i]) if "referee_id" in cols else None,
                "referee_name": safe_str(cols["referee_name"][i]) if "referee_name" in cols else None,
                "attendance": safe_int(cols["attendance"][i], lo=0) if "attendance" in cols else None,
            })

    comp_codes = {fx["competition"] for fx in eligible if fx["competition"]}
    if dry_run:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            _, team_stats = reconcile_teams(conn, eligible, country_cache, dry_run=True, reep_index=reep_index)
        return total_rows, 0, {"eligible_fixtures": len(eligible), "teams": team_stats}

    # Commit competitions & teams first (no fixture locks held), then reconcile matches in bounded
    # complete-edition chunks (<= 25 editions per transaction) so advisory locks stay tiny and Tier 5
    # always sees complete editions without exhausting max_locks_per_transaction.
    with conn.transaction():
        comp_map = reconcile_competitions(conn, comp_codes, country_cache)
        team_map, team_stats = reconcile_teams(conn, eligible, country_cache, dry_run=False, reep_index=reep_index)

    by_edition: dict[tuple[str | None, int], list[dict]] = defaultdict(list)
    for fx in eligible:
        by_edition[(fx["competition"], fx["season_id"])].append(fx)
    ed_keys = sorted(by_edition.keys(), key=lambda k: (k[0] or "", k[1]))

    match_stats = {"matched_existing": 0, "created": 0, "skipped_quarantined_team": 0, "quarantined_match": 0, "updated": 0}
    ed_chunk_size = 25
    for start in range(0, len(ed_keys), ed_chunk_size):
        chunk_fixtures: list[dict] = []
        for ek in ed_keys[start : start + ed_chunk_size]:
            chunk_fixtures.extend(by_edition[ek])
        with conn.transaction():
            _, chunk_stats = reconcile_matches(conn, chunk_fixtures, comp_map, team_map, season_cache)
        for k in match_stats:
            match_stats[k] += chunk_stats.get(k, 0)

    written = match_stats["created"] + match_stats["updated"] + match_stats["matched_existing"]
    return total_rows, written, {"eligible_fixtures": len(eligible), "teams": team_stats, "matches": match_stats}


def read_players_bio_map(path: Path) -> tuple[int, list[dict], dict[str, dict]]:
    """Read opta_players.parquet into (total_rows, bio_rows, bio_map) without mutating RDS."""
    pf = pq.ParquetFile(path)
    bio_rows = []
    bio_map: dict[str, dict] = {}
    total_rows = 0
    for batch in pf.iter_batches(batch_size=BATCH_SIZE):
        cols = batch.to_pydict()
        n = batch.num_rows
        total_rows += n
        h_col = "height_cm" if "height_cm" in cols else ("height" if "height" in cols else None)
        for i in range(n):
            pid = safe_str(cols["player_id"][i])
            if not pid:
                continue
            first_name = safe_str(cols["first_name"][i]) if "first_name" in cols else None
            last_name = safe_str(cols["last_name"][i]) if "last_name" in cols else None
            full_name = (
                f"{first_name} {last_name}".strip()
                if first_name and last_name
                else (safe_str(cols["player_name"][i]) if "player_name" in cols else None)
            )
            entry = {
                "player_id": pid,
                "player_name": safe_str(cols["player_name"][i]) if "player_name" in cols else None,
                "first_name": first_name,
                "last_name": last_name,
                "full_name": full_name,
                "dob": parse_date(cols["dob"][i]) if "dob" in cols else None,
                "country_code": normalize_country_code(cols["nationality"][i]) if "nationality" in cols else None,
                "height_cm": safe_smallint(cols[h_col][i]) if h_col else None,
            }
            bio_rows.append(entry)
            bio_map[pid] = entry
    return total_rows, bio_rows, bio_map


def load_players_bio(conn, path: Path, country_cache: set[str]) -> tuple[int, int, dict[str, dict]]:
    total_rows, bio_rows, bio_map = read_players_bio_map(path)
    _, stats = reconcile_players_from_bios_chunked(conn, bio_rows, country_cache)
    return total_rows, stats["enriched"] + stats["linked_by_dob"], bio_map


def load_squads(conn, path: Path, country_cache: set[str], season_cache: set[int]) -> tuple[int, int]:
    pf = pq.ParquetFile(path)
    team_map = _opta_team_map(conn)
    comp_map = dict(
        conn.execute("SELECT provider_key, entity_id FROM core.provider_ids WHERE entity_type='competition' AND provider='opta' AND is_current").fetchall()
    )
    total_rows = 0
    pairs: set[tuple[int, int, int]] = set()
    for batch in pf.iter_batches(batch_size=BATCH_SIZE):
        cols = batch.to_pydict()
        n = batch.num_rows
        total_rows += n
        for i in range(n):
            league = safe_str(cols["league"][i]) if "league" in cols else None
            season_raw = safe_str(cols["season"][i]) if "season" in cols else None
            tid_raw = safe_str(cols["team_id"][i]) if "team_id" in cols else None
            sid = resolve_season_id(league, season_raw)
            if sid is None or not tid_raw or tid_raw not in team_map or league not in comp_map:
                continue
            pairs.add((team_map[tid_raw], comp_map[league], sid))
    written = 0
    if pairs:
        with conn.transaction():
            editions = {
                (cid, sid): eid
                for eid, cid, sid in conn.execute("SELECT id, competition_id, season_id FROM core.competition_seasons")
            }
            ts_pairs = []
            for tid, cid, sid in sorted(pairs):
                ensure_season(conn, sid, season_cache)
                ed = editions.get((cid, sid))
                if ed:
                    ts_pairs.append((tid, ed))
            if ts_pairs:
                conn.execute(
                    "INSERT INTO core.team_seasons(team_id, competition_season_id) SELECT * FROM unnest(%s::integer[], %s::integer[]) ON CONFLICT DO NOTHING",
                    ([p[0] for p in ts_pairs], [p[1] for p in ts_pairs]),
                )
                written = len(ts_pairs)
    return total_rows, written


# ---------------------------------------------------------------------------
# BLOC B: Lineups, Events, Shot Events, Shot Aggregates, Player Stats, xMetrics
# ---------------------------------------------------------------------------

def _reconcile_players_two_pass(
    conn,
    pf: pq.ParquetFile,
    match_map: dict[str, tuple[int, int]],
    team_map: dict[str, int],
    bio_map: dict[str, dict],
    country_cache: set[str],
    *,
    reep_index=None,
) -> dict[str, int]:
    """Pass 1 global player reconciliation across ALL matches in a Parquet file before writing rows (PN-36/PN-61).

    Prevents batch-order duplication when a player appears first in an Opta-only cup match and later in shared PitchAPI league matches.
    Also preserves full PitchAPI lineup observations for ops.reep_links bio-only players with 0 prior opta_lineup_details (PN-61).
    """
    from .reep import load_quarantined_reep_keys, load_unverified_reep_opta_players

    already_linked = _opta_player_map(conn)
    quarantined_opids = load_quarantined_reep_keys(conn, "player", "opta")

    # PN-61 / P0-2: Identify active Stage 0 Reep Opta player links not yet PitchAPI-lineup verified so we NEVER strip
    # their (vega_match_id, vega_team_id, shirt_number) observations before verification on a PitchAPI match!
    reep_unverified_opids = load_unverified_reep_opta_players(conn)

    # For general unlinked player reconciliation (excludes matches already marked opta-owned)
    pitch_mids = {
        r[0]
        for r in conn.execute(
            """SELECT DISTINCT lp.match_id
               FROM core.lineup_players lp
               JOIN core.provider_ids pi
                 ON pi.entity_type = 'player' AND pi.provider = 'pitchapi'
                AND pi.is_current AND pi.entity_id = lp.player_id
               WHERE lp.season_id >= 2021
                 AND NOT EXISTS (
                   SELECT 1 FROM ops.family_provenance fp
                   WHERE fp.match_id = lp.match_id AND fp.family = 'lineups' AND fp.provider = 'opta'
                 )"""
        )
    }
    # R3-P1-1: For unverified Path B Reep links, query exact un-overwritten (match_id, player_id) PitchAPI lineup pairs
    # so previously synced matches already in core.opta_lineup_details NEVER crowd out fresh PitchAPI matches!
    reep_unverified_pitch_mp: set[tuple[int, int]] = set()
    if reep_unverified_opids:
        unverified_vpids = sorted({already_linked[k] for k in reep_unverified_opids if k in already_linked})
        if unverified_vpids:
            for mid_u, pid_u in conn.execute(
                """SELECT lp.match_id, lp.player_id
                   FROM core.lineup_players lp
                   WHERE lp.season_id >= 2021
                     AND lp.player_id = ANY(%s)
                     AND NOT EXISTS (
                       SELECT 1 FROM core.opta_lineup_details o
                       WHERE o.season_id = lp.season_id AND o.match_id = lp.match_id AND o.player_id = lp.player_id
                     )
                     AND (
                       EXISTS (
                         SELECT 1 FROM ops.family_state fs
                         WHERE fs.match_id = lp.match_id AND fs.family = 'lineups' AND fs.status = 'ok'
                       )
                       OR EXISTS (
                         SELECT 1 FROM ops.family_provenance fp
                         WHERE fp.match_id = lp.match_id AND fp.family = 'lineups' AND fp.provider <> 'opta'
                       )
                     )""",
                (unverified_vpids,),
            ):
                reep_unverified_pitch_mp.add((mid_u, pid_u))

    # P0-2 / R2-P0-3 (Case 3C): For unlinked Stage 0 Path A, keep matches with genuine PitchAPI lineup coverage
    # (family_state='ok' or non-opta family_provenance — NEVER bare calendar provider='pitchapi'!)
    reep_verify_pitch_mids = set(pitch_mids)
    if reep_index is not None:
        reep_verify_pitch_mids.update(
            r[0]
            for r in conn.execute(
                """SELECT DISTINCT lp.match_id
                   FROM core.lineup_players lp
                   WHERE lp.season_id >= 2021
                     AND (
                       EXISTS (
                         SELECT 1 FROM ops.family_state fs
                         WHERE fs.match_id = lp.match_id AND fs.family = 'lineups' AND fs.status = 'ok'
                       )
                       OR EXISTS (
                         SELECT 1 FROM ops.family_provenance fp
                         WHERE fp.match_id = lp.match_id AND fp.family = 'lineups' AND fp.provider <> 'opta'
                       )
                     )"""
            )
        )

    avail = set(pf.schema_arrow.names)
    scan_cols = [c for c in ("match_id", "team_id", "player_id", "player_name", "shirt_number") if c in avail]
    unlinked_obs: dict[str, list[dict]] = defaultdict(list)
    unlinked_fallback: dict[str, dict] = {}
    reep_verify_obs: dict[str, list[dict]] = defaultdict(list)
    reep_verify_seen: set[tuple[str, int, int]] = set()
    linked_seen: set[str] = set()

    for batch in pf.iter_batches(batch_size=BATCH_SIZE, columns=scan_cols):
        cols = batch.to_pydict()
        n = batch.num_rows
        has_name = "player_name" in cols
        has_shirt = "shirt_number" in cols
        has_team = "team_id" in cols
        for i in range(n):
            omid = safe_str(cols["match_id"][i])
            if not omid or omid not in match_map:
                continue
            opid = safe_str(cols["player_id"][i]) if "player_id" in cols else None
            if not opid or opid in quarantined_opids:
                continue
            if opid in already_linked:
                if opid in reep_unverified_opids:
                    vtid = team_map.get(safe_str(cols["team_id"][i]) or "") if has_team else None
                    vmid, _sid = match_map[omid]
                    if vtid and (vmid, already_linked[opid]) in reep_unverified_pitch_mp:
                        if (opid, vmid, vtid) not in reep_verify_seen:
                            reep_verify_seen.add((opid, vmid, vtid))
                            reep_verify_obs[opid].append({
                                "vega_match_id": vmid,
                                "vega_team_id": vtid,
                                "player_id": opid,
                                "player_name": safe_str(cols["player_name"][i]) if has_name else None,
                                "shirt_number": safe_smallint(cols["shirt_number"][i]) if has_shirt else None,
                            })
                    else:
                        linked_seen.add(opid)
                else:
                    linked_seen.add(opid)
                continue
            vtid = team_map.get(safe_str(cols["team_id"][i]) or "") if has_team else None
            if not vtid:
                continue
            vmid, _sid = match_map[omid]
            obs = {
                "vega_match_id": vmid,
                "vega_team_id": vtid,
                "player_id": opid,
                "player_name": safe_str(cols["player_name"][i]) if has_name else None,
                "shirt_number": safe_smallint(cols["shirt_number"][i]) if has_shirt else None,
            }
            if vmid in pitch_mids or (reep_index is not None and vmid in reep_verify_pitch_mids):
                bucket = unlinked_obs[opid]
                if len(bucket) < 25:
                    bucket.append(obs)
            elif opid not in unlinked_fallback:
                unlinked_fallback[opid] = obs

    unlinked_and_verify_obs: list[dict] = []
    for opid, rows in unlinked_obs.items():
        unlinked_and_verify_obs.extend(rows)
    for opid, obs in unlinked_fallback.items():
        if opid not in unlinked_obs:
            unlinked_and_verify_obs.append(obs)
    for opid, rows in reep_verify_obs.items():
        unlinked_and_verify_obs.extend(rows)

    linked_bio_rows: list[dict] = []
    if bio_map:
        for opid in sorted(linked_seen):
            if opid in bio_map and opid not in reep_verify_obs:
                b = bio_map[opid]
                linked_bio_rows.append(b if "player_id" in b else {"player_id": opid, **b})

    if not unlinked_and_verify_obs and not linked_bio_rows:
        return already_linked

    if _in_transaction(conn):
        global_obs = list(unlinked_and_verify_obs)
        for b in linked_bio_rows:
            global_obs.append({"player_id": b["player_id"]})
        return reconcile_players_for_appearances(conn, global_obs, bio_map, country_cache, reep_index=reep_index)

    # PN-85: Enrich already-linked players in short bounded ascending-PK chunks (FOR NO KEY UPDATE, 0 locks on no-ops)
    # before running unlinked/Stage-0 reconciliation inside a deadlock-retryable transaction!
    if linked_bio_rows:
        reconcile_players_from_bios_chunked(conn, linked_bio_rows, country_cache)
    if not unlinked_and_verify_obs:
        return already_linked

    def _run_appearances():
        attempt_countries = set(country_cache)
        res_map = reconcile_players_for_appearances(
            conn, unlinked_and_verify_obs, bio_map, attempt_countries, reep_index=reep_index,
        )
        return res_map, attempt_countries

    res_map, committed_countries = _run_tx_with_retry(
        conn, _run_appearances, label="reconcile_players_appearances",
    )
    country_cache.update(committed_countries)
    return res_map


def load_lineups(
    conn,
    path: Path,
    bio_map: dict[str, dict],
    country_cache: set[str],
    *,
    reep_index=None,
    recent_days: int | None = None,
    sync_started_at=None,
) -> tuple[int, int]:
    match_map = _opta_effective_match_map(conn)
    skip_mids = _settled_skip_mids_by_provenance(conn, recent_days, "lineups", sync_started_at=sync_started_at)
    if skip_mids:
        match_map = {k: v for k, v in match_map.items() if v[0] not in skip_mids}
    team_map = _opta_team_map(conn)
    pf = pq.ParquetFile(path)
    # PN-36: Global Pass 1 reconciles all players across all competitions before writing any lineup row.
    pmap = _reconcile_players_two_pass(conn, pf, match_map, team_map, bio_map, country_cache, reep_index=reep_index)
    # Zero-downtime deploy guard (Fable P2 #7): only write opta_player_key if Migration 197 has been applied!
    has_opta_player_key = bool(
        conn.execute(
            """SELECT EXISTS (
                 SELECT 1 FROM information_schema.columns
                 WHERE table_schema = 'core' AND table_name = 'opta_lineup_details' AND column_name = 'opta_player_key'
               )"""
        ).fetchone()[0]
    )

    total_rows = 0
    written = 0
    coach_cache: dict[str, int] = {}

    for batch in pf.iter_batches(batch_size=BATCH_SIZE):
        cols = batch.to_pydict()
        n = batch.num_rows
        total_rows += n
        obs = []
        for i in range(n):
            omid = safe_str(cols["match_id"][i])
            if not omid or omid not in match_map:
                continue
            vega_mid, sid = match_map[omid]
            otid = safe_str(cols["team_id"][i]) if "team_id" in cols else None
            vtid = team_map.get(otid) if otid else None
            opid = safe_str(cols["player_id"][i]) if "player_id" in cols else None
            if not opid or not vtid:
                continue
            pos_val = safe_str(cols["position"][i]) if "position" in cols else None
            sub_on_val = safe_smallint(cols["sub_on_minute"][i]) if "sub_on_minute" in cols else None
            raw_starter = bool(cols["is_starter"][i]) if cols["is_starter"][i] is not None else False
            # PN-76 / Residual #4: Never stamp a substitute or sub_on_minute>0 player as is_starter=True!
            norm_starter = raw_starter and ((pos_val or "").strip().lower() != "substitute") and (sub_on_val is None or sub_on_val <= 0)
            obs.append({
                "omid": omid,
                "vega_match_id": vega_mid,
                "season_id": sid,
                "vega_team_id": vtid,
                "player_id": opid,
                "player_name": safe_str(cols["player_name"][i]) if "player_name" in cols else None,
                "side": "away" if str(cols["team_position"][i] or "").strip().lower() == "away" else "home",
                "position": pos_val,
                "position_side": safe_str(cols["position_side"][i]) if "position_side" in cols else None,
                "sub_position": safe_str(cols["sub_position"][i]) if "sub_position" in cols else None,
                "formation_place": safe_smallint(cols["formation_place"][i]) if "formation_place" in cols else None,
                "shirt_number": safe_smallint(cols["shirt_number"][i]) if "shirt_number" in cols else None,
                "is_starter": norm_starter,
                "minutes_played": safe_smallint(cols["minutes_played"][i]) if "minutes_played" in cols else None,
                "sub_on_minute": sub_on_val,
                "sub_off_minute": safe_smallint(cols["sub_off_minute"][i]) if "sub_off_minute" in cols else None,
                "captain": bool(cols["captain"][i]) if "captain" in cols and cols["captain"][i] is not None else False,
                "team_average_age": safe_real(cols["team_average_age"][i]) if "team_average_age" in cols else None,
                "team_formation": safe_str(cols["team_formation"][i]) if "team_formation" in cols else None,
                "team_official_json": safe_str(cols["team_official_json"][i]) if "team_official_json" in cols else None,
            })
        if not obs:
            continue

        # PN-76 + P1-8: Per (season_id, match_id, team_id) within batch, if >11 starters and exact 11 DISTINCT
        # non-substitute rows have formation_place IN 1..11, trust formation_place as the starting XI (never promoting subs!).
        by_tm_obs: dict[tuple[int, int, int], list[dict]] = defaultdict(list)
        for r in obs:
            by_tm_obs[(r["season_id"], r["vega_match_id"], r["vega_team_id"])].append(r)
        for tm_rows in by_tm_obs.values():
            if sum(1 for r in tm_rows if r["is_starter"]) > 11:
                fp_starters = [
                    r for r in tm_rows
                    if (r["position"] or "").strip().lower() != "substitute"
                    and (r["sub_on_minute"] is None or r["sub_on_minute"] <= 0)
                    and r["formation_place"] is not None
                    and 1 <= r["formation_place"] <= 11
                ]
                if len(fp_starters) == 11 and len({r["formation_place"] for r in fp_starters}) == 11:
                    fp_set = {id(r) for r in fp_starters}
                    for r in tm_rows:
                        r["is_starter"] = (id(r) in fp_set)

        def _write_lineups_batch(obs_batch=obs):
            attempt_coaches = dict(coach_cache)
            live_pairs = _lock_and_verify_current_opta_matches(
                conn, {(r["omid"], r["vega_match_id"]) for r in obs_batch},
            )
            lineups_rows = {}
            lp_rows = []
            det_rows = []
            touched = set()
            for r in obs_batch:
                if (r["omid"], r["vega_match_id"]) not in live_pairs:
                    continue
                vpid = pmap.get(r["player_id"])
                if not vpid:
                    continue
                key = (r["season_id"], r["vega_match_id"], r["vega_team_id"])
                touched.add((r["vega_match_id"], r["season_id"]))
                if key not in lineups_rows:
                    coach_id = _resolve_coach(conn, r["team_official_json"], attempt_coaches)
                    lineups_rows[key] = (r["season_id"], r["vega_match_id"], r["vega_team_id"], r["side"], True, coach_id, r.get("team_formation"))
                pos_id = opta_position_id(r["position"], r["position_side"], r["sub_position"], formation=r.get("team_formation"))
                lp_rows.append((
                    r["season_id"], r["vega_match_id"], r["vega_team_id"], vpid,
                    r["is_starter"], r["shirt_number"], pos_id, r["captain"], r["formation_place"],
                ))
                base_det = (
                    r["season_id"], r["vega_match_id"], r["vega_team_id"], vpid,
                    r["position"], r["position_side"], r["sub_position"], r["formation_place"],
                    r["minutes_played"], r["sub_on_minute"], r["sub_off_minute"], r["team_average_age"],
                )
                det_rows.append((*base_det, r["player_id"]) if has_opta_player_key else base_det)
            if not lp_rows:
                return 0, attempt_coaches
            _mark_family_opta(conn, touched, ("lineups",))
            _copy_upsert(
                conn, "lineups",
                ["season_id", "match_id", "team_id", "side", "confirmed", "coach_id", "formation"],
                list(lineups_rows.values()),
                ["season_id", "match_id", "team_id"],
                coalesce_update=True,
            )
            # PN-38: Preserve PitchAPI fine-grained tactical position_id (and pitch_x/pitch_y).
            _copy_upsert(
                conn, "lineup_players",
                ["season_id", "match_id", "team_id", "player_id", "is_starter", "shirt_number", "position_id", "is_captain", "lineup_order"],
                lp_rows,
                ["season_id", "match_id", "player_id"],
                coalesce_update=True,
                preserve_cols={"position_id"},
            )
            det_cols = [
                "season_id", "match_id", "team_id", "player_id", "position", "position_side", "sub_position",
                "formation_place", "minutes_played", "sub_on_minute", "sub_off_minute", "team_average_age",
            ]
            if has_opta_player_key:
                det_cols.append("opta_player_key")
            _copy_upsert(
                conn, "opta_lineup_details",
                det_cols,
                det_rows,
                ["season_id", "match_id", "player_id"],
            )
            # P1-8 + PN-92B: Handle teams split across batch boundaries AND prune stale pre-match PitchAPI forecast
            # rows lacking opta_lineup_details (when zero facts) + normalize all remaining non-XI rows via LEFT JOIN!
            touched_keys = sorted(lineups_rows.keys())
            if touched_keys:
                tk_params = ([k[0] for k in touched_keys], [k[1] for k in touched_keys], [k[2] for k in touched_keys])
                conn.execute(
                    """WITH RECURSIVE chk AS (
                         SELECT lp.season_id, lp.match_id, lp.team_id
                         FROM unnest(%s::smallint[], %s::integer[], %s::integer[]) AS u(sid, mid, tid)
                         JOIN core.lineup_players lp
                           ON lp.season_id = u.sid AND lp.match_id = u.mid AND lp.team_id = u.tid
                         LEFT JOIN core.opta_lineup_details d
                           ON d.season_id = lp.season_id AND d.match_id = lp.match_id AND d.player_id = lp.player_id
                         GROUP BY 1, 2, 3
                         HAVING count(*) FILTER (WHERE lp.is_starter IS TRUE) > 11
                            AND count(*) FILTER (
                              WHERE d.formation_place BETWEEN 1 AND 11
                                AND lower(coalesce(d.position, '')) <> 'substitute'
                                AND (d.sub_on_minute IS NULL OR d.sub_on_minute <= 0)
                            ) = 11
                            AND count(DISTINCT d.formation_place) FILTER (
                              WHERE d.formation_place BETWEEN 1 AND 11
                                AND lower(coalesce(d.position, '')) <> 'substitute'
                                AND (d.sub_on_minute IS NULL OR d.sub_on_minute <= 0)
                            ) = 11
                       ),
                       cand_pids AS (
                         SELECT DISTINCT lp.player_id
                         FROM chk
                         JOIN core.lineup_players lp
                           ON lp.season_id = chk.season_id AND lp.match_id = chk.match_id AND lp.team_id = chk.team_id
                         WHERE lp.is_starter IS TRUE
                           AND NOT EXISTS (
                             SELECT 1 FROM core.opta_lineup_details d
                             WHERE d.season_id = lp.season_id AND d.match_id = lp.match_id AND d.player_id = lp.player_id
                           )
                       ),
                       alias_tree(root_id, pid) AS (
                         SELECT player_id, player_id FROM cand_pids
                         UNION
                         SELECT t.root_id, p.id FROM core.players p JOIN alias_tree t ON p.merged_into = t.pid
                       ),
                       cand_opta_aliases AS (
                         SELECT DISTINCT t.root_id AS player_id, pi.provider_key
                         FROM alias_tree t
                         JOIN core.provider_ids pi
                           ON pi.entity_type = 'player' AND pi.provider = 'opta' AND pi.entity_id = t.pid
                       )
                       DELETE FROM core.lineup_players lp
                       USING chk
                       WHERE lp.season_id = chk.season_id AND lp.match_id = chk.match_id AND lp.team_id = chk.team_id
                         AND lp.is_starter IS TRUE
                         AND NOT EXISTS (
                           SELECT 1 FROM core.opta_lineup_details d
                           WHERE d.season_id = lp.season_id AND d.match_id = lp.match_id AND d.player_id = lp.player_id
                         )
                         AND NOT EXISTS (
                           SELECT 1 FROM core.player_match_stats pms
                           WHERE pms.season_id = lp.season_id AND pms.match_id = lp.match_id AND pms.player_id = lp.player_id
                         )
                         AND NOT EXISTS (
                           SELECT 1 FROM core.match_events ev
                           WHERE ev.season_id = lp.season_id AND ev.match_id = lp.match_id
                             AND (ev.player_id = lp.player_id OR ev.related_player_id = lp.player_id)
                         )
                         AND NOT EXISTS (
                           SELECT 1 FROM core.shots sh
                           WHERE sh.season_id = lp.season_id AND sh.match_id = lp.match_id
                             AND (sh.player_id = lp.player_id OR sh.keeper_id = lp.player_id)
                         )
                         AND NOT EXISTS (
                           SELECT 1 FROM core.match_actions ma
                           WHERE ma.season_id = lp.season_id AND ma.match_id = lp.match_id
                             AND (
                               ma.player_id = lp.player_id
                               OR (
                                 ma.player_id IS NULL
                                 AND ma.source_player_key IS NOT NULL
                                 AND EXISTS (
                                   SELECT 1 FROM cand_opta_aliases ca
                                   WHERE ca.player_id = lp.player_id AND ca.provider_key = ma.source_player_key
                                 )
                               )
                             )
                         )
                         AND NOT EXISTS (
                           SELECT 1 FROM core.player_heatmaps hm
                           WHERE hm.season_id = lp.season_id AND hm.match_id = lp.match_id AND hm.player_id = lp.player_id
                         )
                         AND NOT EXISTS (
                           SELECT 1 FROM core.pass_network_nodes pn
                           WHERE pn.season_id = lp.season_id AND pn.match_id = lp.match_id AND pn.player_id = lp.player_id
                         )
                         AND NOT EXISTS (
                           SELECT 1 FROM core.pass_network_edges pe
                           WHERE pe.season_id = lp.season_id AND pe.match_id = lp.match_id
                             AND (pe.from_player_id = lp.player_id OR pe.to_player_id = lp.player_id)
                         )
                         AND NOT EXISTS (
                           SELECT 1 FROM core.player_physical_match ppm
                           WHERE ppm.season_id = lp.season_id AND ppm.match_id = lp.match_id AND ppm.player_id = lp.player_id
                         )
                         AND NOT EXISTS (
                           SELECT 1 FROM core.player_match_advanced pma
                           WHERE pma.season_id = lp.season_id AND pma.match_id = lp.match_id AND pma.player_id = lp.player_id
                         )
                         AND NOT EXISTS (
                           SELECT 1 FROM core.player_match_half_stats pmh
                           WHERE pmh.season_id = lp.season_id AND pmh.match_id = lp.match_id AND pmh.player_id = lp.player_id
                         )""",
                    tk_params,
                )
                conn.execute(
                    """WITH chk AS (
                         SELECT lp.season_id, lp.match_id, lp.team_id
                         FROM unnest(%s::smallint[], %s::integer[], %s::integer[]) AS u(sid, mid, tid)
                         JOIN core.lineup_players lp
                           ON lp.season_id = u.sid AND lp.match_id = u.mid AND lp.team_id = u.tid
                         LEFT JOIN core.opta_lineup_details d
                           ON d.season_id = lp.season_id AND d.match_id = lp.match_id AND d.player_id = lp.player_id
                         GROUP BY 1, 2, 3
                         HAVING count(*) FILTER (WHERE lp.is_starter IS TRUE) > 11
                            AND count(*) FILTER (
                              WHERE d.formation_place BETWEEN 1 AND 11
                                AND lower(coalesce(d.position, '')) <> 'substitute'
                                AND (d.sub_on_minute IS NULL OR d.sub_on_minute <= 0)
                            ) = 11
                            AND count(DISTINCT d.formation_place) FILTER (
                              WHERE d.formation_place BETWEEN 1 AND 11
                                AND lower(coalesce(d.position, '')) <> 'substitute'
                                AND (d.sub_on_minute IS NULL OR d.sub_on_minute <= 0)
                            ) = 11
                       ),
                       desired AS (
                         SELECT lp.season_id, lp.match_id, lp.player_id,
                                (
                                  d.formation_place IS NOT NULL
                                  AND d.formation_place BETWEEN 1 AND 11
                                  AND lower(coalesce(d.position, '')) <> 'substitute'
                                  AND (d.sub_on_minute IS NULL OR d.sub_on_minute <= 0)
                                ) AS want_starter
                         FROM chk
                         JOIN core.lineup_players lp
                           ON lp.season_id = chk.season_id AND lp.match_id = chk.match_id AND lp.team_id = chk.team_id
                         LEFT JOIN core.opta_lineup_details d
                           ON d.season_id = lp.season_id AND d.match_id = lp.match_id AND d.player_id = lp.player_id
                       )
                       UPDATE core.lineup_players lp
                       SET is_starter = desired.want_starter
                       FROM desired
                       WHERE lp.season_id = desired.season_id
                         AND lp.match_id = desired.match_id
                         AND lp.player_id = desired.player_id
                         AND lp.is_starter IS DISTINCT FROM desired.want_starter""",
                    tk_params,
                )
            return len(lp_rows), attempt_coaches

        batch_written, committed_coaches = _run_tx_with_retry(
            conn, _write_lineups_batch, label=f"load_lineups:{total_rows}",
        )
        coach_cache.update(committed_coaches)
        written += batch_written
    return total_rows, written


def _map_event_type(raw: str | None) -> tuple[str | None, bool, bool]:
    s = (raw or "").strip().lower()
    if "own" in s and "goal" in s:
        return "goal", True, False
    if ("penalty" in s or re.search(r"(?:^|[^a-z])pen(?:[^a-z]|$)", s)) and "goal" in s:
        return "goal", False, True
    if "goal" in s:
        return "goal", False, False
    if "sub" in s:
        return "substitution", False, False
    # PN-94: Match Opta "second_yellow", "second yellow", "2nd_yellow", "2nd yellow" BEFORE yellow/red
    # so second yellows map to core.event_type 'second_yellow' (023_events_discipline.sql, normalize.py:618).
    if ("second" in s or "2nd" in s) and "yellow" in s:
        return "second_yellow", False, False
    if "red" in s:
        return "red_card", False, False
    if "yellow" in s:
        return "yellow_card", False, False
    return None, False, False


def _opt_num(v) -> tuple[int, float]:
    return (0, 0.0) if v is None else (1, float(v))


def _opt_str(v) -> tuple[int, str]:
    return (0, "") if v is None else (1, str(v))


def _dedupe_retired_observations(
    items: list[tuple[str, tuple]],
    *,
    ev_id_fn,
    fact_fn,
    sort_key_fn,
) -> tuple[list[tuple], list[tuple[str, list[str]]]]:
    """Order-independent deduplication & keyed-to-unkeyed reconciliation for retired replay streams (Astra R4 P1-12 + R5 P1-9).

    - Equivalent observations (identical factual payload) collapse cleanly regardless of Parquet row order.
    - Conflicting observations sharing a provider `event_id` with disagreeing factual fields are NEVER
      resolved by file order: returns `([], conflicts)` so the caller records `ops.identity_review` and
      defers writing until adjudicated.
    - Unkeyed observations (`event_id is None`) are reconciled against accepted keyed observations:
      a unique exact or NULL-compatible keyed counterpart collapses (no double-counting); >=2 ambiguous
      counterparts defer to review.
    """
    by_ev_id: dict[str, list[tuple[str, tuple]]] = defaultdict(list)
    unkeyed: dict[tuple, tuple] = {}
    for omid, row in items:
        ev_id = ev_id_fn(row)
        fact = fact_fn(row)
        if ev_id is not None:
            by_ev_id[ev_id].append((omid, row))
        elif fact not in unkeyed:
            unkeyed[fact] = row

    accepted_keyed: list[tuple[str, tuple, tuple]] = []  # (ev_id, fact, row)
    conflicts: list[tuple[str, list[str]]] = []
    for ev_id, obs_list in sorted(by_ev_id.items()):
        distinct: dict[tuple, tuple] = {}
        for _omid, row in obs_list:
            distinct.setdefault(fact_fn(row), row)
        if len(distinct) == 1:
            fact_k, row_k = next(iter(distinct.items()))
            accepted_keyed.append((ev_id, fact_k, row_k))
        else:
            summaries = sorted({f"{omid}:{fact_fn(row)!r}" for omid, row in obs_list})
            conflicts.append((ev_id, summaries))

    if conflicts:
        return [], conflicts

    keyed_by_fact: dict[tuple, list[int]] = defaultdict(list)
    for idx_k, (_ev_id, fact_k, _row_k) in enumerate(accepted_keyed):
        keyed_by_fact[fact_k].append(idx_k)

    def _null_compatible(u_fact: tuple, k_fact: tuple) -> bool:
        if len(u_fact) != len(k_fact):
            return False
        has_shared = False
        for uv, kv in zip(u_fact, k_fact):
            if uv is not None and kv is not None:
                if uv != kv:
                    return False
                has_shared = True
        return has_shared

    # Order-independent keyed-to-unkeyed reconciliation (Astra R5 P1-9 + R6 edges.py #4):
    # Match every unkeyed observation against the initial accepted_keyed table so reconciliation
    # and coalescing of richer non-NULL unkeyed fields (e.g. xg=0.62 onto keyed xg=None) never
    # depend on Parquet row order; defer >=2 ambiguous keyed counterparts OR mutually conflicting
    # unkeyed enrichments targeting the same keyed observation!
    matched_unkeyed: dict[int, list[tuple[tuple, tuple]]] = defaultdict(list)
    standalone_unkeyed: list[tuple] = []
    for u_fact, u_row in sorted(unkeyed.items(), key=lambda kv: sort_key_fn(kv[1])):
        exact_matches = keyed_by_fact.get(u_fact, ())
        if len(exact_matches) == 1:
            matched_unkeyed[exact_matches[0]].append((u_fact, u_row))
            continue
        if len(exact_matches) >= 2:
            eids = sorted(accepted_keyed[i][0] for i in exact_matches)
            conflicts.append((f"unkeyed_exact:{eids[0]}", [repr(u_fact), *eids]))
            continue
        compat = [idx_k for idx_k, (_ev_id, fact_k, _rk) in enumerate(accepted_keyed) if _null_compatible(u_fact, fact_k)]
        if len(compat) == 1:
            matched_unkeyed[compat[0]].append((u_fact, u_row))
            continue
        if len(compat) >= 2:
            eids = sorted(accepted_keyed[i][0] for i in compat)
            conflicts.append((f"unkeyed_ambig:{eids[0]}", [repr(u_fact), *eids]))
            continue
        standalone_unkeyed.append(u_row)

    accepted: list[tuple] = []
    for idx_k, (ev_id, fact_k, row_k) in enumerate(accepted_keyed):
        enrichments = matched_unkeyed.get(idx_k)
        if not enrichments:
            accepted.append(row_k)
            continue
        merged_fact = list(fact_k)
        merged_row = list(row_k)
        row_conflict = False
        for u_fact, u_row in enrichments:
            for j, uv in enumerate(u_fact):
                if uv is None:
                    continue
                if merged_fact[j] is None:
                    merged_fact[j] = uv
                elif merged_fact[j] != uv:
                    row_conflict = True
                    break
            if row_conflict:
                break
            for j, uv in enumerate(u_row):
                if merged_row[j] is None and uv is not None:
                    merged_row[j] = uv
        if row_conflict:
            conflicts.append((f"unkeyed_enrich_conflict:{ev_id}", [repr(fact_k), *(repr(uf) for uf, _ in enrichments)]))
        else:
            accepted.append(tuple(merged_row))

    if conflicts:
        return [], conflicts
    accepted.extend(standalone_unkeyed)
    accepted.sort(key=sort_key_fn)
    return accepted, []


def load_events(
    conn,
    path: Path,
    *,
    allow_retired_replay: bool = False,
    recent_days: int | None = None,
    sync_started_at=None,
) -> tuple[int, int]:
    match_map, retired_match_keys = _opta_match_map_with_status(conn)
    skip_mids = _settled_skip_mids_by_provenance(conn, recent_days, "events", sync_started_at=sync_started_at)
    if skip_mids:
        match_map = {k: v for k, v in match_map.items() if v[0] not in skip_mids}
    team_map = _opta_team_map(conn)
    player_map = _opta_player_map(conn)
    et_mids = {
        int(r[0])
        for r in conn.execute(
            """SELECT id FROM core.matches
               WHERE home_score_et IS NOT NULL OR away_score_et IS NOT NULL
                  OR home_penalty_score IS NOT NULL OR away_penalty_score IS NOT NULL"""
        ).fetchall()
    }
    pf = pq.ParquetFile(path)
    total_rows = 0
    by_match_current: dict[tuple[int, int, str], list[tuple]] = defaultdict(list)
    by_match_retired: dict[tuple[int, int], list[tuple[str, tuple]]] = defaultdict(list)

    for batch in pf.iter_batches(batch_size=BATCH_SIZE):
        cols = batch.to_pydict()
        n = batch.num_rows
        total_rows += n
        has_ev_id = "event_id" in cols
        for i in range(n):
            omid = safe_str(cols["match_id"][i])
            if not omid or omid not in match_map:
                continue
            is_ret = omid in retired_match_keys
            if is_ret and not allow_retired_replay:
                continue
            vmid, sid = match_map[omid]
            ev_type, is_og, is_pen = _map_event_type(safe_str(cols["event_type"][i]))
            if not ev_type:
                continue
            ev_id = safe_str(cols["event_id"][i]) if has_ev_id else None
            minute = safe_smallint(cols["minute"][i])
            second = safe_smallint(cols["second"][i]) or 0
            vtid = team_map.get(safe_str(cols["team_id"][i]) or "")
            if ev_type == "substitution":
                # PN-94: Canonical Vega match_events contract (normalize.py / match-families.mjs / PlayerMatchSections.jsx):
                # player_id = player going OFF (player_off_id), related_player_id = player coming ON (player_on_id).
                pid = player_map.get(safe_str(cols["player_off_id"][i]) or "") if "player_off_id" in cols else None
                rel = player_map.get(safe_str(cols["player_on_id"][i]) or "") if "player_on_id" in cols else None
            else:
                pid = player_map.get(safe_str(cols["player_id"][i]) or "")
                # PN-94: Do not store assist_player_id in related_player_id (eventsBody renders related_id as sub_in_player).
                rel = None
            period = infer_opta_shot_period(minute, has_et=(vmid in et_mids))
            row_tup = (minute if minute is not None else -1, second, vtid, ev_type, minute, period, pid, rel, is_og, is_pen, ev_id)
            if not is_ret:
                by_match_current[(sid, vmid, omid)].append(row_tup)
            else:
                # Astra P1-4 + P1-11: Carry each contributing retired omid into the locked write tx!
                by_match_retired[(sid, vmid)].append((omid, row_tup))

    # Keep retired-key and current-key event streams strictly separated:
    # discard retired-key rows for ANY match that has a current Opta key in DB or in this file!
    mids_with_current = {vmid for k, (vmid, _sid) in match_map.items() if k not in retired_match_keys}
    current_sid_mids = {(sid, vmid) for sid, vmid, _omid in by_match_current}
    selected_entries: list[tuple[int, int, str, bool, list]] = [
        (sid, vmid, omid, False, evs) for (sid, vmid, omid), evs in by_match_current.items()
    ]
    if allow_retired_replay:
        for (sid, vmid), ret_items in by_match_retired.items():
            if (sid, vmid) not in current_sid_mids and vmid not in mids_with_current:
                selected_entries.append((sid, vmid, "", True, ret_items))

    def _ev_sort_key(x: tuple) -> tuple:
        return (
            x[0], x[1], _opt_str(x[3]), _opt_str(x[10]),
            _opt_num(x[2]), _opt_num(x[4]), _opt_str(x[5]),
            _opt_num(x[6]), _opt_num(x[7]), bool(x[8]), bool(x[9]),
        )

    written = 0
    for chunk_start in range(0, len(selected_entries), 1000):
        chunk = selected_entries[chunk_start:chunk_start + 1000]
        rows = []
        touched = set()
        with conn.transaction():
            chunk_mids = sorted({vmid for _s, vmid, _o, _r, _evs in chunk})
            match_scores: dict[int, tuple[int | None, int | None, int | None, int | None]] = {}
            if chunk_mids:
                for mid_r, h_id, a_id, h_sc, a_sc in conn.execute(
                    "SELECT id, home_team_id, away_team_id, home_score, away_score FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                    (chunk_mids,),
                ).fetchall():
                    match_scores[int(mid_r)] = (h_id, a_id, h_sc, a_sc)

            cur_entries = [(s, m, o) for s, m, o, is_ret, _evs in chunk if not is_ret]
            live_cur_pairs: set[tuple[str, int]] = set()
            if cur_entries:
                live_cur_pairs = {
                    (r[0], int(r[1]))
                    for r in conn.execute(
                        """SELECT u.omid, u.vmid
                           FROM unnest(%s::text[], %s::integer[]) AS u(omid, vmid)
                           WHERE EXISTS (
                             SELECT 1 FROM core.provider_ids pi
                             WHERE pi.entity_type = 'match' AND pi.provider = 'opta'
                               AND pi.provider_key = u.omid AND pi.entity_id = u.vmid AND pi.is_current
                           )""",
                        ([o for _s, _m, o in cur_entries], [m for _s, m, _o in cur_entries]),
                    ).fetchall()
                }

            retired_entries = [(s, m, items) for s, m, _o, is_ret, items in chunk if is_ret]
            blocked_retired: set[tuple[int, int]] = set()
            live_ret_pairs: set[tuple[str, int]] = set()
            if retired_entries:
                ret_sids = [s for s, _m, _it in retired_entries]
                ret_mids = [m for _s, m, _it in retired_entries]
                blocked_retired = {
                    (int(r[0]), int(r[1]))
                    for r in conn.execute(
                        """SELECT c.sid, c.mid
                           FROM unnest(%s::smallint[], %s::integer[]) AS c(sid, mid)
                           WHERE EXISTS (
                             SELECT 1 FROM core.match_events e WHERE e.season_id = c.sid AND e.match_id = c.mid
                           ) OR EXISTS (
                             SELECT 1 FROM core.provider_ids pi
                             WHERE pi.entity_type = 'match' AND pi.provider = 'opta' AND pi.entity_id = c.mid AND pi.is_current
                           ) OR EXISTS (
                             SELECT 1 FROM ops.family_provenance fp
                             WHERE fp.match_id = c.mid AND fp.family = 'events' AND fp.provider <> 'opta'
                           ) OR (
                             EXISTS (
                               SELECT 1 FROM core.provider_ids pa
                               WHERE pa.entity_type = 'match' AND pa.provider = 'pitchapi' AND pa.entity_id = c.mid AND pa.is_current
                             ) AND NOT EXISTS (
                               SELECT 1 FROM ops.family_provenance fp
                               WHERE fp.match_id = c.mid AND fp.family = 'events' AND fp.provider = 'opta'
                             )
                           )""",
                        (ret_sids, ret_mids),
                    ).fetchall()
                }
                # Astra P1-11: Verify EVERY contributing retired (omid, vmid) STILL belongs to vmid with is_current=false!
                ret_key_pairs = sorted({(omid, m) for _s, m, items in retired_entries for omid, _row in items})
                if ret_key_pairs:
                    live_ret_pairs = {
                        (r[0], int(r[1]))
                        for r in conn.execute(
                            """SELECT u.omid, u.vmid
                               FROM unnest(%s::text[], %s::integer[]) AS u(omid, vmid)
                               WHERE EXISTS (
                                 SELECT 1 FROM core.provider_ids pi
                                 WHERE pi.entity_type = 'match' AND pi.provider = 'opta'
                                   AND pi.provider_key = u.omid AND pi.entity_id = u.vmid AND NOT pi.is_current
                               )""",
                            ([o for o, _m in ret_key_pairs], [m for _o, m in ret_key_pairs]),
                        ).fetchall()
                    }

            verified_to_replace: list[tuple[int, int]] = []
            for sid, vmid, omid, is_ret, payload in chunk:
                if not is_ret:
                    if (omid, vmid) not in live_cur_pairs:
                        continue
                    verified_to_replace.append((sid, vmid))
                    evs = sorted(payload, key=_ev_sort_key)
                else:
                    if (sid, vmid) in blocked_retired:
                        continue
                    live_items = [(o, r) for o, r in payload if (o, vmid) in live_ret_pairs]
                    if not live_items:
                        continue
                    evs, conflicts = _dedupe_retired_observations(
                        live_items,
                        ev_id_fn=lambda r: r[10],
                        fact_fn=lambda r: r[:10],
                        sort_key_fn=_ev_sort_key,
                    )
                    if conflicts:
                        record_review(
                            conn,
                            "match",
                            "opta",
                            f"retired_events_conflict:{vmid}",
                            f"match:{vmid}",
                            [vmid],
                            "CONFLICTING_RETIRED_EVENT_OBSERVATION",
                            context=f"season={sid};conflicts={conflicts[:5]}"[:500],
                        )
                        continue
                touched.add((vmid, sid))
                ms = match_scores.get(vmid)
                if ms is not None:
                    evs = normalize_opta_own_goal_teams(evs, *ms)
                for seq, (_, _, vtid, ev_type, minute, period, pid, rel, is_og, is_pen, _ev_id) in enumerate(evs, start=1):
                    if seq > 32767:
                        break
                    rows.append((sid, vmid, vtid, seq, ev_type, minute, period, pid, rel, is_og, is_pen))
            if rows:
                _mark_family_opta(conn, touched, ("events",))
                if verified_to_replace:
                    _bulk_delete_by_season_match(conn, "match_events", verified_to_replace)
                written += _copy_upsert(
                    conn, "match_events",
                    ["season_id", "match_id", "team_id", "seq", "event_type", "minute", "period",
                     "player_id", "related_player_id", "is_own_goal", "is_penalty"],
                    rows,
                    ["season_id", "match_id", "seq"],
                    return_rowcount=True,
                )
                # PN-92B / PN-94: On Opta-owned >11 teams lacking formation_place, flip substitution ev.related_player_id
                # (subbed-on players) to is_starter=false automatically when remaining starters stay >= 11!
                # Check over11_teams FIRST from core.lineup_players so 99.9% of daily matches skip scanning match_events (P2 #3),
                # respect PitchAPI provenance & dual-match opta_lineup_details guard + e.team_id scoping (P1 #6)!
                touched_ev_m = sorted(touched)
                if touched_ev_m:
                    conn.execute(
                        """WITH touched_m(mid, sid) AS (
                             SELECT * FROM unnest(%s::integer[], %s::smallint[])
                           ),
                           over11_teams AS (
                             SELECT lp.season_id, lp.match_id, lp.team_id,
                                    EXISTS (
                                      SELECT 1 FROM core.provider_ids pi
                                      WHERE pi.entity_type = 'match' AND pi.provider = 'pitchapi' AND pi.entity_id = lp.match_id
                                    ) AS has_pitch
                             FROM touched_m tm
                             JOIN core.lineup_players lp
                               ON lp.season_id = tm.sid AND lp.match_id = tm.mid
                             WHERE lp.team_id IS NOT NULL
                               AND NOT EXISTS (
                                 SELECT 1 FROM ops.family_provenance fp
                                 WHERE fp.match_id = lp.match_id AND fp.family = 'lineups' AND fp.provider <> 'opta'
                               )
                               AND (
                                 EXISTS (
                                   SELECT 1 FROM ops.family_provenance fp
                                   WHERE fp.match_id = lp.match_id AND fp.family = 'lineups' AND fp.provider = 'opta'
                                 )
                                 OR NOT EXISTS (
                                   SELECT 1 FROM core.provider_ids pi
                                   WHERE pi.entity_type = 'match' AND pi.provider = 'pitchapi' AND pi.entity_id = lp.match_id
                                 )
                               )
                             GROUP BY 1, 2, 3
                             HAVING count(*) FILTER (WHERE lp.is_starter IS TRUE) > 11
                           ),
                           sub_on AS (
                             SELECT DISTINCT ot.season_id, ot.match_id, ot.team_id, e.related_player_id AS player_id
                             FROM over11_teams ot
                             JOIN core.match_events e
                               ON e.season_id = ot.season_id AND e.match_id = ot.match_id
                             WHERE e.event_type = 'substitution' AND e.related_player_id IS NOT NULL
                               AND (e.team_id IS NULL OR e.team_id = ot.team_id)
                           ),
                           team_ok AS (
                             SELECT ot.season_id, ot.match_id, ot.team_id, ot.has_pitch
                             FROM over11_teams ot
                             JOIN core.lineup_players lp
                               ON lp.season_id = ot.season_id AND lp.match_id = ot.match_id AND lp.team_id = ot.team_id
                             LEFT JOIN core.opta_lineup_details d
                               ON d.season_id = lp.season_id AND d.match_id = lp.match_id AND d.player_id = lp.player_id
                             LEFT JOIN sub_on so
                               ON so.season_id = lp.season_id AND so.match_id = lp.match_id
                              AND so.team_id = lp.team_id AND so.player_id = lp.player_id
                             GROUP BY 1, 2, 3, 4
                             HAVING count(*) FILTER (WHERE lp.is_starter IS TRUE) > 11
                                AND count(*) FILTER (
                                  WHERE lp.is_starter IS TRUE
                                    AND so.player_id IS NOT NULL
                                    AND (NOT ot.has_pitch OR d.player_id IS NOT NULL)
                                    AND (d.formation_place IS NULL OR d.formation_place NOT BETWEEN 1 AND 11)
                                ) > 0
                                AND (
                                  count(*) FILTER (WHERE lp.is_starter IS TRUE)
                                  - count(*) FILTER (
                                      WHERE lp.is_starter IS TRUE
                                        AND so.player_id IS NOT NULL
                                        AND (NOT ot.has_pitch OR d.player_id IS NOT NULL)
                                        AND (d.formation_place IS NULL OR d.formation_place NOT BETWEEN 1 AND 11)
                                    )
                                ) >= 11
                           )
                           UPDATE core.lineup_players lp
                           SET is_starter = false
                           FROM team_ok tk
                           JOIN sub_on so
                             ON so.season_id = tk.season_id AND so.match_id = tk.match_id
                            AND so.team_id = tk.team_id
                           LEFT JOIN core.opta_lineup_details d
                             ON d.season_id = tk.season_id AND d.match_id = tk.match_id AND d.player_id = so.player_id
                           WHERE lp.season_id = tk.season_id
                             AND lp.match_id = tk.match_id
                             AND lp.team_id = tk.team_id
                             AND lp.player_id = so.player_id
                             AND lp.is_starter IS TRUE
                             AND (NOT tk.has_pitch OR d.player_id IS NOT NULL)
                             AND (d.formation_place IS NULL OR d.formation_place NOT BETWEEN 1 AND 11)""",
                        ([m for m, _s in touched_ev_m], [s for _m, s in touched_ev_m]),
                    )
    return total_rows, written


def _map_shot_outcome(is_goal: bool, type_id: int | None) -> str | None:
    if is_goal or type_id == 16:
        return "goal"
    if type_id == 14:
        return "post"
    if type_id == 15:
        return "saved"
    if type_id == 13:
        return "miss"
    return None


_SHOTS_AGG_PENDING_TAG = "_shots_agg_pending"


def _record_shots_agg_pending_tx(cur, asset_name: str, sid_mids: list[tuple[int, int]]) -> None:
    clean = sorted({(int(s), int(m)) for s, m in sid_mids})
    if not clean:
        return
    payload = json.dumps({"sid_mids": [[s, m] for s, m in clean]}, separators=(",", ":"))
    cur.execute(
        """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint, updated_at)
           VALUES (%s, %s, 'pending', %s, now())
           ON CONFLICT (release_tag, asset_name) DO UPDATE
           SET status = 'pending', checkpoint = EXCLUDED.checkpoint, updated_at = now()""",
        (_SHOTS_AGG_PENDING_TAG, asset_name, payload),
    )


def _norm_shot_event_id(raw) -> str | None:
    """Normalize Opta shot `event_id` including finite float-encoded integers (e.g. `1001.0` -> `'1001'` — P0-5)."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, float):
        import math

        if not math.isfinite(raw):
            return None
        if raw.is_integer():
            return str(int(raw))
        return str(raw)
    s = safe_str(raw)
    if not s:
        return None
    if s.endswith(".0") and s[:-2].isdigit():
        return s[:-2]
    return s


def _drain_shots_agg_pending(conn, calc_conn=None, *, chunk_size: int = 200) -> int:
    """Drain pending `_shots_agg_pending` entries by purging ONLY stale `agg.shot_xg` in PK-ordered chunks (PN-80 / OP-03 / P1-4).

    Before deleting a match's `agg.shot_xg`, compares stored rows against the latest `agg.xg_models` scoring
    formula: if a match was ALREADY freshly rescored by `xg.refresh` (zero orphan shot_nos AND every valid
    `core.shots` row already carries the exact fresh `model_id` & `xg` within `1e-4`), it is skipped so a
    delayed drain NEVER wipes freshly rescored `agg.shot_xg`!
    """
    from .. import xg as _xg_mod
    from .ownership import _can_delete_agg, _chunked, _delete_agg_pk_ordered, _load_agg_table_pks, _run_agg_tx_with_retry

    rows = conn.execute(
        "SELECT asset_name, checkpoint FROM ops.panna_sync_state WHERE release_tag = %s AND status = 'pending'",
        (_SHOTS_AGG_PENDING_TAG,),
    ).fetchall()
    if not rows:
        return 0
    agg_target = calc_conn or conn
    if not _can_delete_agg(agg_target):
        return 0
    asset_names: list[str] = []
    sid_mids: set[tuple[int, int]] = set()
    for aname, ckpt in rows:
        asset_names.append(aname)
        if not ckpt:
            continue
        try:
            data = json.loads(ckpt)
        except ValueError:
            continue
        for pair in data.get("sid_mids") or ():
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                sid_mids.add((int(pair[0]), int(pair[1])))
    agg_pks = _load_agg_table_pks(agg_target)
    has_xg_models_tbl = bool(agg_target.execute("SELECT to_regclass('agg.xg_models') IS NOT NULL").fetchone()[0])
    deleted = 0
    all_ok = True
    for batch in _chunked(sorted(sid_mids), chunk_size):
        sids = [s for s, _m in batch]
        mids = [m for _s, m in batch]

        skipped_unknown_model = False

        def _do_del(sids_=sids, mids_=mids):
            nonlocal skipped_unknown_model
            if not sids_:
                return 0
            # R2-P1-7 + R3-P1-6: Lock target agg.shot_xg rows PK-ordered FOR UPDATE FIRST, THEN read latest xg_model
            # and verify staleness INSIDE the same tx under held locks; preserve journal if another model version exists!
            locked_any = agg_target.execute(
                """SELECT 1 FROM agg.shot_xg sx
                   WHERE (sx.season_id, sx.match_id) IN (SELECT * FROM unnest(%s::smallint[], %s::integer[]))
                   ORDER BY sx.season_id, sx.match_id, sx.shot_no
                   FOR UPDATE""",
                (sids_, mids_),
            ).fetchall()
            if not locked_any:
                return 0
            latest_model = _xg_mod._latest(agg_target) if has_xg_models_tbl else None
            if latest_model is None and has_xg_models_tbl:
                if agg_target.execute("SELECT EXISTS (SELECT 1 FROM agg.xg_models)").fetchone()[0]:
                    skipped_unknown_model = True
                    return 0
            if latest_model is not None:
                # Filter out matches whose agg.shot_xg is ALREADY provably fresh under latest_model!
                params_m = {
                    "model": latest_model[0],
                    "penalty": latest_model[2],
                    **dict(zip(_xg_mod.TERMS, latest_model[3:])),
                    "sids": sids_,
                    "mids": mids_,
                }
                stale_rows = agg_target.execute(
                    f"""WITH cand(season_id, match_id) AS (
                          SELECT * FROM unnest(%(sids)s::smallint[], %(mids)s::integer[])
                        ),
                        expected AS (
                          SELECT z.season_id, z.match_id, z.shot_no,
                            CASE WHEN z.penalty THEN %(penalty)s::float8 ELSE 1 / (1 + exp(-greatest(-30::float8, least(30::float8,
                              %(intercept)s::float8 + %(angle)s::float8 * z.th + %(distance)s::float8 * z.d + %(distance_sq)s::float8 * z.d * z.d / 100
                              + %(angle_distance)s::float8 * z.th * z.d / 10 + coalesce(%(log_distance)s::float8, 0) * ln(1 + z.d)
                              + CASE z.body WHEN 'header' THEN %(header)s::float8 + %(header_distance)s::float8 * z.d / 10 WHEN 'other' THEN %(other_body)s::float8 ELSE 0 END
                              + CASE z.situation WHEN 'from_corner' THEN %(from_corner)s::float8 WHEN 'set_piece' THEN %(set_piece)s::float8
                                  WHEN 'fast_break' THEN %(fast_break)s::float8 WHEN 'free_kick' THEN %(free_kick)s::float8
                                  WHEN 'throw_in_set_piece' THEN %(throw_in)s::float8 WHEN 'individual_play' THEN %(individual_play)s::float8 ELSE 0 END)))) END AS exp_xg
                          FROM (
                            SELECT s.season_id, s.match_id, s.shot_no,
                                   s.situation IS NOT DISTINCT FROM 'penalty' AS penalty,
                                   coalesce(s.situation::text, 'regular_play') AS situation,
                                   coalesce(s.body_part::text, 'right_foot') AS body,
                                   {_xg_mod._GEOMETRY}
                            {_xg_mod._SHOTS}
                              AND (s.season_id, s.match_id) IN (SELECT season_id, match_id FROM cand)
                          ) z
                          WHERE NOT z.penalty OR %(penalty)s::float8 IS NOT NULL
                        ),
                        stored AS (
                          SELECT sx.season_id, sx.match_id, sx.shot_no, sx.xg, sx.model_id
                          FROM agg.shot_xg sx
                          JOIN cand c ON c.season_id = sx.season_id AND c.match_id = sx.match_id
                        )
                        SELECT DISTINCT c.season_id, c.match_id
                        FROM cand c
                        WHERE EXISTS (
                          -- Orphan or wrong-model or drifted stored row
                          SELECT 1 FROM stored st
                          LEFT JOIN expected ex
                            ON ex.season_id = st.season_id AND ex.match_id = st.match_id AND ex.shot_no = st.shot_no
                          WHERE st.season_id = c.season_id AND st.match_id = c.match_id
                            AND (ex.shot_no IS NULL OR st.model_id <> %(model)s OR abs(st.xg - ex.exp_xg) > 1e-4)
                        ) OR EXISTS (
                          -- Missing expected shot row while stored rows exist (partial/stale)
                          SELECT 1 FROM expected ex
                          WHERE ex.season_id = c.season_id AND ex.match_id = c.match_id
                            AND EXISTS (SELECT 1 FROM stored st WHERE st.season_id = c.season_id AND st.match_id = c.match_id)
                            AND NOT EXISTS (
                              SELECT 1 FROM stored st
                              WHERE st.season_id = ex.season_id AND st.match_id = ex.match_id AND st.shot_no = ex.shot_no
                            )
                        )""",
                    params_m,
                ).fetchall()
                if not stale_rows:
                    return 0
                sids_ = [int(r[0]) for r in stale_rows]
                mids_ = [int(r[1]) for r in stale_rows]
            return _delete_agg_pk_ordered(
                agg_target,
                sql.Identifier("agg"),
                sql.Identifier("shot_xg"),
                "sx",
                agg_pks.get("shot_xg"),
                sql.SQL("(sx.season_id, sx.match_id) IN (SELECT * FROM unnest(%s::smallint[], %s::integer[]))"),
                (sids_, mids_),
            )

        ok, cnt = _run_agg_tx_with_retry(agg_target, _do_del, label="shots_agg_purge")
        if not ok or skipped_unknown_model:
            all_ok = False
            break
        deleted += int(cnt or 0)
    if all_ok and asset_names:
        with conn.transaction():
            conn.execute(
                "DELETE FROM ops.panna_sync_state WHERE release_tag = %s AND asset_name = ANY(%s)",
                (_SHOTS_AGG_PENDING_TAG, asset_names),
            )
    return deleted


def _bump_shots_invalidation_tx(conn, touched_sid_mids: list[tuple[int, int]], *, asset_prefix: str = "shots") -> None:
    """Bump core.matches.revision, queue ops.dirty_scopes (before ops.resource_versions!), and journal agg.shot_xg purge (PN-80)."""
    if not touched_sid_mids:
        return
    mids = sorted({int(m) for _s, m in touched_sid_mids})
    conn.execute("UPDATE core.matches SET revision = revision + 1, updated_at = now() WHERE id = ANY(%s)", (mids,))
    m_meta = conn.execute(
        """SELECT competition_season_id, home_team_id, away_team_id
           FROM core.matches
           WHERE id = ANY(%s) AND competition_season_id IS NOT NULL""",
        (mids,),
    ).fetchall()
    eds = sorted({int(r[0]) for r in m_meta})
    team_ed_pairs = sorted({
        (int(ed), int(tid))
        for ed, htid, atid in m_meta
        for tid in (htid, atid)
        if tid is not None
    })
    if team_ed_pairs:
        # R6-P0-1: Enqueue scoped 'team_season' (never 'competition_season' -> STANDINGS_STALE_SQL!).
        conn.execute(
            """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
               SELECT 'team_season'::ops.scope_kind, NULL::integer, u.tid, u.ed
               FROM unnest(%s::integer[], %s::integer[]) AS u(ed, tid)
               ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
               SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
            ([ed for ed, _ in team_ed_pairs], [tid for _, tid in team_ed_pairs]),
        )
    ver_pairs = sorted({("home", 1)} | {("match", m) for m in mids} | {("competition_season", e) for e in eds})
    conn.execute(
        """INSERT INTO ops.resource_versions(resource_kind, resource_id)
           SELECT k::ops.resource_kind, i FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
           ON CONFLICT (resource_kind, resource_id) DO UPDATE
           SET version = ops.resource_versions.version + 1, updated_at = now()""",
        ([k for k, _ in ver_pairs], [i for _, i in ver_pairs]),
    )
    with conn.cursor() as cur:
        _record_shots_agg_pending_tx(cur, f"{asset_prefix}:{mids[0]}:{uuid.uuid4().hex[:8]}", touched_sid_mids)


def _map_body_part(raw: str | None) -> str | None:
    s = (raw or "").strip().lower().replace("_", "").replace(" ", "")
    if not s:
        return None
    if "right" in s:
        return "right_foot"
    if "left" in s:
        return "left_foot"
    if "head" in s:
        return "header"
    return "other"


def _map_situation(raw: str | None) -> str | None:
    """Map Opta/PitchAPI shot situation text to `core.shot_situation` enum (PN-84).

    Handles `openplay`/`regularplay`/`regular` BEFORE penalty checks and matches penalty
    strictly via `'penalty' in s or s == 'pen'` (never substring `'pen'` in `'openplay'`).
    """
    s = (raw or "").strip().lower().replace("_", "").replace("-", "").replace(" ", "")
    if not s:
        return None
    if s in ("openplay", "regularplay", "regular", "open") or "openplay" in s or "regularplay" in s:
        return "regular_play"
    if "corner" in s:
        return "from_corner"
    if "penalty" in s or s == "pen":
        return "penalty"
    if "fast" in s or "counter" in s:
        return "fast_break"
    if "throw" in s:
        return "throw_in_set_piece"
    if "free" in s:
        return "free_kick"
    if "individual" in s:
        return "individual_play"
    if "set" in s:
        return "set_piece"
    if "owngoal" in s:
        return None
    return "regular_play"


def load_shot_events(
    conn,
    path: Path,
    *,
    allow_retired_replay: bool = False,
    calc_conn=None,
    recent_days: int | None = None,
    sync_started_at=None,
) -> tuple[int, int]:
    match_map, retired_match_keys = _opta_match_map_with_status(conn)
    skip_mids = _settled_skip_mids_by_provenance(conn, recent_days, "shots", sync_started_at=sync_started_at)
    if skip_mids:
        match_map = {k: v for k, v in match_map.items() if v[0] not in skip_mids}
    team_map = _opta_team_map(conn)
    player_map = _opta_player_map(conn)
    et_mids = {
        int(r[0])
        for r in conn.execute(
            """SELECT id FROM core.matches
               WHERE home_score_et IS NOT NULL OR away_score_et IS NOT NULL
                  OR home_penalty_score IS NOT NULL OR away_penalty_score IS NOT NULL"""
        ).fetchall()
    }
    pf = pq.ParquetFile(path)
    total_rows = 0
    by_match_current: dict[tuple[int, int, str], list[tuple]] = defaultdict(list)
    by_match_retired: dict[tuple[int, int], list[tuple[str, tuple]]] = defaultdict(list)

    for batch in pf.iter_batches(batch_size=BATCH_SIZE):
        cols = batch.to_pydict()
        n = batch.num_rows
        total_rows += n
        for i in range(n):
            omid = safe_str(cols["match_id"][i])
            if not omid or omid not in match_map:
                continue
            is_ret = omid in retired_match_keys
            if is_ret and not allow_retired_replay:
                continue
            vmid, sid = match_map[omid]
            vtid = team_map.get(safe_str(cols["team_id"][i]) or "")
            vpid = player_map.get(safe_str(cols["player_id"][i]) or "")
            ev_id = _norm_shot_event_id(cols["event_id"][i]) if "event_id" in cols else None
            minute = safe_smallint(cols["minute"][i])
            second = safe_smallint(cols["second"][i]) or 0
            raw_x = safe_real(cols["x"][i])
            raw_y = safe_real(cols["y"][i])
            xg = safe_real(cols["xg"][i]) if "xg" in cols else None
            xgot = safe_real(cols["xgot"][i]) if "xgot" in cols else None
            raw_gy = safe_real(cols["goalmouth_y"][i]) if "goalmouth_y" in cols else None
            raw_gz = safe_real(cols["goalmouth_z"][i]) if "goalmouth_z" in cols else None
            # PN-79 / OP-02: Scale raw Opta [0..100] coords -> Vega 105x68m frame & null (0,0) sentinels!
            x, y, gy, gz = normalize_opta_shot_coords(raw_x, raw_y, raw_gy, raw_gz, thin_feed=(xg is None))
            is_goal = bool(cols["is_goal"][i]) if "is_goal" in cols and cols["is_goal"][i] is not None else False
            type_id = safe_smallint(cols["type_id"][i]) if "type_id" in cols else None
            outcome = _map_shot_outcome(is_goal, type_id)
            is_on_target = None if outcome is None else (outcome in ("goal", "saved"))
            body_part = _map_body_part(safe_str(cols["body_part"][i])) if "body_part" in cols else None
            situation = _map_situation(safe_str(cols["situation"][i])) if "situation" in cols else None
            is_og = bool(cols["is_own_goal"][i]) if "is_own_goal" in cols and cols["is_own_goal"][i] is not None else False
            is_blk = bool(cols["is_blocked"][i]) if "is_blocked" in cols and cols["is_blocked"][i] is not None else False
            period = infer_opta_shot_period(minute, has_et=(vmid in et_mids))
            row_tup = (
                minute if minute is not None else -1, second, ev_id, vtid, period, minute, vpid, x, y, xg, xgot,
                is_on_target, gy, gz, outcome, situation, body_part, is_blk, is_og,
            )
            if not is_ret:
                by_match_current[(sid, vmid, omid)].append(row_tup)
            else:
                # Astra P1-4 + P1-11: Carry each contributing retired omid into the locked write tx!
                by_match_retired[(sid, vmid)].append((omid, row_tup))

    # Keep retired-key and current-key shot streams strictly separated so shots/xG are never double-counted.
    mids_with_current = {vmid for k, (vmid, _sid) in match_map.items() if k not in retired_match_keys}
    current_sid_mids = {(sid, vmid) for sid, vmid, _omid in by_match_current}
    selected_entries: list[tuple[int, int, str, bool, list]] = [
        (sid, vmid, omid, False, shots) for (sid, vmid, omid), shots in by_match_current.items()
    ]
    if allow_retired_replay:
        for (sid, vmid), ret_items in by_match_retired.items():
            if (sid, vmid) not in current_sid_mids and vmid not in mids_with_current:
                selected_entries.append((sid, vmid, "", True, ret_items))

    def _sh_sort_key(s: tuple) -> tuple:
        return (
            s[0], s[1], _opt_str(s[2]), _opt_num(s[3]), _opt_str(s[4]), _opt_num(s[5]),
            _opt_num(s[6]), _opt_num(s[7]), _opt_num(s[8]), _opt_num(s[9]), _opt_num(s[10]),
            bool(s[11]), _opt_num(s[12]), _opt_num(s[13]), _opt_str(s[14]), _opt_str(s[15]),
            _opt_str(s[16]), bool(s[17]), bool(s[18]),
        )

    def _sh_fact_sig(s: tuple) -> tuple:
        return (s[3], s[4], s[5], s[1], s[6], s[7], s[8], s[9], s[10], s[11], s[12], s[13], s[14], s[15], s[16], s[17], s[18])

    written = 0
    for chunk_start in range(0, len(selected_entries), 1000):
        chunk = selected_entries[chunk_start:chunk_start + 1000]

        def _write_shots_chunk(chunk_=chunk):
            rows = []
            touched = set()
            chunk_mids = sorted({vmid for _s, vmid, _o, _r, _sh in chunk_})
            if chunk_mids:
                conn.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (chunk_mids,))

            cur_entries = [(s, m, o) for s, m, o, is_ret, _sh in chunk_ if not is_ret]
            live_cur_pairs: set[tuple[str, int]] = set()
            if cur_entries:
                live_cur_pairs = {
                    (r[0], int(r[1]))
                    for r in conn.execute(
                        """SELECT u.omid, u.vmid
                           FROM unnest(%s::text[], %s::integer[]) AS u(omid, vmid)
                           WHERE EXISTS (
                             SELECT 1 FROM core.provider_ids pi
                             WHERE pi.entity_type = 'match' AND pi.provider = 'opta'
                               AND pi.provider_key = u.omid AND pi.entity_id = u.vmid AND pi.is_current
                           )""",
                        ([o for _s, _m, o in cur_entries], [m for _s, m, _o in cur_entries]),
                    ).fetchall()
                }

            retired_entries = [(s, m, items) for s, m, _o, is_ret, items in chunk_ if is_ret]
            blocked_retired: set[tuple[int, int]] = set()
            live_ret_pairs: set[tuple[str, int]] = set()
            if retired_entries:
                ret_sids = [s for s, _m, _it in retired_entries]
                ret_mids = [m for _s, m, _it in retired_entries]
                blocked_retired = {
                    (int(r[0]), int(r[1]))
                    for r in conn.execute(
                        """SELECT c.sid, c.mid
                           FROM unnest(%s::smallint[], %s::integer[]) AS c(sid, mid)
                           WHERE EXISTS (
                             SELECT 1 FROM core.shots s WHERE s.season_id = c.sid AND s.match_id = c.mid
                           ) OR EXISTS (
                             SELECT 1 FROM core.provider_ids pi
                             WHERE pi.entity_type = 'match' AND pi.provider = 'opta' AND pi.entity_id = c.mid AND pi.is_current
                           ) OR EXISTS (
                             SELECT 1 FROM ops.family_provenance fp
                             WHERE fp.match_id = c.mid AND fp.family = 'shots' AND fp.provider <> 'opta'
                           ) OR (
                             EXISTS (
                               SELECT 1 FROM core.provider_ids pa
                               WHERE pa.entity_type = 'match' AND pa.provider = 'pitchapi' AND pa.entity_id = c.mid AND pa.is_current
                             ) AND NOT EXISTS (
                               SELECT 1 FROM ops.family_provenance fp
                               WHERE fp.match_id = c.mid AND fp.family = 'shots' AND fp.provider = 'opta'
                             )
                           )""",
                        (ret_sids, ret_mids),
                    ).fetchall()
                }
                # Astra P1-11: Verify EVERY contributing retired (omid, vmid) STILL belongs to vmid with is_current=false!
                ret_key_pairs = sorted({(omid, m) for _s, m, items in retired_entries for omid, _row in items})
                if ret_key_pairs:
                    live_ret_pairs = {
                        (r[0], int(r[1]))
                        for r in conn.execute(
                            """SELECT u.omid, u.vmid
                               FROM unnest(%s::text[], %s::integer[]) AS u(omid, vmid)
                               WHERE EXISTS (
                                 SELECT 1 FROM core.provider_ids pi
                                 WHERE pi.entity_type = 'match' AND pi.provider = 'opta'
                                   AND pi.provider_key = u.omid AND pi.entity_id = u.vmid AND NOT pi.is_current
                               )""",
                            ([o for o, _m in ret_key_pairs], [m for _o, m in ret_key_pairs]),
                        ).fetchall()
                    }

            verified_to_replace: list[tuple[int, int]] = []
            for sid, vmid, omid, is_ret, payload in chunk_:
                if not is_ret:
                    if (omid, vmid) not in live_cur_pairs:
                        continue
                    verified_to_replace.append((sid, vmid))
                    shots = sorted(payload, key=_sh_sort_key)
                else:
                    if (sid, vmid) in blocked_retired:
                        continue
                    live_items = [(o, r) for o, r in payload if (o, vmid) in live_ret_pairs]
                    if not live_items:
                        continue
                    shots, conflicts = _dedupe_retired_observations(
                        live_items,
                        ev_id_fn=lambda s: s[2],
                        fact_fn=_sh_fact_sig,
                        sort_key_fn=_sh_sort_key,
                    )
                    if conflicts:
                        record_review(
                            conn,
                            "match",
                            "opta",
                            f"retired_shots_conflict:{vmid}",
                            f"match:{vmid}",
                            [vmid],
                            "CONFLICTING_RETIRED_SHOT_OBSERVATION",
                            context=f"season={sid};conflicts={conflicts[:5]}"[:500],
                        )
                        continue
                touched.add((vmid, sid))
                for shot_no, s in enumerate(shots, start=1):
                    if shot_no > 32767:
                        break
                    rows.append((sid, vmid, s[3], shot_no, s[2], s[4], s[5], s[6], s[7], s[8], s[9], s[10], s[11], s[12], s[13], s[14], s[15], s[16], s[17], s[18]))
            if not rows:
                return 0
            _mark_family_opta(conn, touched, ("shots",))
            if verified_to_replace:
                _bulk_delete_by_season_match(conn, "shots", verified_to_replace)
            cnt = _copy_upsert(
                conn, "shots",
                ["season_id", "match_id", "team_id", "shot_no", "provider_shot_key", "period", "minute",
                 "player_id", "x", "y", "xg", "xgot", "is_on_target", "goal_crossed_y", "goal_crossed_z",
                 "outcome", "situation", "body_part", "is_blocked", "is_own_goal"],
                rows,
                ["season_id", "match_id", "shot_no"],
                return_rowcount=True,
            )
            # PN-80 / OP-03: Bump core.matches.revision, queue ops.dirty_scopes, and journal agg.shot_xg purge!
            _bump_shots_invalidation_tx(conn, [(sid_t, mid_t) for mid_t, sid_t in touched], asset_prefix="load_shots")
            return cnt

        written += _run_tx_with_retry(conn, _write_shots_chunk, label=f"load_shot_events:{chunk_start}")
    _drain_shots_agg_pending(conn, calc_conn=calc_conn)
    return total_rows, written


def repair_shot_coords(
    conn,
    opta_shot_events_path: Path | None = None,
    *,
    calc_conn=None,
    scratch_dir: Path | None = None,
    dry_run: bool = False,
    chunk_size: int = 500,
) -> dict:
    """Idempotent Parquet-sourced repair for raw [0..100] Opta coordinates in `core.shots` (PN-79 / OP-02 + PN-80 / OP-03).

    Streams authoritative raw [0..100] coordinates from `opta_shot_events.parquet`, computes the exact
    105x68m transform via `normalize_opta_shot_coords`, and updates ONLY Opta-keyed (`^[0-9]+$`) rows
    where stored values `IS DISTINCT FROM` target values — guaranteeing 0 double-scaling across retries!
    """
    from .catalog import classify_asset, discover_github_assets
    from .sync import _materialize_ephemeral

    summary = {
        "status": "ok",
        "dry_run": dry_run,
        "matches_scanned": 0,
        "matches_updated": 0,
        "rows_updated": 0,
        "sentinel_zeros_nulled": 0,
        "agg_shot_xg_purged": 0,
    }
    temp_path: Path | None = None
    ephemeral_scratch: Path | None = None
    try:
        if opta_shot_events_path is None:
            scratch = Path(scratch_dir) if scratch_dir else Path(tempfile.mkdtemp(prefix="vega-panna-shots-"))
            if scratch_dir is None:
                ephemeral_scratch = scratch
            token = os.environ.get("GITHUB_TOKEN")
            assets = discover_github_assets(token=token, releases=("opta-latest",))
            target = next((a for a in assets if classify_asset(a["release_tag"], a["name"]) == "opta_shot_events"), None)
            if target is None:
                raise RuntimeError("MISSING_PANNADATA_ASSET: opta_shot_events")
            mat = _materialize_ephemeral(target, scratch, token=token)
            opta_shot_events_path = mat[0]
            if mat[1]:
                temp_path = mat[0]

        match_map, retired_match_keys = _opta_match_map_with_status(conn)
        # P2-4 + P0-5: Restrict in-memory coordinate map to Opta matches that actually hold Opta-keyed shots in DB,
        # and strictly separate current vs retired-only Opta match keys (verifying is_current under lock!).
        mids_with_opta_shots = {
            int(r[0])
            for r in conn.execute(
                "SELECT DISTINCT match_id FROM core.shots WHERE provider_shot_key ~ '^[0-9]+$'"
            ).fetchall()
        }
        mids_with_current_key = {vmid for k, (vmid, _sid) in match_map.items() if k not in retired_match_keys}

        pf = pq.ParquetFile(Path(opta_shot_events_path))
        schema_names = set(pf.schema_arrow.names)
        req_cols = {"match_id", "event_id", "x", "y", "goalmouth_y", "goalmouth_z"}
        missing_cols = sorted(req_cols - schema_names)
        if missing_cols:
            raise ValueError(f"MISSING_REQUIRED_COLUMNS: opta_shot_events missing {missing_cols}")
        want_cols = ["match_id", "event_id", "x", "y", "goalmouth_y", "goalmouth_z"]
        if "xg" in schema_names:
            want_cols.append("xg")

        # Map Opta raw coords by (season_id, match_id, omid, is_retired) -> {event_id: coord_or_set_for_retired}
        # R3-P1-4: Store a set of observed coord tuples per event_id for retired keys so intra-key conflicts are
        # quarantined deterministically regardless of Parquet row order!
        coords_by_smo: dict[tuple[int, int, str, bool], dict[str, tuple | set[tuple]]] = defaultdict(dict)
        for batch in pf.iter_batches(batch_size=BATCH_SIZE, columns=want_cols):
            cols = batch.to_pydict()
            n = batch.num_rows
            for i in range(n):
                omid = safe_str(cols["match_id"][i])
                if not omid or omid not in match_map:
                    continue
                vmid, sid = match_map[omid]
                if int(vmid) not in mids_with_opta_shots:
                    continue
                is_ret = omid in retired_match_keys
                if is_ret and vmid in mids_with_current_key:
                    # Retired duplicate key MUST NEVER collide with a match that has a current Opta key!
                    continue
                ev_id = _norm_shot_event_id(cols["event_id"][i])
                if not ev_id or not ev_id.isdigit():
                    continue
                raw_x = safe_real(cols["x"][i])
                raw_y = safe_real(cols["y"][i])
                raw_gy = safe_real(cols["goalmouth_y"][i])
                raw_gz = safe_real(cols["goalmouth_z"][i])
                raw_xg = safe_real(cols["xg"][i]) if "xg" in cols else None
                norm_c = normalize_opta_shot_coords(
                    raw_x, raw_y, raw_gy, raw_gz, thin_feed=(raw_xg is None),
                )
                key_smo_r = (int(sid), int(vmid), omid, is_ret)
                if is_ret:
                    coords_by_smo[key_smo_r].setdefault(ev_id, set()).add(norm_c)
                else:
                    coords_by_smo[key_smo_r][ev_id] = norm_c

        # R2-P1-3b: Group ALL Opta keys for each (season_id, match_id) together so multi-retired-key matches are
        # ALWAYS evaluated atomically in the same chunk (quarantining conflicting retired coords instead of overwriting)!
        entries_by_sm: dict[tuple[int, int], list[tuple[str, bool]]] = defaultdict(list)
        for sid_k, vmid_k, omid_k, is_ret_k in sorted(coords_by_smo.keys(), key=lambda x: (x[1], x[0], x[3], x[2])):
            entries_by_sm[(sid_k, vmid_k)].append((omid_k, is_ret_k))
        ordered_sms = sorted(entries_by_sm.keys(), key=lambda x: (x[1], x[0]))
        summary["matches_scanned"] = len(ordered_sms)
        dry_counted_keys: set[tuple[int, int, str]] = set()
        dry_updated_sms: set[tuple[int, int]] = set()

        def _merge_sm_coords(sid_m: int, vmid_m: int, sm_items: list[tuple[str, bool, dict]]) -> tuple[dict[str, tuple], list[str]]:
            """Return (safe_ev_coords, conflict_ev_ids) for one match; quarantines any conflicting retired event_id."""
            cur_items = [(o, evm) for o, is_r, evm in sm_items if not is_r]
            if cur_items:
                out: dict[str, tuple] = {}
                for _o, evm in cur_items:
                    for ev_k, coord_t in evm.items():
                        out.setdefault(ev_k, coord_t)
                return out, []
            by_ev: dict[str, set[tuple]] = defaultdict(set)
            for _o, _is_r, evm in sm_items:
                for ev_k, coord_val in evm.items():
                    if isinstance(coord_val, set):
                        by_ev[ev_k].update(coord_val)
                    else:
                        by_ev[ev_k].add(coord_val)
            safe_out: dict[str, tuple] = {}
            conflicts: list[str] = []
            for ev_k, coord_set in by_ev.items():
                if len(coord_set) == 1:
                    safe_out[ev_k] = next(iter(coord_set))
                else:
                    conflicts.append(ev_k)
            return safe_out, sorted(conflicts)

        for start in range(0, len(ordered_sms), max(1, int(chunk_size))):
            chunk_sms = ordered_sms[start:start + max(1, int(chunk_size))]
            chunk_mids = sorted({m for _s, m in chunk_sms})
            chunk_entries = [(s, m, o, r) for s, m in chunk_sms for o, r in entries_by_sm[(s, m)]]

            if dry_run:
                u_sids: list[int] = []
                u_mids: list[int] = []
                u_keys: list[str] = []
                u_x: list[float | None] = []
                u_y: list[float | None] = []
                u_gy: list[float | None] = []
                u_gz: list[float | None] = []
                for sid, vmid in chunk_sms:
                    sm_items = [(o, r, coords_by_smo.pop((sid, vmid, o, r), {})) for o, r in entries_by_sm[(sid, vmid)]]
                    safe_map, _confs = _merge_sm_coords(sid, vmid, sm_items)
                    for ev_id, (nx, ny, ngy, ngz) in safe_map.items():
                        u_sids.append(sid)
                        u_mids.append(vmid)
                        u_keys.append(ev_id)
                        u_x.append(nx)
                        u_y.append(ny)
                        u_gy.append(ngy)
                        u_gz.append(ngz)
                        dry_counted_keys.add((sid, vmid, ev_id))
                if not u_keys:
                    continue
                diff_rows = conn.execute(
                    """SELECT s.season_id, s.match_id, count(*)::int
                       FROM core.shots s
                       JOIN unnest(%s::smallint[], %s::integer[], %s::text[], %s::real[], %s::real[], %s::real[], %s::real[])
                         AS v(sid, mid, skey, nx, ny, ngy, ngz)
                         ON s.season_id = v.sid AND s.match_id = v.mid AND s.provider_shot_key = v.skey
                       WHERE s.provider_shot_key ~ '^[0-9]+$'
                         AND (s.x, s.y, s.goal_crossed_y, s.goal_crossed_z)
                             IS DISTINCT FROM (v.nx, v.ny, v.ngy, v.ngz)
                       GROUP BY 1, 2""",
                    (u_sids, u_mids, u_keys, u_x, u_y, u_gy, u_gz),
                ).fetchall()
                for ds_, dm_, dc_ in diff_rows:
                    dry_updated_sms.add((int(ds_), int(dm_)))
                summary["matches_updated"] += len(diff_rows)
                summary["rows_updated"] += sum(int(r[2]) for r in diff_rows)
                continue

            def _apply_coord_chunk(c_sms=chunk_sms, c_mids=chunk_mids, c_entries=chunk_entries):
                conn.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (c_mids,))
                cur_pairs = sorted({(o, m) for _s, m, o, r in c_entries if not r})
                live_cur_pairs: set[tuple[str, int]] = set()
                if cur_pairs:
                    live_cur_pairs = {
                        (r[0], int(r[1]))
                        for r in conn.execute(
                            """SELECT u.omid, u.vmid
                               FROM unnest(%s::text[], %s::integer[]) AS u(omid, vmid)
                               WHERE EXISTS (
                                 SELECT 1 FROM core.provider_ids pi
                                 WHERE pi.entity_type = 'match' AND pi.provider = 'opta'
                                   AND pi.provider_key = u.omid AND pi.entity_id = u.vmid AND pi.is_current
                               )""",
                            ([o for o, _m in cur_pairs], [m for _o, m in cur_pairs]),
                        ).fetchall()
                    }
                ret_pairs = sorted({(o, m) for _s, m, o, r in c_entries if r})
                live_ret_pairs: set[tuple[str, int]] = set()
                if ret_pairs:
                    live_ret_pairs = {
                        (r[0], int(r[1]))
                        for r in conn.execute(
                            """SELECT u.omid, u.vmid
                               FROM unnest(%s::text[], %s::integer[]) AS u(omid, vmid)
                               WHERE EXISTS (
                                 SELECT 1 FROM core.provider_ids pi
                                 WHERE pi.entity_type = 'match' AND pi.provider = 'opta'
                                   AND pi.provider_key = u.omid AND pi.entity_id = u.vmid AND NOT pi.is_current
                               ) AND NOT EXISTS (
                                 SELECT 1 FROM core.provider_ids pc
                                 WHERE pc.entity_type = 'match' AND pc.provider = 'opta'
                                   AND pc.entity_id = u.vmid AND pc.is_current
                               )""",
                            ([o for o, _m in ret_pairs], [m for _o, m in ret_pairs]),
                        ).fetchall()
                    }

                u_sids, u_mids, u_keys, u_x, u_y, u_gy, u_gz = [], [], [], [], [], [], []
                verified_mids: set[int] = set()
                for sid, vmid in c_sms:
                    live_sm_items = []
                    for omid, is_ret in entries_by_sm[(sid, vmid)]:
                        # PN-85: Never pop before tx commits so deadlock retries keep full chunk data!
                        ev_map = coords_by_smo.get((sid, vmid, omid, is_ret), {})
                        if (not is_ret and (omid, vmid) in live_cur_pairs) or (is_ret and (omid, vmid) in live_ret_pairs):
                            live_sm_items.append((omid, is_ret, ev_map))
                    if not live_sm_items:
                        continue
                    safe_map, conf_evs = _merge_sm_coords(sid, vmid, live_sm_items)
                    if conf_evs:
                        record_review(
                            conn, "match", "opta", f"retired_shot_coord_conflict:{vmid}", f"match:{vmid}",
                            [vmid], "CONFLICTING_RETIRED_SHOT_COORD",
                            context=f"season={sid};event_ids={','.join(conf_evs[:10])}"[:500],
                        )
                    if not safe_map:
                        continue
                    verified_mids.add(vmid)
                    for ev_id, (nx, ny, ngy, ngz) in safe_map.items():
                        u_sids.append(sid)
                        u_mids.append(vmid)
                        u_keys.append(ev_id)
                        u_x.append(nx)
                        u_y.append(ny)
                        u_gy.append(ngy)
                        u_gz.append(ngz)
                if not u_keys:
                    return 0, 0, 0

                changed_sms = conn.execute(
                    """UPDATE core.shots s
                       SET x = v.nx,
                           y = v.ny,
                           goal_crossed_y = v.ngy,
                           goal_crossed_z = v.ngz,
                           updated_at = now()
                       FROM unnest(%s::smallint[], %s::integer[], %s::text[], %s::real[], %s::real[], %s::real[], %s::real[])
                         AS v(sid, mid, skey, nx, ny, ngy, ngz)
                       WHERE s.season_id = v.sid
                         AND s.match_id = v.mid
                         AND s.provider_shot_key = v.skey
                         AND s.provider_shot_key ~ '^[0-9]+$'
                         AND (s.x, s.y, s.goal_crossed_y, s.goal_crossed_z)
                             IS DISTINCT FROM (v.nx, v.ny, v.ngy, v.ngz)
                       RETURNING s.season_id, s.match_id""",
                    (u_sids, u_mids, u_keys, u_x, u_y, u_gy, u_gz),
                ).fetchall()
                # Also null any remaining Opta (0,0) pitch OR goalmouth sentinels on verified matches!
                zero_sms = conn.execute(
                    """UPDATE core.shots
                       SET x = CASE WHEN x = 0 AND y = 0 THEN NULL ELSE x END,
                           y = CASE WHEN x = 0 AND y = 0 THEN NULL ELSE y END,
                           goal_crossed_y = CASE WHEN goal_crossed_y = 0 AND goal_crossed_z = 0 THEN NULL ELSE goal_crossed_y END,
                           goal_crossed_z = CASE WHEN goal_crossed_y = 0 AND goal_crossed_z = 0 THEN NULL ELSE goal_crossed_z END,
                           updated_at = now()
                       WHERE match_id = ANY(%s)
                         AND provider_shot_key ~ '^[0-9]+$'
                         AND ((x = 0 AND y = 0) OR (goal_crossed_y = 0 AND goal_crossed_z = 0))
                       RETURNING season_id, match_id""",
                    (sorted(verified_mids),),
                ).fetchall()
                touched_sm = sorted({(int(s), int(m)) for s, m in (*changed_sms, *zero_sms)})
                if touched_sm:
                    _bump_shots_invalidation_tx(conn, touched_sm, asset_prefix="repair_shot_coords")
                return len(changed_sms) + len(zero_sms), len(zero_sms), len(touched_sm)

            c_rows, c_zeros, c_matches = _run_tx_with_retry(
                conn, _apply_coord_chunk, label=f"repair_shot_coords:{start}",
            )
            for sid, vmid in chunk_sms:
                for omid, is_ret in entries_by_sm[(sid, vmid)]:
                    coords_by_smo.pop((sid, vmid, omid, is_ret), None)
            if c_matches:
                summary["rows_updated"] += c_rows
                summary["sentinel_zeros_nulled"] += c_zeros
                summary["matches_updated"] += c_matches

        # Final sweep for any Opta-keyed (0,0) pitch OR goalmouth sentinel shots absent from opta_shot_events.parquet
        orphan_zero_rows = conn.execute(
            """SELECT season_id, match_id, provider_shot_key
               FROM core.shots
               WHERE provider_shot_key ~ '^[0-9]+$'
                 AND ((x = 0 AND y = 0) OR (goal_crossed_y = 0 AND goal_crossed_z = 0))
               ORDER BY match_id, season_id"""
        ).fetchall()
        if orphan_zero_rows:
            if dry_run:
                # P2-4 + R2-P2-2a: Exclude rows already counted in Parquet pass AND count orphan-zero matches!
                rem_zeros = [r for r in orphan_zero_rows if (int(r[0]), int(r[1]), str(r[2])) not in dry_counted_keys]
                rem_zero_sms = {(int(r[0]), int(r[1])) for r in rem_zeros} - dry_updated_sms
                summary["sentinel_zeros_nulled"] += len(rem_zeros)
                summary["rows_updated"] += len(rem_zeros)
                summary["matches_updated"] += len(rem_zero_sms)
            else:
                orphan_zero_mids = sorted({int(r[1]) for r in orphan_zero_rows})
                for start in range(0, len(orphan_zero_mids), max(1, int(chunk_size))):
                    zmids = orphan_zero_mids[start:start + max(1, int(chunk_size))]

                    def _apply_zero_chunk(zmids_=zmids):
                        conn.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (zmids_,))
                        z_sms = conn.execute(
                            """UPDATE core.shots
                               SET x = CASE WHEN x = 0 AND y = 0 THEN NULL ELSE x END,
                                   y = CASE WHEN x = 0 AND y = 0 THEN NULL ELSE y END,
                                   goal_crossed_y = CASE WHEN goal_crossed_y = 0 AND goal_crossed_z = 0 THEN NULL ELSE goal_crossed_y END,
                                   goal_crossed_z = CASE WHEN goal_crossed_y = 0 AND goal_crossed_z = 0 THEN NULL ELSE goal_crossed_z END,
                                   updated_at = now()
                               WHERE match_id = ANY(%s)
                                 AND provider_shot_key ~ '^[0-9]+$'
                                 AND ((x = 0 AND y = 0) OR (goal_crossed_y = 0 AND goal_crossed_z = 0))
                               RETURNING season_id, match_id""",
                            (zmids_,),
                        ).fetchall()
                        touched_z = sorted({(int(s), int(m)) for s, m in z_sms})
                        if touched_z:
                            _bump_shots_invalidation_tx(conn, touched_z, asset_prefix="repair_shot_zeros")
                        return len(z_sms), len(touched_z)

                    z_cnt, z_m_cnt = _run_tx_with_retry(
                        conn, _apply_zero_chunk, label=f"repair_shot_zeros:{start}",
                    )
                    if z_m_cnt:
                        summary["sentinel_zeros_nulled"] += z_cnt
                        summary["rows_updated"] += z_cnt
                        summary["matches_updated"] += z_m_cnt

        if not dry_run:
            summary["agg_shot_xg_purged"] = _drain_shots_agg_pending(conn, calc_conn=calc_conn)
        return summary
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        if ephemeral_scratch is not None:
            import shutil

            shutil.rmtree(ephemeral_scratch, ignore_errors=True)


def repair_shot_situations(
    conn,
    opta_shot_events_path: Path | None = None,
    *,
    calc_conn=None,
    scratch_dir: Path | None = None,
    dry_run: bool = False,
    chunk_size: int = 500,
) -> dict:
    """Idempotent Parquet-sourced repair for Opta `core.shots.situation` (PN-84).

    Streams authoritative `["match_id", "event_id", "situation"]` from `opta_shot_events.parquet`,
    computes `expected_situation = _map_situation(...)`, updates ONLY Opta-keyed (`^[0-9]+$`) rows
    where `core.shots.situation IS DISTINCT FROM expected_situation` (zero touch on PitchAPI `^s_` shots!),
    bumps `core.matches.revision` + queues `ops.dirty_scopes` + invalidates stale `agg.shot_xg` via
    `_drain_shots_agg_pending`. 100% idempotent (2nd run reports 0 updates).
    """
    from .catalog import classify_asset, discover_github_assets
    from .sync import _materialize_ephemeral

    summary = {
        "status": "ok",
        "dry_run": dry_run,
        "matches_scanned": 0,
        "matches_updated": 0,
        "rows_updated": 0,
        "agg_shot_xg_purged": 0,
    }
    temp_path: Path | None = None
    ephemeral_scratch: Path | None = None
    try:
        if opta_shot_events_path is None:
            scratch = Path(scratch_dir) if scratch_dir else Path(tempfile.mkdtemp(prefix="vega-panna-shot-sit-"))
            if scratch_dir is None:
                ephemeral_scratch = scratch
            token = os.environ.get("GITHUB_TOKEN")
            assets = discover_github_assets(token=token, releases=("opta-latest",))
            target = next((a for a in assets if classify_asset(a["release_tag"], a["name"]) == "opta_shot_events"), None)
            if target is None:
                raise RuntimeError("MISSING_PANNADATA_ASSET: opta_shot_events")
            mat = _materialize_ephemeral(target, scratch, token=token)
            opta_shot_events_path = mat[0]
            if mat[1]:
                temp_path = mat[0]

        match_map, retired_match_keys = _opta_match_map_with_status(conn)
        mids_with_opta_shots = {
            int(r[0])
            for r in conn.execute(
                "SELECT DISTINCT match_id FROM core.shots WHERE provider_shot_key ~ '^[0-9]+$'"
            ).fetchall()
        }
        mids_with_current_key = {vmid for k, (vmid, _sid) in match_map.items() if k not in retired_match_keys}

        pf = pq.ParquetFile(Path(opta_shot_events_path))
        schema_names = set(pf.schema_arrow.names)
        req_cols = {"match_id", "event_id", "situation"}
        missing_cols = sorted(req_cols - schema_names)
        if missing_cols:
            raise ValueError(f"MISSING_REQUIRED_COLUMNS: opta_shot_events missing {missing_cols}")
        want_cols = ["match_id", "event_id", "situation"]

        sits_by_smo: dict[tuple[int, int, str, bool], dict[str, str | None | set[str | None]]] = defaultdict(dict)
        for batch in pf.iter_batches(batch_size=BATCH_SIZE, columns=want_cols):
            cols = batch.to_pydict()
            n = batch.num_rows
            for i in range(n):
                omid = safe_str(cols["match_id"][i])
                if not omid or omid not in match_map:
                    continue
                vmid, sid = match_map[omid]
                if int(vmid) not in mids_with_opta_shots:
                    continue
                is_ret = omid in retired_match_keys
                if is_ret and vmid in mids_with_current_key:
                    continue
                ev_id = _norm_shot_event_id(cols["event_id"][i])
                if not ev_id or not ev_id.isdigit():
                    continue
                exp_sit = _map_situation(safe_str(cols["situation"][i]))
                key_smo_r = (int(sid), int(vmid), omid, is_ret)
                if is_ret:
                    sits_by_smo[key_smo_r].setdefault(ev_id, set()).add(exp_sit)
                else:
                    sits_by_smo[key_smo_r][ev_id] = exp_sit

        entries_by_sm: dict[tuple[int, int], list[tuple[str, bool]]] = defaultdict(list)
        for sid_k, vmid_k, omid_k, is_ret_k in sorted(sits_by_smo.keys(), key=lambda x: (x[1], x[0], x[3], x[2])):
            entries_by_sm[(sid_k, vmid_k)].append((omid_k, is_ret_k))
        ordered_sms = sorted(entries_by_sm.keys(), key=lambda x: (x[1], x[0]))
        summary["matches_scanned"] = len(ordered_sms)

        def _merge_sm_sits(sm_items: list[tuple[str, bool, dict]]) -> tuple[dict[str, str | None], list[str]]:
            cur_items = [(o, evm) for o, is_r, evm in sm_items if not is_r]
            if cur_items:
                out: dict[str, str | None] = {}
                for _o, evm in cur_items:
                    for ev_k, sit_v in evm.items():
                        out.setdefault(ev_k, sit_v)
                return out, []
            by_ev: dict[str, set[str | None]] = defaultdict(set)
            for _o, _is_r, evm in sm_items:
                for ev_k, sit_val in evm.items():
                    if isinstance(sit_val, set):
                        by_ev[ev_k].update(sit_val)
                    else:
                        by_ev[ev_k].add(sit_val)
            safe_out: dict[str, str | None] = {}
            conflicts: list[str] = []
            for ev_k, sit_set in by_ev.items():
                if len(sit_set) == 1:
                    safe_out[ev_k] = next(iter(sit_set))
                else:
                    conflicts.append(ev_k)
            return safe_out, sorted(conflicts)

        step = max(1, int(chunk_size))
        for start in range(0, len(ordered_sms), step):
            chunk_sms = ordered_sms[start:start + step]
            chunk_mids = sorted({m for _s, m in chunk_sms})
            chunk_entries = [(s, m, o, r) for s, m in chunk_sms for o, r in entries_by_sm[(s, m)]]

            if dry_run:
                u_sids: list[int] = []
                u_mids: list[int] = []
                u_keys: list[str] = []
                u_sits: list[str | None] = []
                for sid, vmid in chunk_sms:
                    sm_items = [(o, r, sits_by_smo.pop((sid, vmid, o, r), {})) for o, r in entries_by_sm[(sid, vmid)]]
                    safe_map, _confs = _merge_sm_sits(sm_items)
                    for ev_id, exp_sit in safe_map.items():
                        u_sids.append(sid)
                        u_mids.append(vmid)
                        u_keys.append(ev_id)
                        u_sits.append(exp_sit)
                if not u_keys:
                    continue
                diff_rows = conn.execute(
                    """SELECT s.season_id, s.match_id, count(*)::int
                       FROM core.shots s
                       JOIN unnest(%s::smallint[], %s::integer[], %s::text[], %s::text[])
                         AS v(sid, mid, skey, exp_sit)
                         ON s.season_id = v.sid AND s.match_id = v.mid AND s.provider_shot_key = v.skey
                       WHERE s.provider_shot_key ~ '^[0-9]+$'
                         AND s.situation IS DISTINCT FROM v.exp_sit::core.shot_situation
                       GROUP BY 1, 2""",
                    (u_sids, u_mids, u_keys, u_sits),
                ).fetchall()
                summary["matches_updated"] += len(diff_rows)
                summary["rows_updated"] += sum(int(r[2]) for r in diff_rows)
                continue

            def _apply_sit_chunk(c_sms=chunk_sms, c_mids=chunk_mids, c_entries=chunk_entries):
                conn.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (c_mids,))
                cur_pairs = sorted({(o, m) for _s, m, o, r in c_entries if not r})
                live_cur_pairs: set[tuple[str, int]] = set()
                if cur_pairs:
                    live_cur_pairs = {
                        (r[0], int(r[1]))
                        for r in conn.execute(
                            """SELECT u.omid, u.vmid
                               FROM unnest(%s::text[], %s::integer[]) AS u(omid, vmid)
                               WHERE EXISTS (
                                 SELECT 1 FROM core.provider_ids pi
                                 WHERE pi.entity_type = 'match' AND pi.provider = 'opta'
                                   AND pi.provider_key = u.omid AND pi.entity_id = u.vmid AND pi.is_current
                               )""",
                            ([o for o, _m in cur_pairs], [m for _o, m in cur_pairs]),
                        ).fetchall()
                    }
                ret_pairs = sorted({(o, m) for _s, m, o, r in c_entries if r})
                live_ret_pairs: set[tuple[str, int]] = set()
                if ret_pairs:
                    live_ret_pairs = {
                        (r[0], int(r[1]))
                        for r in conn.execute(
                            """SELECT u.omid, u.vmid
                               FROM unnest(%s::text[], %s::integer[]) AS u(omid, vmid)
                               WHERE EXISTS (
                                 SELECT 1 FROM core.provider_ids pi
                                 WHERE pi.entity_type = 'match' AND pi.provider = 'opta'
                                   AND pi.provider_key = u.omid AND pi.entity_id = u.vmid AND NOT pi.is_current
                               ) AND NOT EXISTS (
                                 SELECT 1 FROM core.provider_ids pc
                                 WHERE pc.entity_type = 'match' AND pc.provider = 'opta'
                                   AND pc.entity_id = u.vmid AND pc.is_current
                               )""",
                            ([o for o, _m in ret_pairs], [m for _o, m in ret_pairs]),
                        ).fetchall()
                    }

                u_sids: list[int] = []
                u_mids: list[int] = []
                u_keys: list[str] = []
                u_sits: list[str | None] = []
                for sid, vmid in c_sms:
                    live_sm_items = []
                    for omid, is_ret in entries_by_sm[(sid, vmid)]:
                        ev_map = sits_by_smo.get((sid, vmid, omid, is_ret), {})
                        if (not is_ret and (omid, vmid) in live_cur_pairs) or (is_ret and (omid, vmid) in live_ret_pairs):
                            live_sm_items.append((omid, is_ret, ev_map))
                    if not live_sm_items:
                        continue
                    safe_map, conf_evs = _merge_sm_sits(live_sm_items)
                    if conf_evs:
                        record_review(
                            conn, "match", "opta", f"retired_shot_situation_conflict:{vmid}", f"match:{vmid}",
                            [vmid], "CONFLICTING_RETIRED_SHOT_SITUATION",
                            context=f"season={sid};event_ids={','.join(conf_evs[:10])}"[:500],
                        )
                    if not safe_map:
                        continue
                    for ev_id, exp_sit in safe_map.items():
                        u_sids.append(sid)
                        u_mids.append(vmid)
                        u_keys.append(ev_id)
                        u_sits.append(exp_sit)
                if not u_keys:
                    return 0, 0

                changed_sms = conn.execute(
                    """UPDATE core.shots s
                       SET situation = v.exp_sit::core.shot_situation,
                           updated_at = now()
                       FROM unnest(%s::smallint[], %s::integer[], %s::text[], %s::text[])
                         AS v(sid, mid, skey, exp_sit)
                       WHERE s.season_id = v.sid
                         AND s.match_id = v.mid
                         AND s.provider_shot_key = v.skey
                         AND s.provider_shot_key ~ '^[0-9]+$'
                         AND s.situation IS DISTINCT FROM v.exp_sit::core.shot_situation
                       RETURNING s.season_id, s.match_id""",
                    (u_sids, u_mids, u_keys, u_sits),
                ).fetchall()
                touched_sm = sorted({(int(s), int(m)) for s, m in changed_sms})
                if touched_sm:
                    _bump_shots_invalidation_tx(conn, touched_sm, asset_prefix="repair_shot_situations")
                return len(changed_sms), len(touched_sm)

            c_rows, c_matches = _run_tx_with_retry(
                conn, _apply_sit_chunk, label=f"repair_shot_situations:{start}",
            )
            for sid, vmid in chunk_sms:
                for omid, is_ret in entries_by_sm[(sid, vmid)]:
                    sits_by_smo.pop((sid, vmid, omid, is_ret), None)
            if c_matches:
                summary["rows_updated"] += c_rows
                summary["matches_updated"] += c_matches

        if not dry_run:
            summary["agg_shot_xg_purged"] = _drain_shots_agg_pending(conn, calc_conn=calc_conn)
        return summary
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        if ephemeral_scratch is not None:
            import shutil

            shutil.rmtree(ephemeral_scratch, ignore_errors=True)


def load_shot_aggregates(
    conn,
    path: Path,
    *,
    recent_days: int | None = None,
    sync_started_at=None,
) -> tuple[int, int]:
    match_map = _opta_effective_match_map(conn)
    candidate_settled = _settled_historical_matches(conn, recent_days, sync_started_at=sync_started_at)
    checked_present: dict[int, bool] = {}
    team_map = _opta_team_map(conn)
    player_map = _opta_player_map(conn)
    pf = pq.ParquetFile(path)
    total_rows = 0
    written = 0
    stat_cols = [
        "minutes_played", "total_shots", "shots_on_target", "shots_off_target", "shots_blocked",
        "shots_inside_box", "shots_outside_box", "shots_box_centre", "shots_box_left", "shots_box_right",
        "shots_right_foot", "shots_left_foot", "shots_header", "goals", "goals_inside_box",
        "shots_open_play", "shots_corner", "shots_penalty", "big_chance_created", "big_chance_missed",
        "big_chance_scored",
    ]
    for batch in pf.iter_batches(batch_size=BATCH_SIZE):
        n = batch.num_rows
        total_rows += n
        if candidate_settled:
            raw_mids = batch.column("match_id").to_pylist()
            _probe_batch_settled_presence(conn, "opta_shot_aggregates", raw_mids, match_map, candidate_settled, checked_present)
            if not any((omid := safe_str(m)) and omid in match_map and not checked_present.get(match_map[omid][0]) for m in raw_mids):
                continue
        cols = batch.to_pydict()
        raw_rows = []
        for i in range(n):
            omid = safe_str(cols["match_id"][i])
            if not omid or omid not in match_map:
                continue
            vmid, sid = match_map[omid]
            if checked_present.get(vmid):
                continue
            vpid = player_map.get(safe_str(cols["player_id"][i]) or "")
            if not vpid:
                continue
            vtid = team_map.get(safe_str(cols["team_id"][i]) or "")
            vals = [safe_smallint(cols[c][i]) if c in cols else None for c in stat_cols]
            raw_rows.append((omid, (sid, vmid, vtid, vpid, *vals)))
        if raw_rows:
            with conn.transaction():
                live_pairs = _lock_and_verify_current_opta_matches(
                    conn, {(omid, r[1]) for omid, r in raw_rows},
                )
                rows = [r for omid, r in raw_rows if (omid, r[1]) in live_pairs]
                if rows:
                    written += _copy_upsert(
                        conn, "opta_shot_aggregates",
                        ["season_id", "match_id", "team_id", "player_id", *stat_cols],
                        rows,
                        ["season_id", "match_id", "player_id"],
                    )
    return total_rows, written


def load_player_stats(
    conn,
    path: Path,
    bio_map: dict[str, dict],
    country_cache: set[str],
    *,
    reep_index=None,
    recent_days: int | None = None,
    sync_started_at=None,
) -> tuple[int, int]:
    match_map = _opta_effective_match_map(conn)
    skip_mids = _settled_skip_mids_by_provenance(conn, recent_days, "player_stats", sync_started_at=sync_started_at)
    if skip_mids:
        match_map = {k: v for k, v in match_map.items() if v[0] not in skip_mids}
    team_map = _opta_team_map(conn)
    extra_db_cols = set(_table_columns(conn, "core", "opta_player_match_extra")) - {
        "season_id", "match_id", "team_id", "player_id", "updated_at",
    }

    pf = pq.ParquetFile(path)
    src_cols = [f.name for f in pf.schema_arrow]
    extra_pairs = []
    seen_sn: set[str] = set()
    for sc in src_cols:
        if sc in OPTA_PLAYER_STATS_HEADER or sc in OPTA_TO_PLAYER_STATS:
            continue
        sn = camel_to_snake(sc)
        if sn in extra_db_cols and sn not in seen_sn:
            extra_pairs.append((sc, sn))
            seen_sn.add(sn)

    pms_target_cols = [
        "season_id", "match_id", "team_id", "player_id", "position_id",
        *OPTA_TO_PLAYER_STATS.values(),
        "passes_into_final_third",
        "accurate_crosses_total", "aerials_total", "ground_duels_won", "ground_duels_total", "defensive_actions",
    ]
    adv_target_cols = [
        "season_id", "match_id", "team_id", "player_id", "minutes_played",
        "passes", "passes_into_box", "key_passes", "assists", "through_balls", "crosses",
        "carries", "progressive_carries", "take_ons", "take_ons_won", "dispossessed",
        "second_assists", "tackles", "interceptions", "blocks", "clearances",
        "duels_won", "aerials", "aerials_won", "claims", "claims_won", "sweeper_actions", "launches",
    ]

    # PN-36: Global Pass 1 reconciles all players across all competitions before writing any stat row.
    pmap = _reconcile_players_two_pass(conn, pf, match_map, team_map, bio_map, country_cache, reep_index=reep_index)
    # Include both PitchAPI-annotated GKs (core.players.position_id) and Opta-only GKs who started at slot 11.
    gk_player_ids = {
        int(r[0])
        for r in conn.execute(
            """SELECT id FROM core.players WHERE position_id IN (0, 11)
               UNION
               SELECT DISTINCT player_id FROM core.lineup_players WHERE position_id = 11"""
        ).fetchall()
    }
    pms_items = list(OPTA_TO_PLAYER_STATS.items())

    total_rows = 0
    written = 0
    # Accumulate team match stats across batches per (season_id, match_id, team_id)
    team_agg: dict[tuple[int, int, int], dict[str, int]] = {}
    team_agg_omids: dict[tuple[int, int, int], set[str]] = defaultdict(set)
    team_formations: dict[tuple[int, int, int], str] = {}

    for batch in pf.iter_batches(batch_size=BATCH_SIZE):
        n = batch.num_rows
        total_rows += n
        if skip_mids:
            raw_mids = batch.column("match_id").to_pylist()
            if not any((omid := safe_str(m)) and omid in match_map for m in raw_mids):
                continue
        cols = batch.to_pydict()
        eligible_idx = []
        for i in range(n):
            omid = safe_str(cols["match_id"][i])
            if not omid or omid not in match_map:
                continue
            vmid, sid = match_map[omid]
            vtid = team_map.get(safe_str(cols["team_id"][i]) or "") if "team_id" in cols else None
            opid = safe_str(cols["player_id"][i]) if "player_id" in cols else None
            if not opid or not vtid:
                continue
            eligible_idx.append((i, omid, vmid, sid, vtid, opid))
        if not eligible_idx:
            continue

        def _write_pms_batch(elig=eligible_idx, cols_=cols):
            live_pairs = _lock_and_verify_current_opta_matches(
                conn, {(omid, vmid) for _i, omid, vmid, _s, _t, _p in elig},
            )
            live_sm = sorted({(sid, vmid) for _i, omid, vmid, sid, _t, _p in elig if (omid, vmid) in live_pairs})
            lp_pos_map: dict[tuple[int, int, int], int] = {}
            if live_sm:
                for s_id, m_id, p_id, lp_pos in conn.execute(
                    """SELECT lp.season_id, lp.match_id, lp.player_id, lp.position_id
                       FROM core.lineup_players lp
                       JOIN unnest(%s::smallint[], %s::integer[]) AS k(sid, mid)
                         ON lp.season_id = k.sid AND lp.match_id = k.mid
                       WHERE lp.position_id IS NOT NULL""",
                    ([s for s, _ in live_sm], [m for _, m in live_sm]),
                ).fetchall():
                    lp_pos_map[(int(s_id), int(m_id), int(p_id))] = int(lp_pos)
            pms_rows = []
            pms_pos_mins: dict[tuple[int, int, int], int] = {}
            non_gk_keys: set[tuple[int, int, int]] = set()
            extra_rows = []
            adv_rows = []
            pms_touched = set()
            adv_touched = set()
            batch_team_agg: dict[tuple[int, int, int], dict[str, int]] = {}
            batch_team_agg_omids: dict[tuple[int, int, int], set[str]] = defaultdict(set)
            batch_team_formations: dict[tuple[int, int, int], str] = {}

            # PC-3 (GH #401): Track per-match support for progressiveCarries and successfulFinalThirdEntries
            # in this batch so measured Opta appearances with 0 store 0 rather than NULL (while unsupported
            # matches stay NULL, preserving PN-38!).
            match_has_prog_carries: set[int] = set()
            match_has_f3_entries: set[int] = set()
            for i_chk, _om_chk, vm_chk, _s_chk, _t_chk, _p_chk in elig:
                if "progressiveCarries" in cols_ and (safe_smallint(cols_["progressiveCarries"][i_chk]) or 0) > 0:
                    match_has_prog_carries.add(vm_chk)
                if "successfulFinalThirdEntries" in cols_ and (safe_smallint(cols_["successfulFinalThirdEntries"][i_chk]) or 0) > 0:
                    match_has_f3_entries.add(vm_chk)

            for i, omid, vmid, sid, vtid, opid in elig:
                if (omid, vmid) not in live_pairs:
                    continue
                vpid = pmap.get(opid)
                if not vpid:
                    continue
                pos_raw = safe_str(cols_["position"][i]) if "position" in cols_ else None
                pos_side_raw = safe_str(cols_["position_side"][i]) if "position_side" in cols_ else None
                sub_pos_raw = safe_str(cols_["sub_position"][i]) if "sub_position" in cols_ else None
                fm_raw = safe_str(cols_["team_formation"][i]) if "team_formation" in cols_ else None
                pos_id = opta_position_id(pos_raw, pos_side_raw, sub_pos_raw, formation=fm_raw)
                g = lambda name: safe_smallint(cols_[name][i]) if name in cols_ else None

                mins_played = g("minsPlayed")
                touches = g("touches")
                # PN-39: Skip unused bench substitutes (minsPlayed NULL/0 and touches NULL); they belong only in lineup_players.
                if (mins_played is None or mins_played <= 0) and touches is None:
                    continue
                is_measured = bool(mins_played and mins_played > 0 and touches is not None)
                lp_pos = lp_pos_map.get((sid, vmid, vpid))
                # Never let PitchAPI's occasional unknown-line sub code 0 override an explicit Opta outfield position.
                if lp_pos == 0 and pos_id is not None and pos_id not in (0, 11):
                    eff_pos = pos_id
                else:
                    eff_pos = lp_pos if lp_pos is not None else pos_id
                has_pos_gk_action = any(
                    (g(oc) or 0) > 0
                    for oc in ("saves", "savedIbox", "divingSave", "totalHighClaim", "punches", "accurateKeeperSweeper", "penaltySave")
                )
                is_gk = (
                    (eff_pos == 11)
                    or (pos_id in (0, 11))
                    or has_pos_gk_action
                    or (eff_pos == 0 and (vpid in gk_player_ids or pos_id is None))
                    or (eff_pos is None and vpid in gk_player_ids)
                )

                # PN-38 + GH #379: Fill Opta's sparse omitted NULL counting stats to 0 for active measured appearances,
                # and never copy Opta's outfield team goalsConceded or GK columns onto non-GK rows.
                mapped = []
                for opta_col, target_col in pms_items:
                    if target_col in OPTA_GK_ZERO_COLS and not is_gk:
                        mapped.append(None)
                        continue
                    val = g(opta_col)
                    if val is None and is_measured:
                        if target_col in OPTA_OUTFIELD_ZERO_COLS or (is_gk and target_col in OPTA_GK_ZERO_COLS):
                            val = 0
                    mapped.append(val)
                if not is_gk:
                    non_gk_keys.add((sid, vmid, vpid))
                else:
                    non_gk_keys.discard((sid, vmid, vpid))

                total_cross = g("totalCross")
                if total_cross is None and is_measured:
                    total_cross = 0
                aer_w, aer_l = g("aerialWon"), g("aerialLost")
                if is_measured:
                    aer_w_z, aer_l_z = aer_w or 0, aer_l or 0
                    aer_tot = aer_w_z + aer_l_z
                else:
                    aer_tot = (aer_w or 0) + (aer_l or 0) if (aer_w is not None or aer_l is not None) else None
                duel_w, duel_l = g("duelWon"), g("duelLost")
                if is_measured:
                    gduel_w = max(0, (duel_w or 0) - (aer_w or 0))
                    gduel_tot = max(0, (duel_w or 0) + (duel_l or 0) - (aer_tot or 0))
                else:
                    gduel_w = max(0, duel_w - (aer_w or 0)) if duel_w is not None else None
                    gduel_tot = max(0, (duel_w or 0) + (duel_l or 0) - (aer_tot or 0)) if (duel_w is not None or duel_l is not None) else None
                tkl, intr, clr, blk = g("totalTackle"), g("interception"), g("totalClearance"), g("outfielderBlock")
                if is_measured:
                    def_act = (tkl or 0) + (intr or 0) + (clr or 0) + (blk or 0)
                else:
                    def_act = (tkl or 0) + (intr or 0) + (clr or 0) + (blk or 0) if any(x is not None for x in (tkl, intr, clr, blk)) else None

                f3_entries = g("successfulFinalThirdEntries")
                if f3_entries is None and is_measured and vmid in match_has_f3_entries:
                    f3_entries = 0

                pms_rows.append((sid, vmid, vtid, vpid, pos_id, *mapped, f3_entries, total_cross, aer_tot, gduel_w, gduel_tot, def_act))
                if mins_played is not None and mins_played > 0:
                    prev_m_pos = pms_pos_mins.get((sid, vmid, vpid), 0)
                    if mins_played > prev_m_pos:
                        pms_pos_mins[(sid, vmid, vpid)] = mins_played
                pms_touched.add((vmid, sid))
                if extra_pairs:
                    extra_rows.append((sid, vmid, vtid, vpid, *(g(sc) for sc, _ in extra_pairs)))

                # PN-81 / OP-04 + PC-3 (GH #401): Only write core.player_match_advanced & stamp advanced_players='ok'
                # when >= 1 raw Opta advanced metric is genuinely non-NULL; restore progressive_carries=0 when
                # measured and carries are tracked (either player has carries != NULL or match has progressiveCarries > 0).
                raw_carries = g("carries")
                raw_prog_carries = g("progressiveCarries")
                prog_carries = (
                    0
                    if (raw_prog_carries is None and is_measured and (raw_carries is not None or vmid in match_has_prog_carries))
                    else raw_prog_carries
                )
                raw_adv_vals = (
                    g("totalPass"), g("penAreaEntries"), g("totalAttAssist"), g("goalAssist"),
                    g("totalThroughBall"), g("totalCross"), raw_carries, raw_prog_carries,
                    g("totalContest"), g("wonContest"), g("dispossessed"), g("secondGoalAssist"),
                    tkl, intr, blk, clr, duel_w, aer_w, aer_l,
                    g("totalHighClaim"), g("goodHighClaim"), g("totalKeeperSweeper"), g("totalLaunches"),
                )
                if any(v is not None for v in raw_adv_vals):
                    adv_rows.append((
                        sid, vmid, vtid, vpid, mins_played,
                        g("totalPass"), g("penAreaEntries"), g("totalAttAssist"), g("goalAssist"),
                        g("totalThroughBall"), total_cross, raw_carries, prog_carries,
                        g("totalContest"), g("wonContest"), g("dispossessed"), g("secondGoalAssist"),
                        tkl, intr, blk, clr, duel_w, aer_tot, aer_w,
                        g("totalHighClaim"), g("goodHighClaim"), g("totalKeeperSweeper"), g("totalLaunches"),
                    ))
                    adv_touched.add((vmid, sid))

                # Team-level totals (staged locally so a deadlock retry NEVER double-counts!)
                tk = (sid, vmid, vtid)
                batch_team_agg_omids[tk].add(omid)
                acc = batch_team_agg.setdefault(tk, defaultdict(int))
                for tcol, ocol in (
                    ("total_shots", "totalScoringAtt"),
                    ("shots_on_target", "ontargetScoringAtt"),
                    ("shots_off_target", "shotOffTarget"),
                    ("blocked_shots", "blockedScoringAtt"),
                    ("shots_woodwork", "hitWoodwork"),
                    ("shots_inside_box", "attemptsIbox"),
                    ("shots_outside_box", "attemptsObox"),
                    ("big_chances_missed", "bigChanceMissed"),
                    ("passes", "totalPass"),
                    ("accurate_passes", "accuratePass"),
                    ("own_half_passes", "totalBackZonePass"),
                    ("opposition_half_passes", "totalFwdZonePass"),
                    ("long_balls_accurate", "accurateLongBalls"),
                    ("accurate_crosses", "accurateCross"),
                    ("touches_opp_box", "touchesInOppBox"),
                    ("corners", "cornerTaken"),
                    ("offsides", "totalOffside"),
                    ("throw_ins", "totalThrows"),
                    ("tackles", "totalTackle"),
                    ("interceptions", "interception"),
                    ("clearances", "totalClearance"),
                    ("shot_blocks", "outfielderBlock"),
                    ("keeper_saves", "saves"),
                    ("duels_won", "duelWon"),
                    ("aerials_won", "aerialWon"),
                    ("dribbles_succeeded", "wonContest"),
                    ("fouls", "fouls"),
                    ("yellow_cards", "yellowCard"),
                    ("red_cards", "redCard"),
                    ("poss_won_att_3rd", "possWonAtt3rd"),
                    ("poss_won_mid_3rd", "possWonMid3rd"),
                    ("poss_won_def_3rd", "possWonDef3rd"),
                    ("recoveries", "ballRecovery"),
                    ("final_third_entries", "finalThirdEntries"),
                    ("penalty_area_entries", "penAreaEntries"),
                ):
                    v = g(ocol)
                    if v is not None:
                        acc[tcol] += v
                if "team_formation" in cols_:
                    fm = safe_str(cols_["team_formation"][i])
                    if fm and tk not in batch_team_formations:
                        batch_team_formations[tk] = fm

            if not pms_rows:
                return 0, batch_team_agg, batch_team_agg_omids, batch_team_formations
            # PN-38 + PC-3 (GH #401): Preserve PitchAPI fine-grained tactical position_id and calibrated passes_into_final_third
            _copy_upsert(
                conn, "player_match_stats", pms_target_cols, pms_rows,
                ["season_id", "match_id", "player_id"],
                coalesce_update=True,
                preserve_cols={"position_id", "passes_into_final_third"},
            )
            # Codex PR#405-T2: Allow Opta re-ingestion to refresh passes_into_final_third on Opta-only matches
            # (where no current PitchAPI match link exists) so inferred zeros are not frozen forever.
            if "passes_into_final_third" in pms_target_cols:
                f3_idx = pms_target_cols.index("passes_into_final_third")
                sid_idx = pms_target_cols.index("season_id")
                mid_idx = pms_target_cols.index("match_id")
                pid_idx = pms_target_cols.index("player_id")
                f3_updates = [
                    (row[sid_idx], row[mid_idx], row[pid_idx], row[f3_idx])
                    for row in pms_rows
                    if row[f3_idx] is not None
                ]
                if f3_updates:
                    conn.execute(
                        """UPDATE core.player_match_stats s
                           SET passes_into_final_third = u.val,
                               updated_at = now()
                           FROM unnest(%s::smallint[], %s::integer[], %s::integer[], %s::smallint[]) AS u(sid, mid, pid, val)
                           WHERE s.season_id = u.sid
                             AND s.match_id = u.mid
                             AND s.player_id = u.pid
                             AND s.passes_into_final_third IS DISTINCT FROM u.val
                             AND NOT EXISTS (
                               SELECT 1 FROM core.provider_ids pa
                               WHERE pa.entity_type = 'match' AND pa.provider = 'pitchapi'
                                 AND pa.is_current AND pa.entity_id = s.match_id
                             )""",
                        (
                            [u[0] for u in f3_updates],
                            [u[1] for u in f3_updates],
                            [u[2] for u in f3_updates],
                            [u[3] for u in f3_updates],
                        ),
                    )
            # GH #379: Self-heal any pre-existing polluted GK columns on Opta-owned non-GK rows during re-runs.
            if non_gk_keys:
                sorted_ngk = sorted(non_gk_keys)
                conn.execute(
                    """UPDATE core.player_match_stats s
                       SET saves = NULL,
                           saves_inside_box = NULL,
                           diving_saves = NULL,
                           high_claims = NULL,
                           punches = NULL,
                           sweeper_actions = NULL,
                           goals_conceded = NULL,
                           penalties_saved = NULL,
                           updated_at = now()
                       FROM unnest(%s::smallint[], %s::integer[], %s::integer[]) AS u(sid, mid, pid)
                       WHERE s.season_id = u.sid
                         AND s.match_id = u.mid
                         AND s.player_id = u.pid
                         AND NOT EXISTS (
                           SELECT 1 FROM core.provider_ids pa
                           WHERE pa.entity_type = 'match' AND pa.provider = 'pitchapi'
                             AND pa.is_current AND pa.entity_id = s.match_id
                         )
                         AND coalesce(s.saves, 0) = 0
                         AND coalesce(s.saves_inside_box, 0) = 0
                         AND coalesce(s.diving_saves, 0) = 0
                         AND coalesce(s.high_claims, 0) = 0
                         AND coalesce(s.punches, 0) = 0
                         AND coalesce(s.sweeper_actions, 0) = 0
                         AND coalesce(s.penalties_saved, 0) = 0
                         AND coalesce(s.shootout_penalties_saved, 0) = 0
                         AND coalesce(s.xgot_faced, 0) = 0
                         AND coalesce(s.goals_prevented, 0) = 0
                         AND NOT EXISTS (
                           SELECT 1 FROM core.shots sh
                           WHERE sh.season_id = s.season_id AND sh.match_id = s.match_id AND sh.keeper_id = s.player_id
                         )
                         AND (
                           s.goals_conceded IS NOT NULL
                           OR s.saves IS NOT NULL
                           OR s.saves_inside_box IS NOT NULL
                           OR s.diving_saves IS NOT NULL
                           OR s.high_claims IS NOT NULL
                           OR s.punches IS NOT NULL
                           OR s.sweeper_actions IS NOT NULL
                           OR s.penalties_saved IS NOT NULL
                         )""",
                    (
                        [k[0] for k in sorted_ngk],
                        [k[1] for k in sorted_ngk],
                        [k[2] for k in sorted_ngk],
                    ),
                )
            if extra_pairs and extra_rows:
                _copy_upsert(
                    conn, "opta_player_match_extra",
                    ["season_id", "match_id", "team_id", "player_id", *(sn for _, sn in extra_pairs)],
                    extra_rows,
                    ["season_id", "match_id", "player_id"],
                )
            if adv_rows:
                _copy_upsert(conn, "player_match_advanced", adv_target_cols, adv_rows, ["season_id", "match_id", "player_id"], coalesce_update=True)
            _mark_family_opta(conn, pms_touched, ("player_stats",))
            if adv_touched:
                _mark_family_opta(conn, adv_touched, ("advanced_players",))
            # PN-91 (P1 #6): Synchronize opta_lineup_details.minutes_played STRICTLY from rows in THIS Opta batch
            # that affirmatively had minsPlayed > 0 (NEVER joining unrelated teammates' pre-existing phantom PMS rows!)
            if pms_pos_mins:
                pos_items = sorted(pms_pos_mins.items())
                conn.execute(
                    """UPDATE core.opta_lineup_details o
                       SET minutes_played = u.mins, updated_at = now()
                       FROM unnest(%s::smallint[], %s::integer[], %s::integer[], %s::smallint[]) AS u(sid, mid, pid, mins)
                       WHERE o.season_id = u.sid
                         AND o.match_id = u.mid
                         AND o.player_id = u.pid
                         AND o.minutes_played = 0""",
                    (
                        [k[0] for k, _m in pos_items],
                        [k[1] for k, _m in pos_items],
                        [k[2] for k, _m in pos_items],
                        [m for _k, m in pos_items],
                    ),
                )
            # Astra P2: Bump ops.resource_versions('player', pid) + ('home', 1) inside write tx so conditional
            # scouting GETs never serve stale 304 ETags after real daily stats ingest!
            written_pids = sorted({int(r[3]) for r in pms_rows if r[3] is not None})
            if written_pids:
                ver_kinds = ["home"] + ["player"] * len(written_pids)
                ver_ids = [1] + written_pids
                conn.execute(
                    """INSERT INTO ops.resource_versions(resource_kind, resource_id)
                       SELECT k::ops.resource_kind, i FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                       ON CONFLICT (resource_kind, resource_id) DO UPDATE
                       SET version = ops.resource_versions.version + 1, updated_at = now()""",
                    (ver_kinds, ver_ids),
                )
            return len(pms_rows), batch_team_agg, batch_team_agg_omids, batch_team_formations

        batch_writ, b_team_agg, b_team_omids, b_team_fms = _run_tx_with_retry(
            conn, _write_pms_batch, label=f"load_player_stats:{total_rows}",
        )
        written += batch_writ
        for tk, b_acc in b_team_agg.items():
            dst = team_agg.setdefault(tk, defaultdict(int))
            for k_col, val in b_acc.items():
                dst[k_col] += val
        for tk, omids_set in b_team_omids.items():
            team_agg_omids[tk].update(omids_set)
        for tk, fm in b_team_fms.items():
            if tk not in team_formations:
                team_formations[tk] = fm

    # Flush aggregated team_match_stats & lineup formations in bounded match chunks (Fable P2: avoids locking all matches at once!)
    if team_agg:
        tms_cols = [
            "season_id", "match_id", "team_id", "period",
            "total_shots", "shots_on_target", "shots_off_target", "blocked_shots", "shots_woodwork",
            "shots_inside_box", "shots_outside_box", "big_chances_missed", "passes", "accurate_passes",
            "own_half_passes", "opposition_half_passes", "long_balls_accurate", "accurate_crosses",
            "touches_opp_box", "corners", "offsides", "throw_ins", "tackles", "interceptions",
            "clearances", "shot_blocks", "keeper_saves", "duels_won", "aerials_won", "dribbles_succeeded",
            "fouls", "yellow_cards", "red_cards", "poss_won_att_3rd", "poss_won_mid_3rd",
            "poss_won_def_3rd", "recoveries", "final_third_entries", "penalty_area_entries", "accurate_passes_pct",
        ]
        by_vmid: dict[int, list[tuple[tuple[int, int, int], dict]]] = defaultdict(list)
        for tk, acc in team_agg.items():
            by_vmid[tk[1]].append((tk, acc))
        sorted_vmids = sorted(by_vmid.keys())
        for chunk_start in range(0, len(sorted_vmids), 500):
            chunk_vmids = sorted_vmids[chunk_start:chunk_start + 500]
            chunk_items = [item for vmid in chunk_vmids for item in by_vmid[vmid]]

            def _write_tms_chunk(c_items=chunk_items):
                live_team_pairs = _lock_and_verify_current_opta_matches(
                    conn,
                    {(omid, tk[1]) for tk, _acc in c_items for omid in team_agg_omids.get(tk, ())},
                )
                tms_rows = []
                touched_teams = set()
                live_formations = []
                for (sid, vmid, vtid), acc in c_items:
                    if not any((omid, vmid) in live_team_pairs for omid in team_agg_omids.get((sid, vmid, vtid), ())):
                        continue
                    touched_teams.add((vmid, sid))
                    p_tot, p_acc = acc.get("passes", 0), acc.get("accurate_passes", 0)
                    pct = (100.0 * p_acc / p_tot) if p_tot > 0 else None
                    row = [sid, vmid, vtid, "all"]
                    for c in tms_cols[4:-1]:
                        val = acc.get(c)
                        row.append(min(val, 32767) if val is not None else None)
                    row.append(pct)
                    tms_rows.append(tuple(row))
                    fm = team_formations.get((sid, vmid, vtid))
                    if fm:
                        live_formations.append(((sid, vmid, vtid), fm))
                if tms_rows:
                    _copy_upsert(conn, "team_match_stats", tms_cols, tms_rows, ["season_id", "match_id", "team_id", "period"], coalesce_update=True)
                    if live_formations:
                        # PN-81 / OP-04: Never clobber PitchAPI's formation while claiming only team_stats!
                        conn.execute(
                            """UPDATE core.lineups AS l
                               SET formation = coalesce(v.fm, l.formation), updated_at = now()
                               FROM unnest(%s::smallint[], %s::integer[], %s::integer[], %s::text[]) AS v(sid, mid, tid, fm)
                               WHERE l.season_id = v.sid AND l.match_id = v.mid AND l.team_id = v.tid
                                 AND (
                                   l.formation IS NULL
                                   OR EXISTS (
                                     SELECT 1 FROM ops.family_provenance fp
                                     WHERE fp.match_id = l.match_id AND fp.family = 'lineups' AND fp.provider = 'opta'
                                   )
                                 )
                                 AND l.formation IS DISTINCT FROM coalesce(v.fm, l.formation)""",
                            (
                                [k[0] for k, _ in live_formations],
                                [k[1] for k, _ in live_formations],
                                [k[2] for k, _ in live_formations],
                                [fm for _, fm in live_formations],
                            ),
                        )
                    _mark_family_opta(conn, touched_teams, ("team_stats",))

            _run_tx_with_retry(conn, _write_tms_chunk, label=f"load_player_stats_tms:{chunk_start}")

    return total_rows, written


def load_xmetrics(
    conn,
    path: Path,
    *,
    recent_days: int | None = None,
    sync_started_at=None,
) -> tuple[int, int]:
    match_map = _opta_effective_match_map(conn)
    candidate_settled = _settled_historical_matches(conn, recent_days, sync_started_at=sync_started_at)
    checked_present: dict[int, bool] = {}
    team_map = _opta_team_map(conn)
    player_map = _opta_player_map(conn)
    pf = pq.ParquetFile(path)
    xm_cols = [
        ("minutes", safe_real), ("xg", safe_real), ("npxg", safe_real), ("xgot", safe_real), ("xa", safe_real),
        ("ibox_xg", safe_real), ("obox_xg", safe_real), ("goals_minus_xg", safe_real), ("npg_minus_npxg", safe_real),
        ("goals_minus_xgot", safe_real), ("placement_added", safe_real), ("xgot_placement", safe_real),
        ("targeting", safe_real), ("gsaa", safe_real), ("gsaa_per90", safe_real), ("xgot_faced", safe_real),
        ("goals_conceded", safe_smallint), ("passes_attempted", safe_smallint), ("passes_completed", safe_smallint),
        ("sum_xpass", safe_real), ("xpass_overperformance", safe_real), ("xpass_avg", safe_real),
        ("key_passes", safe_smallint), ("assists", safe_smallint), ("shots", safe_smallint),
        ("shots_on_target", safe_smallint), ("goals", safe_smallint), ("penalty_goals", safe_smallint),
        ("ibox_goals", safe_smallint), ("obox_goals", safe_smallint), ("chains_involved", safe_smallint),
        ("chain_actions", safe_smallint), ("successful_chains", safe_smallint), ("chain_goals", safe_smallint),
        ("chain_starts", safe_smallint), ("chain_xg", safe_real), ("aerial_woe", safe_real),
        ("aerial_poss_woe", safe_real), ("takeon_woe", safe_real), ("tackle_poss_woe", safe_real),
        ("containment_woe", safe_real),
    ]
    total_rows = 0
    written = 0
    # P1-7 + R2-P1-4b + R4-P1-5 + R5-P1-2 + R6-P1-1/2: Deduplicate per (sid, vmid, vpid) (matching
    # opta_player_xmetrics PK) keeping last row's team_id and metrics BEFORE summing into team_xg, AND track
    # every touched (sid, vmid) so Opta-only column-independent stale xG resets are 100% crash-idempotent
    # while preserving shot-backed opponent xg/xgot!
    player_xm_contrib: dict[tuple[int, int, int], tuple[int, float | None, float | None, float | None]] = {}
    team_xg_omids: dict[tuple[int, int, int], set[str]] = defaultdict(set)
    touched_xm_matches: dict[tuple[int, int], set[str]] = defaultdict(set)

    for batch in pf.iter_batches(batch_size=BATCH_SIZE):
        n = batch.num_rows
        total_rows += n
        if candidate_settled:
            raw_mids = batch.column("match_id").to_pylist()
            _probe_batch_settled_presence(conn, "opta_player_xmetrics", raw_mids, match_map, candidate_settled, checked_present)
            if not any((omid := safe_str(m)) and omid in match_map and not checked_present.get(match_map[omid][0]) for m in raw_mids):
                continue
        cols = batch.to_pydict()
        raw_xm = []
        for i in range(n):
            omid = safe_str(cols["match_id"][i])
            if not omid or omid not in match_map:
                continue
            vmid, sid = match_map[omid]
            if checked_present.get(vmid):
                continue
            vpid = player_map.get(safe_str(cols["player_id"][i]) or "")
            if not vpid:
                continue
            vtid = team_map.get(safe_str(cols["team_id"][i]) or "")
            vals = [fn(cols[c][i]) if c in cols else None for c, fn in xm_cols]
            xg = safe_real(cols["xg"][i]) if "xg" in cols else None
            npxg = safe_real(cols["npxg"][i]) if "npxg" in cols else None
            xgot = safe_real(cols["xgot"][i]) if "xgot" in cols else None
            xa = safe_real(cols["xa"][i]) if "xa" in cols else None
            gsaa = safe_real(cols["gsaa"][i]) if "gsaa" in cols else None
            xgot_f = safe_real(cols["xgot_faced"][i]) if "xgot_faced" in cols else None
            raw_xm.append((
                omid,
                (sid, vmid, vtid, vpid, *vals),
                (sid, vmid, vtid, vpid, xg, npxg, xgot, xa, gsaa, xgot_f),
            ))
        if raw_xm:
            with conn.transaction():
                live_pairs = _lock_and_verify_current_opta_matches(
                    conn, {(omid, xm_r[1]) for omid, xm_r, _p in raw_xm},
                )
                xm_rows = []
                pms_patch = []
                for omid, xm_r, p_r in raw_xm:
                    if (omid, xm_r[1]) not in live_pairs:
                        continue
                    xm_rows.append(xm_r)
                    pms_patch.append(p_r)
                    sid_, vmid_, vtid_, vpid_, xg_, npxg_, xgot_, _xa_, _gsaa_, _xgf_ = p_r
                    touched_xm_matches[(sid_, vmid_)].add(omid)
                    if vtid_:
                        team_xg_omids[(sid_, vmid_, vtid_)].add(omid)
                        player_xm_contrib[(sid_, vmid_, vpid_)] = (vtid_, xg_, npxg_, xgot_)
                    else:
                        # R3-P1-5: Later duplicate row with NULL/unmapped team_id clears prior contribution!
                        player_xm_contrib.pop((sid_, vmid_, vpid_), None)
                if not xm_rows:
                    continue
                written += _copy_upsert(
                    conn, "opta_player_xmetrics",
                    ["season_id", "match_id", "team_id", "player_id", *(c for c, _ in xm_cols)],
                    xm_rows,
                    ["season_id", "match_id", "player_id"],
                )
                # PN-39: UPDATE ONLY existing played core.player_match_stats rows (never insert phantom bench rows,
                # and preserve calibrated non-NULL PitchAPI xg/xa values).
                with conn.cursor() as cur:
                    cur.execute("DROP TABLE IF EXISTS pg_temp._panna_xm_pms")
                    cur.execute(
                        """CREATE TEMP TABLE _panna_xm_pms (
                             _stage_ord bigint GENERATED ALWAYS AS IDENTITY,
                             season_id smallint NOT NULL,
                             match_id integer NOT NULL,
                             player_id integer NOT NULL,
                             xg real,
                             npxg real,
                             xgot real,
                             xa real,
                             goals_prevented real,
                             xgot_faced real
                           ) ON COMMIT DROP"""
                    )
                    with cur.copy(
                        "COPY pg_temp._panna_xm_pms (season_id, match_id, player_id, xg, npxg, xgot, xa, goals_prevented, xgot_faced) FROM STDIN"
                    ) as copy:
                        for sid_, vmid_, _vtid, vpid_, xg_, npxg_, xgot_, xa_, gsaa_, xgot_f_ in pms_patch:
                            copy.write_row((sid_, vmid_, vpid_, xg_, npxg_, xgot_, xa_, gsaa_, xgot_f_))
                    # PN-39 + Codex #310 + GH #379: UPDATE ONLY existing played core.player_match_stats rows (never insert phantom bench rows).
                    # Refresh revised Opta metrics on Opta-owned matches; preserve calibrated non-NULL PitchAPI metrics on PitchAPI matches.
                    # Never write Opta's 0.0 goals_prevented / xgot_faced sentinels onto outfield players.
                    cur.execute(
                        """UPDATE core.player_match_stats t
                           SET xg = CASE WHEN v.opta_owned THEN coalesce(v.xg, t.xg) ELSE coalesce(t.xg, v.xg) END,
                               npxg = CASE WHEN v.opta_owned THEN coalesce(v.npxg, t.npxg) ELSE coalesce(t.npxg, v.npxg) END,
                               xgot = CASE WHEN v.opta_owned THEN coalesce(v.xgot, t.xgot) ELSE coalesce(t.xgot, v.xgot) END,
                               xa = CASE WHEN v.opta_owned THEN coalesce(v.xa, t.xa) ELSE coalesce(t.xa, v.xa) END,
                               goals_prevented = CASE
                                 WHEN (
                                   v.is_gk_row
                                   OR coalesce(t.saves, 0) > 0
                                   OR coalesce(t.diving_saves, 0) > 0
                                   OR coalesce(t.high_claims, 0) > 0
                                   OR coalesce(t.punches, 0) > 0
                                   OR coalesce(t.saves_inside_box, 0) > 0
                                   OR coalesce(t.sweeper_actions, 0) > 0
                                   OR coalesce(t.penalties_saved, 0) > 0
                                   OR coalesce(t.shootout_penalties_saved, 0) > 0
                                   OR coalesce(v.xgot_faced, 0) > 0
                                   OR coalesce(v.goals_prevented, 0) <> 0
                                 ) THEN CASE WHEN v.opta_owned THEN coalesce(v.goals_prevented, t.goals_prevented) ELSE coalesce(t.goals_prevented, v.goals_prevented) END
                                 WHEN v.opta_owned
                                   AND coalesce(t.saves, 0) = 0
                                   AND coalesce(t.diving_saves, 0) = 0
                                   AND coalesce(t.high_claims, 0) = 0
                                   AND coalesce(t.punches, 0) = 0
                                   AND coalesce(t.saves_inside_box, 0) = 0
                                   AND coalesce(t.sweeper_actions, 0) = 0
                                   AND coalesce(t.penalties_saved, 0) = 0
                                   AND coalesce(t.shootout_penalties_saved, 0) = 0
                                   AND coalesce(t.xgot_faced, 0) = 0
                                   AND coalesce(t.goals_prevented, 0) = 0
                                 THEN NULL
                                 ELSE t.goals_prevented
                               END,
                               xgot_faced = CASE
                                 WHEN (
                                   v.is_gk_row
                                   OR coalesce(t.saves, 0) > 0
                                   OR coalesce(t.diving_saves, 0) > 0
                                   OR coalesce(t.high_claims, 0) > 0
                                   OR coalesce(t.punches, 0) > 0
                                   OR coalesce(t.saves_inside_box, 0) > 0
                                   OR coalesce(t.sweeper_actions, 0) > 0
                                   OR coalesce(t.penalties_saved, 0) > 0
                                   OR coalesce(t.shootout_penalties_saved, 0) > 0
                                   OR coalesce(v.xgot_faced, 0) > 0
                                   OR coalesce(v.goals_prevented, 0) <> 0
                                 ) THEN CASE WHEN v.opta_owned THEN coalesce(v.xgot_faced, t.xgot_faced) ELSE coalesce(t.xgot_faced, v.xgot_faced) END
                                 WHEN v.opta_owned
                                   AND coalesce(t.saves, 0) = 0
                                   AND coalesce(t.diving_saves, 0) = 0
                                   AND coalesce(t.high_claims, 0) = 0
                                   AND coalesce(t.punches, 0) = 0
                                   AND coalesce(t.saves_inside_box, 0) = 0
                                   AND coalesce(t.sweeper_actions, 0) = 0
                                   AND coalesce(t.penalties_saved, 0) = 0
                                   AND coalesce(t.shootout_penalties_saved, 0) = 0
                                   AND coalesce(t.xgot_faced, 0) = 0
                                   AND coalesce(t.goals_prevented, 0) = 0
                                 THEN NULL
                                 ELSE t.xgot_faced
                               END,
                               updated_at = now()
                           FROM (
                             SELECT d.*,
                                    (
                                      coalesce(lp.position_id, -1) = 11
                                      OR coalesce(pms0.position_id, -1) = 11
                                      OR lower(coalesce(old.position, '')) = 'goalkeeper'
                                      OR lower(coalesce(old.sub_position, '')) = 'goalkeeper'
                                      OR (
                                        coalesce(lp.position_id, pms0.position_id, -1) = 0
                                        AND NOT (pms0.position_id IS NOT NULL AND pms0.position_id NOT IN (0, 11))
                                        AND NOT (pl.position_id IS NOT NULL AND pl.position_id NOT IN (0, 11))
                                      )
                                      OR (
                                        coalesce(lp.position_id, pms0.position_id) IS NULL
                                        AND (
                                          coalesce(pl.position_id, -1) IN (0, 11)
                                          OR EXISTS (
                                            SELECT 1 FROM core.lineup_players lp2
                                            WHERE lp2.player_id = d.player_id AND lp2.position_id = 11
                                          )
                                        )
                                      )
                                    ) AS is_gk_row,
                                    (fp.provider = 'opta' AND NOT EXISTS (
                                      SELECT 1 FROM core.provider_ids pa
                                      WHERE pa.entity_type = 'match' AND pa.provider = 'pitchapi'
                                        AND pa.is_current AND pa.entity_id = d.match_id
                                    )) AS opta_owned
                             FROM (
                               SELECT DISTINCT ON (season_id, match_id, player_id) *
                               FROM pg_temp._panna_xm_pms
                               ORDER BY season_id, match_id, player_id, _stage_ord DESC
                             ) d
                             JOIN core.player_match_stats pms0
                               ON pms0.season_id = d.season_id AND pms0.match_id = d.match_id AND pms0.player_id = d.player_id
                             LEFT JOIN ops.family_provenance fp
                               ON fp.match_id = d.match_id AND fp.family = 'player_stats'
                             LEFT JOIN core.lineup_players lp
                               ON lp.season_id = d.season_id AND lp.match_id = d.match_id AND lp.player_id = d.player_id
                             LEFT JOIN core.opta_lineup_details old
                               ON old.season_id = d.season_id AND old.match_id = d.match_id AND old.player_id = d.player_id
                             LEFT JOIN core.players pl
                               ON pl.id = d.player_id
                           ) v
                           WHERE t.season_id = v.season_id
                             AND t.match_id = v.match_id
                             AND t.player_id = v.player_id
                             AND t.minutes_played > 0"""
                    )

    team_xg: dict[tuple[int, int, int], list[float | None]] = {}
    for (sid_, vmid_, _vpid_), (vtid_, xg_, npxg_, xgot_) in player_xm_contrib.items():
        tk = (sid_, vmid_, vtid_)
        # PN-82 / OP-05: Track None vs 0.0 per metric so all-NULL player metrics never fabricate 0.0!
        acc = team_xg.setdefault(tk, [None, None, None])
        for idx, val in enumerate((xg_, npxg_, xgot_)):
            if val is not None:
                acc[idx] = val if acc[idx] is None else (acc[idx] + val)

    by_xg_vmid: dict[int, list[tuple[tuple[int, int, int], list[float | None]]]] = defaultdict(list)
    for tk, vals in team_xg.items():
        if vals[0] is None and vals[1] is None and vals[2] is None:
            continue
        by_xg_vmid[tk[1]].append((tk, vals))
    by_touched_vmid: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for sm in sorted(touched_xm_matches.keys()):
        by_touched_vmid[sm[1]].append(sm)

    sorted_xg_vmids = sorted(set(by_xg_vmid.keys()) | set(by_touched_vmid.keys()))
    if sorted_xg_vmids:
        for chunk_start in range(0, len(sorted_xg_vmids), 500):
            chunk_vmids = sorted_xg_vmids[chunk_start:chunk_start + 500]
            chunk_items = [item for vmid in chunk_vmids for item in by_xg_vmid.get(vmid, ())]
            chunk_touched = [sm for vmid in chunk_vmids for sm in by_touched_vmid.get(vmid, ())]
            chunk_omid_pairs = (
                {(omid, tk[1]) for tk, _v in chunk_items for omid in team_xg_omids.get(tk, ())}
                | {(omid, sm[1]) for sm in chunk_touched for omid in touched_xm_matches.get(sm, ())}
            )
            with conn.transaction():
                live_tx_pairs = _lock_and_verify_current_opta_matches(conn, chunk_omid_pairs)
                # PN-82 / OP-05: Mirror player_match_stats's opta_owned guard on team_match_stats so
                # calibrated PitchAPI team xg/npxg/xgot are NEVER overwritten on PitchAPI-linked matches!
                opta_owned_mids = {
                    int(r[0])
                    for r in conn.execute(
                        """SELECT fp.match_id
                           FROM ops.family_provenance fp
                           WHERE fp.match_id = ANY(%s)
                             AND fp.family = 'team_stats'
                             AND fp.provider = 'opta'
                             AND NOT EXISTS (
                               SELECT 1 FROM core.provider_ids pa
                               WHERE pa.entity_type = 'match' AND pa.provider = 'pitchapi'
                                 AND pa.is_current AND pa.entity_id = fp.match_id
                             )""",
                        (chunk_vmids,),
                    ).fetchall()
                }
                opta_rows = []
                pitch_preserve_rows = []
                for (sid, vmid, vtid), v in chunk_items:
                    if not any((omid, vmid) in live_tx_pairs for omid in team_xg_omids.get((sid, vmid, vtid), ())):
                        continue
                    row_tup = (sid, vmid, vtid, "all", v[0], v[1], v[2])
                    if vmid in opta_owned_mids:
                        opta_rows.append(row_tup)
                    else:
                        pitch_preserve_rows.append(row_tup)
                upsert_changed_mids: set[int] = set()
                if opta_rows:
                    _copy_upsert(
                        conn, "team_match_stats",
                        ["season_id", "match_id", "team_id", "period", "xg", "npxg", "xgot"],
                        opta_rows,
                        ["season_id", "match_id", "team_id", "period"],
                        coalesce_update=True,
                        returning_col="match_id",
                        changed_out=upsert_changed_mids,
                    )
                if pitch_preserve_rows:
                    _copy_upsert(
                        conn, "team_match_stats",
                        ["season_id", "match_id", "team_id", "period", "xg", "npxg", "xgot"],
                        pitch_preserve_rows,
                        ["season_id", "match_id", "team_id", "period"],
                        preserve_cols={"xg", "npxg", "xgot"},
                        returning_col="match_id",
                        changed_out=upsert_changed_mids,
                    )
                # R6-P1-1 + R6-P1-2 + R7-P1-2: Unified crash-idempotent Opta-only stale-team xG reconciliation
                # across every touched Opta-owned match: for any column with 0 non-NULL core.opta_player_xmetrics
                # rows, converge xg/xgot to the exact core.shots sum (or NULL if no shots, untouched when already
                # equal within 1e-4!) and reset npxg to NULL! Never touches PitchAPI-linked matches.
                reconciled_mids: set[int] = set()
                live_opta_touched = [
                    (sid, vmid)
                    for sid, vmid in chunk_touched
                    if vmid in opta_owned_mids
                    and any((omid, vmid) in live_tx_pairs for omid in touched_xm_matches.get((sid, vmid), ()))
                ]
                if live_opta_touched:
                    # R8-P1-2: Reconcile NULL -> known shot sums too!
                    reconciled_mids = {
                        int(r[0])
                        for r in conn.execute(
                            """WITH targets AS (
                                 SELECT k.season_id, k.match_id
                                 FROM unnest(%s::smallint[], %s::integer[]) AS k(season_id, match_id)
                               ),
                               base AS (
                                 SELECT t.season_id, t.match_id, t.team_id, t.xg, t.npxg, t.xgot,
                                        EXISTS (
                                          SELECT 1 FROM core.opta_player_xmetrics ox
                                          WHERE ox.season_id = t.season_id AND ox.match_id = t.match_id
                                            AND ox.team_id = t.team_id AND ox.xg IS NOT NULL
                                        ) AS has_ox_xg,
                                        EXISTS (
                                          SELECT 1 FROM core.opta_player_xmetrics ox
                                          WHERE ox.season_id = t.season_id AND ox.match_id = t.match_id
                                            AND ox.team_id = t.team_id AND ox.npxg IS NOT NULL
                                        ) AS has_ox_npxg,
                                        EXISTS (
                                          SELECT 1 FROM core.opta_player_xmetrics ox
                                          WHERE ox.season_id = t.season_id AND ox.match_id = t.match_id
                                            AND ox.team_id = t.team_id AND ox.xgot IS NOT NULL
                                        ) AS has_ox_xgot,
                                        (
                                          SELECT sum(sh.xg)::real FROM core.shots sh
                                          WHERE sh.season_id = t.season_id AND sh.match_id = t.match_id
                                            AND sh.team_id = t.team_id AND sh.xg IS NOT NULL
                                        ) AS sh_xg,
                                        (
                                          SELECT sum(sh.xgot)::real FROM core.shots sh
                                          WHERE sh.season_id = t.season_id AND sh.match_id = t.match_id
                                            AND sh.team_id = t.team_id AND sh.xgot IS NOT NULL
                                        ) AS sh_xgot
                                 FROM core.team_match_stats t
                                 JOIN targets k ON k.season_id = t.season_id AND k.match_id = t.match_id
                                 WHERE t.period = 'all'
                               ),
                               flags AS (
                                 SELECT season_id, match_id, team_id, sh_xg, sh_xgot,
                                        (NOT has_ox_xg AND (
                                          ((xg IS NULL) <> (sh_xg IS NULL))
                                          OR (xg IS NOT NULL AND sh_xg IS NOT NULL AND abs(xg - sh_xg) > 1e-4)
                                        )) AS fix_xg,
                                        (NOT has_ox_npxg AND npxg IS NOT NULL) AS fix_npxg,
                                        (NOT has_ox_xgot AND (
                                          ((xgot IS NULL) <> (sh_xgot IS NULL))
                                          OR (xgot IS NOT NULL AND sh_xgot IS NOT NULL AND abs(xgot - sh_xgot) > 1e-4)
                                        )) AS fix_xgot
                                 FROM base
                               )
                               UPDATE core.team_match_stats t
                               SET xg = CASE WHEN f.fix_xg THEN f.sh_xg ELSE t.xg END,
                                   npxg = CASE WHEN f.fix_npxg THEN NULL ELSE t.npxg END,
                                   xgot = CASE WHEN f.fix_xgot THEN f.sh_xgot ELSE t.xgot END,
                                   updated_at = now()
                               FROM flags f
                               WHERE t.season_id = f.season_id
                                 AND t.match_id = f.match_id
                                 AND t.team_id = f.team_id
                                 AND t.period = 'all'
                                 AND (f.fix_xg OR f.fix_npxg OR f.fix_xgot)
                               RETURNING t.match_id""",
                            (
                                [k[0] for k in live_opta_touched],
                                [k[1] for k in live_opta_touched],
                            ),
                        ).fetchall()
                    }
                # R8-P1-3 + R9-P1-2: Whenever EITHER team_match_stats upsert (Opta OR PitchAPI NULL->filled)
                # OR shot reconciliation actually modifies a row, bump core.matches.revision, enqueue
                # 'team_season' for BOTH participating clubs (ordered (ed, tid)), and bump ops.resource_versions!
                # Identical / preserved no-op replays produce an empty set -> 0 invalidation writes!
                changed_tms_mids = sorted({int(m) for m in upsert_changed_mids} | reconciled_mids)
                if changed_tms_mids:
                    conn.execute(
                        "SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                        (changed_tms_mids,),
                    )
                    conn.execute(
                        "UPDATE core.matches SET revision = revision + 1, updated_at = now() WHERE id = ANY(%s)",
                        (changed_tms_mids,),
                    )
                    rec_meta = conn.execute(
                        """SELECT competition_season_id, home_team_id, away_team_id
                           FROM core.matches
                           WHERE id = ANY(%s) AND competition_season_id IS NOT NULL""",
                        (changed_tms_mids,),
                    ).fetchall()
                    rec_eds = sorted({int(r[0]) for r in rec_meta})
                    rec_team_ed_pairs = sorted({
                        (int(ed), int(tid))
                        for ed, htid, atid in rec_meta
                        for tid in (htid, atid)
                        if tid is not None
                    })
                    if rec_team_ed_pairs:
                        conn.execute(
                            """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
                               SELECT 'team_season'::ops.scope_kind, NULL::integer, u.tid, u.ed
                               FROM unnest(%s::integer[], %s::integer[]) AS u(ed, tid)
                               ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
                               SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
                            ([ed for ed, _ in rec_team_ed_pairs], [tid for _, tid in rec_team_ed_pairs]),
                        )
                    ver_pairs = sorted(
                        {("home", 1)}
                        | {("match", m) for m in changed_tms_mids}
                        | {("competition_season", e) for e in rec_eds}
                    )
                    conn.execute(
                        """INSERT INTO ops.resource_versions(resource_kind, resource_id)
                           SELECT k::ops.resource_kind, i FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                           ON CONFLICT (resource_kind, resource_id) DO UPDATE
                           SET version = ops.resource_versions.version + 1, updated_at = now()""",
                        ([k for k, _ in ver_pairs], [i for _, i in ver_pairs]),
                    )
    return total_rows, written


# ---------------------------------------------------------------------------
# BLOC C: Full Opta Event-Stream Actions (events_<competition>.parquet)
# ---------------------------------------------------------------------------

def load_match_actions(
    conn,
    path: Path,
    *,
    allow_retired_replay: bool = False,
    recent_days: int | None = None,
    sync_started_at=None,
) -> tuple[int, int]:
    match_map, retired_match_keys = _opta_match_map_with_status(conn)
    candidate_settled = _settled_historical_matches(conn, recent_days, sync_started_at=sync_started_at)
    checked_present: dict[int, bool] = {}
    team_map = _opta_team_map(conn)
    player_map = _opta_player_map(conn)
    pf = pq.ParquetFile(path)
    total_rows = 0
    written = 0
    ordinals: dict[int, int] = defaultdict(int)
    cleared_matches: set[tuple[int, int]] = set()
    current_key_matches_seen: set[tuple[int, int]] = set()

    def _null_action_sig(team_id, player_id, type_code, period_code, minute, second, outcome_code, x, y):
        return (
            team_id,
            player_id,
            type_code,
            period_code,
            minute,
            second,
            outcome_code,
            round(float(x), 4) if x is not None else None,
            round(float(y), 4) if y is not None else None,
        )

    for batch in pf.iter_batches(batch_size=BATCH_SIZE):
        n = batch.num_rows
        total_rows += n
        if candidate_settled:
            raw_mids = batch.column("match_id").to_pylist()
            _probe_batch_settled_presence(conn, "match_actions", raw_mids, match_map, candidate_settled, checked_present)
            if not any((omid := safe_str(m)) and omid in match_map and not checked_present.get(match_map[omid][0]) for m in raw_mids):
                continue
        cols = batch.to_pydict()
        rows = []
        row_is_retired: list[bool] = []
        batch_matches: set[tuple[int, int]] = set()
        current_key_matches: set[tuple[int, int]] = set()
        for i in range(n):
            omid = safe_str(cols["match_id"][i])
            if not omid or omid not in match_map:
                continue
            vmid, sid = match_map[omid]
            if checked_present.get(vmid):
                continue
            is_ret = omid in retired_match_keys
            if is_ret and not allow_retired_replay:
                continue
            ord_no = ordinals[vmid]
            ordinals[vmid] = ord_no + 1
            batch_matches.add((sid, vmid))
            if not is_ret:
                current_key_matches.add((sid, vmid))
                current_key_matches_seen.add((sid, vmid))

            otid = safe_str(cols["team_id"][i]) if "team_id" in cols else None
            opid = safe_str(cols["player_id"][i]) if "player_id" in cols else None
            vtid = team_map.get(otid) if otid else None
            vpid = player_map.get(opid) if opid else None

            # PN-22: strict exact integer coercion (handles double-encoded ints in EPL/Scottish)
            ev_id = safe_bigint(cols["event_id"][i], strict_exact=True) if "event_id" in cols else None
            type_code = safe_smallint(cols["type_id"][i], strict_exact=True) if "type_id" in cols else None
            period_code = safe_smallint(cols["period_id"][i], strict_exact=True) if "period_id" in cols else None
            minute = safe_smallint(cols["minute"][i], strict_exact=True) if "minute" in cols else None
            second = safe_smallint(cols["second"][i], strict_exact=True) if "second" in cols else None
            outcome_code = safe_smallint(cols["outcome"][i], strict_exact=True) if "outcome" in cols else None

            rows.append((
                ev_id, vmid, ord_no, vtid, vpid,
                safe_real(cols["x"][i]) if "x" in cols else None,
                safe_real(cols["y"][i]) if "y" in cols else None,
                safe_real(cols["end_x"][i]) if "end_x" in cols else None,
                safe_real(cols["end_y"][i]) if "end_y" in cols else None,
                sid, type_code, period_code, minute, second, outcome_code,
                safe_str(cols["qualifier_json"][i]) if "qualifier_json" in cols else None,
                None if vtid else otid,
                None if vpid else opid,
            ))
            row_is_retired.append(is_ret)

        if not rows:
            continue

        to_clear = current_key_matches - cleared_matches
        with conn.transaction():
            # Lock target matches FOR KEY SHARE in ascending ID order so concurrent match merges
            # (which lock FOR NO KEY UPDATE/FOR UPDATE before deleting and inserting core.match_redirects) serialize cleanly!
            batch_mids = sorted({m for _s, m in batch_matches})
            live_mids = {
                r[0]
                for r in conn.execute(
                    "SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR KEY SHARE",
                    (batch_mids,),
                ).fetchall()
            }
            missing_mids = [m for m in batch_mids if m not in live_mids]
            remap: dict[int, int] = {}
            if missing_mids:
                has_redirects = conn.execute("SELECT to_regclass('core.match_redirects') IS NOT NULL").fetchone()[0]
                if has_redirects:
                    redir = dict(
                        conn.execute(
                            "SELECT old_match_id, match_id FROM core.match_redirects WHERE old_match_id = ANY(%s)",
                            (missing_mids,),
                        ).fetchall()
                    )
                    if redir:
                        canon_targets = sorted(set(redir.values()))
                        live_targets = {
                            r[0]
                            for r in conn.execute(
                                "SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR KEY SHARE",
                                (canon_targets,),
                            ).fetchall()
                        }
                        for old_m, new_m in redir.items():
                            if new_m in live_targets:
                                remap[old_m] = new_m

            # Any match receiving redirected OR retired-only rows MUST append distinct actions rather than wiping existing history!
            # When a match ALREADY has current-key rows in this file, drop retired-key rows completely so streams never double-count.
            append_targets: set[tuple[int, int]] = set()
            has_mixed_retired = False
            for r, is_ret in zip(rows, row_is_retired):
                m = r[1]
                sid_r = r[9]
                if m in remap:
                    if is_ret and (sid_r, remap[m]) in current_key_matches_seen:
                        has_mixed_retired = True
                    else:
                        append_targets.add((sid_r, remap[m]))
                elif is_ret and m in live_mids:
                    if (sid_r, m) in current_key_matches_seen:
                        has_mixed_retired = True
                    else:
                        append_targets.add((sid_r, m))

            if missing_mids or append_targets or has_mixed_retired:
                # NEVER clear an append target (preserves existing canonical actions like event_id 90001!)
                eff_clear = {(s, m) for s, m in to_clear if m in live_mids and (s, m) not in append_targets}
                append_ord: dict[tuple[int, int], int] = {}
                append_evids: dict[tuple[int, int], set[int]] = {}
                append_null_sigs: dict[tuple[int, int], set[tuple]] = {}
                for sid_t, mid_t in sorted(append_targets):
                    max_o = conn.execute(
                        "SELECT coalesce(max(ordinal), -1) FROM core.match_actions WHERE season_id = %s AND match_id = %s",
                        (sid_t, mid_t),
                    ).fetchone()[0]
                    append_ord[(sid_t, mid_t)] = max(ordinals[mid_t], max_o + 1)
                    append_evids[(sid_t, mid_t)] = {
                        ev[0]
                        for ev in conn.execute(
                            "SELECT event_id FROM core.match_actions WHERE season_id = %s AND match_id = %s AND event_id IS NOT NULL",
                            (sid_t, mid_t),
                        ).fetchall()
                    }
                    append_null_sigs[(sid_t, mid_t)] = {
                        _null_action_sig(*sig)
                        for sig in conn.execute(
                            """SELECT team_id, player_id, type_code, period_code, minute, second, outcome_code, x, y
                               FROM core.match_actions
                               WHERE season_id = %s AND match_id = %s AND event_id IS NULL""",
                            (sid_t, mid_t),
                        ).fetchall()
                    }
                eff_rows = []
                for r, is_ret in zip(rows, row_is_retired):
                    m = r[1]
                    sid_r = r[9]
                    if m in remap:
                        nm = remap[m]
                        key_t = (sid_r, nm)
                        if is_ret and key_t in current_key_matches_seen:
                            continue
                        if r[0] is not None:
                            if r[0] in append_evids[key_t]:
                                continue
                            append_evids[key_t].add(r[0])
                        else:
                            sig = _null_action_sig(r[3], r[4], r[10], r[11], r[12], r[13], r[14], r[5], r[6])
                            if sig in append_null_sigs[key_t]:
                                continue
                            append_null_sigs[key_t].add(sig)
                        ord_no = append_ord[key_t]
                        append_ord[key_t] = ord_no + 1
                        ordinals[nm] = append_ord[key_t]
                        eff_rows.append((r[0], nm, ord_no, *r[3:]))
                    elif m in live_mids:
                        key_t = (sid_r, m)
                        if is_ret and key_t in current_key_matches_seen:
                            continue
                        if key_t in append_targets:
                            if r[0] is not None:
                                if r[0] in append_evids[key_t]:
                                    continue
                                append_evids[key_t].add(r[0])
                            else:
                                sig = _null_action_sig(r[3], r[4], r[10], r[11], r[12], r[13], r[14], r[5], r[6])
                                if sig in append_null_sigs[key_t]:
                                    continue
                                append_null_sigs[key_t].add(sig)
                            ord_no = append_ord[key_t]
                            append_ord[key_t] = ord_no + 1
                            ordinals[m] = append_ord[key_t]
                            eff_rows.append((r[0], m, ord_no, *r[3:]))
                        else:
                            eff_rows.append(r)
                rows = eff_rows
                to_clear = eff_clear

            if not rows:
                continue
            if to_clear:
                _bulk_delete_by_season_match(conn, "match_actions", sorted(to_clear))
                cleared_matches.update(to_clear)
            with conn.cursor() as cur:
                with cur.copy(
                    """COPY core.match_actions (
                         event_id, match_id, ordinal, team_id, player_id, x, y, end_x, end_y,
                         season_id, type_code, period_code, minute, second, outcome_code,
                         qualifiers, source_team_key, source_player_key
                       ) FROM STDIN"""
                ) as copy:
                    for r in rows:
                        copy.write_row(r)
            written += len(rows)

    return total_rows, written


# ---------------------------------------------------------------------------
# BLOC D: Frozen Historical Sources (FBref & Understat, 2021 -> April 2026)
# ---------------------------------------------------------------------------

_EXTERNAL_LEAGUE_ALIASES: dict[str, tuple[str | None, str | None, int | None, tuple[str, ...]]] = {
    # normalized code -> (expected_country, expected_kind, expected_tier, canonical_name_tokens)
    "eng": ("ENG", "league", 1, ("premierleague",)),
    "epl": ("ENG", "league", 1, ("premierleague",)),
    "premierleague": ("ENG", "league", 1, ("premierleague",)),
    "eng2": ("ENG", "league", 2, ("championship",)),
    "championship": ("ENG", "league", 2, ("championship",)),
    "esp": ("ESP", "league", 1, ("laliga",)),
    "laliga": ("ESP", "league", 1, ("laliga",)),
    "esp2": ("ESP", "league", 2, ("laliga2", "segunda")),
    "ger": ("GER", "league", 1, ("bundesliga",)),
    "deu": ("GER", "league", 1, ("bundesliga",)),
    "bundesliga": ("GER", "league", 1, ("bundesliga",)),
    "ger2": ("GER", "league", 2, ("2bundesliga",)),
    "ita": ("ITA", "league", 1, ("seriea",)),
    "seriea": ("ITA", "league", 1, ("seriea",)),
    "ita2": ("ITA", "league", 2, ("serieb",)),
    "fra": ("FRA", "league", 1, ("ligue1",)),
    "ligue1": ("FRA", "league", 1, ("ligue1",)),
    "fra2": ("FRA", "league", 2, ("ligue2",)),
    "ned": ("NED", "league", 1, ("eredivisie",)),
    "nld": ("NED", "league", 1, ("eredivisie",)),
    "eredivisie": ("NED", "league", 1, ("eredivisie",)),
    "por": ("POR", "league", 1, ("primeiraliga", "ligaportugal")),
    "prt": ("POR", "league", 1, ("primeiraliga", "ligaportugal")),
    "primeiraliga": ("POR", "league", 1, ("primeiraliga", "ligaportugal")),
    "bel": ("BEL", "league", 1, ("firstdivisiona", "proleague", "jupiler")),
    "sco": ("SCO", "league", 1, ("scottishpremiership", "premiership")),
    "usa": ("USA", "league", 1, ("mls", "majorleaguesoccer")),
    "mls": ("USA", "league", 1, ("mls", "majorleaguesoccer")),
    "bra": ("BRA", "league", 1, ("seriea", "brasileir")),
    "arg": ("ARG", "league", 1, ("ligaprofesional", "primeradivision")),
    "mex": ("MEX", "league", 1, ("ligamx",)),
    "rfpl": ("RUS", "league", 1, ("russianpremierleague", "premierliga")),
    "ucl": (None, "cup", 1, ("championsleague",)),
    "championsleague": (None, "cup", 1, ("championsleague",)),
    "uefachampionsleague": (None, "cup", 1, ("championsleague",)),
    "uel": (None, "cup", 2, ("europaleague",)),
    "europaleague": (None, "cup", 2, ("europaleague",)),
    "uefaeuropaleague": (None, "cup", 2, ("europaleague",)),
    "uecl": (None, "cup", 3, ("conferenceleague",)),
    "conferenceleague": (None, "cup", 3, ("conferenceleague",)),
    "uefaconferenceleague": (None, "cup", 3, ("conferenceleague",)),
    "facup": ("ENG", "cup", 1, ("facup",)),
    "eflcup": ("ENG", "cup", 1, ("eflcup", "carabaocup", "leaguecup")),
    "carabaocup": ("ENG", "cup", 1, ("eflcup", "carabaocup", "leaguecup")),
    "leaguecup": ("ENG", "cup", 1, ("eflcup", "carabaocup", "leaguecup")),
    "wc": (None, "international", 1, ("worldcup",)),
    "worldcup": (None, "international", 1, ("worldcup",)),
    "fifaworldcup": (None, "international", 1, ("worldcup",)),
    "euro": (None, "international", 1, ("euro", "europeanchampionship")),
    "uefaeuro": (None, "international", 1, ("euro", "europeanchampionship")),
    "uefaeuros": (None, "international", 1, ("euro", "europeanchampionship")),
    "europeanchampionship": (None, "international", 1, ("euro", "europeanchampionship")),
}
_EXT_LEAGUE_PREFIX_RE = re.compile(r"^([A-Za-z]{2,3})-(.+)$")
_EXT_CUP_KW_RE = re.compile(r"\b(?:cup|copa|coppa|coupe|pokal|ta[cç]a|beker|trophy|shield|supercup|supercopa|supercoppa)\b", re.IGNORECASE)
_EXT_LEAGUE_KW_RE = re.compile(r"\b(?:league|liga|bundesliga|serie\s+[ab]|ligue\s+[12]|eredivisie|premiership|championship|division)\b", re.IGNORECASE)
_EXT_TIER2_OR_YOUTH_RE = re.compile(r"(?:\b(?:u1[5-9]|u2[0-3]|under[\s-]?\d{2}|youth|reserves?|pl2|b)\b|\b2\b|2\.)", re.IGNORECASE)


def _external_league_compatible(
    ext_league: str | None,
    comp_name: str | None,
    comp_country: str | None,
    comp_kind: str | None,
    comp_tier: int | None,
) -> bool:
    """Verify FBref/Understat league label is compatible with the Vega match's competition (P1-3 / R2-P0-1 / R3-P1-2)."""
    if not ext_league:
        return True
    from .catalog import COMPETITIONS, FBREF_LEAGUE_TO_OPTA, UNDERSTAT_LEAGUE_TO_OPTA
    from .reep import countries_compatible, is_known_country_code, is_womens_text

    # Women's competition parity: men's external labels like 'ENG'/'ENG-Premier League' NEVER match WSL!
    if comp_name and is_womens_text(ext_league) != is_womens_text(comp_name):
        return False

    raw = ext_league.strip()
    key = normalize(raw)
    prefix_cc: str | None = None
    rest_raw = raw

    # Check exact normalized aliases and known Opta/FBref/Understat codes FIRST before prefix stripping!
    spec = _EXTERNAL_LEAGUE_ALIASES.get(key)
    if spec is None:
        opta_code = (
            raw if raw in COMPETITIONS
            else FBREF_LEAGUE_TO_OPTA.get(raw) or UNDERSTAT_LEAGUE_TO_OPTA.get(raw)
        )
        if opta_code and opta_code in COMPETITIONS:
            cname, cc, ck, ctier, _a, _b, aliases = COMPETITIONS[opta_code]
            exp_names = tuple(dict.fromkeys([normalize(cname), *(normalize(a) for a in (aliases or ()))]))
            spec = (cc, ck, ctier, exp_names)
    if spec is None:
        m_pref = _EXT_LEAGUE_PREFIX_RE.match(raw)
        if m_pref:
            cand_cc = m_pref.group(1).upper()
            if cand_cc == "INT":
                rest_raw = m_pref.group(2).strip()
            elif is_known_country_code(cand_cc):
                prefix_cc = cand_cc
                rest_raw = m_pref.group(2).strip()
        rest_key = normalize(rest_raw)
        if rest_key != key:
            spec = _EXTERNAL_LEAGUE_ALIASES.get(rest_key)
    else:
        rest_key = key

    if spec is not None:
        exp_cc, exp_kind, exp_tier, exp_names = spec
        # Prefer explicit country prefix (e.g. 'BRA-Serie A' vs 'ITA-Serie A') when present
        eff_cc = prefix_cc or exp_cc
        if exp_kind and comp_kind and comp_kind != exp_kind:
            return False
        if eff_cc and comp_country and not countries_compatible(eff_cc, comp_country):
            return False
        if exp_kind == "league":
            if exp_tier is not None and comp_tier is not None and comp_tier != exp_tier:
                return False
            if comp_name:
                # Reject youth/tier-2 competitions (e.g. 'Premier League 2') against tier-1 senior leagues!
                if exp_tier == 1 and _EXT_TIER2_OR_YOUTH_RE.search(comp_name) and not _EXT_TIER2_OR_YOUTH_RE.search(raw):
                    return False
                if comp_tier is None:
                    cn = normalize(comp_name)
                    if not any(en in cn or cn in en for en in exp_names):
                        return False
        if exp_kind in ("cup", "international") and comp_name:
            cn = normalize(comp_name)
            if not any(en in cn or cn in en for en in exp_names):
                return False
        return True

    # Unknown league label: check explicit country prefix, cup-vs-league kind mismatch, and name overlap (never fail open!)
    if prefix_cc and comp_country and not countries_compatible(prefix_cc, comp_country):
        return False
    is_cup_lbl = bool(_EXT_CUP_KW_RE.search(rest_raw))
    is_league_lbl = bool(_EXT_LEAGUE_KW_RE.search(rest_raw)) and not is_cup_lbl
    if is_cup_lbl and comp_kind == "league":
        return False
    if is_league_lbl and comp_kind == "cup":
        return False
    if comp_name:
        cn = normalize(comp_name)
        if rest_key and cn and (rest_key in cn or cn in rest_key or key in cn or cn in key):
            return True
        if is_cup_lbl or is_league_lbl or prefix_cc:
            return False
    return True


def _match_external_fixtures(conn, provider: str, rows: list[dict], *, reep_index=None) -> int:
    """Match FBref/Understat metadata rows to existing Vega matches (season_id >= 2021) via Stage 0 Reep + date ± 1d + teams (PN-55/PN-59).

    Enforces exact PN-55 archive/cup/open_matchday boundary, competition/edition compatibility, played-vs-unplayed status check,
    two-way uniqueness, non-circular Reep anchors, post-claim team bindings, and atomic claim-with-RETURNING under Phase 2 lock order.
    """
    from .reep import (
        _OMD_PROTECTED_IDS,
        claim_reep_link,
        is_team_pn55_protected_live,
        load_pn55_protected_matches_and_teams,
        load_quarantined_reep_keys,
        load_reep_created_keys,
    )

    pn55_mids, pn55_teams = load_pn55_protected_matches_and_teams(conn)

    existing_links: set[str] = set()
    used_vega_mids: set[int] = set()
    for pkey, mid, is_cur in conn.execute(
        "SELECT provider_key, entity_id, is_current FROM core.provider_ids WHERE entity_type='match' AND provider=%s",
        (provider,),
    ):
        existing_links.add(pkey)
        if is_cur:
            used_vega_mids.add(mid)

    team_keys: dict[int, set[str]] = defaultdict(set)
    team_cores: dict[int, list[tuple[str, frozenset[str]]]] = defaultdict(list)

    def _index_team(tid: int, name: str):
        keys, core, forms = _name_keys(name)
        team_keys[tid].update(keys)
        if core:
            team_cores[tid].append((core, forms))

    for tid, name in conn.execute("SELECT id, name FROM core.teams WHERE merged_into IS NULL"):
        if name:
            _index_team(tid, name)
    for tid, name in conn.execute("SELECT entity_id, name FROM core.entity_names WHERE entity_type='team'"):
        if name:
            _index_team(tid, name)

    # Load active, PN-55-clean Vega matches (season >= 2021) with competition metadata for P1-3 edition verification
    by_day: dict = defaultdict(list)
    vega_match_info: dict[int, tuple] = {}
    for mid, sid, ed_id, mday, htid, atid, hs, as_, st, cname, ccountry, ckind, ctier in conn.execute(
        """SELECT m.id, m.season_id, m.competition_season_id, m.match_date,
                  coalesce(th.merged_into, m.home_team_id),
                  coalesce(ta.merged_into, m.away_team_id),
                  m.home_score, m.away_score, m.status::text,
                  c.name, c.country_code, c.kind::text, c.tier
           FROM core.matches m
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
           JOIN core.competitions c ON c.id = cs.competition_id
           LEFT JOIN core.teams th ON th.id = m.home_team_id
           LEFT JOIN core.teams ta ON ta.id = m.away_team_id
           WHERE m.season_id >= 2021
             AND m.match_date IS NOT NULL
             AND m.archive_key IS NULL
             AND cs.archive_key IS NULL
             AND cs.cup_key IS NULL
             AND m.source <> 'open_matchday'::core.provider"""
    ):
        if mid in pn55_mids or not htid or not atid:
            continue
        comp_meta = (cname, ccountry, ckind, ctier)
        by_day[mday].append((mid, sid, ed_id, htid, atid, hs, as_, st, comp_meta))
        vega_match_info[mid] = (sid, ed_id, mday, htid, atid, hs, as_, st, comp_meta)

    ext_key_cache: dict[str, tuple[set[str], str, frozenset[str]]] = {}

    def _team_matches(ext_name: str | None, tid: int) -> bool:
        if not ext_name:
            return False
        parsed = ext_key_cache.get(ext_name)
        if parsed is None:
            parsed = _name_keys(ext_name)
            ext_key_cache[ext_name] = parsed
        ekeys, ecore, eforms = parsed
        if ekeys and (ekeys & team_keys.get(tid, ())):
            return True
        if ecore:
            for tcore, tforms in team_cores.get(tid, ()):
                if ecore == tcore and (not eforms or not tforms or eforms <= tforms or tforms <= eforms):
                    return True
        return False

    def _score_status_ok(r: dict, v_hs: int | None, v_as: int | None, v_st: str) -> bool:
        if v_st == "canceled":
            return False
        ehs, eas = r.get("home_score"), r.get("away_score")
        # P1-3: Played external result MUST NOT attach onto postponed/suspended/not_started/scheduled match!
        if ehs is not None and eas is not None and v_st in ("postponed", "suspended", "not_started", "scheduled"):
            return False
        if ehs is not None and v_hs is not None and ehs != v_hs:
            return False
        if eas is not None and v_as is not None and eas != v_as:
            return False
        return True

    linked_cnt = 0
    team_claims: dict[str, set[int]] = defaultdict(set)
    vega_team_claims: dict[int, set[str]] = defaultdict(set)
    stage0_team_reep_meta: dict[str, tuple[str, str]] = {}  # ext_tid -> (reep_id, opta_tid)

    # --- Stage 0 Reep Match & Team Resolution (PN-55/PN-57/PN-59) ---
    if reep_index is not None:
        reep_created_matches = load_reep_created_keys(conn, "match")
        reep_created_teams = load_reep_created_keys(conn, "team")
        opta_m_map = {
            k: v[0]
            for k, v in _opta_effective_match_map(conn).items()
            if v[0] in vega_match_info and ("opta", k) not in reep_created_matches
        }
        q_opta_teams = load_quarantined_reep_keys(conn, "team", "opta")
        opta_t_map = {
            k: v
            for k, v in _opta_team_map(conn).items()
            if k not in q_opta_teams and v not in pn55_teams and ("opta", k) not in reep_created_teams
        }

        # Map ext_id -> list of (vmid, htid, atid, reep_id, anchor_prov, anchor_key, row)
        s0_by_ext: dict[str, list[tuple]] = defaultdict(list)
        for r in rows:
            ext_id = r["ext_id"]
            if ext_id in existing_links:
                continue
            mday = r["match_date"]
            if not mday:
                continue
            r_sid = r.get("season_id")
            r_league = r.get("league")
            hname, aname = r.get("home_team"), r.get("away_team")

            # Direct match bridge: ext_id -> reep(fbref|understat) -> opta:match -> active Vega match
            direct = reep_index.resolve_1to1("match", provider, ext_id, "opta")
            if direct is not None:
                m_rid, opta_mid = direct
                vmid = opta_m_map.get(opta_mid)
                if vmid is not None and vmid not in used_vega_mids and vmid in vega_match_info:
                    v_sid, _ed, v_day, v_htid, v_atid, v_hs, v_as, v_st, comp_meta = vega_match_info[vmid]
                    if (
                        abs((mday - v_day).days) <= 1
                        and (r_sid is None or v_sid == r_sid)
                        and _external_league_compatible(r_league, *comp_meta)
                        and _score_status_ok(r, v_hs, v_as, v_st)
                    ):
                        h_ok = _team_matches(hname, v_htid)
                        a_ok = _team_matches(aname, v_atid)
                        if provider == "understat":
                            if not h_ok and r.get("home_team_id"):
                                hr = reep_index.resolve_1to1("team", "understat", r["home_team_id"], "opta")
                                if hr and opta_t_map.get(hr[1]) == v_htid:
                                    h_ok = True
                            if not a_ok and r.get("away_team_id"):
                                ar = reep_index.resolve_1to1("team", "understat", r["away_team_id"], "opta")
                                if ar and opta_t_map.get(ar[1]) == v_atid:
                                    a_ok = True
                        if h_ok and a_ok:
                            s0_by_ext[ext_id].append((vmid, v_htid, v_atid, m_rid, "opta", opta_mid, r))
                            continue

            # Understat Path 2: understat:{home,away}_team_id -> reep -> opta:team -> exact (htid, atid, ±1d)
            if provider == "understat" and r.get("home_team_id") and r.get("away_team_id"):
                hr = reep_index.resolve_1to1("team", "understat", r["home_team_id"], "opta")
                ar = reep_index.resolve_1to1("team", "understat", r["away_team_id"], "opta")
                if hr and ar:
                    v_h = opta_t_map.get(hr[1])
                    v_a = opta_t_map.get(ar[1])
                    if v_h and v_a and v_h != v_a:
                        hits = []
                        for delta in (0, -1, 1):
                            for mid, v_sid, _ed, htid, atid, v_hs, v_as, v_st, comp_meta in by_day.get(mday + timedelta(days=delta), ()):
                                if mid in used_vega_mids:
                                    continue
                                if (
                                    htid == v_h
                                    and atid == v_a
                                    and (r_sid is None or v_sid == r_sid)
                                    and _external_league_compatible(r_league, *comp_meta)
                                    and _score_status_ok(r, v_hs, v_as, v_st)
                                ):
                                    hits.append((mid, htid, atid, f"{hr[0]}:{ar[0]}", "opta", f"{hr[1]}:{ar[1]}", r))
                        if len(hits) == 1:
                            s0_by_ext[ext_id].append(hits[0])

        # Enforce two-way uniqueness (1:1 external match <-> Vega match)
        s0_by_vmid: dict[int, list[str]] = defaultdict(list)
        unique_s0: dict[str, tuple] = {}
        for ext_id, cands in s0_by_ext.items():
            uniq_mids = {c[0] for c in cands}
            if len(uniq_mids) == 1:
                unique_s0[ext_id] = cands[0]
                s0_by_vmid[cands[0][0]].append(ext_id)

        for ext_id, cand in sorted(unique_s0.items()):
            vmid, htid, atid, m_rid, aprob, akey, r = cand
            if len(s0_by_vmid[vmid]) != 1 or vmid in used_vega_mids:
                continue
            claim = claim_reep_link(
                conn,
                entity_type="match",
                target_provider=provider,
                target_key=ext_id,
                entity_id=vmid,
                reep_id=m_rid,
                release_stamp=reep_index.stamp,
                release_sha256=reep_index.release_sha256,
                direction="forward",
                anchor_tier="tier0a",
                anchor_provider=aprob,
                anchor_key=akey,
                entity_name=f"{r.get('home_team')} vs {r.get('away_team')}",
                check_pn55_match=True,
                record_discrepancy_review=False,
            )
            if claim.claimed:
                existing_links.add(ext_id)
                used_vega_mids.add(vmid)
                linked_cnt += 1
                if r.get("home_team_id"):
                    team_claims[r["home_team_id"]].add(htid)
                    vega_team_claims[htid].add(r["home_team_id"])
                    if provider == "understat":
                        hr = reep_index.resolve_1to1("team", "understat", r["home_team_id"], "opta")
                        if hr and opta_t_map.get(hr[1]) == htid:
                            stage0_team_reep_meta[r["home_team_id"]] = hr
                if r.get("away_team_id"):
                    team_claims[r["away_team_id"]].add(atid)
                    vega_team_claims[atid].add(r["away_team_id"])
                    if provider == "understat":
                        ar = reep_index.resolve_1to1("team", "understat", r["away_team_id"], "opta")
                        if ar and opta_t_map.get(ar[1]) == atid:
                            stage0_team_reep_meta[r["away_team_id"]] = ar

    # --- Fallback Heuristic Matcher (PN-55 filtered, league/score-checked, two-way unique!) ---
    fb_by_ext: dict[str, tuple[int, int, int, dict]] = {}
    fb_by_vmid: dict[int, list[str]] = defaultdict(list)
    for r in rows:
        ext_id = r["ext_id"]
        if ext_id in existing_links:
            continue
        mday = r["match_date"]
        hname, aname = r["home_team"], r["away_team"]
        if not mday or not hname or not aname:
            continue
        r_sid = r.get("season_id")
        r_league = r.get("league")
        hits = []
        for delta in (0, -1, 1):
            for mid, sid, _ed, htid, atid, v_hs, v_as, v_st, comp_meta in by_day.get(mday + timedelta(days=delta), ()):
                if mid in used_vega_mids:
                    continue
                if r_sid is not None and sid != r_sid:
                    continue
                if not _external_league_compatible(r_league, *comp_meta):
                    continue
                if _team_matches(hname, htid) and _team_matches(aname, atid) and _score_status_ok(r, v_hs, v_as, v_st):
                    hits.append((mid, htid, atid))
        if len(hits) == 1:
            mid, htid, atid = hits[0]
            fb_by_ext[ext_id] = (mid, htid, atid, r)
            fb_by_vmid[mid].append(ext_id)

    match_links: list[tuple[str, int]] = []
    fb_meta_by_ext: dict[str, tuple[int, int, dict]] = {}
    for ext_id, (mid, htid, atid, r) in sorted(fb_by_ext.items()):
        if len(fb_by_vmid[mid]) != 1 or mid in used_vega_mids:
            continue
        match_links.append((ext_id, mid))
        fb_meta_by_ext[ext_id] = (htid, atid, r)
        used_vega_mids.add(mid)
        existing_links.add(ext_id)

    # P1-3: Commit fallback match_links FIRST under Phase 2 lock order (fixture_ed -> competition_seasons FOR SHARE -> matches FOR UPDATE),
    # and populate fallback team_claims STRICTLY from confirmed RETURNING match claims!
    omd_ids = list(_OMD_PROTECTED_IDS)
    if match_links:
        with conn.transaction():
            fb_eds = sorted({
                vega_match_info[mid][1]
                for _k, mid in match_links
                if mid in vega_match_info and vega_match_info[mid][1] is not None
            })
            for ed_id in fb_eds:
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"fixture_ed:{ed_id}",))
            if fb_eds:
                conn.execute("SELECT id FROM core.competition_seasons WHERE id = ANY(%s) ORDER BY id FOR SHARE", (fb_eds,))
            fb_mids = sorted({mid for _k, mid in match_links})
            conn.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (fb_mids,))
            res = conn.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   SELECT 'match'::core.entity_type, %s::core.provider, t.k, m.id, true
                   FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                   JOIN core.matches m ON m.id = t.i
                   JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                   WHERE m.archive_key IS NULL
                     AND cs.archive_key IS NULL
                     AND cs.cup_key IS NULL
                     AND m.source <> 'open_matchday'::core.provider
                     AND NOT (m.id = ANY(%s))
                     AND NOT EXISTS (SELECT 1 FROM core.archive_match_attestations a WHERE a.match_id = m.id)
                     AND NOT EXISTS (SELECT 1 FROM core.team_side_corrections tc WHERE tc.match_id = m.id)
                   ON CONFLICT DO NOTHING
                   RETURNING provider_key""",
                (provider, [p[0] for p in match_links], [p[1] for p in match_links], omd_ids),
            ).fetchall()
            confirmed_fb_keys = {r_k[0] for r_k in res}
            linked_cnt += len(confirmed_fb_keys)
            for ext_id in sorted(confirmed_fb_keys):
                htid, atid, r = fb_meta_by_ext[ext_id]
                if r.get("home_team_id"):
                    team_claims[r["home_team_id"]].add(htid)
                    vega_team_claims[htid].add(r["home_team_id"])
                if r.get("away_team_id"):
                    team_claims[r["away_team_id"]].add(atid)
                    vega_team_claims[atid].add(r["away_team_id"])

    # Filter team_claims strictly to unambiguous 1:1 non-PN-55 bindings (NEVER silently overwrite team_links!)
    reep_team_links: list[tuple[str, int, str, str]] = []
    plain_team_links: list[tuple[str, int]] = []
    for ext_tid, vtids in sorted(team_claims.items()):
        if len(vtids) != 1:
            continue
        vtid = next(iter(vtids))
        if len(vega_team_claims.get(vtid, ())) != 1 or vtid in pn55_teams:
            continue
        if reep_index is not None and ext_tid in stage0_team_reep_meta:
            t_rid, opta_tid = stage0_team_reep_meta[ext_tid]
            reep_team_links.append((ext_tid, vtid, t_rid, opta_tid))
        else:
            plain_team_links.append((ext_tid, vtid))

    if plain_team_links:
        with conn.transaction():
            safe_plain: list[tuple[str, int]] = []
            for ext_tid, vtid in sorted(plain_team_links, key=lambda x: x[1]):
                trow = conn.execute("SELECT merged_into FROM core.teams WHERE id = %s FOR UPDATE", (vtid,)).fetchone()
                if trow and trow[0] is None and not is_team_pn55_protected_live(conn, vtid):
                    safe_plain.append((ext_tid, vtid))
            if safe_plain:
                conn.execute(
                    """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                       SELECT 'team'::core.entity_type, %s::core.provider, t.k, t.i, true
                       FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                       ON CONFLICT DO NOTHING""",
                    (provider, [p[0] for p in safe_plain], [p[1] for p in safe_plain]),
                )

    if reep_index is not None and reep_team_links:
        for ext_tid, vtid, t_rid, opta_tid in reep_team_links:
            claim_reep_link(
                conn,
                entity_type="team",
                target_provider=provider,
                target_key=ext_tid,
                entity_id=vtid,
                reep_id=t_rid,
                release_stamp=reep_index.stamp,
                release_sha256=reep_index.release_sha256,
                direction="forward",
                anchor_tier="tier0a",
                anchor_provider="opta",
                anchor_key=opta_tid,
                check_pn55_team=True,
                record_discrepancy_review=False,
            )
    return linked_cnt


def _match_player_index(conn, match_ids: list[int]) -> dict[tuple[int, int], list[tuple[int, str, int | None]]]:
    idx: dict[tuple[int, int], list[tuple[int, str, int | None]]] = defaultdict(list)
    if not match_ids:
        return idx
    for mid, tid, pid, pname, shirt in conn.execute(
        """SELECT lp.match_id,
                  coalesce(t.merged_into, lp.team_id),
                  coalesce(p.merged_into, lp.player_id),
                  coalesce(pm.name, p.name),
                  lp.shirt_number
           FROM core.lineup_players lp
           JOIN core.players p ON p.id = lp.player_id
           LEFT JOIN core.players pm ON pm.id = p.merged_into
           LEFT JOIN core.teams t ON t.id = lp.team_id
           WHERE lp.match_id = ANY(%s)""",
        (match_ids,),
    ):
        if tid and pname:
            idx[(mid, tid)].append((pid, pname, shirt))
    return idx


def _resolve_match_player(
    idx,
    vmid: int,
    vtid: int | None,
    pname: str | None,
    shirt: int | None = None,
    *,
    exclude_pids: set[int] | None = None,
) -> int | None:
    if not vtid or not pname:
        return None
    cands = []
    for pid, vname, vshirt in idx.get((vmid, vtid), ()):
        if exclude_pids and pid in exclude_pids:
            continue
        same_shirt = shirt is not None and vshirt is not None and shirt == vshirt
        if _player_names_compatible(pname, vname, same_shirt=same_shirt):
            cands.append((2 if same_shirt else 1, pid))
    if not cands:
        return None
    cands.sort(reverse=True)
    if len(cands) == 1 or cands[0][0] > cands[1][0]:
        return cands[0][1]
    return None


def _external_match_map(conn, provider: str) -> dict[str, tuple[int, int, int | None, int | None]]:
    return {
        pkey: (mid, sid, htid, atid)
        for pkey, mid, sid, htid, atid in conn.execute(
            """SELECT p.provider_key, m.id, m.season_id,
                      coalesce(th.merged_into, m.home_team_id),
                      coalesce(ta.merged_into, m.away_team_id)
               FROM core.provider_ids p
               JOIN core.matches m ON m.id = p.entity_id
               LEFT JOIN core.teams th ON th.id = m.home_team_id
               LEFT JOIN core.teams ta ON ta.id = m.away_team_id
               WHERE p.entity_type='match' AND p.provider=%s AND p.is_current""",
            (provider,),
        )
    }


def load_fbref_asset(conn, asset_name: str, path: Path, *, reep_index=None) -> tuple[int, int]:
    pf = pq.ParquetFile(path)
    total_rows = 0
    written = 0

    if asset_name == "metadata.parquet":
        rows = []
        captain_obs: list[tuple[str, str, str]] = []  # (fbref_match_id, side, fbref_captain_id)
        for batch in pf.iter_batches(batch_size=BATCH_SIZE):
            cols = batch.to_pydict()
            n = batch.num_rows
            total_rows += n
            has_hs = "home_score" in cols or "home_goals" in cols
            hs_col = "home_score" if "home_score" in cols else ("home_goals" if "home_goals" in cols else None)
            as_col = "away_score" if "away_score" in cols else ("away_goals" if "away_goals" in cols else None)
            for i in range(n):
                ext_id = safe_str(cols["fbref_id"][i])
                mday = parse_date(cols["match_date"][i]) if "match_date" in cols else None
                lg = safe_str(cols["league"][i]) if "league" in cols else None
                sid = resolve_season_id(lg, safe_str(cols["season"][i]) if "season" in cols else None, mday)
                if not ext_id or sid is None:
                    continue
                rows.append({
                    "ext_id": ext_id,
                    "league": lg,
                    "season_id": sid,
                    "match_date": mday,
                    "home_team": safe_str(cols["home_team"][i]),
                    "away_team": safe_str(cols["away_team"][i]),
                    "home_team_id": safe_str(cols["home_team_id"][i]) if "home_team_id" in cols else None,
                    "away_team_id": safe_str(cols["away_team_id"][i]) if "away_team_id" in cols else None,
                    "home_score": safe_smallint(cols[hs_col][i]) if (has_hs and hs_col) else None,
                    "away_score": safe_smallint(cols[as_col][i]) if as_col else None,
                })
                if "home_captain_id" in cols:
                    hcap = safe_str(cols["home_captain_id"][i])
                    if hcap:
                        captain_obs.append((ext_id, "home", hcap))
                if "away_captain_id" in cols:
                    acap = safe_str(cols["away_captain_id"][i])
                    if acap:
                        captain_obs.append((ext_id, "away", acap))
        written = _match_external_fixtures(conn, "fbref", rows, reep_index=reep_index)

        # Side-strict Stage 0 FBref captain linking (PN-57 non-circularity + PN-61 captain/side ONLY + PN-55 protected!)
        if reep_index is not None and captain_obs:
            from .reep import claim_reep_link, load_pn55_protected_matches_and_teams, load_reep_created_keys

            pn55_mids, _ = load_pn55_protected_matches_and_teams(conn)
            reep_created_players = load_reep_created_keys(conn, "player")
            mmap_fb = _external_match_map(conn, "fbref")
            opta_pmap = _opta_player_map(conn)
            matched_mids = sorted({mmap_fb[fbid][0] for fbid, _s, _c in captain_obs if fbid in mmap_fb and mmap_fb[fbid][0] not in pn55_mids})
            if matched_mids:
                # R2-P0-2: Gate on independent PitchAPI lineup coverage (ops.family_state='ok' or non-opta provenance),
                # NOT excluding ops.family_provenance='opta' which load_lineups writes on PitchAPI matches during run_sync!
                # Reep-created Opta player keys are separately blocked below via reep_created_players (PN-57 non-circularity).
                captains = {
                    (r[0], r[1], r[2])
                    for r in conn.execute(
                        """SELECT lp.match_id,
                                  coalesce(t.merged_into, lp.team_id),
                                  coalesce(p.merged_into, lp.player_id)
                           FROM core.lineup_players lp
                           LEFT JOIN core.teams t ON t.id = lp.team_id
                           LEFT JOIN core.players p ON p.id = lp.player_id
                           WHERE lp.match_id = ANY(%s) AND lp.is_captain = true
                             AND (
                               EXISTS (
                                 SELECT 1 FROM ops.family_state fs
                                 WHERE fs.match_id = lp.match_id AND fs.family = 'lineups' AND fs.status = 'ok'
                               )
                               OR EXISTS (
                                 SELECT 1 FROM ops.family_provenance fp
                                 WHERE fp.match_id = lp.match_id AND fp.family = 'lineups' AND fp.provider <> 'opta'
                               )
                             )""",
                        (matched_mids,),
                    )
                }
                seen_caps: set[str] = set()
                for fbid, side, cap_id in captain_obs:
                    if cap_id in seen_caps or fbid not in mmap_fb:
                        continue
                    vmid, _sid, htid, atid = mmap_fb[fbid]
                    if vmid in pn55_mids:
                        continue
                    expected_tid = htid if side == "home" else atid
                    if not expected_tid:
                        continue
                    resolved = reep_index.resolve_1to1("player", "fbref", cap_id, "opta")
                    if not resolved:
                        continue
                    p_rid, opta_pid = resolved
                    # P0-3 / PN-57: Never allow a Reep-created Opta key to act as an anchor for another Reep jump!
                    if ("opta", opta_pid) in reep_created_players:
                        continue
                    vpid = opta_pmap.get(opta_pid)
                    if not vpid or (vmid, expected_tid, vpid) not in captains:
                        continue
                    seen_caps.add(cap_id)
                    claim_reep_link(
                        conn,
                        entity_type="player",
                        target_provider="fbref",
                        target_key=cap_id,
                        entity_id=vpid,
                        reep_id=p_rid,
                        release_stamp=reep_index.stamp,
                        release_sha256=reep_index.release_sha256,
                        direction="forward",
                        anchor_tier="tier0a",
                        anchor_provider="opta",
                        anchor_key=opta_pid,
                        record_discrepancy_review=False,
                    )
        return total_rows, written

    mmap = _external_match_map(conn, "fbref")
    if not mmap:
        return pf.metadata.num_rows, 0
    pidx = _match_player_index(conn, [v[0] for v in mmap.values()])

    if asset_name == "shots.parquet":
        team_names_by_id: dict[int, set[str]] = defaultdict(set)
        all_tids = sorted({t for _m, _s, h, a in mmap.values() for t in (h, a) if t})
        if all_tids:
            for tid, nm in conn.execute("SELECT id, name FROM core.teams WHERE id = ANY(%s)", (all_tids,)):
                if nm:
                    team_names_by_id[tid].add(nm)
            for tid, nm in conn.execute(
                "SELECT entity_id, name FROM core.entity_names WHERE entity_type='team' AND entity_id = ANY(%s)",
                (all_tids,),
            ):
                if nm:
                    team_names_by_id[tid].add(nm)

        by_match: dict[tuple[int, int], list[tuple]] = defaultdict(list)
        for batch in pf.iter_batches(batch_size=BATCH_SIZE):
            cols = batch.to_pydict()
            n = batch.num_rows
            total_rows += n
            team_col = "squad" if "squad" in cols else ("team" if "team" in cols else None)
            for i in range(n):
                fbid = safe_str(cols["fbref_id"][i])
                if not fbid or fbid not in mmap:
                    continue
                vmid, sid, htid, atid = mmap[fbid]
                pname = safe_str(cols["player"][i])
                # PN-61 / P2-1: When squad/team hint unambiguously names one side, resolve STRICTLY on that side!
                t_hint = safe_str(cols[team_col][i]) if team_col else None
                h_hint = bool(t_hint and htid and any(_names_compatible(t_hint, n_) for n_ in team_names_by_id.get(htid, ())))
                a_hint = bool(t_hint and atid and any(_names_compatible(t_hint, n_) for n_ in team_names_by_id.get(atid, ())))
                if h_hint and not a_hint:
                    vtid = htid
                    vpid = _resolve_match_player(pidx, vmid, htid, pname)
                elif a_hint and not h_hint:
                    vtid = atid
                    vpid = _resolve_match_player(pidx, vmid, atid, pname)
                else:
                    # No unambiguous team hint -> check BOTH sides and require unambiguous resolution (NEVER blindly pick home!)
                    hp = _resolve_match_player(pidx, vmid, htid, pname)
                    ap = _resolve_match_player(pidx, vmid, atid, pname)
                    if hp and not ap:
                        vpid, vtid = hp, htid
                    elif ap and not hp:
                        vpid, vtid = ap, atid
                    else:
                        vpid, vtid = None, None
                by_match[(sid, vmid)].append((
                    vtid, vpid, fbid,
                    safe_str(cols["minute"][i]) if "minute" in cols else None,
                    safe_real(cols["x_g"][i]) if "x_g" in cols else None,
                    safe_real(cols["p_sx_g"][i]) if "p_sx_g" in cols else None,
                    safe_str(cols["outcome"][i]) if "outcome" in cols else None,
                    safe_smallint(cols["distance"][i]) if "distance" in cols else None,
                    safe_str(cols["body_part"][i]) if "body_part" in cols else None,
                    safe_str(cols["notes"][i]) if "notes" in cols else None,
                    safe_str(cols["player_2"][i]) if "player_2" in cols else None,
                    safe_str(cols["event"][i]) if "event" in cols else None,
                    safe_str(cols["player_3"][i]) if "player_3" in cols else None,
                    safe_str(cols["event_2"][i]) if "event_2" in cols else None,
                ))
        items = list(by_match.items())
        for chunk_start in range(0, len(items), 1000):
            chunk = items[chunk_start:chunk_start + 1000]
            rows = []
            with conn.transaction():
                _bulk_delete_by_season_match(conn, "fbref_shots", [k for k, _ in chunk])
                for (sid, vmid), shots in chunk:
                    for no, s in enumerate(shots, start=1):
                        if no > 32767:
                            break
                        rows.append((sid, vmid, no, *s))
                written += _copy_upsert(
                    conn, "fbref_shots",
                    ["season_id", "match_id", "shot_no", "team_id", "player_id", "fbref_match_key",
                     "minute", "xg", "psxg", "outcome", "distance", "body_part", "notes",
                     "sca1_player_name", "sca1_event", "sca2_player_name", "sca2_event"],
                    rows,
                    ["season_id", "match_id", "shot_no"],
                )
        return total_rows, written

    # FBref player-match tables merged into core.fbref_player_match_stats
    fb_maps = {
        "summary.parquet": [
            ("pos", "pos", safe_str), ("min", "minutes", safe_smallint), ("gls", "goals", safe_smallint),
            ("ast", "assists", safe_smallint), ("sh", "shots", safe_smallint), ("so_t", "shots_on_target", safe_smallint),
            ("touches", "touches", safe_smallint), ("x_g", "xg", safe_real), ("npx_g", "npxg", safe_real),
            ("x_ag", "xag", safe_real), ("sca", "sca", safe_smallint), ("gca", "gca", safe_smallint),
            ("cmp", "passes_cmp", safe_smallint), ("att", "passes_att", safe_smallint),
            ("prg_p", "prg_p", safe_smallint), ("carries", "carries", safe_smallint), ("prg_c", "prg_c", safe_smallint),
        ],
        "passing.parquet": [
            ("tot_dist", "tot_pass_dist", safe_int), ("prg_dist", "prg_pass_dist", safe_int),
            ("cmp_2", "short_cmp", safe_smallint), ("att_2", "short_att", safe_smallint),
            ("cmp_3", "medium_cmp", safe_smallint), ("att_3", "medium_att", safe_smallint),
            ("cmp_4", "long_cmp", safe_smallint), ("att_4", "long_att", safe_smallint),
            ("x_a", "xa", safe_real), ("kp", "key_passes", safe_smallint),
            ("x1_3", "passes_into_final_third", safe_smallint), ("ppa", "passes_into_penalty_area", safe_smallint),
            ("crs_pa", "crosses_into_penalty_area", safe_smallint), ("prg_p", "prg_p", safe_smallint),
        ],
        "defense.parquet": [
            ("tkl", "tackles", safe_smallint), ("tkl_w", "tackles_won", safe_smallint),
            ("def_3rd", "tackles_def_3rd", safe_smallint), ("mid_3rd", "tackles_mid_3rd", safe_smallint),
            ("att_3rd", "tackles_att_3rd", safe_smallint), ("blocks", "blocks", safe_smallint),
            ("sh", "blocked_shots", safe_smallint), ("pass", "blocked_passes", safe_smallint),
            ("int", "interceptions", safe_smallint), ("clr", "clearances", safe_smallint), ("err", "errors", safe_smallint),
        ],
        "possession.parquet": [
            ("touches", "touches", safe_smallint), ("att", "take_ons_att", safe_smallint),
            ("succ", "take_ons_succ", safe_smallint), ("carries", "carries", safe_smallint),
            ("tot_dist", "tot_carry_dist", safe_int), ("prg_dist", "prg_carry_dist", safe_int),
            ("prg_c", "prg_c", safe_smallint), ("x1_3", "carries_into_final_third", safe_smallint),
            ("cpa", "carries_into_penalty_area", safe_smallint), ("mis", "miscontrols", safe_smallint),
            ("dis", "dispossessed", safe_smallint), ("rec", "passes_received", safe_smallint), ("prg_r", "prg_r", safe_smallint),
        ],
        "misc.parquet": [
            ("recov", "ball_recoveries", safe_smallint), ("won", "aerials_won", safe_smallint), ("lost", "aerials_lost", safe_smallint),
        ],
        "keeper.parquet": [
            ("so_ta", "gk_sota", safe_smallint), ("ga", "gk_ga", safe_smallint), ("saves", "gk_saves", safe_smallint),
            ("p_sx_g", "gk_psxg", safe_real), ("opp", "gk_crosses_faced", safe_smallint),
            ("stp", "gk_crosses_stopped", safe_smallint), ("number_opa", "gk_opa", safe_smallint),
            ("avg_dist", "gk_avg_dist", safe_real),
        ],
    }
    col_map = fb_maps.get(asset_name)
    if not col_map:
        return pf.metadata.num_rows, 0

    for batch in pf.iter_batches(batch_size=BATCH_SIZE):
        cols = batch.to_pydict()
        n = batch.num_rows
        total_rows += n
        rows = []
        for i in range(n):
            fbid = safe_str(cols["fbref_id"][i])
            if not fbid or fbid not in mmap:
                continue
            vmid, sid, htid, atid = mmap[fbid]
            is_home = bool(cols["is_home"][i]) if "is_home" in cols and cols["is_home"][i] is not None else True
            vtid = htid if is_home else atid
            shirt = safe_smallint(cols["number"][i]) if "number" in cols else None
            vpid = _resolve_match_player(pidx, vmid, vtid, safe_str(cols["player"][i]), shirt)
            if not vpid:
                continue
            vals = [fn(cols[sc][i]) if sc in cols else None for sc, _, fn in col_map]
            rows.append((sid, vmid, vtid, vpid, fbid, *vals))
        if rows:
            with conn.transaction():
                written += _copy_upsert(
                    conn, "fbref_player_match_stats",
                    ["season_id", "match_id", "team_id", "player_id", "fbref_match_key", *(tc for _, tc, _ in col_map)],
                    rows,
                    ["season_id", "match_id", "player_id"],
                    coalesce_update=True,
                )
    return total_rows, written


def load_understat_asset(conn, asset_name: str, path: Path, *, reep_index=None) -> tuple[int, int]:
    pf = pq.ParquetFile(path)
    total_rows = 0
    written = 0

    if asset_name == "understat_metadata.parquet":
        meta_rows = []
        stat_by_ext = {}
        for batch in pf.iter_batches(batch_size=BATCH_SIZE):
            cols = batch.to_pydict()
            n = batch.num_rows
            total_rows += n
            hs_col = "home_score" if "home_score" in cols else ("home_goals" if "home_goals" in cols else None)
            as_col = "away_score" if "away_score" in cols else ("away_goals" if "away_goals" in cols else None)
            for i in range(n):
                usid = safe_str(cols["understat_id"][i])
                mday = parse_date(cols["match_date"][i]) if "match_date" in cols else None
                lg = safe_str(cols["league"][i]) if "league" in cols else None
                sid = resolve_season_id(lg, safe_str(cols["season"][i]) if "season" in cols else None, mday)
                if not usid or sid is None:
                    continue
                meta_rows.append({
                    "ext_id": usid,
                    "league": lg,
                    "season_id": sid,
                    "match_date": mday,
                    "home_team": safe_str(cols["home_team"][i]),
                    "away_team": safe_str(cols["away_team"][i]),
                    "home_team_id": safe_str(cols["home_team_id"][i]) if "home_team_id" in cols else None,
                    "away_team_id": safe_str(cols["away_team_id"][i]) if "away_team_id" in cols else None,
                    "home_score": safe_smallint(cols[hs_col][i]) if hs_col else None,
                    "away_score": safe_smallint(cols[as_col][i]) if as_col else None,
                })
                stat_by_ext[usid] = (
                    safe_real(cols["home_xg"][i]) if "home_xg" in cols else None,
                    safe_real(cols["away_xg"][i]) if "away_xg" in cols else None,
                    safe_smallint(cols["home_shots"][i]) if "home_shots" in cols else None,
                    safe_smallint(cols["away_shots"][i]) if "away_shots" in cols else None,
                    safe_smallint(cols["home_shots_on_target"][i]) if "home_shots_on_target" in cols else None,
                    safe_smallint(cols["away_shots_on_target"][i]) if "away_shots_on_target" in cols else None,
                    safe_smallint(cols["home_deep"][i]) if "home_deep" in cols else None,
                    safe_smallint(cols["away_deep"][i]) if "away_deep" in cols else None,
                    safe_real(cols["home_ppda"][i]) if "home_ppda" in cols else None,
                    safe_real(cols["away_ppda"][i]) if "away_ppda" in cols else None,
                )
        _match_external_fixtures(conn, "understat", meta_rows, reep_index=reep_index)
        mmap = _external_match_map(conn, "understat")
        rows = [(sid, vmid, usid, *vals) for usid, vals in stat_by_ext.items() if usid in mmap for vmid, sid, _, _ in [mmap[usid]]]
        with conn.transaction():
            written = _copy_upsert(
                conn, "understat_match_stats",
                ["season_id", "match_id", "understat_match_key", "home_xg", "away_xg", "home_shots", "away_shots",
                 "home_shots_on_target", "away_shots_on_target", "home_deep", "away_deep", "home_ppda", "away_ppda"],
                rows,
                ["season_id", "match_id"],
            )
        return total_rows, written

    mmap = _external_match_map(conn, "understat")
    if not mmap:
        return pf.metadata.num_rows, 0
    matched_mids = [v[0] for v in mmap.values()]
    pidx = _match_player_index(conn, matched_mids)

    if asset_name == "understat_roster.parquet":
        from .reep import claim_reep_link, load_quarantined_reep_keys, load_reep_created_keys

        opta_pmap = _opta_player_map(conn) if reep_index is not None else {}
        reep_created_players = load_reep_created_keys(conn, "player") if reep_index is not None else set()
        q_us_players = load_quarantined_reep_keys(conn, "player", "understat")
        existing_us_pmap = {
            r[0]: r[1]
            for r in conn.execute(
                """SELECT pi.provider_key, coalesce(p.merged_into, pi.entity_id)
                   FROM core.provider_ids pi
                   LEFT JOIN core.players p ON p.id = pi.entity_id
                   WHERE pi.entity_type = 'player' AND pi.provider = 'understat' AND pi.is_current"""
            )
            if r[0] not in q_us_players
        }
        # Verified lineup presence per (vmid, vtid):
        # R2-P0-2: Gate pitch_lineup_pids_by_mt on independent PitchAPI lineup coverage (family_state='ok' or non-opta provenance),
        # NOT excluding ops.family_provenance='opta' written by load_lineups during standard run_sync!
        pitch_lineup_pids_by_mt: dict[tuple[int, int], set[int]] = defaultdict(set)
        lineup_pids_by_mt: dict[tuple[int, int], set[int]] = defaultdict(set)
        for mid, tid, pid in conn.execute(
            """SELECT lp.match_id,
                      coalesce(t.merged_into, lp.team_id),
                      coalesce(p.merged_into, lp.player_id)
               FROM core.lineup_players lp
               LEFT JOIN core.teams t ON t.id = lp.team_id
               LEFT JOIN core.players p ON p.id = lp.player_id
               WHERE lp.match_id = ANY(%s)
                 AND (
                   EXISTS (
                     SELECT 1 FROM ops.family_state fs
                     WHERE fs.match_id = lp.match_id AND fs.family = 'lineups' AND fs.status = 'ok'
                   )
                   OR EXISTS (
                     SELECT 1 FROM ops.family_provenance fp
                     WHERE fp.match_id = lp.match_id AND fp.family = 'lineups' AND fp.provider <> 'opta'
                   )
                 )""",
            (matched_mids,),
        ):
            if tid:
                pitch_lineup_pids_by_mt[(mid, tid)].add(pid)
                lineup_pids_by_mt[(mid, tid)].add(pid)
        for (vmid, vtid), entries in pidx.items():
            for pid, _nm, _sh in entries:
                lineup_pids_by_mt[(vmid, vtid)].add(pid)
        for mid, tid, pid in conn.execute(
            """SELECT o.match_id,
                      coalesce(t.merged_into, o.team_id),
                      coalesce(p.merged_into, o.player_id)
               FROM core.opta_lineup_details o
               LEFT JOIN core.teams t ON t.id = o.team_id
               LEFT JOIN core.players p ON p.id = o.player_id
               WHERE o.match_id = ANY(%s)""",
            (matched_mids,),
        ):
            if tid:
                lineup_pids_by_mt[(mid, tid)].add(pid)

        claimed_us_player_keys: set[str] = set(existing_us_pmap.keys())

        for batch in pf.iter_batches(batch_size=BATCH_SIZE):
            cols = batch.to_pydict()
            n = batch.num_rows
            total_rows += n

            # Group batch rows by (sid, vmid, vtid) for two-phase resolution:
            # Phase 1: Stage 0 Reep / existing understat player_id (lineup-verified!)
            # Phase 2: Non-greedy name fallback with bridged vega_pids REMOVED from the per-(vmid, vtid) pool (PN-61 / Fable P1 #6)!
            grouped: dict[tuple[int, int, int], list[tuple[int, str, str | None, str | None]]] = defaultdict(list)
            for i in range(n):
                usid = safe_str(cols["understat_id"][i])
                if not usid or usid not in mmap:
                    continue
                vmid, sid, htid, atid = mmap[usid]
                is_home = bool(cols["is_home"][i]) if "is_home" in cols and cols["is_home"][i] is not None else (safe_str(cols["h_a"][i]) == "h")
                vtid = htid if is_home else atid
                if not vtid:
                    continue
                us_pid = safe_str(cols["player_id"][i]) if "player_id" in cols else None
                pname = safe_str(cols["player"][i]) if "player" in cols else None
                grouped[(sid, vmid, vtid)].append((i, usid, us_pid, pname))

            rows = []
            reep_player_claims: list[tuple[str, int, str, str, str | None]] = []

            for (sid, vmid, vtid), items_mt in grouped.items():
                valid_lineup = lineup_pids_by_mt.get((vmid, vtid), set())
                pitch_lineup = pitch_lineup_pids_by_mt.get((vmid, vtid), set())
                bridged_by_idx: dict[int, int] = {}
                bridged_vpid_counts: Counter = Counter()
                bridged_meta: dict[int, tuple[str, int, str, str, str | None]] = {}

                # Phase 1: Deterministic existing understat key OR Reep Stage 0 bridge (lineup-verified, non-circular!)
                for idx_row, _usid, us_pid, pname in items_mt:
                    if not us_pid:
                        continue
                    vpid = existing_us_pmap.get(us_pid)
                    if vpid is not None and vpid in valid_lineup:
                        bridged_by_idx[idx_row] = vpid
                        bridged_vpid_counts[vpid] += 1
                        continue
                    if reep_index is not None and us_pid not in q_us_players:
                        resolved = reep_index.resolve_1to1("player", "understat", us_pid, "opta")
                        if resolved is not None:
                            p_rid, opta_pid = resolved
                            # P0-3 / PN-57: NEVER allow a Reep-created Opta key to act as an anchor for another Reep jump!
                            if ("opta", opta_pid) in reep_created_players:
                                continue
                            vpid = opta_pmap.get(opta_pid)
                            if vpid is not None and vpid in pitch_lineup:
                                bridged_by_idx[idx_row] = vpid
                                bridged_vpid_counts[vpid] += 1
                                bridged_meta[idx_row] = (us_pid, vpid, p_rid, opta_pid, pname)

                # Exclude ALL Phase-1 touched vega_pids (including 2-to-1 conflicted ones, P2-2!) from Phase 2 name fallback!
                excluded_pool: set[int] = set(bridged_vpid_counts.keys())
                resolved_by_idx: dict[int, int] = {}
                for idx_row, vpid in bridged_by_idx.items():
                    if bridged_vpid_counts[vpid] == 1:
                        resolved_by_idx[idx_row] = vpid
                        meta = bridged_meta.get(idx_row)
                        if meta is not None and meta[0] not in claimed_us_player_keys:
                            reep_player_claims.append(meta)
                            claimed_us_player_keys.add(meta[0])

                # Phase 2: Non-greedy name fallback on unbridged rows with bridged vega_pids REMOVED from pool!
                fb_resolved: dict[int, int] = {}
                fb_counts: Counter = Counter()
                for idx_row, _usid, _us_pid, pname in items_mt:
                    if idx_row in resolved_by_idx:
                        continue
                    vpid = _resolve_match_player(pidx, vmid, vtid, pname, exclude_pids=excluded_pool)
                    if vpid is not None:
                        fb_resolved[idx_row] = vpid
                        fb_counts[vpid] += 1
                for idx_row, vpid in fb_resolved.items():
                    if fb_counts[vpid] == 1:
                        resolved_by_idx[idx_row] = vpid

                for idx_row, usid, us_pid, _pname in items_mt:
                    vpid = resolved_by_idx.get(idx_row)
                    if not vpid:
                        continue
                    rows.append((
                        sid, vmid, vtid, vpid, usid,
                        us_pid,
                        safe_str(cols["position"][idx_row]) if "position" in cols else None,
                        safe_smallint(cols["time"][idx_row]) if "time" in cols else None,
                        safe_smallint(cols["goals"][idx_row]) if "goals" in cols else None,
                        safe_smallint(cols["own_goals"][idx_row]) if "own_goals" in cols else None,
                        safe_smallint(cols["assists"][idx_row]) if "assists" in cols else None,
                        safe_smallint(cols["shots"][idx_row]) if "shots" in cols else None,
                        safe_smallint(cols["key_passes"][idx_row]) if "key_passes" in cols else None,
                        safe_real(cols["x_g"][idx_row]) if "x_g" in cols else None,
                        safe_real(cols["x_a"][idx_row]) if "x_a" in cols else None,
                        safe_real(cols["x_g_chain"][idx_row]) if "x_g_chain" in cols else None,
                        safe_real(cols["x_g_buildup"][idx_row]) if "x_g_buildup" in cols else None,
                        safe_smallint(cols["yellow_card"][idx_row]) if "yellow_card" in cols else None,
                        safe_smallint(cols["red_card"][idx_row]) if "red_card" in cols else None,
                    ))

            if reep_index is not None and reep_player_claims:
                for us_pid, vpid, p_rid, opta_pid, pname in reep_player_claims:
                    claim = claim_reep_link(
                        conn,
                        entity_type="player",
                        target_provider="understat",
                        target_key=us_pid,
                        entity_id=vpid,
                        reep_id=p_rid,
                        release_stamp=reep_index.stamp,
                        release_sha256=reep_index.release_sha256,
                        direction="forward",
                        anchor_tier="tier0a",
                        anchor_provider="opta",
                        anchor_key=opta_pid,
                        entity_name=pname,
                        record_discrepancy_review=False,
                    )
                    if claim.claimed:
                        existing_us_pmap[us_pid] = vpid

            if rows:
                with conn.transaction():
                    written += _copy_upsert(
                        conn, "understat_player_match_stats",
                        ["season_id", "match_id", "team_id", "player_id", "understat_match_key", "understat_player_id",
                         "position", "minutes", "goals", "own_goals", "assists", "shots", "key_passes",
                         "xg", "xa", "xg_chain", "xg_buildup", "yellow_card", "red_card"],
                        rows,
                        ["season_id", "match_id", "player_id"],
                    )
        return total_rows, written

    if asset_name == "understat_shots.parquet":
        # PN-61: Consume verified roster mapping from core.understat_player_match_stats FIRST!
        roster_by_uspid: dict[tuple[int, int, str], int] = {}
        roster_pids_with_uspid: dict[tuple[int, int], set[int]] = defaultdict(set)
        roster_idx: dict[tuple[int, int], list[tuple[int, str, int | None]]] = defaultdict(list)
        for mid, tid, pid, us_pid, pname in conn.execute(
            """SELECT u.match_id,
                      coalesce(t.merged_into, u.team_id),
                      coalesce(p.merged_into, u.player_id),
                      u.understat_player_id,
                      coalesce(pm.name, p.name)
               FROM core.understat_player_match_stats u
               JOIN core.players p ON p.id = u.player_id
               LEFT JOIN core.players pm ON pm.id = p.merged_into
               LEFT JOIN core.teams t ON t.id = u.team_id
               WHERE u.match_id = ANY(%s)""",
            (matched_mids,),
        ):
            if tid:
                if us_pid:
                    roster_by_uspid[(mid, tid, us_pid)] = pid
                    roster_pids_with_uspid[(mid, tid)].add(pid)
                if pname:
                    roster_idx[(mid, tid)].append((pid, pname, None))

        by_match: dict[tuple[int, int], list[tuple]] = defaultdict(list)
        for batch in pf.iter_batches(batch_size=BATCH_SIZE):
            cols = batch.to_pydict()
            n = batch.num_rows
            total_rows += n
            has_pid = "player_id" in cols
            for i in range(n):
                usid = safe_str(cols["understat_id"][i])
                if not usid or usid not in mmap:
                    continue
                vmid, sid, htid, atid = mmap[usid]
                is_home = bool(cols["is_home"][i]) if "is_home" in cols and cols["is_home"][i] is not None else (safe_str(cols["h_a"][i]) == "h")
                vtid = htid if is_home else atid
                us_pid = safe_str(cols["player_id"][i]) if has_pid else None
                pname = safe_str(cols["player"][i]) if "player" in cols else None
                vpid = None
                if vtid and us_pid:
                    vpid = roster_by_uspid.get((vmid, vtid, us_pid))
                excl_claimed = roster_pids_with_uspid.get((vmid, vtid)) if (us_pid and vtid) else None
                if vpid is None and vtid and (vmid, vtid) in roster_idx:
                    vpid = _resolve_match_player(roster_idx, vmid, vtid, pname, exclude_pids=excl_claimed)
                if vpid is None:
                    vpid = _resolve_match_player(pidx, vmid, vtid, pname, exclude_pids=excl_claimed)
                by_match[(sid, vmid)].append((
                    vtid, vpid,
                    safe_str(cols["id"][i]) if "id" in cols else None,
                    safe_smallint(cols["minute"][i]) if "minute" in cols else None,
                    safe_real(cols["x"][i]) if "x" in cols else None,
                    safe_real(cols["y"][i]) if "y" in cols else None,
                    safe_real(cols["x_g"][i]) if "x_g" in cols else None,
                    safe_str(cols["result"][i]) if "result" in cols else None,
                    safe_str(cols["situation"][i]) if "situation" in cols else None,
                    safe_str(cols["shot_type"][i]) if "shot_type" in cols else None,
                    safe_str(cols["last_action"][i]) if "last_action" in cols else None,
                    safe_str(cols["player_assisted"][i]) if "player_assisted" in cols else None,
                ))
        items = list(by_match.items())
        for chunk_start in range(0, len(items), 1000):
            chunk = items[chunk_start:chunk_start + 1000]
            rows = []
            with conn.transaction():
                _bulk_delete_by_season_match(conn, "understat_shots", [k for k, _ in chunk])
                for (sid, vmid), shots in chunk:
                    for no, s in enumerate(shots, start=1):
                        if no > 32767:
                            break
                        rows.append((sid, vmid, no, *s))
                written += _copy_upsert(
                    conn, "understat_shots",
                    ["season_id", "match_id", "shot_no", "team_id", "player_id", "understat_shot_id",
                     "minute", "x", "y", "xg", "result", "situation", "shot_type", "last_action", "assist_player_name"],
                    rows,
                    ["season_id", "match_id", "shot_no"],
                )
        return total_rows, written

    return 0, 0


def repair_opta_events(
    conn,
    opta_events_path: Path | None = None,
    *,
    scratch_dir: Path | None = None,
    dry_run: bool = False,
) -> dict:
    """Idempotent, chunked, locked backfill for Opta-owned core.match_events (PN-94).

    Repairs legacy rows affected by:
      1. Inverted substitutions (player_id=player_off_id, related_player_id=player_on_id);
      2. Goal assist_player_id leaked into related_player_id (must be NULL on non-substitutions);
      3. Opta "second_yellow" misclassified as "yellow_card" (must be "second_yellow");
      4. Broken period mapping (NULL minute -> NULL; ET >90' on ET matches -> "extra_time").

    Strictly skips any match whose 'events' family is owned by a non-Opta provider (e.g. PitchAPI).
    Only rewrites and bumps core.matches.revision + ops.resource_versions on matches whose
    canonical event tuples actually differ (100% idempotent on repeat runs).
    """
    import shutil
    import tempfile

    from .catalog import classify_asset, discover_github_assets
    from .sync import _materialize_ephemeral

    summary: dict = {
        "status": "ok",
        "dry_run": bool(dry_run),
        "matches_scanned": 0,
        "matches_needing_repair": 0,
        "matches_repaired": 0,
        "rows_written": 0,
        "skipped_non_opta": 0,
    }
    got_lock = False
    ephemeral_scratch: Path | None = None
    temp_cleanup: list[Path] = []
    try:
        if not dry_run:
            got_lock = bool(
                conn.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0]
            )
            if not got_lock:
                summary["status"] = "skipped_locked"
                return summary

        if opta_events_path is None:
            sc_dir = Path(scratch_dir) if scratch_dir else None
            if sc_dir is None:
                ephemeral_scratch = Path(tempfile.mkdtemp(prefix="vega_opta_ev_"))
                sc_dir = ephemeral_scratch
            cand = sc_dir / "opta_events.parquet"
            if cand.exists():
                ev_path = cand
            else:
                token = os.environ.get("GITHUB_TOKEN")
                assets = discover_github_assets(token=token, releases=("opta-latest",))
                target = next((a for a in assets if classify_asset(a["release_tag"], a["name"]) == "opta_events"), None)
                if target is None:
                    summary["status"] = "missing_asset"
                    return summary
                mat = _materialize_ephemeral(target, sc_dir, token=token)
                ev_path, is_temp = mat[0], mat[1]
                if is_temp and ephemeral_scratch is None:
                    temp_cleanup.append(ev_path)
        else:
            ev_path = Path(opta_events_path)
            if not ev_path.exists():
                summary["status"] = "missing_asset"
                return summary

        # Load Opta-owned current match mappings + ET flag + edition id.
        # Strict ownership guard:
        #   - Never touch matches where events family provenance belongs to a non-Opta provider;
        #   - Never touch attested archive matches (core.archive_match_attestations);
        #   - Without explicit ops.family_provenance(family='events', provider='opta'), require
        #     m.source = 'opta' AND ZERO PitchAPI provider_ids (current OR retired — PN-87 R2-P1-8b).
        total_opta_current = int(
            conn.execute(
                """SELECT count(*) FROM core.provider_ids pi
                   WHERE pi.entity_type = 'match' AND pi.provider = 'opta' AND pi.is_current"""
            ).fetchone()[0]
        )
        opta_matches: dict[str, tuple[int, int, int | None, bool]] = {}
        for omid, vmid, sid, ed_id, has_et in conn.execute(
            """SELECT pi.provider_key, m.id, m.season_id, m.competition_season_id,
                      (m.home_score_et IS NOT NULL OR m.away_score_et IS NOT NULL
                       OR m.home_penalty_score IS NOT NULL OR m.away_penalty_score IS NOT NULL)
               FROM core.provider_ids pi
               JOIN core.matches m ON m.id = pi.entity_id
               WHERE pi.entity_type = 'match' AND pi.provider = 'opta' AND pi.is_current
                 AND NOT EXISTS (
                   SELECT 1 FROM ops.family_provenance fp
                   WHERE fp.match_id = m.id AND fp.family = 'events' AND fp.provider <> 'opta'
                 )
                 AND NOT EXISTS (
                   SELECT 1 FROM core.archive_match_attestations ama
                   WHERE ama.match_id = m.id
                 )
                 AND (
                   EXISTS (
                     SELECT 1 FROM ops.family_provenance fp
                     WHERE fp.match_id = m.id AND fp.family = 'events' AND fp.provider = 'opta'
                   )
                   OR (
                     m.source = 'opta'
                     AND NOT EXISTS (
                       SELECT 1 FROM core.provider_ids pa
                       WHERE pa.entity_type = 'match' AND pa.provider = 'pitchapi'
                         AND pa.entity_id = m.id
                     )
                   )
                 )"""
        ).fetchall():
            opta_matches[str(omid)] = (int(vmid), int(sid), int(ed_id) if ed_id is not None else None, bool(has_et))

        summary["skipped_non_opta"] += max(0, total_opta_current - len(opta_matches))
        if not opta_matches:
            return summary

        team_map = _opta_team_map(conn)
        player_map = _opta_player_map(conn)

        pf = pq.ParquetFile(ev_path)
        schema_names = set(pf.schema_arrow.names)
        req_cols = {"match_id", "event_type", "minute", "second", "team_id", "player_id", "player_off_id", "player_on_id"}
        missing_cols = sorted(req_cols - schema_names)
        if missing_cols:
            raise ValueError(f"MISSING_REQUIRED_COLUMNS: opta_events missing {missing_cols}")
        has_ev_id = "event_id" in schema_names
        want_cols = [
            "match_id", "event_type", "minute", "second", "team_id",
            "player_id", "player_off_id", "player_on_id",
        ] + (["event_id"] if has_ev_id else [])

        def _ev_sort_key(x: tuple) -> tuple:
            return (
                x[0], x[1], _opt_str(x[3]), _opt_str(x[10]),
                _opt_num(x[2]), _opt_num(x[4]), _opt_str(x[5]),
                _opt_num(x[6]), _opt_num(x[7]), bool(x[8]), bool(x[9]),
            )

        # Bound peak RAM on 4 GiB Fargate by partitioning large backfills into waves of <= 30,000 matches
        # ordered by (season_id, match_id) so each 500-match chunk also prunes core.match_events partitions!
        ordered_omids = sorted(opta_matches.keys(), key=lambda k: (opta_matches[k][1], opta_matches[k][0], k))
        wave_size = 30_000
        for wave_start in range(0, len(ordered_omids), wave_size):
            wave_omids = ordered_omids[wave_start:wave_start + wave_size]
            wave_map = {k: opta_matches[k] for k in wave_omids}

            by_match: dict[tuple[int, int, str, int | None], list[tuple]] = defaultdict(list)
            for batch in pf.iter_batches(batch_size=BATCH_SIZE, columns=want_cols):
                cols = batch.to_pydict()
                n = batch.num_rows
                for i in range(n):
                    omid = safe_str(cols["match_id"][i])
                    if not omid or omid not in wave_map:
                        continue
                    vmid, sid, ed_id, has_et = wave_map[omid]
                    ev_type, is_og, is_pen = _map_event_type(safe_str(cols["event_type"][i]))
                    if not ev_type:
                        continue
                    ev_id = safe_str(cols["event_id"][i]) if has_ev_id else None
                    minute = safe_smallint(cols["minute"][i])
                    second = safe_smallint(cols["second"][i]) or 0
                    vtid = team_map.get(safe_str(cols["team_id"][i]) or "")
                    if ev_type == "substitution":
                        pid = player_map.get(safe_str(cols["player_off_id"][i]) or "")
                        rel = player_map.get(safe_str(cols["player_on_id"][i]) or "")
                    else:
                        pid = player_map.get(safe_str(cols["player_id"][i]) or "")
                        rel = None
                    period = infer_opta_shot_period(minute, has_et=has_et)
                    by_match[(sid, vmid, omid, ed_id)].append(
                        (minute if minute is not None else -1, second, vtid, ev_type, minute, period, pid, rel, is_og, is_pen, ev_id)
                    )

            wave_keys = sorted(by_match.keys(), key=lambda k: (k[0], k[1], k[2]))
            summary["matches_scanned"] += len(wave_keys)

            for chunk_start in range(0, len(wave_keys), 500):
                chunk_keys = wave_keys[chunk_start:chunk_start + 500]
                chunk_sids = sorted({k[0] for k in chunk_keys})
                chunk_mids = sorted({k[1] for k in chunk_keys})
                existing_by_sm: dict[tuple[int, int], list[tuple]] = defaultdict(list)
                for r in conn.execute(
                    """SELECT season_id, match_id, seq, team_id, event_type::text, minute, period::text,
                              player_id, related_player_id, coalesce(is_own_goal, false), coalesce(is_penalty, false)
                       FROM core.match_events
                       WHERE season_id = ANY(%s) AND match_id = ANY(%s)
                       ORDER BY season_id, match_id, seq""",
                    (chunk_sids, chunk_mids),
                ).fetchall():
                    existing_by_sm[(int(r[0]), int(r[1]))].append(
                        (r[3], r[4], r[5], r[6], r[7], r[8], bool(r[9]), bool(r[10]))
                    )

                diff_entries: list[tuple[int, int, str, int | None, list[tuple], set[int]]] = []
                for key in chunk_keys:
                    sid, vmid, omid, ed_id = key
                    raw_evs = by_match.pop(key)
                    evs_sorted = sorted(raw_evs, key=_ev_sort_key)[:32767]
                    want_sig = [
                        (vtid, ev_type, minute, period, pid, rel, bool(is_og), bool(is_pen))
                        for _, _, vtid, ev_type, minute, period, pid, rel, is_og, is_pen, _eid in evs_sorted
                    ]
                    cur_sig = existing_by_sm.get((sid, vmid), [])
                    if want_sig != cur_sig:
                        old_pids: set[int] = set()
                        for _vt, _et, _mn, _pr, opid, orel, _og, _pn in cur_sig:
                            if opid is not None:
                                old_pids.add(int(opid))
                            if orel is not None:
                                old_pids.add(int(orel))
                        diff_entries.append((sid, vmid, omid, ed_id, evs_sorted, old_pids))

                if not diff_entries:
                    continue
                summary["matches_needing_repair"] += len(diff_entries)
                if dry_run:
                    continue

                def _apply_chunk(_diff=diff_entries):
                    lock_mids = sorted({m for _s, m, _o, _ed, _evs, _op in _diff})
                    rows_to_ins = []
                    repaired_sm: list[tuple[int, int]] = []
                    ver_pairs: set[tuple[str, int]] = set()
                    conn.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (lock_mids,))
                    live_ok = {
                        (str(r[0]), int(r[1]))
                        for r in conn.execute(
                            """SELECT pi.provider_key, pi.entity_id
                               FROM core.provider_ids pi
                               JOIN core.matches m ON m.id = pi.entity_id
                               WHERE pi.entity_type = 'match' AND pi.provider = 'opta'
                                 AND pi.is_current AND pi.entity_id = ANY(%s)
                                 AND NOT EXISTS (
                                   SELECT 1 FROM ops.family_provenance fp
                                   WHERE fp.match_id = pi.entity_id AND fp.family = 'events' AND fp.provider <> 'opta'
                                 )
                                 AND NOT EXISTS (
                                   SELECT 1 FROM core.archive_match_attestations ama
                                   WHERE ama.match_id = pi.entity_id
                                 )
                                 AND (
                                   EXISTS (
                                     SELECT 1 FROM ops.family_provenance fp
                                     WHERE fp.match_id = pi.entity_id AND fp.family = 'events' AND fp.provider = 'opta'
                                   )
                                   OR (
                                     m.source = 'opta'
                                     AND NOT EXISTS (
                                       SELECT 1 FROM core.provider_ids pa
                                       WHERE pa.entity_type = 'match' AND pa.provider = 'pitchapi'
                                         AND pa.entity_id = pi.entity_id
                                     )
                                   )
                                 )""",
                            (lock_mids,),
                        ).fetchall()
                    }
                    repaired_mids: list[int] = []
                    skipped_live = 0
                    for sid, vmid, omid, ed_id, evs_sorted, old_pids in _diff:
                        if (omid, vmid) not in live_ok:
                            skipped_live += 1
                            continue
                        repaired_sm.append((sid, vmid))
                        repaired_mids.append(vmid)
                        ver_pairs.add(("match", vmid))
                        if ed_id is not None:
                            ver_pairs.add(("competition_season", ed_id))
                        for opid in old_pids:
                            ver_pairs.add(("player", opid))
                        for seq, (_, _, vtid, ev_type, minute, period, pid, rel, is_og, is_pen, _eid) in enumerate(evs_sorted, start=1):
                            if pid is not None:
                                ver_pairs.add(("player", int(pid)))
                            if rel is not None:
                                ver_pairs.add(("player", int(rel)))
                            rows_to_ins.append((sid, vmid, vtid, seq, ev_type, minute, period, pid, rel, is_og, is_pen))
                    if repaired_sm:
                        _mark_family_opta(conn, {(vmid, sid) for sid, vmid in repaired_sm}, ("events",))
                        _bulk_delete_by_season_match(conn, "match_events", repaired_sm)
                        w_cnt = _copy_upsert(
                            conn, "match_events",
                            ["season_id", "match_id", "team_id", "seq", "event_type", "minute", "period",
                             "player_id", "related_player_id", "is_own_goal", "is_penalty"],
                            rows_to_ins,
                            ["season_id", "match_id", "seq"],
                            return_rowcount=True,
                        )
                        conn.execute(
                            "UPDATE core.matches SET revision = revision + 1, updated_at = now() WHERE id = ANY(%s)",
                            (sorted(repaired_mids),),
                        )
                        if ver_pairs:
                            vp_sorted = sorted(ver_pairs | {("home", 1)})
                            conn.execute(
                                """INSERT INTO ops.resource_versions(resource_kind, resource_id)
                                   SELECT k::ops.resource_kind, i FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                                   ON CONFLICT (resource_kind, resource_id) DO UPDATE
                                   SET version = ops.resource_versions.version + 1, updated_at = now()""",
                                ([k for k, _ in vp_sorted], [i for _, i in vp_sorted]),
                            )
                        return len(repaired_sm), w_cnt, skipped_live
                    return 0, 0, skipped_live

                m_cnt, r_cnt, sk_cnt = _run_tx_with_retry(conn, _apply_chunk, label=f"repair_opta_events:{wave_start}:{chunk_start}")
                summary["matches_repaired"] += int(m_cnt)
                summary["rows_written"] += int(r_cnt)
                summary["skipped_non_opta"] += int(sk_cnt)
            by_match.clear()
        return summary
    finally:
        for p in temp_cleanup:
            p.unlink(missing_ok=True)
        if ephemeral_scratch is not None:
            shutil.rmtree(ephemeral_scratch, ignore_errors=True)
        if got_lock and not getattr(conn, "closed", False):
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")
            except Exception:
                pass
