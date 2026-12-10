"""Parquet-authoritative Opta player ownership, decontamination, dual-PitchAPI merge, and profile hygiene (PN-51..PN-53)."""

from collections import Counter, defaultdict
from datetime import date
from difflib import SequenceMatcher
import gc
import json
import math
import os
from pathlib import Path
import random
import re
import sys
import tempfile
import time
import uuid

import psycopg
from psycopg import sql
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from .catalog import (
    OPTA_EVENTS_RE,
    classify_asset,
    discover_github_assets,
    infer_opta_shot_period,
    normalize_country_code,
    normalize_opta_shot_coords,
    parse_date,
    safe_bigint,
    safe_real,
    safe_smallint,
    safe_str,
)
from .reconcile import (
    _can_delete_agg,
    _is_abbreviated_player_name,
    _load_fk_refs,
    _load_player_fks,
    _name_tokens,
    _player_names_compatible,
    _rebind_provider_ids,
    _rebind_reep_links_safe,
    _strip_invisible_chars,
    record_review,
)


_AGG_PENDING_TAG = "_ownership_agg_pending"
_XMETRICS_COLS = frozenset({"xg", "npxg", "xgot", "xa", "goals_prevented", "xgot_faced"})
_PASS6_CHUNK_SIZE = 200
_PASS6_MAX_RETRIES = 6
# Sentinel tuple stored in okey_apps[opid][(vmid, vtid)] when raw Opta lineups contain contradictory
# shirts or starter flags for the same player/match/team (presence is still recorded for absence checks,
# while shirt=-1 & starter=None makes the slot permanently ineligible regardless of Parquet row order).
_CONFLICT_RAW_APP = (-1, None, None, None)


def _olog(step: str, **kw):
    print(json.dumps({"event": "repair_player_ownership", "step": step, **kw}, default=str), file=sys.stderr, flush=True)


def _record_agg_pending_tx(
    cur,
    asset_name: str,
    *,
    pids: set[int] | list[int] = (),
    eds: set[int] | list[int] = (),
    mids: set[int] | list[int] = (),
    seasons: set[int] | list[int] = (),
    recent: set[tuple[int, int]] | list[tuple[int, int]] = (),
    changed_pm: set[tuple[int, int, int]] | list[tuple[int, int, int]] = (),
    migrated_pm: list[tuple[int, int, int, int]] | set[tuple[int, int, int, int]] = (),
    pid_seasons: set[tuple[int, int]] | list[tuple[int, int]] = (),
    pid_mids: set[tuple[int, int]] | list[tuple[int, int]] = (),
    purged_witness_dobs: dict[int, set[date]] | dict[int, list[str]] | None = None,
    shot_sid_mids: set[tuple[int, int]] | list[tuple[int, int]] = (),
    scoped_only: bool = False,
    player_scopes: set[tuple[int, int, int]] | list[tuple[int, int, int]] = (),
    team_scopes: set[tuple[int, int]] | list[tuple[int, int]] = (),
):
    """Persist a durable pending agg.* purge, first_z/frozen-round migration, match-update, witness DOBs, & dirty-edition journal row inside a Pass 1-4 tx."""
    clean_pids = sorted({int(p) for p in pids if p is not None})
    clean_mids = sorted({int(m) for m in mids if m is not None})
    clean_pid_mids = (
        [[int(p), int(m)] for p, m in sorted({(int(p), int(m)) for p, m in pid_mids if p is not None and m is not None})]
        if pid_mids
        else [[p, m] for p in clean_pids for m in clean_mids]
    )
    payload_obj: dict = {
        "pids": clean_pids,
        "eds": sorted({int(e) for e in eds if e is not None}),
        "mids": clean_mids,
        "seasons": sorted({int(s) for s in seasons if s is not None}),
        "recent": [[int(s), int(m)] for s, m in sorted({(int(s), int(m)) for s, m in recent})],
        "changed_pm": [[int(s), int(m), int(p)] for s, m, p in sorted({(int(s), int(m), int(p)) for s, m, p in changed_pm})],
        "migrated_pm": [
            [int(s), int(m), int(fp), int(tp)]
            for s, m, fp, tp in sorted({(int(s), int(m), int(fp), int(tp)) for s, m, fp, tp in migrated_pm})
        ],
        "pid_seasons": [[int(p), int(s)] for p, s in sorted({(int(p), int(s)) for p, s in pid_seasons})],
        "pid_mids": clean_pid_mids,
    }
    if purged_witness_dobs:
        clean_wdobs: dict[str, list[str]] = {}
        for pid_w, dobs_w in sorted(purged_witness_dobs.items(), key=lambda kv: int(kv[0])):
            iso_dobs = sorted({d.isoformat() if hasattr(d, "isoformat") else str(d) for d in (dobs_w or ()) if d})
            if iso_dobs:
                clean_wdobs[str(int(pid_w))] = iso_dobs
        if clean_wdobs:
            payload_obj["purged_witness_dobs"] = clean_wdobs
    if shot_sid_mids:
        payload_obj["shot_sid_mids"] = [[int(s), int(m)] for s, m in sorted({(int(s), int(m)) for s, m in shot_sid_mids})]
    # R8-P0-1: Preserve Phase 3 scoped dirty scopes across Pass 6 journal replay so they are NEVER
    # promoted back into 'competition_season' full rebuilds!
    if scoped_only:
        payload_obj["scoped_only"] = True
    if player_scopes:
        payload_obj["player_scopes"] = [
            [int(e), int(p), int(t)]
            for e, p, t in sorted({(int(e), int(p), int(t)) for e, p, t in player_scopes if e is not None and p is not None and t is not None})
        ]
    if team_scopes:
        payload_obj["team_scopes"] = [
            [int(e), int(t)]
            for e, t in sorted({(int(e), int(t)) for e, t in team_scopes if e is not None and t is not None})
        ]
    payload = json.dumps(payload_obj, separators=(",", ":"))
    cur.execute(
        """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint, updated_at)
           VALUES (%s, %s, 'pending', %s, now())
           ON CONFLICT (release_tag, asset_name) DO UPDATE
           SET status = 'pending', checkpoint = EXCLUDED.checkpoint, updated_at = now()""",
        (_AGG_PENDING_TAG, asset_name, payload),
    )


def _load_match_family_provenance(cur, mids: list[int]) -> tuple[dict[tuple[int, str], str], set[int]]:
    """Load authoritative per-family provenance (ALL providers) plus current PitchAPI match links for `mids`."""
    if not mids:
        return {}, set()
    fam_prov = {
        (int(r[0]), str(r[1])): str(r[2])
        for r in cur.execute(
            "SELECT match_id, family::text, provider::text FROM ops.family_provenance WHERE match_id = ANY(%s)",
            (mids,),
        ).fetchall()
    }
    pitch_mids = {
        int(r[0])
        for r in cur.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND is_current AND entity_id = ANY(%s)",
            (mids,),
        ).fetchall()
    }
    return fam_prov, pitch_mids


def _is_opta_owned(mid: int, fam: str, fam_prov: dict[tuple[int, str], str], pitch_mids: set[int]) -> bool:
    """Explicit ops.family_provenance is ALWAYS authoritative (even if PitchAPI match key was retired);
    fallback to `mid not in pitch_mids` ONLY when no family_provenance row exists (Astra P0-4).
    """
    owner = fam_prov.get((mid, fam))
    if owner is not None:
        return owner == "opta"
    return mid not in pitch_mids


def _is_pitch_owned(mid: int, fam: str, fam_prov: dict[tuple[int, str], str], pitch_mids: set[int]) -> bool:
    """Explicit ops.family_provenance='pitchapi' is authoritative even when PitchAPI match key is is_current=false (Astra P0-4)."""
    owner = fam_prov.get((mid, fam))
    if owner is not None:
        return owner == "pitchapi"
    return mid in pitch_mids


def _read_opta_players_verified(path: Path) -> dict[str, dict]:
    """Read opta_players.parquet completely, asserting row count matches metadata (rejects truncated files)."""
    pf = pq.ParquetFile(path)
    expected = pf.metadata.num_rows
    avail = set(pf.schema_arrow.names)
    want = [c for c in ("player_id", "player_name", "first_name", "last_name", "dob", "nationality", "height_cm", "height") if c in avail]
    bio_by_okey: dict[str, dict] = {}
    read_rows = 0
    for batch in pf.iter_batches(batch_size=50_000, columns=want):
        cols = batch.to_pydict()
        n = batch.num_rows
        read_rows += n
        h_col = "height_cm" if "height_cm" in cols else ("height" if "height" in cols else None)
        for i in range(n):
            pid = safe_str(cols["player_id"][i]) if "player_id" in cols else None
            if not pid:
                continue
            pname = safe_str(cols["player_name"][i]) if "player_name" in cols else None
            fname = safe_str(cols["first_name"][i]) if "first_name" in cols else None
            lname = safe_str(cols["last_name"][i]) if "last_name" in cols else None
            full_name = f"{fname} {lname}".strip() if (fname and lname) else pname
            bio_by_okey[pid] = {
                "player_id": pid,
                "player_name": pname,
                "first_name": fname,
                "last_name": lname,
                "full_name": full_name,
                "dob": parse_date(cols["dob"][i]) if "dob" in cols else None,
                "country_code": normalize_country_code(cols["nationality"][i]) if "nationality" in cols else None,
                "height_cm": safe_smallint(cols[h_col][i]) if h_col else None,
            }
    if read_rows != expected:
        raise RuntimeError(f"TRUNCATED_OPTA_PLAYERS_PARQUET: read {read_rows} != metadata {expected}")
    return bio_by_okey


def _scan_opta_lineups_verified(
    path: Path,
    current_opta_matches: dict[str, tuple],
    opta_teams: dict[str, int],
    watched_okeys: set[str],
    *,
    return_sub_coverage: bool = False,
    return_starter_coverage: bool = False,
):
    """Stream opta_lineups.parquet once, asserting completeness and returning:
    - attested_mids: vega match_ids with a current Opta match key and >= 11 DISTINCT raw opta_player_ids
      on BOTH of the fixture's actual (home_team_id, away_team_id) sides (or >= 2 distinct sides when 2-tuples given).
    - okey_apps: {opta_player_key: {(vega_mid, vega_tid): (shirt, is_starter, mins, fp)}} for watched_okeys
      (is_starter preserves None when NULL/missing in Parquet!).
    - raw_colisted_okeys: {(min(k1, k2), max(k1, k2))} for ANY two watched_okeys co-appearing anywhere in the
      SAME match (same team OR opponents, INCLUDING shirt_number = 0!).
    - mt_has_sub (when return_sub_coverage or return_starter_coverage): {(vega_mid, vega_tid)} sides where raw Opta
      lineups include substitutes.
    - mt_complete_starters (when return_starter_coverage): {(vega_mid, vega_tid)} sides with >= 11 DISTINCT
      explicit `is_starter=True` players (complete starting XI proof for Pass 2!).
    """
    pf = pq.ParquetFile(path)
    expected = pf.metadata.num_rows
    avail = set(pf.schema_arrow.names)
    want = [c for c in ("match_id", "team_id", "player_id", "shirt_number", "is_starter", "minutes_played", "formation_place") if c in avail]

    # Memory-bounded distinct-player attestation: replace set with True sentinel once a side reaches 12 distinct IDs
    mt_distinct: dict[tuple[int, int], set[str] | bool] = {}
    mt_starters: dict[tuple[int, int], set[str] | bool] = {}
    mt_has_sub: set[tuple[int, int]] = set()
    match_expected_sides: dict[int, tuple[int, int]] = {}
    for _omid, info in current_opta_matches.items():
        if len(info) >= 4 and info[2] is not None and info[3] is not None:
            match_expected_sides[info[0]] = (info[2], info[3])

    okey_apps: dict[str, dict[tuple[int, int], tuple[int | None, bool | None, int | None, int | None]]] = defaultdict(dict)
    watched_by_mid: dict[int, set[str]] = defaultdict(set)
    read_rows = 0

    for batch in pf.iter_batches(batch_size=50_000, columns=want):
        cols = batch.to_pydict()
        n = batch.num_rows
        read_rows += n
        has_sh = "shirt_number" in cols
        has_st = "is_starter" in cols
        has_min = "minutes_played" in cols
        has_fp = "formation_place" in cols
        for i in range(n):
            omid = safe_str(cols["match_id"][i]) if "match_id" in cols else None
            if not omid or omid not in current_opta_matches:
                continue
            vmid = current_opta_matches[omid][0]
            otid = safe_str(cols["team_id"][i]) if "team_id" in cols else None
            vtid = opta_teams.get(otid) if otid else None
            opid = safe_str(cols["player_id"][i]) if "player_id" in cols else None
            if vtid is None or not opid:
                continue
            mt = (vmid, vtid)
            raw_st = cols["is_starter"][i] if has_st else None
            if raw_st is False:
                mt_has_sub.add(mt)
            elif raw_st is True:
                st_slot = mt_starters.get(mt)
                if st_slot is not True:
                    if st_slot is None:
                        mt_starters[mt] = {opid}
                    else:
                        st_slot.add(opid)
                        if len(st_slot) >= 11:
                            mt_starters[mt] = True
            cur_slot = mt_distinct.get(mt)
            if cur_slot is not True:
                if cur_slot is None:
                    cur_slot = {opid}
                    mt_distinct[mt] = cur_slot
                else:
                    cur_slot.add(opid)
                    if len(cur_slot) >= 12:
                        mt_distinct[mt] = True
                        mt_has_sub.add(mt)
            if opid in watched_okeys:
                sh = safe_smallint(cols["shirt_number"][i]) if has_sh else None
                st = bool(raw_st) if raw_st is not None else None
                mins = safe_smallint(cols["minutes_played"][i]) if has_min else None
                fp = safe_smallint(cols["formation_place"][i]) if has_fp else None
                prev = okey_apps[opid].get(mt)
                if prev is None:
                    okey_apps[opid][mt] = (sh, st, mins, fp)
                elif prev != _CONFLICT_RAW_APP:
                    p_sh, p_st, p_mins, p_fp = prev
                    # Astra R5 P0-1: Contradictory raw shirts or starter flags on the same (player, match, team)
                    # mark the slot permanently ambiguous/ineligible regardless of Parquet row order!
                    if (p_sh is not None and sh is not None and p_sh != sh) or (p_st is not None and st is not None and p_st != st):
                        okey_apps[opid][mt] = _CONFLICT_RAW_APP
                    else:
                        okey_apps[opid][mt] = (
                            p_sh if p_sh is not None else sh,
                            p_st if p_st is not None else st,
                            p_mins if p_mins is not None else mins,
                            p_fp if p_fp is not None else fp,
                        )
                watched_by_mid[vmid].add(opid)

    if read_rows != expected:
        raise RuntimeError(f"TRUNCATED_OPTA_LINEUPS_PARQUET: read {read_rows} != metadata {expected}")

    mt_complete_starters = {mt for mt, slot in mt_starters.items() if slot is True or len(slot) >= 11}
    mt_starters.clear()

    attested_sides: dict[int, set[int]] = defaultdict(set)
    for (vmid, vtid), slot in mt_distinct.items():
        if slot is True or len(slot) >= 11:
            attested_sides[vmid].add(vtid)
    mt_distinct.clear()

    attested_mids: set[int] = set()
    for vmid, tids in attested_sides.items():
        expected_sides = match_expected_sides.get(vmid)
        if expected_sides is not None:
            if expected_sides[0] in tids and expected_sides[1] in tids:
                attested_mids.add(vmid)
        elif len(tids) >= 2:
            attested_mids.add(vmid)
    attested_sides.clear()

    raw_colisted_okeys: set[tuple[str, str]] = set()
    for ks in watched_by_mid.values():
        if len(ks) >= 2:
            s = sorted(ks)
            for idx_a in range(len(s)):
                for idx_b in range(idx_a + 1, len(s)):
                    raw_colisted_okeys.add((s[idx_a], s[idx_b]))
    watched_by_mid.clear()

    if return_starter_coverage:
        return attested_mids, okey_apps, raw_colisted_okeys, mt_has_sub, mt_complete_starters
    if return_sub_coverage:
        return attested_mids, okey_apps, raw_colisted_okeys, mt_has_sub
    return attested_mids, okey_apps, raw_colisted_okeys


def _load_player_anchors(conn, pids: list[int]) -> dict[int, dict]:
    if not pids:
        return {}
    out: dict[int, dict] = {}
    for pid, name, dob, cc, merged in conn.execute(
        "SELECT id, name, birth_date, country_code, merged_into FROM core.players WHERE id = ANY(%s)",
        (pids,),
    ).fetchall():
        out[pid] = {
            "id": pid,
            "name": name,
            "dob": dob,
            "cc": cc,
            "merged_into": merged,
            "pitch_keys": [],
            "opta_key": None,
            "all_opta_keys": [],
            "tm_keys": [],
            "wd_keys": [],
            "tm_name": None,
            "tm_dob": None,
            "pa_names": [],
            "opta_enames": [],
        }
    for eid, prov, pkey, is_cur in conn.execute(
        """SELECT entity_id, provider::text, provider_key, is_current
           FROM core.provider_ids
           WHERE entity_type = 'player' AND entity_id = ANY(%s)
           ORDER BY is_current DESC, provider_key""",
        (pids,),
    ).fetchall():
        rec = out.get(eid)
        if not rec:
            continue
        if prov == "pitchapi":
            if is_cur:
                rec["pitch_keys"].insert(0, pkey)
            else:
                rec["pitch_keys"].append(pkey)
        elif prov == "opta":
            if pkey not in rec["all_opta_keys"]:
                rec["all_opta_keys"].append(pkey)
            if is_cur and rec["opta_key"] is None:
                rec["opta_key"] = pkey
        elif prov == "transfermarkt" and is_cur:
            rec["tm_keys"].append(pkey)
        elif prov == "wikidata" and is_cur:
            rec["wd_keys"].append(pkey)

    for eid, name, dob in conn.execute(
        """SELECT pi.entity_id, pp.name, pp.birth_date
           FROM core.provider_ids pi
           JOIN core.provider_players pp ON pp.provider = pi.provider AND pp.provider_key = pi.provider_key
           WHERE pi.entity_type = 'player' AND pi.provider = 'transfermarkt' AND pi.is_current
             AND pi.entity_id = ANY(%s)""",
        (pids,),
    ).fetchall():
        rec = out.get(eid)
        if rec:
            if name and not rec["tm_name"]:
                rec["tm_name"] = name
            if dob and not rec["tm_dob"]:
                rec["tm_dob"] = dob

    for eid, ename, src in conn.execute(
        """SELECT entity_id, name, source::text
           FROM core.entity_names
           WHERE entity_type = 'player' AND entity_id = ANY(%s)""",
        (pids,),
    ).fetchall():
        rec = out.get(eid)
        if not rec or not ename:
            continue
        if src == "pitchapi":
            rec["pa_names"].append(ename)
        elif src == "opta":
            rec["opta_enames"].append(ename)
    return out


def _is_jan1_placeholder_match(d1: date, d2: date) -> bool:
    """True when one date is a Jan-1 placeholder (YYYY-01-01) sharing the exact same birth year."""
    return d1.year == d2.year and ((d1.month == 1 and d1.day == 1) or (d2.month == 1 and d2.day == 1))


def _dobs_compatible(d1: date | None, d2: date | None, *, strong_name: bool = False) -> bool:
    """DOB compatibility (<= 1d, plus Jan-1 placeholder same-year tolerance when corroborated by a strong name match — PN-76)."""
    if d1 is None or d2 is None:
        return True
    if abs((d1 - d2).days) <= 1:
        return True
    if strong_name and _is_jan1_placeholder_match(d1, d2):
        return True
    return False


def _given_name_prefix_match(name_a: str | None, name_b: str | None, *, allow_two_token: bool = False) -> bool:
    """True for non-abbreviated given-name prefix pairs sharing exact surname(s) (e.g. Alex <-> Alexander Timossi Andersson — PN-76)."""
    if not name_a or not name_b:
        return False
    if _is_abbreviated_player_name(name_a) or _is_abbreviated_player_name(name_b):
        return False
    ta = _name_tokens(name_a)
    tb = _name_tokens(name_b)
    if len(ta) != len(tb) or len(ta) < 2:
        return False
    if ta[1:] != tb[1:]:
        return False
    if len(ta) == 2 and not (allow_two_token and len(ta[1]) >= 4):
        return False
    g1, g2 = ta[0], tb[0]
    if min(len(g1), len(g2)) < 3:
        return False
    return g1.startswith(g2) or g2.startswith(g1)


def _bio_match_names(bio: dict | None, *, allow_mononym_disp: bool = False) -> list[str]:
    """Return Opta bio match names, including non-abbreviated multi-token display names (e.g. 'Al Musrati',
    'Beni Mukendi') and corroborated non-abbreviated mononyms while ALWAYS excluding abbreviated initials
    like 'M. Sangaré' whenever a full non-abbreviated bio name exists (PN-76).
    """
    if not bio:
        return []
    bio_full = bio.get("full_name")
    bio_disp = bio.get("player_name")
    if bio_full and not _is_abbreviated_player_name(bio_full):
        out = [bio_full]
        if bio_disp and bio_disp != bio_full and not _is_abbreviated_player_name(bio_disp):
            disp_toks = _name_tokens(bio_disp)
            if len(disp_toks) >= 2 or (allow_mononym_disp and len(disp_toks) == 1):
                out.append(bio_disp)
        return out
    return [n for n in (bio_full, bio_disp) if n]


def _names_match_strict(name_a: str | None, name_b: str | None, *, allow_two_token_prefix: bool = False) -> bool:
    """Strict order-aware player name compatibility with 3-token East Asian cyclic rotations & given-name prefix (PN-46 / PN-63 / PN-76)."""
    if not name_a or not name_b:
        return False
    if _player_names_compatible(name_a, name_b, same_shirt=False, allow_skeleton=True):
        return True
    return _given_name_prefix_match(name_a, name_b, allow_two_token=allow_two_token_prefix)


def _tokens_subset_match(name_a: str | None, name_b: str | None) -> bool:
    """Order-insensitive multi-token subset match for high-confidence Pass 3 P+PO pairs (e.g. 'Mohammed Aziz Ouattara' vs 'Aziz Mohammed' — PN-76)."""
    if not name_a or not name_b:
        return False
    if _is_abbreviated_player_name(name_a) or _is_abbreviated_player_name(name_b):
        return False
    ta = set(_name_tokens(name_a))
    tb = set(_name_tokens(name_b))
    if len(ta) < 2 or len(tb) < 2:
        return False
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    return all(len(t) >= 3 for t in small) and small.issubset(big)


def _reliable_full_names(names: list[str | None]) -> list[str]:
    """Return non-abbreviated multi-token full names from `names`."""
    out: list[str] = []
    for n in names:
        if not n:
            continue
        clean = _strip_invisible_chars(n)
        if len(_name_tokens(clean)) >= 2 and not _is_abbreviated_player_name(clean):
            out.append(clean)
    return out


def _has_strong_name_pair(names_a: list[str | None] | tuple[str | None, ...], names_b: list[str | None] | tuple[str | None, ...]) -> bool:
    """True when at least one non-abbreviated multi-token full name in `names_a` strictly matches one in `names_b`."""
    full_a = _reliable_full_names(list(names_a))
    full_b = _reliable_full_names(list(names_b))
    return bool(full_a and full_b and any(_names_match_strict(fa, fb) for fa in full_a for fb in full_b))


def _pa_check_names(rec: dict) -> tuple[list[str], bool]:
    """Return (names_to_check, has_reliable_full_pa) excluding abbreviated initials when full names exist (PN-64)."""
    pa_list = [n for n in (rec.get("pa_names") or []) if n]
    if not pa_list and rec.get("pitch_keys") and rec.get("name"):
        pa_list = [rec["name"]]
    pa_full = [n for n in pa_list if len(_name_tokens(n)) >= 2 and not _is_abbreviated_player_name(n)]
    if pa_full:
        return pa_full, True
    pa_multi = [n for n in pa_list if len(_name_tokens(n)) >= 2]
    return (pa_multi if pa_multi else pa_list), False


def _pa_name_matches_bio(
    rec: dict,
    okey: str,
    bio_by_okey: dict[str, dict],
    *,
    require_full: bool = False,
    allow_mononym_disp: bool = False,
) -> bool:
    """True when the player's PitchAPI (or fallback core) name positively matches `okey`'s Opta bio."""
    bio = bio_by_okey.get(okey)
    if not bio:
        return False
    bio_dob = bio.get("dob")
    dob_exact = bool(
        bio_dob is not None
        and any(abs((d - bio_dob).days) <= 1 for d in (rec.get("tm_dob"), rec.get("dob")) if d is not None)
    )
    bio_names = _bio_match_names(bio, allow_mononym_disp=(dob_exact or allow_mononym_disp))
    if not bio_names:
        return False
    pa_check, pa_has_full = _pa_check_names(rec)
    if require_full and not pa_has_full:
        return False
    return bool(
        pa_check
        and any(_names_match_strict(pn, bn, allow_two_token_prefix=dob_exact) for pn in pa_check for bn in bio_names)
    )


def _anchor_bio_compat(
    rec: dict,
    okey: str,
    bio_by_okey: dict[str, dict],
    *,
    allow_mononym_disp: bool = False,
) -> bool | None:
    """Check whether a player's non-Opta identity anchors (Transfermarkt + PitchAPI spelling) are compatible with an Opta bio.

    Evaluates Transfermarkt and PitchAPI independently (Astra P1-1): a matching full PitchAPI spelling NEVER masks a
    contradictory Transfermarkt profile (returns None when independent sources disagree so merges defer), while an
    abbreviated PitchAPI initial compatible with Transfermarkt NEVER masks tm_ok=False (PN-64).
    Includes non-abbreviated multi-token display names (and DOB/corroborated mononyms) while keeping abbreviated
    initials like 'M. Sangaré' strictly excluded, and allows Jan-1 placeholder DOBs on exact-year strong name matches (PN-76).
    Returns True (confirmed compatible), False (contradicts), or None (insufficient or ambiguous).
    """
    bio = bio_by_okey.get(okey)
    if not bio:
        return None
    bio_dob = bio.get("dob")
    dob_exact_match = bool(
        bio_dob is not None
        and any(abs((d - bio_dob).days) <= 1 for d in (rec.get("tm_dob"), rec.get("dob")) if d is not None)
    )
    bio_names = _bio_match_names(bio, allow_mononym_disp=(dob_exact_match or allow_mononym_disp))
    if not bio_names:
        return None

    tm_name = rec.get("tm_name")
    pa_check, pa_has_full = _pa_check_names(rec)

    tm_ok: bool | None = (
        any(_names_match_strict(tm_name, bn, allow_two_token_prefix=dob_exact_match) for bn in bio_names)
        if tm_name
        else None
    )
    pa_ok: bool | None = (
        any(_names_match_strict(pn, bn, allow_two_token_prefix=dob_exact_match) for pn in pa_check for bn in bio_names)
        if pa_check
        else None
    )
    strong_name_tm = bool(
        tm_ok is True and tm_name and len(_name_tokens(tm_name)) >= 2 and not _is_abbreviated_player_name(tm_name)
    )
    strong_name_any = strong_name_tm or bool(pa_ok is True and pa_has_full)

    # Non-Opta DOB anchor: Transfermarkt DOB contradiction is definitive False.
    # Core DOB contradiction without Transfermarkt returns None (review) rather than confirming True (Astra P1).
    tm_dob = rec.get("tm_dob")
    if tm_dob is not None and bio_dob is not None and not _dobs_compatible(tm_dob, bio_dob, strong_name=strong_name_any):
        return False
    core_dob_conflict = (
        tm_dob is None
        and rec.get("dob") is not None
        and bio_dob is not None
        and not _dobs_compatible(rec["dob"], bio_dob, strong_name=strong_name_any)
    )

    if tm_ok is None and pa_ok is None:
        return None
    # PN-64: If PitchAPI only has abbreviated/1-token spelling(s) that are all compatible with a full tm_name
    # (e.g. PA='Á. Benítez' + TM='Ángel Benítez'), the abbreviated PA initial cannot mask tm_ok=False!
    if tm_ok is False and pa_ok is True and not pa_has_full and tm_name:
        if (
            len(_name_tokens(tm_name)) >= 2
            and not _is_abbreviated_player_name(tm_name)
            and all(_names_match_strict(tm_name, pn) for pn in pa_check)
        ):
            return False
    # Contradictory independent sources (e.g. TM='Milan Novotny' vs PitchAPI='Tomas Soucek'): NEVER return True!
    if (tm_ok is True and pa_ok is False) or (tm_ok is False and pa_ok is True):
        return None
    if tm_ok is False or pa_ok is False:
        return False
    if core_dob_conflict:
        return None
    return True


def _has_bio_dob_conflict(rec: dict | None, okey: str | None, bio_by_okey: dict) -> bool:
    """True when either core.players.birth_date OR Transfermarkt DOB contradicts Opta bio DOB beyond allowed tolerance (Astra R6 / PN-76)."""
    if not rec or not okey:
        return False
    bio = bio_by_okey.get(okey)
    bio_dob = bio.get("dob") if bio else None
    if bio_dob is None:
        return False
    bio_names = _bio_match_names(bio)
    rec_names = _reliable_full_names([rec.get("tm_name"), *(rec.get("pa_names") or []), rec.get("name")])
    strong_name = bool(bio_names and rec_names and any(_names_match_strict(rn, bn) for rn in rec_names for bn in bio_names))
    return any(
        not _dobs_compatible(d, bio_dob, strong_name=strong_name)
        for d in (rec.get("dob"), rec.get("tm_dob"))
        if d is not None
    )


def _per_source_reliable_full_names(rec: dict, bio: dict | None = None) -> list[tuple[str, list[str]]]:
    """Return reliable non-abbreviated multi-token full names grouped separately by independent source (Astra P1-1 / PN-76)."""
    groups: list[tuple[str, list[str]]] = []
    tm_full = _reliable_full_names([rec.get("tm_name")])
    if tm_full:
        groups.append(("tm", tm_full))
    pa_list = [n for n in (rec.get("pa_names") or []) if n]
    if not pa_list and rec.get("pitch_keys") and rec.get("name"):
        pa_list = [rec["name"]]
    pa_full = _reliable_full_names(pa_list)
    if pa_full:
        groups.append(("pa", pa_full))
    if bio:
        # _reliable_full_names enforces len(tokens) >= 2 and not abbreviated, so 'M. Sangaré' is excluded while 'Al Musrati'/'Beni Mukendi' are included
        opta_full = _reliable_full_names([bio.get("full_name"), bio.get("player_name")])
        if opta_full:
            groups.append(("opta", opta_full))
    core_full = _reliable_full_names([rec.get("name")])
    if core_full and not groups:
        groups.append(("core", core_full))
    return groups


def _has_internal_anchor_conflict(rec: dict, bio: dict | None = None) -> bool:
    """True when independent reliable full-name sources on a single player contradict one another (Astra P1-1)."""
    groups = _per_source_reliable_full_names(rec, bio)
    for idx_a in range(len(groups)):
        for idx_b in range(idx_a + 1, len(groups)):
            if not any(_names_match_strict(na, nb) for na in groups[idx_a][1] for nb in groups[idx_b][1]):
                return True
    # Also catch contradictory reliable TM name against multi-token abbreviated PitchAPI spelling (e.g. 'T. Soucek')
    tm_full = _reliable_full_names([rec.get("tm_name")])
    if tm_full:
        pa_multi = [n for n in (rec.get("pa_names") or []) if n and len(_name_tokens(n)) >= 2]
        if pa_multi and not any(_names_match_strict(tm_full[0], pn) for pn in pa_multi):
            return True
    return False


def _sources_full_names_compatible(ra: dict, rb: dict, bio_a: dict | None = None, bio_b: dict | None = None) -> bool:
    """Verify internal consistency on both players AND pairwise compatibility across every reliable full-name source."""
    if _has_internal_anchor_conflict(ra, bio_a) or _has_internal_anchor_conflict(rb, bio_b):
        return False
    ga = _per_source_reliable_full_names(ra, bio_a)
    gb = _per_source_reliable_full_names(rb, bio_b)
    for _sa, names_a in ga:
        for _sb, names_b in gb:
            if not any(_names_match_strict(na, nb) for na in names_a for nb in names_b):
                return False
    return True


def _best_canonical_name(rec: dict, bio: dict | None) -> str | None:
    """Select the cleanest canonical display name for a restored player from PitchAPI spelling, TM, or Opta bio."""
    pa_names = [n for n in (rec.get("pa_names") or []) if n]
    multi_pa = [n for n in pa_names if len(_name_tokens(n)) >= 2 and not _is_abbreviated_player_name(n)]
    if multi_pa:
        return _strip_invisible_chars(max(multi_pa, key=len))
    if pa_names:
        return _strip_invisible_chars(max(pa_names, key=len))
    if rec.get("tm_name"):
        return _strip_invisible_chars(rec["tm_name"])
    if bio:
        disp = bio.get("player_name")
        full = bio.get("full_name")
        if disp and not _is_abbreviated_player_name(disp):
            return _strip_invisible_chars(disp)
        if full and not _is_abbreviated_player_name(full):
            return _strip_invisible_chars(full)
        cand = disp or full
        if cand:
            return _strip_invisible_chars(cand)
    return _strip_invisible_chars(rec.get("name")) if rec.get("name") else None


def _group_by_season(sid_mids: list[tuple[int, int]]) -> dict[int, list[int]]:
    by_s: dict[int, list[int]] = defaultdict(list)
    for sid, mid in sid_mids:
        by_s[int(sid)].append(int(mid))
    return {sid: sorted(set(mids)) for sid, mids in sorted(by_s.items())}


def _bump_invalidation_tx(
    cur,
    *,
    pids: set[int] | list[int] = (),
    mids: set[int] | list[int] = (),
    eds: set[int] | list[int] = (),
    teams: set[int] | list[int] = (),
    queue_dirty: bool = True,
    dirty_eds: set[int] | list[int] | None = None,
    player_scopes: set[tuple[int, int, int]] | list[tuple[int, int, int]] = (),
    team_scopes: set[tuple[int, int]] | list[tuple[int, int]] = (),
):
    """Persist ops.dirty_scopes and ops.resource_versions INSIDE the active core transaction using
    the universal lock order matching Store (`core.matches` -> `core.players/teams` ->
    `ops.dirty_scopes (ORDER BY competition_season_id, kind, player_id, team_id)` ->
    `ops.resource_versions (ORDER BY kind, id)` — Astra R5 P1-2 / R7-P0-1 / R8-P0-1).
    """
    dirty_rows: set[tuple[int, str, int | None, int | None]] = set()
    full_dirty_eds = (eds if dirty_eds is None else dirty_eds) if queue_dirty else ()
    for e in (full_dirty_eds or ()):
        if e is not None:
            dirty_rows.add((int(e), "competition_season", None, None))
    for e, p, t in (player_scopes or ()):
        if e is not None and p is not None and t is not None:
            dirty_rows.add((int(e), "player_season", int(p), int(t)))
    for e, t in (team_scopes or ()):
        if e is not None and t is not None:
            dirty_rows.add((int(e), "team_season", None, int(t)))
    if dirty_rows:
        ordered_dirty = sorted(dirty_rows, key=lambda r: (r[0], r[1], r[2] or 0, r[3] or 0))
        cur.execute(
            """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
               SELECT u.kind::ops.scope_kind, u.pid, u.tid, u.ed
               FROM unnest(%s::text[], %s::integer[], %s::integer[], %s::integer[]) AS u(kind, pid, tid, ed)
               ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
               SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
            (
                [r[1] for r in ordered_dirty],
                [r[2] for r in ordered_dirty],
                [r[3] for r in ordered_dirty],
                [r[0] for r in ordered_dirty],
            ),
        )
    ver_pairs = sorted(
        ({("home", 1)} if (pids or mids or eds or teams) else set())
        | {("player", int(p)) for p in pids}
        | {("match", int(m)) for m in mids}
        | {("competition_season", int(e)) for e in eds if e is not None}
        | {("team", int(t)) for t in teams if t is not None}
    )
    if ver_pairs:
        cur.execute(
            """INSERT INTO ops.resource_versions(resource_kind, resource_id)
               SELECT k::ops.resource_kind, i FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
               ON CONFLICT (resource_kind, resource_id) DO UPDATE
               SET version = ops.resource_versions.version + 1, updated_at = now()""",
            ([k for k, _ in ver_pairs], [i for _, i in ver_pairs]),
        )


def _record_native_aliases_before_merge(cur, dup_pid: int, canon_pid: int):
    """Preserve demonstrably issued native p_v* handles before a native root acquires its first PitchAPI key or merges (PN-52).

    - Always-PitchAPI losers NEVER receive a marker (keeping their unissued p_v* handles closed).
    - Formerly native (no PitchAPI key) losers receive a marker on `dup_pid` so `p_v{dup_pid}` redirects via `merged_into`.
    - Formerly native (no PitchAPI key) survivors about to receive a PitchAPI key from `dup_pid` receive a marker on `canon_pid`.
    """
    if not cur.execute("SELECT to_regclass('core.player_native_aliases') IS NOT NULL").fetchone()[0]:
        return
    dup_has_pa = bool(
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM core.provider_ids WHERE entity_type='player' AND provider='pitchapi' AND is_current AND entity_id=%s)",
            (dup_pid,),
        ).fetchone()[0]
    )
    canon_has_pa = bool(
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM core.provider_ids WHERE entity_type='player' AND provider='pitchapi' AND is_current AND entity_id=%s)",
            (canon_pid,),
        ).fetchone()[0]
    )
    to_mark: list[int] = []
    if not dup_has_pa:
        to_mark.append(dup_pid)
    if not canon_has_pa and dup_has_pa:
        to_mark.append(canon_pid)
    if to_mark:
        cur.execute(
            "INSERT INTO core.player_native_aliases(player_id) SELECT unnest(%s::integer[]) ON CONFLICT DO NOTHING",
            (sorted(set(to_mark)),),
        )


def _move_table_slices(cur, tbl: str, from_pid: int, to_pid: int, by_season: dict[int, list[int]], *, extra_pk: tuple[str, ...] = ()) -> set[tuple[int, int]]:
    moved: set[tuple[int, int]] = set()
    if not by_season:
        return moved
    extra_cond = sql.SQL("").join(
        sql.SQL(" AND dst.{c} = src.{c}").format(c=sql.Identifier(c)) for c in extra_pk
    )
    pk_cols = {"season_id", "match_id", "player_id", *extra_pk}
    tbl_cols = [
        r[0]
        for r in cur.execute(
            """SELECT column_name
               FROM information_schema.columns
               WHERE table_schema = 'core' AND table_name = %s AND is_generated = 'NEVER'
               ORDER BY ordinal_position""",
            (tbl,),
        ).fetchall()
    ]
    val_cols = [c for c in tbl_cols if c not in pk_cols and c != "updated_at"]
    has_updated_at = "updated_at" in tbl_cols
    coalesce_sql = None
    if val_cols:
        set_exprs = [
            sql.SQL("{c} = coalesce(dst.{c}, src.{c})").format(c=sql.Identifier(c))
            for c in val_cols
        ]
        if has_updated_at:
            set_exprs.append(sql.SQL("updated_at = now()"))
        null_checks = [
            sql.SQL("(dst.{c} IS NULL AND src.{c} IS NOT NULL)").format(c=sql.Identifier(c))
            for c in val_cols
        ]
        coalesce_sql = sql.SQL(
            """UPDATE core.{t} dst
               SET {sets}
               FROM core.{t} src
               WHERE dst.season_id = %s AND dst.match_id = ANY(%s) AND dst.player_id = %s
                 AND src.season_id = dst.season_id AND src.match_id = dst.match_id AND src.player_id = %s{extra}
                 AND ({checks})
               RETURNING dst.season_id, dst.match_id"""
        ).format(
            t=sql.Identifier(tbl),
            sets=sql.SQL(", ").join(set_exprs),
            extra=extra_cond,
            checks=sql.SQL(" OR ").join(null_checks),
        )
    for sid, mids in by_season.items():
        # Astra R6 edges.py #3: Coalesce complementary non-NULL payload columns (e.g. xg=0.83 onto NULL)
        # onto colliding dst rows (e.g. adopted hijacker) BEFORE deleting duplicate src rows!
        if coalesce_sql is not None:
            for s_r, m_r in cur.execute(coalesce_sql, (sid, mids, to_pid, from_pid)).fetchall():
                moved.add((int(s_r), int(m_r)))
        for s_r, m_r in cur.execute(
            sql.SQL(
                """DELETE FROM core.{t} src
                   WHERE src.season_id = %s AND src.match_id = ANY(%s) AND src.player_id = %s
                     AND EXISTS (
                       SELECT 1 FROM core.{t} dst
                       WHERE dst.season_id = src.season_id AND dst.match_id = src.match_id AND dst.player_id = %s{extra}
                     )
                   RETURNING src.season_id, src.match_id"""
            ).format(t=sql.Identifier(tbl), extra=extra_cond),
            (sid, mids, from_pid, to_pid),
        ).fetchall():
            moved.add((int(s_r), int(m_r)))
        for s_r, m_r in cur.execute(
            sql.SQL(
                "UPDATE core.{t} SET player_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s RETURNING season_id, match_id"
            ).format(t=sql.Identifier(tbl)),
            (to_pid, sid, mids, from_pid),
        ).fetchall():
            moved.add((int(s_r), int(m_r)))
    return moved


def _move_pass_edges_slices(cur, from_pid: int, to_pid: int, by_season: dict[int, list[int]]) -> set[tuple[int, int]]:
    """Move core.pass_network_edges from `from_pid` -> `to_pid` using the actual PK
    `(season_id, match_id, from_player_id, to_player_id)` (Astra P1-4 & P1-5).

    - Handles nullable non-PK `team_id` and `passes` as factual payload (never `dst.team_id = src.team_id`).
    - Coalesces NULL payloads on compatible collisions, deletes compatible duplicates & self-loops,
      retains conflicting non-NULL collisions on `from_pid` with `ops.identity_review`,
      and returns the set of modified `(season_id, match_id)` pairs so callers invalidate/journal cleanly.
    """
    changed: set[tuple[int, int]] = set()
    if not by_season or from_pid == to_pid:
        return changed
    retained_conflicts = 0
    conflict_sql = sql.SQL(
        "((dst.team_id IS NOT NULL AND src.team_id IS NOT NULL AND dst.team_id <> src.team_id)"
        " OR (dst.passes IS NOT NULL AND src.passes IS NOT NULL AND dst.passes <> src.passes))"
    )
    for sid, mids in by_season.items():
        for col, other_col in (("from_player_id", "to_player_id"), ("to_player_id", "from_player_id")):
            col_id = sql.Identifier(col)
            other_id = sql.Identifier(other_col)
            # 1. Remove self-loop edges that would become (to_pid, to_pid)
            for rs, rm in cur.execute(
                sql.SQL(
                    """DELETE FROM core.pass_network_edges
                       WHERE season_id = %s AND match_id = ANY(%s)
                         AND {col} = %s AND {other} = %s
                       RETURNING season_id, match_id"""
                ).format(col=col_id, other=other_id),
                (sid, mids, from_pid, to_pid),
            ).fetchall():
                changed.add((int(rs), int(rm)))

            # 2. Coalesce NULL payload (team_id / passes) onto dst for compatible PK collisions
            for rs, rm in cur.execute(
                sql.SQL(
                    """UPDATE core.pass_network_edges dst
                       SET team_id = coalesce(dst.team_id, src.team_id),
                           passes = coalesce(dst.passes, src.passes),
                           updated_at = now()
                       FROM core.pass_network_edges src
                       WHERE dst.season_id = %s AND dst.match_id = ANY(%s) AND dst.{col} = %s
                         AND src.season_id = dst.season_id AND src.match_id = dst.match_id
                         AND src.{col} = %s AND src.{other} = dst.{other}
                         AND NOT {conflict}
                         AND ((dst.team_id IS NULL AND src.team_id IS NOT NULL)
                              OR (dst.passes IS NULL AND src.passes IS NOT NULL))
                       RETURNING dst.season_id, dst.match_id"""
                ).format(col=col_id, other=other_id, conflict=conflict_sql),
                (sid, mids, to_pid, from_pid),
            ).fetchall():
                changed.add((int(rs), int(rm)))

            # 3. Delete ONLY compatible duplicate src rows on actual PK
            for rs, rm in cur.execute(
                sql.SQL(
                    """DELETE FROM core.pass_network_edges src
                       WHERE src.season_id = %s AND src.match_id = ANY(%s) AND src.{col} = %s
                         AND EXISTS (
                           SELECT 1 FROM core.pass_network_edges dst
                           WHERE dst.season_id = src.season_id AND dst.match_id = src.match_id
                             AND dst.{col} = %s AND dst.{other} = src.{other}
                             AND NOT {conflict}
                         )
                       RETURNING src.season_id, src.match_id"""
                ).format(col=col_id, other=other_id, conflict=conflict_sql),
                (sid, mids, from_pid, to_pid),
            ).fetchall():
                changed.add((int(rs), int(rm)))

            # 4. Repoint all remaining non-colliding src rows -> to_pid (retaining conflicting payloads in place!)
            for rs, rm in cur.execute(
                sql.SQL(
                    """UPDATE core.pass_network_edges src
                       SET {col} = %s, updated_at = now()
                       WHERE src.season_id = %s AND src.match_id = ANY(%s) AND src.{col} = %s
                         AND NOT EXISTS (
                           SELECT 1 FROM core.pass_network_edges dst
                           WHERE dst.season_id = src.season_id AND dst.match_id = src.match_id
                             AND dst.{col} = %s AND dst.{other} = src.{other}
                         )
                       RETURNING src.season_id, src.match_id"""
                ).format(col=col_id, other=other_id),
                (to_pid, sid, mids, from_pid, to_pid),
            ).fetchall():
                changed.add((int(rs), int(rm)))

            retained_conflicts += cur.execute(
                sql.SQL(
                    "SELECT count(*) FROM core.pass_network_edges WHERE season_id = %s AND match_id = ANY(%s) AND {col} = %s"
                ).format(col=col_id),
                (sid, mids, from_pid),
            ).fetchone()[0]

    if retained_conflicts > 0:
        record_review(
            cur,
            "player",
            "opta",
            f"pass_edge_conflict:{to_pid}:{from_pid}",
            f"player:{to_pid}",
            [to_pid, from_pid],
            "CONFLICTING_PASS_NETWORK_EDGE",
            context=f"retained_rows={retained_conflicts}",
        )
    return changed


def _move_match_scoped_player_facts(
    cur,
    from_pid: int,
    to_pid: int,
    kh_only_sid_mids: list[tuple[int, int]],
    joint_sid_mids: list[tuple[int, int]],
    *,
    opta_key: str | None = None,
    joint_kh_shirts: dict[int, tuple[int | None, int | None]] | None = None,
    joint_kh_teams: dict[int, tuple[int, int]] | None = None,
    victim_d_pid: int | None = None,
    victim_okeys: list[str] | set[str] | None = None,
    actions_only_mids: set[int] | None = None,
    joint_kh_mins: dict[int, int | None] | None = None,
    joint_kv_mins: dict[int, int | None] | None = None,
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Move hijacker match-scoped fact rows from `from_pid` -> `to_pid`, strictly gated by authoritative family
    provenance (Astra P0-4), partition-pruned by (season_id, match_id), NEVER moving PitchAPI-owned facts
    or joint-match events/shots/actions, NEVER moving shared rows off `from_pid` on dual PitchAPI+Opta joint
    matches with ambiguous shirts (P0-3), and NEVER moving stat tables onto an unused bench sub (`kh_mins == 0` — PN-75)!

    Returns `(moved_pms_sid_mids, moved_any_sid_mids)` built from ACTUAL moved `core.player_match_stats` rows (P1-7b).
    """
    all_sid_mids = sorted(set(kh_only_sid_mids) | set(joint_sid_mids))
    if not all_sid_mids or from_pid == to_pid:
        return [], []
    all_mids = sorted({mid for _s, mid in all_sid_mids})
    fam_prov, pitch_mids = _load_match_family_provenance(cur, all_mids)

    def _fam_ok(sid_mids: list[tuple[int, int]], fam: str) -> dict[int, list[int]]:
        return _group_by_season(
            [(s, m) for s, m in sid_mids if _is_opta_owned(m, fam, fam_prov, pitch_mids)]
        )

    # 1. Opta-native tables vs shared per-player tables on joint matches (PN-75 + PN-88 + P0-3):
    #    - Never steal a row affirmatively stamped to a different Opta player key!
    #    - On dual PitchAPI+Opta joint matches (`mid in pitch_mids` or `mid in actions_only_mids`),
    #      NEVER move shared lineup_players / player_match_stats / advanced / halves off `from_pid` on
    #      `(0,0)` / `(None,None)` / equal / swapped shirts or onto an existing `to_pid` lineup row;
    #      move ONLY k_h's Opta-native tables when `victim_d_pid` holds k_v's `opta_lineup_details`!
    joint_shared_verified: list[tuple[int, int]] = []
    joint_opta_native_verified: list[tuple[int, int]] = []
    act_only_set = set(actions_only_mids or ())
    v_okey_set = set(victim_okeys) if victim_okeys else None
    if joint_sid_mids:
        j_shirts = joint_kh_shirts or {}
        j_teams = joint_kh_teams or {}
        for sid, mid in joint_sid_mids:
            # Never steal a row affirmatively stamped to a different Opta player key!
            if opta_key is not None:
                old_key_row = cur.execute(
                    "SELECT opta_player_key FROM core.opta_lineup_details WHERE season_id=%s AND match_id=%s AND player_id=%s",
                    (sid, mid, from_pid),
                ).fetchone()
                if old_key_row is not None and old_key_row[0] is not None and old_key_row[0] != opta_key:
                    continue
            kh_sh, kv_sh = j_shirts.get(mid, (None, None))
            lp_row = cur.execute(
                "SELECT shirt_number, team_id FROM core.lineup_players WHERE season_id=%s AND match_id=%s AND player_id=%s",
                (sid, mid, from_pid),
            ).fetchone()
            opp_pair = j_teams.get(mid)
            d_holds_row = False
            if victim_d_pid is not None:
                d_old_r = cur.execute(
                    "SELECT opta_player_key FROM core.opta_lineup_details WHERE season_id=%s AND match_id=%s AND player_id=%s",
                    (sid, mid, victim_d_pid),
                ).fetchone()
                if d_old_r is not None:
                    d_holds_row = (d_old_r[0] is None) or (v_okey_set is None) or (str(d_old_r[0]) in v_okey_set)
            c_holds_kv_shirt = bool(
                lp_row is not None
                and kh_sh and kv_sh and kh_sh > 0 and kv_sh > 0 and kh_sh != kv_sh
                and lp_row[0] == kv_sh
                and (opp_pair is None or opp_pair[0] == opp_pair[1] or lp_row[1] != opp_pair[0])
            )
            is_dual_match = (mid in pitch_mids) or (mid in act_only_set)
            shared_ok = False
            if is_dual_match:
                h_holds_lp = bool(
                    cur.execute(
                        "SELECT EXISTS (SELECT 1 FROM core.lineup_players WHERE season_id=%s AND match_id=%s AND player_id=%s)",
                        (sid, mid, to_pid),
                    ).fetchone()[0]
                )
                if not c_holds_kv_shirt and not h_holds_lp and lp_row is not None:
                    if opp_pair is not None and opp_pair[0] != opp_pair[1] and lp_row[1] == opp_pair[0]:
                        shared_ok = True
                    elif kh_sh and kv_sh and kh_sh > 0 and kv_sh > 0 and kh_sh != kv_sh and lp_row[0] == kh_sh:
                        shared_ok = True
            elif not c_holds_kv_shirt:
                # Opta-only joint match: move c_pid's shared per-player row if:
                # (a) no lineup_players row on c_pid, OR
                # (b) Case 2 opposing teams (`team_h != team_v`) where c_pid's lineup row is on `team_h`, OR
                # (c) c_pid holds k_h's distinct positive shirt (kh_sh != kv_sh), OR
                # (d) Opta-owned lineup where victim d_pid ALREADY holds k_v's opta_lineup_details row (e.g. shirt=0 joint match!)
                if lp_row is None:
                    shared_ok = True
                elif opp_pair is not None and opp_pair[0] != opp_pair[1] and lp_row[1] == opp_pair[0]:
                    shared_ok = True
                elif kh_sh and kh_sh > 0 and kh_sh != kv_sh and lp_row[0] == kh_sh:
                    shared_ok = True
                elif _is_opta_owned(mid, "lineups", fam_prov, pitch_mids):
                    if d_holds_row or (kh_sh != kv_sh and (lp_row[0] is None or lp_row[0] == kh_sh)):
                        shared_ok = True
            if shared_ok:
                joint_shared_verified.append((sid, mid))
                joint_opta_native_verified.append((sid, mid))
            elif d_holds_row:
                # c_pid holds k_h's Opta-native rows while d_pid holds k_v's Opta-native rows, and c_pid's
                # shared lineup_players/player_match_stats belong to victim k_v -> move Opta-native rows ONLY!
                joint_opta_native_verified.append((sid, mid))

    # PN-75 (Residual #3B): On joint matches, NEVER move stat tables (pms/extra/xmetrics/shot_aggregates/advanced/half/physical/heatmaps/network)
    # onto an unused bench sub (`kh_mins == 0`, or `kh_mins is None and kv_mins > 0`) — leave those stats on victim `from_pid`!
    j_kh_m = joint_kh_mins or {}
    j_kv_m = joint_kv_mins or {}

    def _filter_joint_played_stats(sm_list: list[tuple[int, int]]) -> list[tuple[int, int]]:
        out_sm: list[tuple[int, int]] = []
        for sid, mid in sm_list:
            kh_m = j_kh_m.get(mid)
            kv_m = j_kv_m.get(mid)
            if kh_m is not None and kh_m == 0:
                continue
            if kh_m is None and kv_m is not None and kv_m > 0:
                continue
            out_sm.append((sid, mid))
        return out_sm

    joint_opta_stat_verified = _filter_joint_played_stats(joint_opta_native_verified)
    joint_shared_stat_verified = _filter_joint_played_stats(joint_shared_verified)

    opta_lineup_sid_mids = sorted(set(kh_only_sid_mids) | set(joint_opta_native_verified))
    opta_stat_sid_mids = sorted(set(kh_only_sid_mids) | set(joint_opta_stat_verified))
    shared_lineup_sid_mids = sorted(set(kh_only_sid_mids) | set(joint_shared_verified))
    shared_stat_sid_mids = sorted(set(kh_only_sid_mids) | set(joint_shared_stat_verified))
    per_player_sid_mids = sorted(set(opta_lineup_sid_mids) | set(shared_lineup_sid_mids))
    lineup_native_by_s = _group_by_season(opta_lineup_sid_mids)
    stat_native_by_s = _group_by_season(opta_stat_sid_mids)
    _move_table_slices(cur, "opta_lineup_details", from_pid, to_pid, lineup_native_by_s)
    for otbl in ("opta_player_match_extra", "opta_player_xmetrics", "opta_shot_aggregates"):
        _move_table_slices(cur, otbl, from_pid, to_pid, stat_native_by_s)
    if opta_key and lineup_native_by_s:
        for sid, mids in lineup_native_by_s.items():
            cur.execute(
                """UPDATE core.opta_lineup_details
                   SET opta_player_key = %s
                   WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s AND opta_player_key IS NULL""",
                (opta_key, sid, mids, to_pid),
            )

    # 2. Shared per-player tables: lineups on shared_lineup_sid_mids; stat tables strictly on shared_stat_sid_mids (PN-75 + PN-88)!
    _move_table_slices(cur, "lineup_players", from_pid, to_pid, _fam_ok(shared_lineup_sid_mids, "lineups"))
    pms_by_s = _fam_ok(shared_stat_sid_mids, "player_stats")
    # P1-7b: Record ONLY (season_id, match_id) where a core.player_match_stats row was ACTUALLY moved/deleted!
    moved_pms_sid_mids = sorted(_move_table_slices(cur, "player_match_stats", from_pid, to_pid, pms_by_s))
    for tbl, fam in (
        ("player_match_advanced", "advanced_players"),
        ("player_physical_match", "player_stats"),
        ("player_heatmaps", "heatmaps"),
        ("pass_network_nodes", "network"),
    ):
        _move_table_slices(cur, tbl, from_pid, to_pid, _fam_ok(shared_stat_sid_mids, fam))
    _move_table_slices(cur, "player_match_half_stats", from_pid, to_pid, _fam_ok(shared_stat_sid_mids, "player_halves"), extra_pk=("period",))
    _move_pass_edges_slices(cur, from_pid, to_pid, _fam_ok(shared_stat_sid_mids, "network"))

    # 3. Events, shots, and actions: ONLY on kh_only_sid_mids (NEVER on joint_sid_mids!),
    #    strictly gated by family provenance! Independent external provider tables (fbref_*,
    #    understat_*, international_goals) are NEVER moved on a hijack split (full merges only).
    if kh_only_sid_mids:
        kh_by_s = _group_by_season(kh_only_sid_mids)
        for sid, mids in kh_by_s.items():
            cur.execute(
                "UPDATE core.match_actions SET player_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s",
                (to_pid, sid, mids, from_pid),
            )
        ev_by_s = _fam_ok(kh_only_sid_mids, "events")
        for sid, mids in ev_by_s.items():
            cur.execute(
                "UPDATE core.match_events SET player_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s",
                (to_pid, sid, mids, from_pid),
            )
            cur.execute(
                "UPDATE core.match_events SET related_player_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND related_player_id = %s",
                (to_pid, sid, mids, from_pid),
            )
        sh_by_s = _fam_ok(kh_only_sid_mids, "shots")
        for sid, mids in sh_by_s.items():
            cur.execute(
                "UPDATE core.shots SET player_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s",
                (to_pid, sid, mids, from_pid),
            )
            cur.execute(
                "UPDATE core.shots SET keeper_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND keeper_id = %s",
                (to_pid, sid, mids, from_pid),
            )
    return moved_pms_sid_mids, per_player_sid_mids


def _merge_history_table_by_key(
    cur,
    sch: str,
    tbl: str,
    col: str,
    dup_pid: int,
    canon_pid: int,
    key_cols: tuple[str, ...],
    *,
    value_cols: tuple[str, ...] = (),
    extra_where: str | None = None,
):
    """Deduplicate colliding history rows by `key_cols` WITHOUT silently erasing conflicting factual values (R2-P0-3).

    - On compatible collisions (no non-NULL conflict across `value_cols`): coalesce NULL payload columns onto
      `canon_pid` and delete ONLY the non-conflicting duplicate row on `dup_pid`.
    - On conflicting non-NULL collisions: retain `dup_pid`'s row in place, move all non-colliding rows to
      `canon_pid`, and record an `ops.identity_review` row with reason `CONFLICTING_HISTORY_VALUE`.
    """
    existing_cols = {
        r[0]
        for r in cur.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s",
            (sch, tbl),
        ).fetchall()
    }
    vcols = tuple(v for v in value_cols if v in existing_cols)
    # Honor pg_index.indnullsnotdistinct for matching unique indexes (Astra P2: ordinary UNIQUE nullable keys
    # treat NULLs as distinct, matching _merge_generic_fk_table!).
    target_key_set = {col, *key_cols}
    idx_nnd_rows = cur.execute(
        """SELECT array_agg(a.attname::text ORDER BY u.ord) AS cols, ix.indnullsnotdistinct
           FROM pg_index ix
           JOIN pg_class c ON c.oid = ix.indrelid
           JOIN pg_namespace n ON n.oid = c.relnamespace
           JOIN unnest(ix.indkey) WITH ORDINALITY u(attnum, ord) ON u.ord <= ix.indnkeyatts
           LEFT JOIN pg_attribute a ON a.attrelid = ix.indrelid AND a.attnum = u.attnum
           WHERE n.nspname = %s AND c.relname = %s AND ix.indisunique
           GROUP BY ix.indexrelid, ix.indnullsnotdistinct""",
        (sch, tbl),
    ).fetchall()
    matching_nnd = [bool(nnd) for cols_arr, nnd in idx_nnd_rows if cols_arr and set(cols_arr) == target_key_set]
    nulls_not_distinct = any(matching_nnd) if matching_nnd else True
    key_op = "c.{k} IS NOT DISTINCT FROM d.{k}" if nulls_not_distinct else "c.{k} = d.{k}"
    key_cond = (
        sql.SQL(" AND ").join(sql.SQL(key_op).format(k=sql.Identifier(k)) for k in key_cols)
        if key_cols
        else sql.SQL("TRUE")
    )
    conflict_cond = (
        sql.SQL(" OR ").join(
            sql.SQL("(c.{v} IS NOT NULL AND d.{v} IS NOT NULL AND c.{v} IS DISTINCT FROM d.{v})").format(v=sql.Identifier(v))
            for v in vcols
        )
        if vcols
        else sql.SQL("FALSE")
    )
    pred_clause = sql.SQL(f" AND ({extra_where})") if extra_where else sql.SQL("")
    sch_id = sql.Identifier(sch)
    tbl_id = sql.Identifier(tbl)
    col_id = sql.Identifier(col)

    # 1. Coalesce NULL payload columns onto canon_pid for compatible collisions (using (tableoid, ctid) for partition safety!)
    if vcols:
        d_sel = sql.SQL(", ").join(
            sql.SQL("d.{v} AS {a}").format(v=sql.Identifier(v), a=sql.Identifier(f"_d_{v}")) for v in vcols
        )
        set_exprs = sql.SQL(", ").join(
            sql.SQL("{v} = coalesce(t.{v}, m.{a})").format(v=sql.Identifier(v), a=sql.Identifier(f"_d_{v}")) for v in vcols
        )
        cur.execute(
            sql.SQL(
                """WITH d_part AS (
                     SELECT * FROM {sch}.{tbl} WHERE {col} = %s{pred}
                   ),
                   c_part AS (
                     SELECT tableoid AS c_toid, ctid AS c_ctid, * FROM {sch}.{tbl} WHERE {col} = %s{pred}
                   ),
                   matched AS (
                     SELECT DISTINCT ON (c.c_toid, c.c_ctid) c.c_toid, c.c_ctid, {d_sel}
                     FROM c_part c
                     JOIN d_part d ON {key_cond}
                     WHERE NOT ({conflict_cond})
                   )
                   UPDATE {sch}.{tbl} t
                   SET {set_exprs}
                   FROM matched m
                   WHERE t.tableoid = m.c_toid AND t.ctid = m.c_ctid"""
            ).format(
                sch=sch_id, tbl=tbl_id, col=col_id, pred=pred_clause,
                d_sel=d_sel, key_cond=key_cond, conflict_cond=conflict_cond, set_exprs=set_exprs,
            ),
            (dup_pid, canon_pid),
        )

    # 2. Delete ONLY non-conflicting duplicate rows on dup_pid
    cur.execute(
        sql.SQL(
            """WITH d_part AS (
                 SELECT tableoid AS d_toid, ctid AS d_ctid, * FROM {sch}.{tbl} WHERE {col} = %s{pred}
               ),
               c_part AS (
                 SELECT * FROM {sch}.{tbl} WHERE {col} = %s{pred}
               ),
               to_del AS (
                 SELECT d.d_toid, d.d_ctid
                 FROM d_part d
                 WHERE EXISTS (
                   SELECT 1 FROM c_part c
                   WHERE {key_cond} AND NOT ({conflict_cond})
                 )
               )
               DELETE FROM {sch}.{tbl} t
               USING to_del
               WHERE t.tableoid = to_del.d_toid AND t.ctid = to_del.d_ctid"""
        ).format(sch=sch_id, tbl=tbl_id, col=col_id, pred=pred_clause, key_cond=key_cond, conflict_cond=conflict_cond),
        (dup_pid, canon_pid),
    )

    # 3. Move all non-colliding rows of dup_pid -> canon_pid; retain conflicting rows safely on dup_pid!
    cur.execute(
        sql.SQL(
            """WITH d_part AS (
                 SELECT tableoid AS d_toid, ctid AS d_ctid, * FROM {sch}.{tbl} WHERE {col} = %s{pred}
               ),
               c_part AS (
                 SELECT * FROM {sch}.{tbl} WHERE {col} = %s{pred}
               ),
               blocked AS (
                 SELECT d.d_toid, d.d_ctid
                 FROM d_part d
                 WHERE EXISTS (
                   SELECT 1 FROM c_part c WHERE {key_cond}
                 )
               )
               UPDATE {sch}.{tbl} t
               SET {col} = %s
               WHERE t.{col} = %s
                 AND NOT EXISTS (
                   SELECT 1 FROM blocked b WHERE b.d_toid = t.tableoid AND b.d_ctid = t.ctid
                 )"""
        ).format(sch=sch_id, tbl=tbl_id, col=col_id, pred=pred_clause, key_cond=key_cond),
        (dup_pid, canon_pid, canon_pid, dup_pid),
    )

    # 4. Record review if any conflicting rows were retained on dup_pid
    rem = cur.execute(
        sql.SQL("SELECT count(*) FROM {sch}.{tbl} WHERE {col} = %s").format(sch=sch_id, tbl=tbl_id, col=col_id),
        (dup_pid,),
    ).fetchone()[0]
    if rem > 0:
        record_review(
            cur,
            "player",
            "opta",
            f"history_conflict:{tbl}:{canon_pid}:{dup_pid}",
            f"player:{canon_pid}",
            [canon_pid, dup_pid],
            "CONFLICTING_HISTORY_VALUE",
            context=f"table={sch}.{tbl};retained_rows={rem}",
        )


def _merge_generic_fk_table(cur, sch: str, tbl: str, col: str, dup_pid: int, canon_pid: int):
    """Dynamically deduplicate any unique (including partial!) index involving `col` before updating,
    honoring `pg_get_expr(ix.indpred, ix.indrelid)`, `ix.indnullsnotdistinct`, partition-safe `(tableoid, ctid)`,
    and preserving conflicting factual payloads (R2-P0-3 + Astra P2).
    """
    idx_rows = cur.execute(
        """SELECT ix.indexrelid,
                  array_agg(a.attname::text ORDER BY u.ord) AS cols,
                  pg_get_expr(ix.indpred, ix.indrelid) AS pred,
                  ix.indnullsnotdistinct AS nulls_not_distinct,
                  bool_and(u.attnum > 0) AS all_plain_cols
           FROM pg_index ix
           JOIN pg_class c ON c.oid = ix.indrelid
           JOIN pg_namespace n ON n.oid = c.relnamespace
           JOIN unnest(ix.indkey) WITH ORDINALITY u(attnum, ord) ON u.ord <= ix.indnkeyatts
           LEFT JOIN pg_attribute a ON a.attrelid = ix.indrelid AND a.attnum = u.attnum
           WHERE n.nspname = %s AND c.relname = %s AND ix.indisunique
           GROUP BY ix.indexrelid, ix.indpred, ix.indrelid, ix.indnullsnotdistinct""",
        (sch, tbl),
    ).fetchall()
    relevant_idxs = [
        (tuple(cols), pred, bool(nnd))
        for _oid, cols, pred, nnd, all_plain in idx_rows
        if all_plain and cols and col in cols
    ]
    sch_id = sql.Identifier(sch)
    tbl_id = sql.Identifier(tbl)
    col_id = sql.Identifier(col)

    if not relevant_idxs:
        cur.execute(
            sql.SQL("UPDATE {sch}.{tbl} SET {col} = %s WHERE {col} = %s").format(sch=sch_id, tbl=tbl_id, col=col_id),
            (canon_pid, dup_pid),
        )
        return

    def _idx_key_cond(other_cols: tuple[str, ...], nulls_not_distinct: bool):
        if not other_cols:
            return sql.SQL("TRUE")
        op = "c.{k} IS NOT DISTINCT FROM d.{k}" if nulls_not_distinct else "c.{k} = d.{k}"
        return sql.SQL(" AND ").join(sql.SQL(op).format(k=sql.Identifier(k)) for k in other_cols)

    # Discover writable factual payload columns (exclude PK/unique-key cols, generated/identity cols, and metadata cols)
    all_key_cols = {col, "id", "updated_at", "created_at", "as_of"}
    for cols, _pred, _nnd in relevant_idxs:
        all_key_cols.update(cols)
    pk_cols = {
        r[0]
        for r in cur.execute(
            """SELECT a.attname::text
               FROM pg_index ix
               JOIN pg_class c ON c.oid = ix.indrelid
               JOIN pg_namespace n ON n.oid = c.relnamespace
               JOIN unnest(ix.indkey) u(attnum) ON true
               JOIN pg_attribute a ON a.attrelid = ix.indrelid AND a.attnum = u.attnum
               WHERE n.nspname = %s AND c.relname = %s AND ix.indisprimary""",
            (sch, tbl),
        ).fetchall()
    }
    all_key_cols.update(pk_cols)
    vcols = tuple(
        r[0]
        for r in cur.execute(
            """SELECT column_name
               FROM information_schema.columns
               WHERE table_schema = %s AND table_name = %s
                 AND is_generated = 'NEVER' AND is_identity = 'NO'
               ORDER BY ordinal_position""",
            (sch, tbl),
        ).fetchall()
        if r[0] not in all_key_cols
    )
    conflict_cond = (
        sql.SQL(" OR ").join(
            sql.SQL("(c.{v} IS NOT NULL AND d.{v} IS NOT NULL AND c.{v} IS DISTINCT FROM d.{v})").format(v=sql.Identifier(v))
            for v in vcols
        )
        if vcols
        else sql.SQL("FALSE")
    )

    # First identify any dup row that conflicts on ANY unique index using partition-safe (tableoid, ctid)
    conflicting_rows: set[tuple[int, str]] = set()
    if vcols:
        for cols, pred, nnd in relevant_idxs:
            other_cols = tuple(c for c in cols if c != col)
            key_cond = _idx_key_cond(other_cols, nnd)
            pred_clause = sql.SQL(f" AND ({pred})") if pred else sql.SQL("")
            for toid, ctid_s in cur.execute(
                sql.SQL(
                    """WITH d_part AS (
                         SELECT tableoid AS d_toid, ctid AS d_ctid, * FROM {sch}.{tbl} WHERE {col} = %s{pred}
                       ),
                       c_part AS (
                         SELECT * FROM {sch}.{tbl} WHERE {col} = %s{pred}
                       )
                       SELECT d.d_toid::oid, d.d_ctid::text
                       FROM d_part d
                       WHERE EXISTS (
                         SELECT 1 FROM c_part c WHERE {key_cond} AND ({conflict_cond})
                       )"""
                ).format(sch=sch_id, tbl=tbl_id, col=col_id, pred=pred_clause, key_cond=key_cond, conflict_cond=conflict_cond),
                (dup_pid, canon_pid),
            ).fetchall():
                conflicting_rows.add((int(toid), str(ctid_s)))

    conf_list = sorted(conflicting_rows)
    conf_toids = [x[0] for x in conf_list]
    conf_ctids = [x[1] for x in conf_list]
    for cols, pred, nnd in relevant_idxs:
        other_cols = tuple(c for c in cols if c != col)
        key_cond = _idx_key_cond(other_cols, nnd)
        pred_clause = sql.SQL(f" AND ({pred})") if pred else sql.SQL("")
        if vcols:
            d_sel = sql.SQL(", ").join(
                sql.SQL("d.{v} AS {a}").format(v=sql.Identifier(v), a=sql.Identifier(f"_d_{v}")) for v in vcols
            )
            set_exprs = sql.SQL(", ").join(
                sql.SQL("{v} = coalesce(t.{v}, m.{a})").format(v=sql.Identifier(v), a=sql.Identifier(f"_d_{v}")) for v in vcols
            )
            cur.execute(
                sql.SQL(
                    """WITH d_part AS (
                         SELECT tableoid AS d_toid, ctid AS d_ctid, * FROM {sch}.{tbl} WHERE {col} = %s{pred}
                       ),
                       c_part AS (
                         SELECT tableoid AS c_toid, ctid AS c_ctid, * FROM {sch}.{tbl} WHERE {col} = %s{pred}
                       ),
                       matched AS (
                         SELECT DISTINCT ON (c.c_toid, c.c_ctid) c.c_toid, c.c_ctid, {d_sel}
                         FROM c_part c
                         JOIN d_part d ON {key_cond}
                         WHERE NOT ({conflict_cond})
                           AND NOT EXISTS (
                             SELECT 1 FROM unnest(%s::oid[], %s::text[]) AS cf(toid, ctid)
                             WHERE cf.toid = d.d_toid AND cf.ctid = d.d_ctid::text
                           )
                       )
                       UPDATE {sch}.{tbl} t
                       SET {set_exprs}
                       FROM matched m
                       WHERE t.tableoid = m.c_toid AND t.ctid = m.c_ctid"""
                ).format(
                    sch=sch_id, tbl=tbl_id, col=col_id, pred=pred_clause,
                    d_sel=d_sel, key_cond=key_cond, conflict_cond=conflict_cond, set_exprs=set_exprs,
                ),
                (dup_pid, canon_pid, conf_toids, conf_ctids),
            )
        cur.execute(
            sql.SQL(
                """WITH d_part AS (
                     SELECT tableoid AS d_toid, ctid AS d_ctid, * FROM {sch}.{tbl} WHERE {col} = %s{pred}
                   ),
                   c_part AS (
                     SELECT * FROM {sch}.{tbl} WHERE {col} = %s{pred}
                   ),
                   to_del AS (
                     SELECT d.d_toid, d.d_ctid
                     FROM d_part d
                     WHERE NOT EXISTS (
                         SELECT 1 FROM unnest(%s::oid[], %s::text[]) AS cf(toid, ctid)
                         WHERE cf.toid = d.d_toid AND cf.ctid = d.d_ctid::text
                       )
                       AND EXISTS (
                         SELECT 1 FROM c_part c WHERE {key_cond} AND NOT ({conflict_cond})
                       )
                   )
                   DELETE FROM {sch}.{tbl} t
                   USING to_del
                   WHERE t.tableoid = to_del.d_toid AND t.ctid = to_del.d_ctid"""
            ).format(sch=sch_id, tbl=tbl_id, col=col_id, pred=pred_clause, key_cond=key_cond, conflict_cond=conflict_cond),
            (dup_pid, canon_pid, conf_toids, conf_ctids),
        )

    # Collect any remaining dup rows that would still collide under ANY unique index, and update only non-blocked rows
    blocked_rows: set[tuple[int, str]] = set()
    for cols, pred, nnd in relevant_idxs:
        other_cols = tuple(c for c in cols if c != col)
        key_cond = _idx_key_cond(other_cols, nnd)
        pred_clause = sql.SQL(f" AND ({pred})") if pred else sql.SQL("")
        for toid, ctid_s in cur.execute(
            sql.SQL(
                """WITH d_part AS (
                     SELECT tableoid AS d_toid, ctid AS d_ctid, * FROM {sch}.{tbl} WHERE {col} = %s{pred}
                   ),
                   c_part AS (
                     SELECT * FROM {sch}.{tbl} WHERE {col} = %s{pred}
                   )
                   SELECT d.d_toid::oid, d.d_ctid::text
                   FROM d_part d
                   WHERE EXISTS (SELECT 1 FROM c_part c WHERE {key_cond})"""
            ).format(sch=sch_id, tbl=tbl_id, col=col_id, pred=pred_clause, key_cond=key_cond),
            (dup_pid, canon_pid),
        ).fetchall():
            blocked_rows.add((int(toid), str(ctid_s)))

    blk_list = sorted(blocked_rows)
    cur.execute(
        sql.SQL(
            """UPDATE {sch}.{tbl} t
               SET {col} = %s
               WHERE t.{col} = %s
                 AND NOT EXISTS (
                   SELECT 1 FROM unnest(%s::oid[], %s::text[]) AS b(toid, ctid)
                   WHERE b.toid = t.tableoid AND b.ctid = t.ctid::text
                 )"""
        ).format(sch=sch_id, tbl=tbl_id, col=col_id),
        (canon_pid, dup_pid, [x[0] for x in blk_list], [x[1] for x in blk_list]),
    )

    rem = cur.execute(
        sql.SQL("SELECT count(*) FROM {sch}.{tbl} WHERE {col} = %s").format(sch=sch_id, tbl=tbl_id, col=col_id),
        (dup_pid,),
    ).fetchone()[0]
    if rem > 0:
        record_review(
            cur,
            "player",
            "opta",
            f"history_conflict:{tbl}:{canon_pid}:{dup_pid}",
            f"player:{canon_pid}",
            [canon_pid, dup_pid],
            "CONFLICTING_HISTORY_VALUE",
            context=f"table={sch}.{tbl};retained_rows={rem}",
        )


def _merge_match_fact_table_preserving_conflicts(
    cur,
    tbl: str,
    dup_pid: int,
    canon_pid: int,
    by_season: dict[int, list[int]],
    *,
    extra_pk: tuple[str, ...] = (),
    review_reason: str = "CONFLICTING_EXTERNAL_MATCH_STATS",
) -> int:
    """Partition-pruned merge for match-scoped player fact tables (fbref_player_match_stats, understat_player_match_stats)
    that compares ALL factual payload columns on collisions: coalesces compatible NULLs onto `canon_pid`,
    deletes ONLY non-conflicting duplicates, moves non-colliding rows, and retains conflicting rows with review (Astra P0-7).
    Returns number of rows moved/merged.
    """
    if not by_season or dup_pid == canon_pid:
        return 0
    tbl_id = sql.Identifier(tbl)
    pk_set = {"season_id", "match_id", "player_id", "updated_at", "created_at", *extra_pk}
    vcols = tuple(
        r[0]
        for r in cur.execute(
            """SELECT column_name
               FROM information_schema.columns
               WHERE table_schema = 'core' AND table_name = %s
                 AND is_generated = 'NEVER' AND is_identity = 'NO'
               ORDER BY ordinal_position""",
            (tbl,),
        ).fetchall()
        if r[0] not in pk_set
    )
    extra_cond = sql.SQL("").join(sql.SQL(" AND c.{c} = d.{c}").format(c=sql.Identifier(c)) for c in extra_pk)
    conflict_cond = (
        sql.SQL(" OR ").join(
            sql.SQL("(c.{v} IS NOT NULL AND d.{v} IS NOT NULL AND c.{v} IS DISTINCT FROM d.{v})").format(v=sql.Identifier(v))
            for v in vcols
        )
        if vcols
        else sql.SQL("FALSE")
    )
    set_exprs = (
        sql.SQL(", ").join(
            sql.SQL("{v} = coalesce(c.{v}, d.{v})").format(v=sql.Identifier(v)) for v in vcols
        )
        if vcols
        else None
    )

    touched = 0
    retained = 0
    for sid, mids in by_season.items():
        if set_exprs is not None:
            cur.execute(
                sql.SQL(
                    """UPDATE core.{t} c
                       SET {sets}
                       FROM core.{t} d
                       WHERE c.season_id = %s AND c.match_id = ANY(%s) AND c.player_id = %s
                         AND d.season_id = c.season_id AND d.match_id = c.match_id AND d.player_id = %s{extra}
                         AND NOT ({conflict})"""
                ).format(t=tbl_id, sets=set_exprs, extra=extra_cond, conflict=conflict_cond),
                (sid, mids, canon_pid, dup_pid),
            )
        r_del = cur.execute(
            sql.SQL(
                """DELETE FROM core.{t} d
                   WHERE d.season_id = %s AND d.match_id = ANY(%s) AND d.player_id = %s
                     AND EXISTS (
                       SELECT 1 FROM core.{t} c
                       WHERE c.season_id = d.season_id AND c.match_id = d.match_id AND c.player_id = %s{extra}
                         AND NOT ({conflict})
                     )"""
            ).format(t=tbl_id, extra=extra_cond, conflict=conflict_cond),
            (sid, mids, dup_pid, canon_pid),
        )
        touched += r_del.rowcount or 0
        r_upd = cur.execute(
            sql.SQL(
                """UPDATE core.{t} d
                   SET player_id = %s
                   WHERE d.season_id = %s AND d.match_id = ANY(%s) AND d.player_id = %s
                     AND NOT EXISTS (
                       SELECT 1 FROM core.{t} c
                       WHERE c.season_id = d.season_id AND c.match_id = d.match_id AND c.player_id = %s{extra}
                     )"""
            ).format(t=tbl_id, extra=extra_cond),
            (canon_pid, sid, mids, dup_pid, canon_pid),
        )
        touched += r_upd.rowcount or 0
        retained += cur.execute(
            sql.SQL("SELECT count(*) FROM core.{t} WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s").format(t=tbl_id),
            (sid, mids, dup_pid),
        ).fetchone()[0]

    if retained > 0:
        record_review(
            cur,
            "player",
            "opta",
            f"ext_stats_conflict:{tbl}:{canon_pid}:{dup_pid}",
            f"player:{canon_pid}",
            [canon_pid, dup_pid],
            review_reason,
            context=f"table=core.{tbl};retained_rows={retained}",
        )
    return touched


def _collect_player_sid_mids(cur, pid: int) -> dict[int, list[int]]:
    """Collect all (season_id, match_id) pairs for `pid` using ONLY player-indexed tables (no full scans!)."""
    rows = cur.execute(
        """SELECT season_id, match_id FROM core.lineup_players WHERE player_id = %s
           UNION
           SELECT season_id, match_id FROM core.player_match_stats WHERE player_id = %s
           UNION
           SELECT season_id, match_id FROM core.player_match_advanced WHERE player_id = %s
           UNION
           SELECT season_id, match_id FROM core.player_match_half_stats WHERE player_id = %s
           UNION
           SELECT season_id, match_id FROM core.fbref_player_match_stats WHERE player_id = %s
           UNION
           SELECT season_id, match_id FROM core.understat_player_match_stats WHERE player_id = %s
           UNION
           SELECT season_id, match_id FROM core.opta_lineup_details WHERE player_id = %s
           UNION
           SELECT season_id, match_id FROM core.opta_player_match_extra WHERE player_id = %s
           UNION
           SELECT season_id, match_id FROM core.opta_player_xmetrics WHERE player_id = %s
           UNION
           SELECT season_id, match_id FROM core.player_heatmaps WHERE player_id = %s
           UNION
           SELECT season_id, match_id FROM core.match_events WHERE player_id = %s
           UNION
           SELECT season_id, match_id FROM core.shots WHERE player_id = %s
           UNION
           SELECT season_id, match_id FROM core.shots WHERE keeper_id = %s
           UNION
           SELECT season_id, match_id FROM core.match_actions WHERE player_id = %s""",
        (pid,) * 14,
    ).fetchall()
    return _group_by_season([(int(s), int(m)) for s, m in rows])


def _merge_player_full(
    cur,
    dup_pid: int,
    canon_pid: int,
    other_core_ops_fks: list[tuple[str, str, str]],
    *,
    prefer_dup_opta: bool = False,
    prefer_dup_pitch: bool = False,
    pitch_side: str | None = None,
    dup_opta_key: str | None = None,
    attested_dup_sid_mids: list[tuple[int, int]] | None = None,
):
    """Merge ALL core/ops rows from `dup_pid` into `canon_pid` using partition-pruned (season_id, match_id) updates,
    symmetric family-provenance-driven PitchAPI/Opta coalescing on shared match rows in BOTH directions
    (Fable P1 #3 + Astra P0-4), per-natural-key history deduplication with conflict retention (R2-P0-3),
    native-alias preservation, and 1-hop merged_into flattening.
    """
    if dup_pid == canon_pid:
        return
    if pitch_side is None and prefer_dup_pitch:
        pitch_side = "dup"
    cur.execute("SET LOCAL vega.allow_history_delete = 'on'")

    # 0. Record demonstrably issued native p_v* markers BEFORE rebinding provider_ids!
    _record_native_aliases_before_merge(cur, dup_pid, canon_pid)

    # Stamp ONLY attested NULL opta_player_key rows on dup_pid with dup's own originating key before moving (NEVER blanket-overwrite!)
    if dup_opta_key and attested_dup_sid_mids:
        for sid, mids in _group_by_season(attested_dup_sid_mids).items():
            cur.execute(
                """UPDATE core.opta_lineup_details
                   SET opta_player_key = %s
                   WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s AND opta_player_key IS NULL""",
                (dup_opta_key, sid, mids, dup_pid),
            )

    by_s = _collect_player_sid_mids(cur, dup_pid)

    # 1. Opta-native tables (partition-pruned per season_id!):
    #    Coalesce NULL fields (including team_id) from the non-preferred side onto the verified Opta owner,
    #    record conflicting non-NULL payloads to ops.identity_review (Astra R5 P0-3), then drop duplicate!
    for tbl in ("opta_lineup_details", "opta_player_match_extra", "opta_player_xmetrics", "opta_shot_aggregates"):
        if not by_s:
            continue
        tbl_id = sql.Identifier(tbl)
        o_vcols = [
            r[0]
            for r in cur.execute(
                """SELECT column_name
                   FROM information_schema.columns
                   WHERE table_schema = 'core' AND table_name = %s
                     AND is_generated = 'NEVER' AND is_identity = 'NO'
                   ORDER BY ordinal_position""",
                (tbl,),
            ).fetchall()
            if r[0] not in ("season_id", "match_id", "player_id", "updated_at")
        ]
        conflict_count = 0
        for sid, mids in by_s.items():
            if o_vcols:
                pref_pid, other_pid = (dup_pid, canon_pid) if prefer_dup_opta else (canon_pid, dup_pid)
                o_conflict_sql = sql.SQL(" OR ").join(
                    sql.SQL("(p.{v} IS NOT NULL AND o.{v} IS NOT NULL AND p.{v} IS DISTINCT FROM o.{v})").format(v=sql.Identifier(v))
                    for v in o_vcols
                )
                conflict_count += cur.execute(
                    sql.SQL(
                        """SELECT count(*)
                           FROM core.{t} p
                           JOIN core.{t} o
                             ON o.season_id = p.season_id AND o.match_id = p.match_id
                           WHERE p.season_id = %s AND p.match_id = ANY(%s)
                             AND p.player_id = %s AND o.player_id = %s
                             AND ({conflict})"""
                    ).format(t=tbl_id, conflict=o_conflict_sql),
                    (sid, mids, pref_pid, other_pid),
                ).fetchone()[0]
                set_coal = sql.SQL(", ").join(
                    sql.SQL("{v} = coalesce(p.{v}, o.{v})").format(v=sql.Identifier(v)) for v in o_vcols
                )
                cur.execute(
                    sql.SQL(
                        """UPDATE core.{t} p
                           SET {sets}
                           FROM core.{t} o
                           WHERE p.season_id = %s AND p.match_id = ANY(%s)
                             AND p.player_id = %s AND o.player_id = %s
                             AND o.season_id = p.season_id AND o.match_id = p.match_id"""
                    ).format(t=tbl_id, sets=set_coal),
                    (sid, mids, pref_pid, other_pid),
                )
            if prefer_dup_opta:
                cur.execute(
                    sql.SQL(
                        """DELETE FROM core.{t} c
                           WHERE c.season_id = %s AND c.match_id = ANY(%s) AND c.player_id = %s
                             AND EXISTS (
                               SELECT 1 FROM core.{t} d
                               WHERE d.season_id = c.season_id AND d.match_id = c.match_id AND d.player_id = %s
                             )"""
                    ).format(t=tbl_id),
                    (sid, mids, canon_pid, dup_pid),
                )
            else:
                cur.execute(
                    sql.SQL(
                        """DELETE FROM core.{t} d
                           WHERE d.season_id = %s AND d.match_id = ANY(%s) AND d.player_id = %s
                             AND EXISTS (
                               SELECT 1 FROM core.{t} c
                               WHERE c.season_id = d.season_id AND c.match_id = d.match_id AND c.player_id = %s
                             )"""
                    ).format(t=tbl_id),
                    (sid, mids, dup_pid, canon_pid),
                )
            cur.execute(
                sql.SQL("UPDATE core.{t} SET player_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s").format(
                    t=tbl_id
                ),
                (canon_pid, sid, mids, dup_pid),
            )
        if conflict_count > 0:
            record_review(
                cur,
                "player",
                "opta",
                f"opta_native_conflict:{tbl}:{canon_pid}:{dup_pid}",
                f"player:{canon_pid}",
                [canon_pid, dup_pid],
                "CONFLICTING_OPTA_NATIVE_FACT",
                context=f"table=core.{tbl};conflicting_rows={conflict_count};prefer_dup_opta={prefer_dup_opta}",
            )

    # 2. Shared lineup_players & player_match_stats: coalesce ALL columns (including team_id! Astra R5 P0-3)
    #    before deduplicating shared (season, match) rows!
    #    When merging P_only and PO (`pitch_side in ("dup", "canon")`), load authoritative ops.family_provenance in
    #    BOTH merge directions (Astra P0-4) so explicit Opta/PitchAPI family ownership ALWAYS picks the authoritative
    #    side independently of which player ID survives, while keeping Opta xMetrics (Fable P1 #3).
    if by_s:
        all_mids = sorted({m for ms in by_s.values() for m in ms})
        fam_prov: dict[tuple[int, str], str] = {}
        pitch_mids: set[int] = set()
        if pitch_side in ("dup", "canon") and all_mids:
            fam_prov, pitch_mids = _load_match_family_provenance(cur, all_mids)
        pms_value_cols = [
            r[0]
            for r in cur.execute(
                """SELECT column_name
                   FROM information_schema.columns
                   WHERE table_schema = 'core' AND table_name = 'player_match_stats'
                   ORDER BY ordinal_position"""
            ).fetchall()
            if r[0] not in ("season_id", "match_id", "player_id", "updated_at")
        ]
        lp_value_cols = ("team_id", "is_starter", "shirt_number", "position_id", "is_captain", "pitch_x", "pitch_y", "lineup_order")

        def _coalesce_sql(tbl: str, cols: list[str] | tuple[str, ...], dup_first: set[str]):
            exprs = [
                sql.SQL("{c} = coalesce({src1}.{c}, {src2}.{c})").format(
                    c=sql.Identifier(col_name),
                    src1=sql.SQL("d" if col_name in dup_first else "c"),
                    src2=sql.SQL("c" if col_name in dup_first else "d"),
                )
                for col_name in cols
            ]
            exprs.append(sql.SQL("updated_at = now()"))
            return sql.SQL(
                """UPDATE core.{t} c
                   SET {sets}
                   FROM core.{t} d
                   WHERE c.season_id = %s AND c.match_id = ANY(%s)
                     AND c.player_id = %s AND d.player_id = %s
                     AND d.season_id = c.season_id AND d.match_id = c.match_id"""
            ).format(t=sql.Identifier(tbl), sets=sql.SQL(", ").join(exprs))

        lp_all_set = set(lp_value_cols)
        pms_all_set = set(pms_value_cols)
        pms_xmetrics_set = pms_all_set & _XMETRICS_COLS

        for sid, mids in by_s.items():
            if pitch_side in ("dup", "canon"):
                dup_is_pitch = (pitch_side == "dup")
                lu_pitch_mids = [m for m in mids if _is_pitch_owned(m, "lineups", fam_prov, pitch_mids)]
                lu_opta_mids = [m for m in mids if m not in lu_pitch_mids]
                if lu_pitch_mids:
                    cur.execute(
                        _coalesce_sql("lineup_players", lp_value_cols, lp_all_set if dup_is_pitch else set()),
                        (sid, lu_pitch_mids, canon_pid, dup_pid),
                    )
                if lu_opta_mids:
                    cur.execute(
                        _coalesce_sql("lineup_players", lp_value_cols, set() if dup_is_pitch else lp_all_set),
                        (sid, lu_opta_mids, canon_pid, dup_pid),
                    )

                ps_pitch_mids = [m for m in mids if _is_pitch_owned(m, "player_stats", fam_prov, pitch_mids)]
                ps_opta_mids = [m for m in mids if m not in ps_pitch_mids]
                if ps_pitch_mids:
                    cur.execute(
                        _coalesce_sql(
                            "player_match_stats",
                            pms_value_cols,
                            (pms_all_set - pms_xmetrics_set) if dup_is_pitch else pms_xmetrics_set,
                        ),
                        (sid, ps_pitch_mids, canon_pid, dup_pid),
                    )
                if ps_opta_mids:
                    cur.execute(
                        _coalesce_sql("player_match_stats", pms_value_cols, set() if dup_is_pitch else pms_all_set),
                        (sid, ps_opta_mids, canon_pid, dup_pid),
                    )
            else:
                cur.execute(_coalesce_sql("lineup_players", lp_value_cols, set()), (sid, mids, canon_pid, dup_pid))
                cur.execute(_coalesce_sql("player_match_stats", pms_value_cols, set()), (sid, mids, canon_pid, dup_pid))

    for tbl in (
        "lineup_players",
        "player_match_stats",
        "player_match_advanced",
        "player_physical_match",
        "player_heatmaps",
        "pass_network_nodes",
    ):
        _move_table_slices(cur, tbl, dup_pid, canon_pid, by_s)

    # Astra P0-7: Compare factual payload columns on external provider stats (coalesce NULLs, preserve conflicts + review!)
    for ext_tbl in ("fbref_player_match_stats", "understat_player_match_stats"):
        _merge_match_fact_table_preserving_conflicts(cur, ext_tbl, dup_pid, canon_pid, by_s)

    _move_table_slices(cur, "player_match_half_stats", dup_pid, canon_pid, by_s, extra_pk=("period",))
    _move_pass_edges_slices(cur, dup_pid, canon_pid, by_s)

    # Non-PK actor refs (partition-pruned per season_id + match_id!)
    for sid, mids in by_s.items():
        for tbl, col in (
            ("match_events", "player_id"),
            ("match_events", "related_player_id"),
            ("shots", "player_id"),
            ("shots", "keeper_id"),
            ("match_actions", "player_id"),
            ("fbref_shots", "player_id"),
            ("understat_shots", "player_id"),
        ):
            cur.execute(
                sql.SQL("UPDATE core.{t} SET {c} = %s WHERE season_id = %s AND match_id = ANY(%s) AND {c} = %s").format(
                    t=sql.Identifier(tbl), c=sql.Identifier(col)
                ),
                (canon_pid, sid, mids, dup_pid),
            )
    cur.execute("UPDATE core.international_goals SET player_id = %s WHERE player_id = %s", (canon_pid, dup_pid))
    cur.execute("UPDATE core.league_player_seasons SET player_id = %s WHERE player_id = %s", (canon_pid, dup_pid))

    # 3. Player history & remaining core/ops FKs (per-row natural-key dedup with conflict retention — R2-P0-3 + Astra P0-6!)
    explicit_keys = {
        ("core", "player_market_values"): (("valued_at", "source"), ("value_eur", "team_id", "provider_club", "absent_since"), None),
        ("core", "player_contracts"): (("team_id", "start_date"), ("end_date", "release_clause_eur", "agent", "end_season_year", "end_season_competition", "superseded_on"), None),
        ("core", "player_transfers"): (
            ("source_key",),
            ("transfer_date", "from_team_id", "to_team_id", "kind", "fee_eur", "season_label", "from_provider_club", "to_provider_club", "market_value_eur", "contract_until", "pending", "absent_since"),
            "source = 'transfermarkt' AND source_key IS NOT NULL",
        ),
        # Astra P0-6: compare source_player_id, source_url, observed_on so independent profile lineage is NEVER overwritten!
        ("core", "player_fact_observations"): (
            ("source",),
            ("source_player_id", "source_url", "observed_on", "birth_date", "preferred_foot", "club_name", "contract_until"),
            None,
        ),
        ("core", "player_honours"): (("competition_id", "season_id", "honour"), (), None),
        ("core", "player_career_seasons"): (("season_label", "team_id", "competition_name"), ("appearances", "goals"), None),
        ("core", "player_national_caps"): (("team_id", "as_of"), ("caps", "goals", "debut_date"), None),
        ("core", "player_nationalities"): (("country_code",), ("is_primary",), None),
    }
    for sch, tbl, col in other_core_ops_fks:
        if (sch, tbl) == ("core", "player_native_aliases"):
            continue
        if (sch, tbl) == ("ops", "dirty_scopes"):
            cur.execute("DELETE FROM ops.dirty_scopes WHERE player_id = %s", (dup_pid,))
            continue
        if (sch, tbl) == ("core", "player_honour_titles"):
            # Drop exact duplicate titles, then append unique titles of dup_pid with shifted seq onto canon_pid!
            cur.execute(
                """DELETE FROM core.player_honour_titles d
                   WHERE d.player_id = %s
                     AND EXISTS (
                       SELECT 1 FROM core.player_honour_titles c
                       WHERE c.player_id = %s
                         AND c.category IS NOT DISTINCT FROM d.category
                         AND c.name IS NOT DISTINCT FROM d.name
                         AND c.team IS NOT DISTINCT FROM d.team
                         AND c.seasons IS NOT DISTINCT FROM d.seasons
                     )""",
                (dup_pid, canon_pid),
            )
            cur.execute(
                """WITH base AS (
                     SELECT coalesce(max(seq), 0) AS max_seq
                     FROM core.player_honour_titles
                     WHERE player_id = %s
                   ),
                   ins AS (
                     INSERT INTO core.player_honour_titles(player_id, seq, category, name, team, seasons)
                     SELECT %s, (SELECT max_seq FROM base) + row_number() OVER (ORDER BY d.seq),
                            d.category, d.name, d.team, d.seasons
                     FROM core.player_honour_titles d
                     WHERE d.player_id = %s
                   )
                   DELETE FROM core.player_honour_titles WHERE player_id = %s""",
                (canon_pid, canon_pid, dup_pid, dup_pid),
            )
            continue
        if (sch, tbl) in (("core", "player_injuries"), ("core", "player_suspensions")):
            cur.execute(
                sql.SQL("UPDATE {}.{} SET {} = %s WHERE {} = %s").format(
                    sql.Identifier(sch), sql.Identifier(tbl), sql.Identifier(col), sql.Identifier(col)
                ),
                (canon_pid, dup_pid),
            )
            continue
        if (sch, tbl) in explicit_keys:
            key_cols, val_cols, extra_w = explicit_keys[(sch, tbl)]
            _merge_history_table_by_key(cur, sch, tbl, col, dup_pid, canon_pid, key_cols, value_cols=val_cols, extra_where=extra_w)
            continue
        _merge_generic_fk_table(cur, sch, tbl, col, dup_pid, canon_pid)

    # 4. Rebind ALL provider_ids (demoting loser keys where canon already has a current key for that provider)
    _rebind_provider_ids(cur, "player", dup_pid, canon_pid)
    # Astra R5 P1-10: Carry Wikipedia honours publication metadata (honours_source_url, honours_revision,
    # honours_fetched_at, honours_checked_at) onto canon_pid so api.player_honours keeps returning 200!
    cur.execute(
        """UPDATE core.players c
           SET honours_source_url = CASE WHEN c.honours_fetched_at IS NULL AND d.honours_fetched_at IS NOT NULL THEN d.honours_source_url ELSE coalesce(c.honours_source_url, d.honours_source_url) END,
               honours_revision = CASE WHEN c.honours_fetched_at IS NULL AND d.honours_fetched_at IS NOT NULL THEN d.honours_revision ELSE coalesce(c.honours_revision, d.honours_revision) END,
               honours_fetched_at = CASE WHEN c.honours_fetched_at IS NULL AND d.honours_fetched_at IS NOT NULL THEN d.honours_fetched_at ELSE c.honours_fetched_at END,
               honours_checked_at = CASE
                 WHEN c.honours_checked_at IS NULL THEN d.honours_checked_at
                 WHEN d.honours_checked_at IS NULL THEN c.honours_checked_at
                 ELSE GREATEST(c.honours_checked_at, d.honours_checked_at)
               END,
               updated_at = now()
           FROM core.players d
           WHERE c.id = %s AND d.id = %s
             AND (d.honours_source_url IS NOT NULL OR d.honours_revision IS NOT NULL
                  OR d.honours_fetched_at IS NOT NULL OR d.honours_checked_at IS NOT NULL)""",
        (canon_pid, dup_pid),
    )
    # Copy non-conflicting entity_names (preserving valid_from/valid_to — P2-3) and remove loser's stale rows (PN-74)
    cur.execute(
        """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, valid_from, valid_to, source)
           SELECT 'player', %s, name, normalized, kind, valid_from, valid_to, source
           FROM core.entity_names
           WHERE entity_type = 'player' AND entity_id = %s
           ON CONFLICT (entity_type, entity_id, normalized) DO NOTHING""",
        (canon_pid, dup_pid),
    )
    cur.execute(
        "DELETE FROM core.entity_names WHERE entity_type = 'player' AND entity_id = %s",
        (dup_pid,),
    )
    _rebind_reep_links_safe(cur, "player", dup_pid, canon_pid, reason="player_merged")
    # Mark merged_into and flatten any prior merged children in 1 hop
    cur.execute(
        "UPDATE core.players SET merged_into = %s, updated_at = now() WHERE id = %s OR merged_into = %s",
        (canon_pid, dup_pid, dup_pid),
    )
    return by_s


def _adoption_profile_compatible(
    bio: dict,
    pname: str | None,
    pdob,
    tm_name: str | None,
    tm_dob,
    pa_names: list[str] | tuple[str, ...] | None,
) -> bool:
    """Verify a candidate player's core, Transfermarkt, and PitchAPI source spellings all agree with `bio`
    (with zero contradiction on DOB or any PitchAPI/TM/core name) and at least one coherent (name + DOB) anchor!
    """
    full_name = bio.get("full_name") or bio.get("player_name")
    dob = bio.get("dob")
    if not full_name or dob is None or _is_abbreviated_player_name(full_name):
        return False
    if pdob is not None and abs((pdob - dob).days) > 1:
        return False
    if tm_dob is not None and abs((tm_dob - dob).days) > 1:
        return False
    if pname and not _names_match_strict(pname, full_name):
        return False
    if tm_name and not _names_match_strict(tm_name, full_name):
        return False
    clean_pa = [n for n in (pa_names or ()) if n]
    if clean_pa:
        for fn in _reliable_full_names(clean_pa):
            if not _names_match_strict(fn, full_name):
                return False
        if not any(_names_match_strict(pn, full_name) for pn in clean_pa):
            return False
    core_coherent = bool(pname and pdob is not None and abs((pdob - dob).days) <= 1 and _names_match_strict(pname, full_name))
    tm_coherent = bool(tm_name and tm_dob is not None and abs((tm_dob - dob).days) <= 1 and _names_match_strict(tm_name, full_name))
    return core_coherent or tm_coherent


_COUNTRY_CODE_ALIASES: dict[str, str] = {
    "GER": "DEU", "NED": "NLD", "SUI": "CHE", "POR": "PRT", "CRO": "HRV",
    "GRE": "GRC", "URU": "URY", "CHI": "CHL", "RSA": "ZAF", "DEN": "DNK",
    "BUL": "BGR", "KSA": "SAU", "UAE": "ARE", "CRC": "CRI", "HON": "HND",
    "GUA": "GTM", "PAR": "PRY", "ALG": "DZA", "ANG": "AGO", "NGA": "NGA",
    "NIG": "NER", "GUI": "GIN", "GAM": "GMB", "ZAM": "ZMB", "ZIM": "ZWE",
    "TAN": "TZA", "MAD": "MDG", "MTN": "MRT", "LBA": "LBY", "SUD": "SDN",
    "MAS": "MYS", "PHI": "PHL", "SIN": "SGP", "VIE": "VNM", "INA": "IDN",
    "IRN": "IRN", "IRI": "IRN", "SLO": "SVN", "LAT": "LVA", "KOS": "XKX",
    "KVX": "XKX", "ROM": "ROU", "TPE": "TWN",
}


def _canonical_country_code_safe(code: str | None) -> str | None:
    """Canonicalize country codes (using Track C's reep._canonical_country_code when available — PN-75)."""
    if not code:
        return None
    try:
        from . import reep as _reep_mod
        fn = getattr(_reep_mod, "_canonical_country_code", None)
        if fn is not None:
            res = fn(code)
            if res:
                return str(res).strip().upper()
    except Exception:
        pass
    norm = normalize_country_code(code) or str(code).strip().upper()
    if not norm:
        return None
    return _COUNTRY_CODE_ALIASES.get(norm, norm)


def _countries_compatible_safe(code_a: str | None, code_b: str | None) -> bool:
    """Delegate ISO2/ISO3/FIFA & UK home-nation country compatibility to reep.countries_compatible (PN-102)."""
    if not code_a or not code_b:
        return True
    try:
        from . import reep as _reep_mod
        fn = getattr(_reep_mod, "countries_compatible", None)
        if fn is not None:
            return bool(fn(code_a, code_b))
    except Exception:
        pass
    ca = _canonical_country_code_safe(code_a)
    cb = _canonical_country_code_safe(code_b)
    return not ca or not cb or ca == cb


def _is_reep_pair_quarantined(conn, opta_key: str, tm_key: str) -> bool:
    """Return True if either provider key is quarantined in `ops.reep_links` or `ops.provider_links`."""
    if conn.execute("SELECT to_regclass('ops.reep_links') IS NOT NULL").fetchone()[0]:
        if conn.execute(
            """SELECT EXISTS (
                 SELECT 1 FROM ops.reep_links
                 WHERE entity_type = 'player' AND status = 'quarantined'
                   AND ((target_provider = 'opta' AND target_key = %s)
                        OR (anchor_provider = 'opta' AND anchor_key = %s)
                        OR (target_provider = 'transfermarkt' AND target_key = %s)
                        OR (anchor_provider = 'transfermarkt' AND anchor_key = %s))
               )""",
            (opta_key, opta_key, tm_key, tm_key),
        ).fetchone()[0]:
            return True
    if conn.execute("SELECT to_regclass('ops.provider_links') IS NOT NULL").fetchone()[0]:
        if conn.execute(
            """SELECT EXISTS (
                 SELECT 1 FROM ops.provider_links
                 WHERE entity_type = 'player' AND quarantined_at IS NOT NULL
                   AND ((provider = 'opta' AND provider_key = %s)
                        OR (provider = 'transfermarkt' AND provider_key = %s))
               )""",
            (opta_key, tm_key),
        ).fetchone()[0]:
            return True
    return False


def _cleanup_wrong_homonym_tm_history_tx(
    cur,
    from_pid: int,
    to_pid: int | None,
    tm_keys: list[str],
    *,
    move_to_target: bool = False,
) -> None:
    """Move or delete wrong-homonym Transfermarkt observations & history tables from `from_pid` (PN-74 / P1-10)."""
    # Authorize Transfermarkt history deletion under keep_transfermarkt_history trigger (139_transfermarkt_history.sql).
    cur.execute("SET LOCAL vega.allow_history_delete = 'on'")
    can_move = bool(move_to_target and to_pid is not None and to_pid != from_pid)
    # 1. core.player_fact_observations (PK (source, source_player_id), UNIQUE (source, player_id))
    #    Require BOTH transfermarkt source AND exact wrong-homonym source_player_id (never touch other sources or valid TM IDs!).
    tm_list = [str(k) for k in (tm_keys or ()) if k]
    if tm_list and cur.execute("SELECT to_regclass('core.player_fact_observations') IS NOT NULL").fetchone()[0]:
        if can_move:
            cur.execute(
                """DELETE FROM core.player_fact_observations f
                   WHERE f.player_id = %s
                     AND f.source ILIKE '%%transfermarkt%%'
                     AND f.source_player_id = ANY(%s)
                     AND EXISTS (
                       SELECT 1 FROM core.player_fact_observations t
                       WHERE t.source = f.source AND t.player_id = %s
                     )""",
                (from_pid, tm_list, to_pid),
            )
            cur.execute(
                """UPDATE core.player_fact_observations
                   SET player_id = %s
                   WHERE player_id = %s
                     AND source ILIKE '%%transfermarkt%%'
                     AND source_player_id = ANY(%s)""",
                (to_pid, from_pid, tm_list),
            )
        else:
            cur.execute(
                """DELETE FROM core.player_fact_observations
                   WHERE player_id = %s
                     AND source ILIKE '%%transfermarkt%%'
                     AND source_player_id = ANY(%s)""",
                (from_pid, tm_list),
            )

    # 2. All 6 Transfermarkt-sourced core history tables
    keyed_tm_tables = (
        ("player_market_values", ("valued_at", "source")),
        ("player_contracts", ("team_id", "start_date")),
        ("player_national_caps", ("team_id", "as_of")),
        ("player_career_seasons", ("season_label", "team_id", "competition_name")),
    )
    for tbl, extra_pk in keyed_tm_tables:
        if not cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f"core.{tbl}",)).fetchone()[0]:
            continue
        t_id = sql.Identifier(tbl)
        if can_move:
            eq_cond = sql.SQL(" AND ").join(
                sql.SQL("t.{c} IS NOT DISTINCT FROM f.{c}").format(c=sql.Identifier(c)) for c in extra_pk
            )
            cur.execute(
                sql.SQL(
                    """DELETE FROM core.{t} f
                       WHERE f.player_id = %s AND f.source = 'transfermarkt'
                         AND EXISTS (
                           SELECT 1 FROM core.{t} t
                           WHERE t.player_id = %s AND {eq}
                         )"""
                ).format(t=t_id, eq=eq_cond),
                (from_pid, to_pid),
            )
            cur.execute(
                sql.SQL("UPDATE core.{t} SET player_id = %s, updated_at = now() WHERE player_id = %s AND source = 'transfermarkt'").format(t=t_id),
                (to_pid, from_pid),
            )
        else:
            cur.execute(
                sql.SQL("DELETE FROM core.{t} WHERE player_id = %s AND source = 'transfermarkt'").format(t=t_id),
                (from_pid,),
            )

    # player_transfers: coalesce matching source_key rows, NEVER drop distinct non-NULL source_keys via natural fallback!
    if cur.execute("SELECT to_regclass('core.player_transfers') IS NOT NULL").fetchone()[0]:
        if can_move:
            # R4-P1-1: Lock both players' Transfermarkt transfers in deterministic id order FOR UPDATE
            # BEFORE coalescing, copying player_transfer_absences, and deleting f (blocking concurrent
            # transfermarkt.py FK FOR KEY SHARE inserts between copy and ON DELETE CASCADE!).
            cur.execute(
                "SELECT id FROM core.player_transfers WHERE player_id = ANY(%s) AND source = 'transfermarkt' ORDER BY id FOR UPDATE",
                (sorted([from_pid, to_pid]),),
            )
            pt_cols = {
                str(r[0])
                for r in cur.execute(
                    """SELECT column_name FROM information_schema.columns
                       WHERE table_schema = 'core' AND table_name = 'player_transfers'"""
                ).fetchall()
            }
            has_skey = "source_key" in pt_cols
            if has_skey:
                coalesce_cols = [
                    c for c in (
                        "transfer_date", "from_team_id", "to_team_id", "kind", "fee_eur",
                        "season_label", "from_provider_club", "to_provider_club",
                        "market_value_eur", "contract_until",
                    )
                    if c in pt_cols
                ]
                if coalesce_cols:
                    set_sql = sql.SQL(", ").join(
                        sql.SQL("{c} = coalesce(t.{c}, f.{c})").format(c=sql.Identifier(c))
                        for c in coalesce_cols
                    )
                    cur.execute(
                        sql.SQL(
                            """UPDATE core.player_transfers t
                               SET {sets}, updated_at = now()
                               FROM core.player_transfers f
                               WHERE t.player_id = %s AND t.source = 'transfermarkt'
                                 AND f.player_id = %s AND f.source = 'transfermarkt'
                                 AND f.source_key IS NOT NULL AND t.source_key = f.source_key"""
                        ).format(sets=set_sql),
                        (to_pid, from_pid),
                    )
                # R3-P0-3: Copy player_transfer_absences from f.id -> t.id BEFORE deleting same-key f (ON DELETE CASCADE)!
                if cur.execute("SELECT to_regclass('core.player_transfer_absences') IS NOT NULL").fetchone()[0]:
                    cur.execute(
                        """INSERT INTO core.player_transfer_absences(transfer_id, source_key, absent_since, seen_again_on)
                           SELECT t.id, a.source_key, a.absent_since, a.seen_again_on
                           FROM core.player_transfer_absences a
                           JOIN core.player_transfers f ON f.id = a.transfer_id
                           JOIN core.player_transfers t
                             ON t.player_id = %s AND t.source = 'transfermarkt'
                            AND f.source_key IS NOT NULL AND t.source_key = f.source_key
                           WHERE f.player_id = %s AND f.source = 'transfermarkt'
                           ON CONFLICT (transfer_id, absent_since) DO NOTHING""",
                        (to_pid, from_pid),
                    )
                cur.execute(
                    """DELETE FROM core.player_transfers f
                       WHERE f.player_id = %s AND f.source = 'transfermarkt'
                         AND EXISTS (
                           SELECT 1 FROM core.player_transfers t
                           WHERE t.player_id = %s AND t.source = 'transfermarkt'
                             AND (
                               (f.source_key IS NOT NULL AND t.source_key = f.source_key)
                               OR (
                                 f.source_key IS NULL AND t.source_key IS NULL
                                 AND t.transfer_date IS NOT DISTINCT FROM f.transfer_date
                                 AND t.from_team_id IS NOT DISTINCT FROM f.from_team_id
                                 AND t.to_team_id IS NOT DISTINCT FROM f.to_team_id
                                 AND t.kind IS NOT DISTINCT FROM f.kind
                               )
                             )
                         )""",
                    (from_pid, to_pid),
                )
            else:
                cur.execute(
                    """DELETE FROM core.player_transfers f
                       WHERE f.player_id = %s AND f.source = 'transfermarkt'
                         AND EXISTS (
                           SELECT 1 FROM core.player_transfers t
                           WHERE t.player_id = %s AND t.source = 'transfermarkt'
                             AND t.transfer_date IS NOT DISTINCT FROM f.transfer_date
                             AND t.from_team_id IS NOT DISTINCT FROM f.from_team_id
                             AND t.to_team_id IS NOT DISTINCT FROM f.to_team_id
                             AND t.kind IS NOT DISTINCT FROM f.kind
                         )""",
                    (from_pid, to_pid),
                )
            cur.execute(
                "UPDATE core.player_transfers SET player_id = %s, updated_at = now() WHERE player_id = %s AND source = 'transfermarkt'",
                (to_pid, from_pid),
            )
        else:
            cur.execute(
                "DELETE FROM core.player_transfers WHERE player_id = %s AND source = 'transfermarkt'",
                (from_pid,),
            )

    if cur.execute("SELECT to_regclass('core.player_injuries') IS NOT NULL").fetchone()[0]:
        if can_move:
            cur.execute(
                """DELETE FROM core.player_injuries f
                   WHERE f.player_id = %s AND f.source = 'transfermarkt'
                     AND EXISTS (
                       SELECT 1 FROM core.player_injuries t
                       WHERE t.player_id = %s AND t.source = 'transfermarkt'
                         AND t.start_date IS NOT DISTINCT FROM f.start_date
                         AND t.end_date IS NOT DISTINCT FROM f.end_date
                         AND t.label IS NOT DISTINCT FROM f.label
                     )""",
                (from_pid, to_pid),
            )
            cur.execute(
                "UPDATE core.player_injuries SET player_id = %s, updated_at = now() WHERE player_id = %s AND source = 'transfermarkt'",
                (to_pid, from_pid),
            )
        else:
            cur.execute(
                "DELETE FROM core.player_injuries WHERE player_id = %s AND source = 'transfermarkt'",
                (from_pid,),
            )

    # R2-P0-4 + R3-P0-3 + R4-P1-1: Move/delete Transfermarkt core.player_suspensions (matching on
    # (start_date, competition_code, label) and coalescing end_date/days/matches_missed/matches_possible/
    # competition_id/season_year/as_of/absent_since under deterministic id lock before deduplication)!
    if cur.execute("SELECT to_regclass('core.player_suspensions') IS NOT NULL").fetchone()[0]:
        if can_move:
            cur.execute(
                "SELECT id FROM core.player_suspensions WHERE player_id = ANY(%s) AND source = 'transfermarkt' ORDER BY id FOR UPDATE",
                (sorted([from_pid, to_pid]),),
            )
            cur.execute(
                """UPDATE core.player_suspensions t
                   SET end_date = coalesce(t.end_date, f.end_date),
                       days = coalesce(t.days, f.days),
                       matches_missed = coalesce(t.matches_missed, f.matches_missed),
                       matches_possible = coalesce(t.matches_possible, f.matches_possible),
                       competition_id = coalesce(t.competition_id, f.competition_id),
                       season_year = coalesce(t.season_year, f.season_year),
                       as_of = greatest(t.as_of, f.as_of),
                       absent_since = CASE
                         WHEN t.absent_since IS NULL OR f.absent_since IS NULL THEN NULL
                         ELSE least(t.absent_since, f.absent_since)
                       END,
                       updated_at = now()
                   FROM core.player_suspensions f
                   WHERE t.player_id = %s AND t.source = 'transfermarkt'
                     AND f.player_id = %s AND f.source = 'transfermarkt'
                     AND t.start_date IS NOT DISTINCT FROM f.start_date
                     AND t.competition_code IS NOT DISTINCT FROM f.competition_code
                     AND t.label IS NOT DISTINCT FROM f.label""",
                (to_pid, from_pid),
            )
            cur.execute(
                """DELETE FROM core.player_suspensions f
                   WHERE f.player_id = %s AND f.source = 'transfermarkt'
                     AND EXISTS (
                       SELECT 1 FROM core.player_suspensions t
                       WHERE t.player_id = %s AND t.source = 'transfermarkt'
                         AND t.start_date IS NOT DISTINCT FROM f.start_date
                         AND t.competition_code IS NOT DISTINCT FROM f.competition_code
                         AND t.label IS NOT DISTINCT FROM f.label
                     )""",
                (from_pid, to_pid),
            )
            cur.execute(
                "UPDATE core.player_suspensions SET player_id = %s, updated_at = now() WHERE player_id = %s AND source = 'transfermarkt'",
                (to_pid, from_pid),
            )
        else:
            cur.execute(
                "DELETE FROM core.player_suspensions WHERE player_id = %s AND source = 'transfermarkt'",
                (from_pid,),
            )


class _AbortPass1Pair(Exception):
    """Per-pair transactional abort in Pass 1 (e.g. concurrent Reep ledger quarantine)."""


def _adoption_reep_compatible(
    cur,
    adopt_pid: int,
    okey: str,
    bio: dict,
    reep_index,
    kh_mids: set[int] | list[int] | None = None,
) -> bool:
    """Verify a NULL-DOB hijacker adoption candidate via 1:1 Reep opta<->transfermarkt bijection under lock (PN-75 / PN-99)."""
    from .reep import verify_reep_player_pair_guards

    if not okey or reep_index is None:
        return False
    _reep_id, tm_key, err = reep_index.resolve_1to1_detailed("player", "opta", okey, "transfermarkt")
    if err is not None or not tm_key:
        return False
    ok_g, _rid_g, _reason_g = verify_reep_player_pair_guards(
        cur, reep_index, opta_key=okey, entity_id=adopt_pid, tm_key=str(tm_key),
        opta_match_ids=kh_mids, corroborated=False, require_ledger=True,
    )
    if not ok_g:
        return False
    row = cur.execute(
        """SELECT p.name, p.birth_date, p.country_code, pp.name AS tm_name, pp.birth_date AS tm_dob,
                  (SELECT array_agg(en.name) FROM core.entity_names en
                   WHERE en.entity_type = 'player' AND en.entity_id = p.id AND en.source = 'pitchapi') AS pa_names
           FROM core.players p
           JOIN core.provider_ids pi_pa
             ON pi_pa.entity_type = 'player' AND pi_pa.entity_id = p.id AND pi_pa.provider = 'pitchapi' AND pi_pa.is_current
           JOIN core.provider_ids pi_tm
             ON pi_tm.entity_type = 'player' AND pi_tm.entity_id = p.id AND pi_tm.provider = 'transfermarkt'
            AND pi_tm.provider_key = %s AND pi_tm.is_current
           LEFT JOIN core.provider_players pp
             ON pp.provider = 'transfermarkt' AND pp.provider_key = pi_tm.provider_key
           WHERE p.id = %s AND p.merged_into IS NULL
             AND NOT EXISTS (
               SELECT 1 FROM core.provider_ids po
               WHERE po.entity_type = 'player' AND po.entity_id = p.id AND po.provider = 'opta' AND po.is_current
             )""",
        (tm_key, adopt_pid),
    ).fetchone()
    if not row:
        return False
    pname, pdob, pcc, tm_name, tm_dob, pa_names = row
    bio_names = _bio_match_names(bio, allow_mononym_disp=True)
    if not bio_names:
        return False
    cand_names = [n for n in (pname, tm_name, *(pa_names or ())) if n]
    if not cand_names or not any(_names_match_strict(cn, bn) for cn in cand_names for bn in bio_names):
        return False
    if pname and not any(_names_match_strict(pname, bn) for bn in bio_names):
        return False
    if tm_name and not any(_names_match_strict(tm_name, bn) for bn in bio_names):
        return False
    strong_bio_name = _has_strong_name_pair(cand_names, bio_names)
    bio_dob = bio.get("dob")
    if bio_dob is not None:
        if pdob is not None and not _dobs_compatible(pdob, bio_dob, strong_name=strong_bio_name):
            return False
        if tm_dob is not None and not _dobs_compatible(tm_dob, bio_dob, strong_name=strong_bio_name):
            return False
    if pdob is not None and tm_dob is not None and not _dobs_compatible(pdob, tm_dob, strong_name=_has_strong_name_pair([pname], [tm_name])):
        return False
    if not _countries_compatible_safe(bio.get("country_code"), pcc):
        return False
    if kh_mids:
        kh_list = sorted({int(m) for m in kh_mids})
        if kh_list and cur.execute(
            "SELECT EXISTS (SELECT 1 FROM core.lineup_players WHERE player_id = %s AND match_id = ANY(%s))",
            (adopt_pid, kh_list),
        ).fetchone()[0]:
            return False
    return True


def _find_hijacker_adoption_candidate(
    conn,
    bio: dict,
    excluded_pids: set[int],
    *,
    okey: str | None = None,
    reep_index=None,
    kh_mids: set[int] | list[int] | None = None,
) -> int | None:
    """Find a UNIQUE active Opta-key-less PitchAPI/TM player matching `bio`:
    - When `bio.dob` is present: ONE coherent anchor matches BOTH bio full_name AND DOB with zero anchor contradiction.
    - When `bio.dob` is NULL and `reep_index` is provided (PN-75): exact 1:1 non-quarantined Reep opta<->transfermarkt
      match to a unique active PitchAPI+TM player with compatible name, zero country/DOB contradiction, and zero match co-appearance!
    (Always re-verified under FOR UPDATE before adoption!)
    """
    dob = bio.get("dob")
    if dob is None:
        if not okey or reep_index is None:
            return None
        _reep_id, tm_key, err = reep_index.resolve_1to1_detailed("player", "opta", okey, "transfermarkt")
        if err is not None or not tm_key or _is_reep_pair_quarantined(conn, okey, tm_key):
            return None
        cands = conn.execute(
            """SELECT DISTINCT p.id
               FROM core.players p
               JOIN core.provider_ids pi_pa
                 ON pi_pa.entity_type = 'player' AND pi_pa.entity_id = p.id AND pi_pa.provider = 'pitchapi' AND pi_pa.is_current
               JOIN core.provider_ids pi_tm
                 ON pi_tm.entity_type = 'player' AND pi_tm.entity_id = p.id AND pi_tm.provider = 'transfermarkt'
                AND pi_tm.provider_key = %s AND pi_tm.is_current
               WHERE p.merged_into IS NULL
                 AND NOT EXISTS (
                   SELECT 1 FROM core.provider_ids po
                   WHERE po.entity_type = 'player' AND po.entity_id = p.id AND po.provider = 'opta' AND po.is_current
                 )""",
            (tm_key,),
        ).fetchall()
        matched_r = [
            int(r[0]) for r in cands
            if int(r[0]) not in excluded_pids
            and _adoption_reep_compatible(conn, int(r[0]), okey, bio, reep_index, kh_mids=kh_mids)
        ]
        return matched_r[0] if len(matched_r) == 1 else None

    full_name = bio.get("full_name") or bio.get("player_name")
    if not full_name or _is_abbreviated_player_name(full_name):
        return None
    cands = conn.execute(
        """SELECT p.id, p.name, p.birth_date, pp.name AS tm_name, pp.birth_date AS tm_dob,
                  (SELECT array_agg(en.name) FROM core.entity_names en
                   WHERE en.entity_type = 'player' AND en.entity_id = p.id AND en.source = 'pitchapi') AS pa_names
           FROM core.players p
           LEFT JOIN core.provider_ids pi_tm
             ON pi_tm.entity_type = 'player' AND pi_tm.entity_id = p.id AND pi_tm.provider = 'transfermarkt' AND pi_tm.is_current
           LEFT JOIN core.provider_players pp
             ON pp.provider = 'transfermarkt' AND pp.provider_key = pi_tm.provider_key
           WHERE p.merged_into IS NULL
             AND NOT EXISTS (
               SELECT 1 FROM core.provider_ids po
               WHERE po.entity_type = 'player' AND po.entity_id = p.id AND po.provider = 'opta' AND po.is_current
             )
             AND (
               (p.birth_date IS NOT NULL AND abs(p.birth_date - %s::date) <= 1)
               OR (pp.birth_date IS NOT NULL AND abs(pp.birth_date - %s::date) <= 1)
             )""",
        (dob, dob),
    ).fetchall()
    matched = []
    for pid, pname, pdob, tm_name, tm_dob, pa_names in cands:
        if pid in excluded_pids:
            continue
        if _adoption_profile_compatible(bio, pname, pdob, tm_name, tm_dob, pa_names):
            matched.append(pid)
    return matched[0] if len(matched) == 1 else None


def _create_hijacker_row(cur, okey: str, bio: dict) -> int:
    full_name = bio.get("full_name") or bio.get("player_name") or f"Opta {okey[:8]}"
    dob = bio.get("dob")
    cc = bio.get("country_code")
    valid_cc = None
    if cc and cur.execute("SELECT 1 FROM core.countries WHERE code = %s", (cc,)).fetchone():
        valid_cc = cc
    return cur.execute(
        "INSERT INTO core.players(name, birth_date, country_code, height_cm) VALUES (%s, %s, %s, %s) RETURNING id",
        (_strip_invisible_chars(full_name), dob, valid_cc, bio.get("height_cm")),
    ).fetchone()[0]


_ASSET_LOCAL_FILENAMES: dict[str, tuple[str, ...]] = {
    "opta_fixtures": ("opta_fixtures.parquet",),
    "opta_players": ("opta_players.parquet",),
    "opta_lineups": ("opta_lineups.parquet",),
    "opta_events": ("opta_events.parquet",),
    "opta_shot_events": ("opta_shot_events.parquet",),
    "opta_player_stats": ("opta_player_stats.parquet",),
    "opta_xmetrics_bymatch": ("opta_xmetrics_bymatch.parquet",),
}


def _materialize_asset_if_needed(asset_kind: str, scratch: Path, token: str | None) -> tuple[Path, bool]:
    from .sync import _materialize_ephemeral

    # P2-2: Reuse already-present local scratch asset before hitting GitHub API!
    for local_name in _ASSET_LOCAL_FILENAMES.get(asset_kind, ()):
        cand = scratch / local_name
        if cand.is_file():
            return cand, False

    assets = discover_github_assets(token=token or os.environ.get("GITHUB_TOKEN"))
    target = next((a for a in assets if classify_asset(a["release_tag"], a["name"]) == asset_kind), None)
    if target is None:
        raise RuntimeError(f"MISSING_PANNADATA_ASSET: {asset_kind}")
    mat = _materialize_ephemeral(target, scratch, token=token or os.environ.get("GITHUB_TOKEN"))
    return mat[0], mat[1]


def _iter_parquet_filtered_batches(path: Path, target_omids: set[str], wanted_cols: tuple[str, ...]):
    """Stream Parquet batches with C++ predicate pushdown (`match_id IN target_omids`) and column projection (PN-70)."""
    if not target_omids or not path.is_file():
        return
    dset = ds.dataset(path, format="parquet")
    schema_names = set(dset.schema.names)
    if "match_id" not in schema_names:
        return
    avail_cols = [c for c in wanted_cols if c in schema_names]
    if "match_id" not in avail_cols:
        avail_cols.insert(0, "match_id")
    f_type = dset.schema.field("match_id").type
    omids_sorted = sorted(target_omids)
    if pa.types.is_string(f_type) or pa.types.is_large_string(f_type):
        flt = pc.field("match_id").isin(omids_sorted)
    else:
        flt = pc.field("match_id").cast(pa.string()).isin(omids_sorted)
    scanner = dset.scanner(columns=avail_cols, filter=flt, batch_size=32768)
    for batch in scanner.to_batches():
        if batch.num_rows > 0:
            yield batch.num_rows, batch.to_pydict()


# Fixture/bio metadata columns in opta_player_stats.parquet that are NOT player gameplay stats (PN-86..PN-88).
_OPTA_PS_METADATA_COLS = frozenset({
    "match_id", "match_date", "match_description", "player_id", "player_name",
    "first_name", "last_name", "shirt_number", "position", "position_side",
    "formation_place", "team_id", "team_name", "team_position", "team_formation",
    "home_score", "away_score", "competition", "season", "dob_raw",
    "sub_position", "captain", "known_name", "short_first_name", "short_last_name",
    "team_average_age",
})
_OPTA_PS_CORE_STAT_COLS = (
    "touches", "gameStarted", "totalSubOn", "totalSubOff",
    "accuratePass", "totalPass", "totalScoringAtt", "saves",
    "goals", "goalAssist", "yellowCard", "redCard", "secondYellow",
)
# Card-only columns that can legitimately be non-zero for an unused bench substitute (PN-91).
_OPTA_PS_CARD_ONLY_COLS = frozenset({
    "yellowCard", "redCard", "secondYellow", "totalYellowCard", "totalRedCard", "card",
})
# Opta match_actions type_code values that do NOT represent on-pitch gameplay (17=Card, 43=DeletedEvent — PN-91).
_NON_PLAYING_OPTA_ACTION_CODES = (17, 43)
_BENCH_CARD_EVENT_TYPES = ("yellow_card", "red_card", "second_yellow")


def _load_player_opta_aliases(cur, pids: list[int] | set[int]) -> dict[int, set[str]]:
    """Load ALL Opta keys attached to `pids` OR transitively merged into `pids` via `core.players.merged_into` (P0-4)."""
    pid_list = sorted({int(p) for p in pids if p is not None})
    out: dict[int, set[str]] = defaultdict(set)
    if not pid_list:
        return out
    for root_id, pkey in cur.execute(
        """WITH RECURSIVE tree(root_id, pid) AS (
             SELECT id, id FROM core.players WHERE id = ANY(%s)
             UNION
             SELECT t.root_id, p.id FROM core.players p JOIN tree t ON p.merged_into = t.pid
           )
           SELECT DISTINCT t.root_id, pi.provider_key
           FROM tree t
           JOIN core.provider_ids pi
             ON pi.entity_type = 'player' AND pi.provider = 'opta' AND pi.entity_id = t.pid""",
        (pid_list,),
    ).fetchall():
        if pkey:
            out[int(root_id)].add(str(pkey))
    return out


def _player_has_match_activity(cur, sid: int, mid: int, pid: int, opta_aliases: set[str] | list[str] | None = None) -> bool:
    """Return True if `pid` (or any unresolved `source_player_key` in `opta_aliases`) has actions/events/shots (P1-5b)."""
    alias_list = sorted({str(a) for a in (opta_aliases or ()) if a})
    if alias_list:
        return bool(
            cur.execute(
                """SELECT EXISTS (
                     SELECT 1 FROM core.match_actions
                     WHERE season_id = %s AND match_id = %s
                       AND (player_id = %s OR (player_id IS NULL AND source_player_key = ANY(%s)))
                   )
                   OR EXISTS (
                     SELECT 1 FROM core.match_events
                     WHERE season_id = %s AND match_id = %s AND (player_id = %s OR related_player_id = %s)
                   )
                   OR EXISTS (
                     SELECT 1 FROM core.shots
                     WHERE season_id = %s AND match_id = %s AND (player_id = %s OR keeper_id = %s)
                   )""",
                (sid, mid, pid, alias_list, sid, mid, pid, pid, sid, mid, pid, pid),
            ).fetchone()[0]
        )
    return bool(
        cur.execute(
            """SELECT EXISTS (SELECT 1 FROM core.match_actions WHERE season_id=%s AND match_id=%s AND player_id=%s)
               OR EXISTS (SELECT 1 FROM core.match_events WHERE season_id=%s AND match_id=%s AND (player_id=%s OR related_player_id=%s))
               OR EXISTS (SELECT 1 FROM core.shots WHERE season_id=%s AND match_id=%s AND (player_id=%s OR keeper_id=%s))""",
            (sid, mid, pid, sid, mid, pid, pid, sid, mid, pid, pid),
        ).fetchone()[0]
    )


def _scan_opta_player_stats_presence(
    ps_file: Path,
    target_omids: set[str],
    *,
    include_game_started_by_team: bool = False,
) -> dict:
    """Vectorized C++ predicate-pushdown scan of `opta_player_stats.parquet` for `target_omids` (PN-86..PN-88 / P1-3).

    Distinguishes:
    - `present_omids`: attested matches (`>= 1` player with finite `minsPlayed > 0` and zero corrupt null `player_id` rows)
    - `played_mins_by_omid`: `{omid: {opid: max_mins}}` where finite `minsPlayed > 0` (ceiling to `>= 1` for fractional mins)
    - `pos_stat_no_mins_by_omid`: `{omid: {opid}}` where `minsPlayed` is NULL/0/invalid YET ANY numeric/Decimal/string gameplay
      stat col is non-zero, negative, `NaN`/`inf`, or unparseable non-empty string (unconditional veto!)
    - `zero_stat_null_mins_by_omid`: `{omid: {opid}}` where `minsPlayed IS NULL` and ALL gameplay stat cols are NULL/finite 0
    - `explicit_zero_by_omid`: `{omid: {opid}}` where finite `minsPlayed == 0` and ALL gameplay stat cols are NULL/finite 0
    - `has_touches_col`: whether `touches` exists in `opta_player_stats.parquet` schema (required to trust `minsPlayed IS NULL`!)
    - `game_started_by_omid_tid` (when `include_game_started_by_team=True`): `{(omid, raw_tid): {opid}}` where `gameStarted == 1`
    """
    if not ps_file.is_file():
        raise FileNotFoundError(f"MISSING_OPTA_PLAYER_STATS_FILE: {ps_file}")
    dset = ds.dataset(ps_file, format="parquet")
    schema_names = set(dset.schema.names)
    req_ps_cols = {"match_id", "player_id", "minsPlayed"}
    missing_ps_cols = sorted(req_ps_cols - schema_names)
    if missing_ps_cols:
        raise ValueError(f"MISSING_REQUIRED_COLUMNS: opta_player_stats missing {missing_ps_cols}")

    has_touches_col = "touches" in schema_names
    numeric_stat_cols: list[str] = []
    str_stat_cols: list[str] = []
    for field in dset.schema:
        fname = field.name
        if fname in _OPTA_PS_METADATA_COLS or fname == "minsPlayed":
            continue
        if pa.types.is_floating(field.type) or pa.types.is_integer(field.type) or pa.types.is_decimal(field.type):
            numeric_stat_cols.append(fname)
        elif not pa.types.is_null(field.type):
            str_stat_cols.append(fname)

    proj_cols = ["match_id", "player_id", "minsPlayed", *numeric_stat_cols, *str_stat_cols]
    has_tid = include_game_started_by_team and "team_id" in schema_names
    has_gs = include_game_started_by_team and "gameStarted" in schema_names
    if has_tid and "team_id" not in proj_cols:
        proj_cols.append("team_id")
    if has_gs and "gameStarted" not in proj_cols:
        proj_cols.append("gameStarted")

    present_omids: set[str] = set()
    corrupt_omids: set[str] = set()
    played_mins_by_omid: dict[str, dict[str, int]] = defaultdict(dict)
    pos_stat_no_mins_by_omid: dict[str, set[str]] = defaultdict(set)
    zero_stat_null_mins_by_omid: dict[str, set[str]] = defaultdict(set)
    explicit_zero_by_omid: dict[str, set[str]] = defaultdict(set)
    card_only_null_mins_by_omid: dict[str, set[str]] = defaultdict(set)
    card_only_explicit_zero_by_omid: dict[str, set[str]] = defaultdict(set)
    non_card_veto_by_omid: dict[str, set[str]] = defaultdict(set)
    game_started_by_omid_tid: dict[tuple[str, str], set[str]] = defaultdict(set)

    non_card_str_indices = frozenset(idx for idx, sc in enumerate(str_stat_cols) if sc not in _OPTA_PS_CARD_ONLY_COLS)

    if target_omids:
        f_type = dset.schema.field("match_id").type
        omids_sorted = sorted(target_omids)
        if pa.types.is_string(f_type) or pa.types.is_large_string(f_type):
            flt = pc.field("match_id").isin(omids_sorted)
        else:
            flt = pc.field("match_id").cast(pa.string()).isin(omids_sorted)
        scanner = dset.scanner(columns=proj_cols, filter=flt, batch_size=32768)
        for batch in scanner.to_batches():
            n = batch.num_rows
            if n <= 0:
                continue
            any_veto_arr = None
            non_card_veto_arr = None
            for sc in numeric_stat_cols:
                col_a = batch.column(sc)
                c_f = pc.cast(col_a, pa.float64()) if pa.types.is_decimal(col_a.type) else col_a
                # Non-null AND NOT equal to 0 -> catches > 0, < 0, NaN, +inf, -inf!
                veto_mask = pc.and_(pc.is_valid(c_f), pc.invert(pc.fill_null(pc.equal(c_f, 0), False)))
                any_veto_arr = veto_mask if any_veto_arr is None else pc.or_(any_veto_arr, veto_mask)
                if sc not in _OPTA_PS_CARD_ONLY_COLS:
                    non_card_veto_arr = veto_mask if non_card_veto_arr is None else pc.or_(non_card_veto_arr, veto_mask)
                else:
                    # Corrupt card values (NaN, +-inf, or < 0) MUST veto card-only classification!
                    c_dbl = pc.cast(c_f, pa.float64())
                    bad_card_mask = pc.and_(
                        pc.is_valid(c_dbl),
                        pc.or_(pc.invert(pc.fill_null(pc.is_finite(c_dbl), True)), pc.fill_null(pc.less(c_dbl, 0), False)),
                    )
                    non_card_veto_arr = bad_card_mask if non_card_veto_arr is None else pc.or_(non_card_veto_arr, bad_card_mask)
            any_veto_list = any_veto_arr.to_pylist() if any_veto_arr is not None else [False] * n
            non_card_veto_list = non_card_veto_arr.to_pylist() if non_card_veto_arr is not None else [False] * n
            m_col = batch.column("match_id").to_pylist()
            p_col = batch.column("player_id").to_pylist()
            mins_col = batch.column("minsPlayed").to_pylist()
            str_cols_py = [batch.column(sc).to_pylist() for sc in str_stat_cols]
            t_col = batch.column("team_id").to_pylist() if has_tid else None
            gs_col = batch.column("gameStarted").to_pylist() if has_gs else None

            for i in range(n):
                omid = safe_str(m_col[i])
                if not omid or omid not in target_omids:
                    continue
                opid = safe_str(p_col[i])
                if not opid:
                    corrupt_omids.add(omid)
                    continue
                mins_raw = mins_col[i]
                mins_empty = (mins_raw is None) or (isinstance(mins_raw, str) and not mins_raw.strip())
                mins_f: float | None = None
                mins_invalid = False
                if not mins_empty:
                    mins_f = safe_real(mins_raw)
                    if mins_f is None or not math.isfinite(mins_f) or mins_f < 0:
                        mins_invalid = True
                has_veto = bool(any_veto_list[i]) or mins_invalid
                has_non_card_veto = bool(non_card_veto_list[i]) or mins_invalid
                if str_cols_py:
                    for sc_idx, sc_vals in enumerate(str_cols_py):
                        sv = sc_vals[i]
                        if sv is None:
                            continue
                        if isinstance(sv, str) and not sv.strip():
                            continue
                        rv = safe_real(sv)
                        if rv is None or not math.isfinite(rv) or rv != 0.0:
                            has_veto = True
                            if sc_idx in non_card_str_indices or rv is None or not math.isfinite(rv) or rv < 0.0:
                                has_non_card_veto = True
                if has_non_card_veto:
                    non_card_veto_by_omid[omid].add(opid)
                if not mins_invalid and mins_f is not None and mins_f > 0:
                    mins_i = max(1, int(math.ceil(mins_f)))
                    present_omids.add(omid)
                    prev_m = played_mins_by_omid[omid].get(opid, 0)
                    if mins_i > prev_m:
                        played_mins_by_omid[omid][opid] = mins_i
                elif has_veto:
                    pos_stat_no_mins_by_omid[omid].add(opid)
                    if not has_non_card_veto:
                        if mins_empty:
                            card_only_null_mins_by_omid[omid].add(opid)
                        else:
                            card_only_explicit_zero_by_omid[omid].add(opid)
                elif mins_empty:
                    zero_stat_null_mins_by_omid[omid].add(opid)
                else:
                    explicit_zero_by_omid[omid].add(opid)
                if has_tid and has_gs:
                    gs_v = safe_smallint(gs_col[i])
                    if gs_v == 1:
                        otid = safe_str(t_col[i])
                        if otid:
                            game_started_by_omid_tid[(omid, otid)].add(opid)

    for omid, nc_set in non_card_veto_by_omid.items():
        if omid in card_only_null_mins_by_omid:
            card_only_null_mins_by_omid[omid] -= nc_set
        if omid in card_only_explicit_zero_by_omid:
            card_only_explicit_zero_by_omid[omid] -= nc_set
    present_omids -= corrupt_omids
    return {
        "has_touches_col": has_touches_col,
        "present_omids": present_omids,
        "corrupt_omids": corrupt_omids,
        "played_mins_by_omid": played_mins_by_omid,
        "pos_stat_no_mins_by_omid": pos_stat_no_mins_by_omid,
        "zero_stat_null_mins_by_omid": zero_stat_null_mins_by_omid,
        "explicit_zero_by_omid": explicit_zero_by_omid,
        "card_only_null_mins_by_omid": card_only_null_mins_by_omid,
        "card_only_explicit_zero_by_omid": card_only_explicit_zero_by_omid,
        "game_started_by_omid_tid": game_started_by_omid_tid,
    }


def _scan_opta_lineups_unused_sub_info(lu_file: Path, target_omids: set[str]) -> dict:
    """Predicate-pushdown scan of `opta_lineups.parquet` for unused-bench-sub attestation (PN-86, PN-88, P1-3b).

    Requires `sub_on_minute` in schema (fails closed on missing column!).
    A player key `opid` on `omid` is placed in `lu_unused_by_omid[omid]` ONLY when every observed row
    for `(omid, opid)` affirmatively has finite `minutes_played == 0 AND is_starter IS FALSE` AND
    `sub_on_minute` is NULL/0 AND `sub_off_minute` (when present) is NULL/0.
    Any row with `minutes_played > 0`, fractional/invalid minutes, `is_starter IS TRUE/NULL`,
    `sub_on_minute != 0`, or `sub_off_minute != 0` places `opid` in `lu_non_unused_by_omid[omid]`.
    """
    if not lu_file.is_file():
        raise FileNotFoundError(f"MISSING_OPTA_LINEUPS_FILE: {lu_file}")
    dset = ds.dataset(lu_file, format="parquet")
    schema_names = set(dset.schema.names)
    req_lu_cols = {"match_id", "player_id", "minutes_played", "is_starter", "sub_on_minute"}
    missing_lu_cols = sorted(req_lu_cols - schema_names)
    if missing_lu_cols:
        raise ValueError(f"MISSING_REQUIRED_COLUMNS: opta_lineups missing {missing_lu_cols}")

    lu_unused_by_omid: dict[str, set[str]] = defaultdict(set)
    lu_non_unused_by_omid: dict[str, set[str]] = defaultdict(set)
    lu_played_mins_by_omid: dict[str, dict[str, int]] = defaultdict(dict)
    lu_corrupt_omids: set[str] = set()
    lu_present_omids: set[str] = set()

    def _is_null_or_zero_min(val) -> bool:
        if val is None:
            return True
        if isinstance(val, str) and not val.strip():
            return True
        fv = safe_real(val)
        return fv is not None and math.isfinite(fv) and fv == 0.0

    wanted = ("match_id", "player_id", "minutes_played", "is_starter", "sub_on_minute", "sub_off_minute")
    for n, cols in _iter_parquet_filtered_batches(lu_file, target_omids, wanted):
        m_col = cols["match_id"]
        p_col = cols["player_id"]
        mins_col = cols["minutes_played"]
        st_col = cols["is_starter"]
        sub_col = cols["sub_on_minute"]
        sub_off_col = cols.get("sub_off_minute")
        for i in range(n):
            omid = safe_str(m_col[i])
            if not omid or omid not in target_omids:
                continue
            opid = safe_str(p_col[i])
            if not opid:
                lu_corrupt_omids.add(omid)
                continue
            lu_present_omids.add(omid)
            mins_raw = mins_col[i]
            mins_f = None if (mins_raw is None or (isinstance(mins_raw, str) and not mins_raw.strip())) else safe_real(mins_raw)
            raw_st = st_col[i]
            if mins_f is not None and math.isfinite(mins_f) and mins_f > 0:
                mins_i = max(1, int(math.ceil(mins_f)))
                prev_m = lu_played_mins_by_omid[omid].get(opid, 0)
                if mins_i > prev_m:
                    lu_played_mins_by_omid[omid][opid] = mins_i
            sub_on_ok = _is_null_or_zero_min(sub_col[i])
            sub_off_ok = True if sub_off_col is None else _is_null_or_zero_min(sub_off_col[i])
            if (
                mins_f is not None and math.isfinite(mins_f) and mins_f == 0.0
                and raw_st is False
                and sub_on_ok
                and sub_off_ok
            ):
                lu_unused_by_omid[omid].add(opid)
            else:
                lu_non_unused_by_omid[omid].add(opid)

    for omid in lu_corrupt_omids:
        lu_unused_by_omid.pop(omid, None)
        lu_present_omids.discard(omid)
    for omid, non_set in lu_non_unused_by_omid.items():
        if omid in lu_unused_by_omid:
            lu_unused_by_omid[omid] -= non_set
    return {
        "lu_present_omids": lu_present_omids,
        "lu_unused_by_omid": lu_unused_by_omid,
        "lu_non_unused_by_omid": lu_non_unused_by_omid,
        "lu_played_mins_by_omid": lu_played_mins_by_omid,
        "lu_corrupt_omids": lu_corrupt_omids,
    }


def _scan_opta_events_for_omids(
    path: Path,
    omid_to_okeys: dict[str, set[str]],
) -> tuple[set[str], dict[str, list[tuple]]]:
    """Read ONLY target joint-match rows from `opta_events.parquet` matching `ingest.py:load_events` exactly (PN-70)."""
    from .ingest import _map_event_type

    present: set[str] = set()
    rows_by_omid: dict[str, list[tuple]] = defaultdict(list)
    wanted = (
        "match_id", "event_type", "event_id", "minute", "second", "team_id",
        "player_id", "assist_player_id", "player_on_id", "player_off_id",
    )
    for n, cols in _iter_parquet_filtered_batches(path, set(omid_to_okeys.keys()), wanted):
        has_ev_id = "event_id" in cols
        for i in range(n):
            omid = safe_str(cols["match_id"][i])
            if not omid or omid not in omid_to_okeys:
                continue
            ev_type, is_og, is_pen = _map_event_type(safe_str(cols["event_type"][i]) if "event_type" in cols else None)
            if not ev_type:
                continue
            present.add(omid)
            if ev_type == "substitution":
                # PN-94: Canonical Vega match_events contract (player_id=off, related_player_id=on)
                op_pid = safe_str(cols["player_off_id"][i]) if "player_off_id" in cols else None
                op_rel = safe_str(cols["player_on_id"][i]) if "player_on_id" in cols else None
            else:
                op_pid = safe_str(cols["player_id"][i]) if "player_id" in cols else None
                op_rel = None
            watch = omid_to_okeys[omid]
            if (op_pid not in watch) and (op_rel not in watch):
                continue
            ev_id = safe_str(cols["event_id"][i]) if has_ev_id else None
            minute = safe_smallint(cols["minute"][i]) if "minute" in cols else None
            second = (safe_smallint(cols["second"][i]) if "second" in cols else None) or 0
            otid = safe_str(cols["team_id"][i]) if "team_id" in cols else None
            period = infer_opta_shot_period(minute, has_et=False)
            rows_by_omid[omid].append(
                (minute if minute is not None else -1, second, otid, ev_type, minute, period, op_pid, op_rel, is_og, is_pen, ev_id)
            )
    return present, rows_by_omid


def _scan_opta_shots_for_omids(
    path: Path,
    omid_to_okeys: dict[str, set[str]],
) -> tuple[set[str], dict[str, list[tuple]], dict[str, dict[str, str | None]]]:
    """Read ONLY target joint-match rows from `opta_shot_events.parquet` matching `ingest.py:load_shot_events` (PN-70)."""
    from .ingest import _map_body_part, _map_shot_outcome, _map_situation, _norm_shot_event_id

    present: set[str] = set()
    rows_by_omid: dict[str, list[tuple]] = defaultdict(list)
    ev_owners: dict[str, dict[str, str | None]] = defaultdict(dict)
    wanted = (
        "match_id", "team_id", "player_id", "event_id", "minute", "second",
        "x", "y", "xg", "xgot", "goalmouth_y", "goalmouth_z",
        "is_goal", "type_id", "body_part", "situation", "is_own_goal", "is_blocked",
    )
    for n, cols in _iter_parquet_filtered_batches(path, set(omid_to_okeys.keys()), wanted):
        for i in range(n):
            omid = safe_str(cols["match_id"][i])
            if not omid or omid not in omid_to_okeys:
                continue
            present.add(omid)
            op_pid = safe_str(cols["player_id"][i]) if "player_id" in cols else None
            ev_id = _norm_shot_event_id(cols["event_id"][i]) if "event_id" in cols else None
            if ev_id is not None:
                ev_owners[omid][ev_id] = op_pid
            if op_pid not in omid_to_okeys[omid]:
                continue
            otid = safe_str(cols["team_id"][i]) if "team_id" in cols else None
            minute = safe_smallint(cols["minute"][i]) if "minute" in cols else None
            second = (safe_smallint(cols["second"][i]) if "second" in cols else None) or 0
            raw_x = safe_real(cols["x"][i]) if "x" in cols else None
            raw_y = safe_real(cols["y"][i]) if "y" in cols else None
            xg = safe_real(cols["xg"][i]) if "xg" in cols else None
            xgot = safe_real(cols["xgot"][i]) if "xgot" in cols else None
            raw_gy = safe_real(cols["goalmouth_y"][i]) if "goalmouth_y" in cols else None
            raw_gz = safe_real(cols["goalmouth_z"][i]) if "goalmouth_z" in cols else None
            x, y, gy, gz = normalize_opta_shot_coords(raw_x, raw_y, raw_gy, raw_gz, thin_feed=(xg is None))
            is_goal = bool(cols["is_goal"][i]) if "is_goal" in cols and cols["is_goal"][i] is not None else False
            type_id = safe_smallint(cols["type_id"][i]) if "type_id" in cols else None
            outcome = _map_shot_outcome(is_goal, type_id)
            is_on_target = None if outcome is None else (outcome in ("goal", "saved"))
            body_part = _map_body_part(safe_str(cols["body_part"][i])) if "body_part" in cols else None
            situation = _map_situation(safe_str(cols["situation"][i])) if "situation" in cols else None
            is_og = bool(cols["is_own_goal"][i]) if "is_own_goal" in cols and cols["is_own_goal"][i] is not None else False
            is_blk = bool(cols["is_blocked"][i]) if "is_blocked" in cols and cols["is_blocked"][i] is not None else False
            period = infer_opta_shot_period(minute, has_et=False)
            rows_by_omid[omid].append((
                minute if minute is not None else -1, second, ev_id, otid, period, minute, op_pid, x, y, xg, xgot,
                is_on_target, gy, gz, outcome, situation, body_part, is_blk, is_og,
            ))
    return present, rows_by_omid, ev_owners


def _scan_opta_actions_for_omids(
    path: Path,
    omid_to_okeys: dict[str, set[str]],
) -> tuple[set[str], dict[str, list[tuple]], dict[str, dict[int, str | None]]]:
    """Read ONLY target joint-match rows from `events_<comp>.parquet` matching `ingest.py:load_match_actions` (PN-70, PN-22)."""
    present: set[str] = set()
    rows_by_omid: dict[str, list[tuple]] = defaultdict(list)
    ev_owners: dict[str, dict[int, str | None]] = defaultdict(dict)
    wanted = (
        "match_id", "team_id", "player_id", "event_id", "type_id", "period_id",
        "minute", "second", "outcome", "x", "y", "end_x", "end_y", "qualifier_json",
    )
    for n, cols in _iter_parquet_filtered_batches(path, set(omid_to_okeys.keys()), wanted):
        for i in range(n):
            omid = safe_str(cols["match_id"][i])
            if not omid or omid not in omid_to_okeys:
                continue
            present.add(omid)
            op_pid = safe_str(cols["player_id"][i]) if "player_id" in cols else None
            ev_id = safe_bigint(cols["event_id"][i], strict_exact=True) if "event_id" in cols else None
            if ev_id is not None:
                ev_owners[omid][ev_id] = op_pid
            if op_pid not in omid_to_okeys[omid]:
                continue
            otid = safe_str(cols["team_id"][i]) if "team_id" in cols else None
            type_code = safe_smallint(cols["type_id"][i], strict_exact=True) if "type_id" in cols else None
            period_code = safe_smallint(cols["period_id"][i], strict_exact=True) if "period_id" in cols else None
            minute = safe_smallint(cols["minute"][i], strict_exact=True) if "minute" in cols else None
            second = safe_smallint(cols["second"][i], strict_exact=True) if "second" in cols else None
            outcome_code = safe_smallint(cols["outcome"][i], strict_exact=True) if "outcome" in cols else None
            rows_by_omid[omid].append((
                ev_id, otid, op_pid,
                safe_real(cols["x"][i]) if "x" in cols else None,
                safe_real(cols["y"][i]) if "y" in cols else None,
                safe_real(cols["end_x"][i]) if "end_x" in cols else None,
                safe_real(cols["end_y"][i]) if "end_y" in cols else None,
                type_code, period_code, minute, second, outcome_code,
                safe_str(cols["qualifier_json"][i]) if "qualifier_json" in cols else None,
            ))
    return present, rows_by_omid, ev_owners


def _normalize_opta_comp_code(raw) -> str | None:
    """Normalize an Opta competition code from `opta_fixtures.parquet` to an `events_<comp>.parquet` slug (PN-72)."""
    if raw is None or isinstance(raw, bool):
        return None
    s = safe_str(raw)
    if not s:
        return None
    s = re.sub(r"[ -]+", "_", s).strip("_")
    if not s or not OPTA_EVENTS_RE.fullmatch(f"events_{s}.parquet"):
        return None
    return s


def _scan_opta_fixtures_comp_codes(
    path: Path,
    target_omids: set[str],
) -> dict[str, list[str]]:
    """Read ONLY `(match_id, competition)` for `target_omids` from `opta_fixtures.parquet` via C++ predicate pushdown (PN-72)."""
    if not target_omids or not path.is_file():
        return {}
    schema_names = set(pq.read_schema(path).names)
    if "match_id" not in schema_names or "competition" not in schema_names:
        return {}
    out: dict[str, list[str]] = defaultdict(list)
    seen_lower: dict[str, set[str]] = defaultdict(set)
    for n, cols in _iter_parquet_filtered_batches(path, target_omids, ("match_id", "competition")):
        mids_col = cols["match_id"]
        comps_col = cols["competition"]
        for i in range(n):
            raw_mid = mids_col[i]
            if raw_mid is None or isinstance(raw_mid, bool):
                continue
            if isinstance(raw_mid, float):
                omid = str(int(raw_mid)) if (math.isfinite(raw_mid) and raw_mid.is_integer()) else safe_str(raw_mid)
            else:
                omid = safe_str(raw_mid)
            if not omid or omid not in target_omids:
                continue
            cc = _normalize_opta_comp_code(comps_col[i])
            if cc and cc.lower() not in seen_lower[omid]:
                out[omid].append(cc)
                seen_lower[omid].add(cc.lower())
    return dict(out)


def _find_local_parquet(directory: Path | None, fname: str) -> Path | None:
    if directory is None or not directory.is_dir():
        return None
    exact = directory / fname
    if exact.is_file():
        return exact
    fl = fname.lower()
    for cand in directory.iterdir():
        if cand.is_file() and cand.name.lower() == fl:
            return cand
    return None


def _resolve_and_scan_opta_parquet(
    fname: str,
    scan_fn,
    *,
    scratch: Path,
    allow_remote: bool,
    token: str | None,
    remote_cache: dict,
    explicit_path: Path | None = None,
    alt_dir: Path | None = None,
) -> None:
    from .sync import _materialize_ephemeral

    local_cand = None
    if explicit_path is not None and Path(explicit_path).is_file():
        local_cand = Path(explicit_path)
    else:
        local_cand = _find_local_parquet(alt_dir, fname) or _find_local_parquet(scratch, fname)
    if local_cand is not None:
        try:
            scan_fn(local_cand)
        except Exception as exc:
            _olog("joint_parquet_scan_warn", asset=fname, error=type(exc).__name__, detail=str(exc)[:200])
        return
    if not allow_remote:
        return
    if "by_name" not in remote_cache:
        try:
            assets = discover_github_assets(token=token, releases=("opta-latest",))
            by_name = {a["name"]: a for a in assets if a.get("release_tag") == "opta-latest"}
            remote_cache["by_name"] = by_name
            remote_cache["by_lower"] = {k.lower(): v for k, v in by_name.items()}
        except Exception as exc:
            _olog("joint_parquet_discover_warn", error=type(exc).__name__, detail=str(exc)[:200])
            remote_cache["by_name"] = {}
            remote_cache["by_lower"] = {}
    asset = remote_cache["by_name"].get(fname) or remote_cache["by_lower"].get(fname.lower())
    if asset is None:
        return
    tmp_path = None
    should_del = False
    try:
        mat = _materialize_ephemeral(asset, scratch, token=token)
        tmp_path, should_del = mat[0], mat[1]
        scan_fn(tmp_path)
    except Exception as exc:
        _olog("joint_parquet_fetch_warn", asset=fname, error=type(exc).__name__, detail=str(exc)[:200])
    finally:
        if should_del and tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _load_joint_opta_parquets(
    *,
    scratch: Path,
    allow_remote: bool,
    needed_ev_omids: dict[str, set[str]],
    needed_sh_omids: dict[str, set[str]],
    needed_ma_omids_by_comp: dict[str, dict[str, set[str]]],
    opta_events_path: Path | None = None,
    opta_shot_events_path: Path | None = None,
    opta_actions_dir: Path | None = None,
    remote_cache: dict | None = None,
) -> dict:
    """Materialize (on demand, one file at a time, immediate temp cleanup) and predicate-pushdown scan ONLY
    the exact Opta Parquets needed for Pass 1 Case 3 joint matches (PN-70, bounded RAM << 2,500 MiB)."""
    out: dict = {
        "ev_present": set(),
        "ev_rows": defaultdict(list),
        "sh_present": set(),
        "sh_rows": defaultdict(list),
        "sh_ev_owners": defaultdict(dict),
        "ma_present": set(),
        "ma_rows": defaultdict(list),
        "ma_ev_owners": defaultdict(dict),
    }
    if not needed_ev_omids and not needed_sh_omids and not needed_ma_omids_by_comp:
        return out

    token = os.environ.get("GITHUB_TOKEN")
    rcache = remote_cache if remote_cache is not None else {}

    if needed_ev_omids:
        def _do_ev(p: Path):
            pres, rmap = _scan_opta_events_for_omids(p, needed_ev_omids)
            out["ev_present"].update(pres)
            for k, v in rmap.items():
                out["ev_rows"][k].extend(v)
        _resolve_and_scan_opta_parquet(
            "opta_events.parquet", _do_ev, scratch=scratch, allow_remote=allow_remote,
            token=token, remote_cache=rcache, explicit_path=opta_events_path,
        )

    if needed_sh_omids:
        def _do_sh(p: Path):
            pres, rmap, owners = _scan_opta_shots_for_omids(p, needed_sh_omids)
            out["sh_present"].update(pres)
            for k, v in rmap.items():
                out["sh_rows"][k].extend(v)
            for k, v in owners.items():
                out["sh_ev_owners"][k].update(v)
        _resolve_and_scan_opta_parquet(
            "opta_shot_events.parquet", _do_sh, scratch=scratch, allow_remote=allow_remote,
            token=token, remote_cache=rcache, explicit_path=opta_shot_events_path,
        )

    for comp_code in sorted(needed_ma_omids_by_comp.keys()):
        remaining = {
            omid: okeys
            for omid, okeys in needed_ma_omids_by_comp[comp_code].items()
            if omid not in out["ma_present"]
        }
        if not remaining:
            continue
        fname = f"events_{comp_code}.parquet"
        act_dir = Path(opta_actions_dir) if opta_actions_dir is not None else None
        explicit_ma = (act_dir / fname) if act_dir is not None else None

        def _do_ma(p: Path, _rem=remaining):
            pres, rmap, owners = _scan_opta_actions_for_omids(p, _rem)
            out["ma_present"].update(pres)
            for k, v in rmap.items():
                out["ma_rows"][k].extend(v)
            for k, v in owners.items():
                out["ma_ev_owners"][k].update(v)

        _resolve_and_scan_opta_parquet(
            fname, _do_ma, scratch=scratch, allow_remote=allow_remote,
            token=token, remote_cache=rcache, explicit_path=explicit_ma, alt_dir=act_dir,
        )

    return out


def _allocate_smallint_slots(used_slots: set[int], needed: int) -> list[int]:
    """Allocate `needed` unique positive smallint slots (`1..32767`), falling back to gap slots if max+needed > 32767."""
    if needed <= 0:
        return []
    max_used = max(used_slots) if used_slots else 0
    if max_used + needed <= 32767:
        return list(range(max_used + 1, max_used + 1 + needed))
    slots: list[int] = []
    for cand in range(1, 32768):
        if cand not in used_slots:
            slots.append(cand)
            if len(slots) >= needed:
                break
    return slots


def _classify_joint_match_separation(
    cur,
    j_sid: int,
    j_mid: int,
    c_pid: int,
    d_pid: int,
    k_h: str,
    victim_okeys: list[str],
    kh_apps: dict,
    okey_apps: dict,
    match_ht: int | None,
    match_at: int | None,
    omids_set: set[str],
    match_source: str | None,
    j_fam_prov: dict[tuple[int, str], str],
    j_pitch: set[int],
    *,
    has_opta_player_key: bool = True,
    joint_pq_data: dict | None = None,
) -> dict:
    """Classify a Pass 1 joint match `(j_sid, j_mid)` into Case 1 (`zero_facts`), Case 2 (`opposing_teams`),
    Case 3 (`parquet_candidate` / `opta_parquet`), or fail-closed `unseparable` (PN-70)."""
    has_c_ma = bool(
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM core.match_actions WHERE season_id=%s AND match_id=%s AND player_id=%s)",
            (j_sid, j_mid, c_pid),
        ).fetchone()[0]
    )
    ev_opta_owned = _is_opta_owned(j_mid, "events", j_fam_prov, j_pitch)
    has_c_ev = ev_opta_owned and bool(
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM core.match_events WHERE season_id=%s AND match_id=%s AND (player_id=%s OR related_player_id=%s))",
            (j_sid, j_mid, c_pid, c_pid),
        ).fetchone()[0]
    )
    sh_opta_owned = _is_opta_owned(j_mid, "shots", j_fam_prov, j_pitch)
    has_c_sh = sh_opta_owned and bool(
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM core.shots WHERE season_id=%s AND match_id=%s AND (player_id=%s OR keeper_id=%s))",
            (j_sid, j_mid, c_pid, c_pid),
        ).fetchone()[0]
    )

    # Case 1: Zero shared event/shot/action rows on c_pid -> separate directly in SQL with 0 parquet reload!
    if not (has_c_ma or has_c_ev or has_c_sh):
        return {"mode": "zero_facts", "needs_ma": False, "needs_ev": False, "needs_sh": False}

    pair_okeys = {k_h} | set(victim_okeys)
    # Guard against affirmative 3rd-party opta_player_key stamp on c_pid!
    if has_opta_player_key:
        old_k_row = cur.execute(
            "SELECT opta_player_key FROM core.opta_lineup_details WHERE season_id=%s AND match_id=%s AND player_id=%s",
            (j_sid, j_mid, c_pid),
        ).fetchone()
        if old_k_row is not None and old_k_row[0] is not None and old_k_row[0] not in pair_okeys:
            return {"mode": "unseparable", "reason": "third_party_opta_key"}

    # Case 2: Opposing teams on joint_mid (`team_h != team_v`) -> separate cleanly by team_id in SQL!
    valid_sides = {t for t in (match_ht, match_at) if t is not None}
    kh_teams = {vt for (vm, vt), v in kh_apps.items() if vm == j_mid and vt in valid_sides and v != _CONFLICT_RAW_APP}
    kv_teams = {
        vt
        for vk in victim_okeys
        for (vm, vt), v in okey_apps.get(vk, {}).items()
        if vm == j_mid and vt in valid_sides and v != _CONFLICT_RAW_APP
    }
    if len(kh_teams) == 1 and len(kv_teams) == 1:
        team_h = next(iter(kh_teams))
        team_v = next(iter(kv_teams))
        if team_h != team_v:
            lp_teams = dict(
                cur.execute(
                    "SELECT player_id, team_id FROM core.lineup_players WHERE season_id=%s AND match_id=%s AND player_id = ANY(%s)",
                    (j_sid, j_mid, [c_pid, d_pid]),
                ).fetchall()
            )
            db_sides_ok = (
                (d_pid not in lp_teams or lp_teams[d_pid] == team_v)
                and (c_pid not in lp_teams or lp_teams[c_pid] in (team_h, team_v))
                and (c_pid not in lp_teams or d_pid not in lp_teams or lp_teams[c_pid] != lp_teams[d_pid])
            )
            if db_sides_ok:
                ma_clean = (not has_c_ma) or not bool(
                    cur.execute(
                        "SELECT EXISTS (SELECT 1 FROM core.match_actions WHERE season_id=%s AND match_id=%s AND player_id=%s AND (team_id IS NULL OR team_id NOT IN (%s, %s)))",
                        (j_sid, j_mid, c_pid, team_h, team_v),
                    ).fetchone()[0]
                )
                ev_clean = (not has_c_ev) or not bool(
                    cur.execute(
                        "SELECT EXISTS (SELECT 1 FROM core.match_events WHERE season_id=%s AND match_id=%s AND (player_id=%s OR related_player_id=%s) AND (team_id IS NULL OR team_id NOT IN (%s, %s) OR is_own_goal IS TRUE))",
                        (j_sid, j_mid, c_pid, c_pid, team_h, team_v),
                    ).fetchone()[0]
                )
                sh_clean = (not has_c_sh) or not bool(
                    cur.execute(
                        "SELECT EXISTS (SELECT 1 FROM core.shots WHERE season_id=%s AND match_id=%s AND (player_id=%s OR keeper_id=%s) AND (team_id IS NULL OR team_id NOT IN (%s, %s) OR is_own_goal IS TRUE))",
                        (j_sid, j_mid, c_pid, c_pid, team_h, team_v),
                    ).fetchone()[0]
                )
                if ma_clean and ev_clean and sh_clean:
                    return {
                        "mode": "opposing_teams",
                        "team_h": team_h,
                        "team_v": team_v,
                        "needs_ma": has_c_ma,
                        "needs_ev": has_c_ev,
                        "needs_sh": has_c_sh,
                    }

    # Case 2b (PN-88 Upgrade A): `unused_sub_side` — one side is affirmatively proven a 0-min unused bench sub
    # in opta_lineups + opta_player_stats (with 0 bench cards/events) while the other side played!
    unused_sub_check = False
    if len(omids_set) == 1:
        omid_u = next(iter(omids_set))
        if joint_pq_data is None:
            kh_apps_j = [v for (vm, vt), v in kh_apps.items() if vm == j_mid and vt in valid_sides and v != _CONFLICT_RAW_APP]
            kv_apps_j = [
                v
                for vk in victim_okeys
                for (vm, vt), v in okey_apps.get(vk, {}).items()
                if vm == j_mid and vt in valid_sides and v != _CONFLICT_RAW_APP
            ]
            kh_u_hint = bool(kh_apps_j) and all(v[1] is False and v[2] == 0 for v in kh_apps_j) and any(v[2] is not None and v[2] > 0 for v in kv_apps_j)
            kv_u_hint = bool(kv_apps_j) and all(v[1] is False and v[2] == 0 for v in kv_apps_j) and any(v[2] is not None and v[2] > 0 for v in kh_apps_j)
            unused_sub_check = bool(kh_u_hint ^ kv_u_hint)
        elif (
            omid_u in joint_pq_data.get("lu_present_omids", ())
            and omid_u in joint_pq_data.get("ps_present_omids", ())
        ):
            lu_un = joint_pq_data["lu_unused_by_omid"].get(omid_u, set())
            lu_non = joint_pq_data["lu_non_unused_by_omid"].get(omid_u, set())
            lu_pm = joint_pq_data["lu_played_mins_by_omid"].get(omid_u, {})
            ps_played = joint_pq_data["ps_played_mins_by_omid"].get(omid_u, {})
            ps_pos = joint_pq_data["ps_pos_stat_no_mins_by_omid"].get(omid_u, set())
            ps_zero_null = joint_pq_data["ps_zero_stat_null_mins_by_omid"].get(omid_u, set())
            ps_explicit_zero = joint_pq_data.get("ps_explicit_zero_by_omid", {}).get(omid_u, set())
            ps_has_touches = bool(joint_pq_data.get("ps_has_touches_col", False))
            ev_present = joint_pq_data.get("ev_present", set())
            ev_rows_u = joint_pq_data.get("ev_rows", {}).get(omid_u, ())

            def _side_proven_unused(side_okeys: set[str]) -> bool:
                if not side_okeys:
                    return False
                if not (side_okeys & lu_un) or (side_okeys & lu_non):
                    return False
                # P1-6a: Require affirmative presence of unused side in opta_player_stats (not mere absence)!
                has_affirmed_ps_zero = False
                for sk in side_okeys:
                    if sk in ps_played or sk in ps_pos:
                        return False
                    if sk in ps_zero_null:
                        if not ps_has_touches:
                            return False
                        has_affirmed_ps_zero = True
                    elif sk in ps_explicit_zero:
                        has_affirmed_ps_zero = True
                if not has_affirmed_ps_zero:
                    return False
                # P1-6a: Require opta_events attestation whenever ANY shared fact exists on c_pid!
                if (has_c_ev or has_c_ma or has_c_sh) and omid_u not in ev_present:
                    return False
                if omid_u in ev_present:
                    for ev_r in ev_rows_u:
                        if ev_r[6] in side_okeys or ev_r[7] in side_okeys:
                            return False
                return True

            def _side_played(side_okeys: set[str]) -> bool:
                return any(lu_pm.get(sk, 0) > 0 for sk in side_okeys)

            kh_set_u = {k_h}
            kv_set_u = set(victim_okeys)
            kh_proven_u = _side_proven_unused(kh_set_u)
            kv_proven_u = _side_proven_unused(kv_set_u)
            if kh_proven_u and not kv_proven_u and _side_played(kv_set_u):
                return {
                    "mode": "unused_sub_side",
                    "unused_side": "kh",
                    "omid": omid_u,
                    "needs_ma": False,
                    "needs_ev": False,
                    "needs_sh": False,
                }
            if kv_proven_u and not kh_proven_u and _side_played(kh_set_u):
                d_has_ma = bool(
                    cur.execute(
                        "SELECT EXISTS (SELECT 1 FROM core.match_actions WHERE season_id=%s AND match_id=%s AND player_id=%s)",
                        (j_sid, j_mid, d_pid),
                    ).fetchone()[0]
                )
                d_has_ev = ev_opta_owned and bool(
                    cur.execute(
                        "SELECT EXISTS (SELECT 1 FROM core.match_events WHERE season_id=%s AND match_id=%s AND (player_id=%s OR related_player_id=%s))",
                        (j_sid, j_mid, d_pid, d_pid),
                    ).fetchone()[0]
                )
                d_has_sh = sh_opta_owned and bool(
                    cur.execute(
                        "SELECT EXISTS (SELECT 1 FROM core.shots WHERE season_id=%s AND match_id=%s AND (player_id=%s OR keeper_id=%s))",
                        (j_sid, j_mid, d_pid, d_pid),
                    ).fetchone()[0]
                )
                # P1-6b: Fail closed if c_pid has ANY non-Opta (e.g. PitchAPI 's_%') shot on j_mid!
                c_has_non_opta_sh = has_c_sh and bool(
                    cur.execute(
                        """SELECT EXISTS (
                             SELECT 1 FROM core.shots
                             WHERE season_id=%s AND match_id=%s AND (player_id=%s OR keeper_id=%s)
                               AND (provider_shot_key IS NULL OR provider_shot_key !~ '^[0-9]+$')
                           )""",
                        (j_sid, j_mid, c_pid, c_pid),
                    ).fetchone()[0]
                )
                if not (d_has_ma or d_has_ev or d_has_sh or c_has_non_opta_sh):
                    return {
                        "mode": "unused_sub_side",
                        "unused_side": "kv",
                        "omid": omid_u,
                        "needs_ma": has_c_ma,
                        "needs_ev": has_c_ev,
                        "needs_sh": has_c_sh,
                    }

    # Case 3: Same-team Opta-Parquet re-attribution (PN-70 + PN-88 Upgrade B + PN-90):
    # - When ONLY 100% Opta-native `core.match_actions` needs separation (`not has_c_ev and not has_c_sh and has_c_ma`),
    #   require ONLY `len(omids_set) == 1` (PitchAPI NEVER writes `core.match_actions`; PitchAPI events/shots stay untouched!).
    # - Otherwise (when Opta `events` or `shots` also need separation):
    #   * On pure Opta matches (`j_mid not in j_pitch`), require `len(omids_set) == 1`, `match_source == "opta"`,
    #     and no non-"opta" provenance across summary/events/shots.
    #   * On dual-linked matches (`j_mid in j_pitch` — PN-90, e.g. 1. Liga & Ekstraklasa), allow Opta-Parquet separation
    #     ONLY when `len(omids_set) == 1`, `match_source == "opta"`, EXPLICIT `"opta"` provenance on `"summary"`,
    #     EXPLICIT `"opta"` on `"events"` (if `has_c_ev`), EXPLICIT `"opta"` on `"shots"` (if `has_c_sh`),
    #     zero non-`"opta"` provenance across summary/events/shots, AND zero non-numeric (`s_%`) PitchAPI shots!
    actions_only_pitch_safe = bool(has_c_ma and not has_c_ev and not has_c_sh)
    non_num_shots_exist = bool(
        has_c_sh
        and cur.execute(
            """SELECT EXISTS (
                 SELECT 1 FROM core.shots
                 WHERE season_id = %s AND match_id = %s
                   AND (player_id = ANY(%s) OR keeper_id = ANY(%s))
                   AND (provider_shot_key IS NULL OR provider_shot_key !~ '^[0-9]+$')
               )""",
            (j_sid, j_mid, [c_pid, d_pid], [c_pid, d_pid]),
        ).fetchone()[0]
    )
    pitch_or_null_shots_exist = bool(
        has_c_sh
        and non_num_shots_exist
        and cur.execute(
            """SELECT EXISTS (
                 SELECT 1 FROM core.shots
                 WHERE season_id = %s AND match_id = %s
                   AND (player_id = ANY(%s) OR keeper_id = ANY(%s))
                   AND (provider_shot_key IS NULL OR provider_shot_key ~ '^s_')
               )""",
            (j_sid, j_mid, [c_pid, d_pid], [c_pid, d_pid]),
        ).fetchone()[0]
    )
    dual_pitch_opta_owned = False
    if actions_only_pitch_safe:
        pitch_blocked = len(omids_set) != 1
    elif j_mid in j_pitch:
        explicit_opta_fams = (
            j_fam_prov.get((j_mid, "summary")) == "opta"
            and (not has_c_ev or j_fam_prov.get((j_mid, "events")) == "opta")
            and (not has_c_sh or j_fam_prov.get((j_mid, "shots")) == "opta")
            and not any(j_fam_prov.get((j_mid, fam), "opta") != "opta" for fam in ("summary", "events", "shots"))
        )
        pitch_blocked = (
            len(omids_set) != 1
            or match_source != "opta"
            or not explicit_opta_fams
            or non_num_shots_exist
        )
        dual_pitch_opta_owned = not pitch_blocked
    else:
        pitch_blocked = (
            len(omids_set) != 1
            or match_source != "opta"
            or pitch_or_null_shots_exist
            or any(j_fam_prov.get((j_mid, fam), "opta") != "opta" for fam in ("summary", "events", "shots"))
        )
    if pitch_blocked:
        if joint_pq_data is None and unused_sub_check and len(omids_set) == 1:
            return {
                "mode": "unused_sub_candidate",
                "omid": next(iter(omids_set)),
                "needs_ma": False,
                "needs_ev": has_c_ev,
                "needs_sh": False,
                "unused_sub_check": True,
            }
        return {"mode": "unseparable", "reason": "pitchapi_or_non_opta_match"}

    # opta_shot_events.parquet does not carry keeper_id -> fail closed if c_pid/d_pid appears as keeper_id!
    if has_c_sh and bool(
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM core.shots WHERE season_id=%s AND match_id=%s AND keeper_id = ANY(%s))",
            (j_sid, j_mid, [c_pid, d_pid]),
        ).fetchone()[0]
    ):
        if joint_pq_data is None and unused_sub_check and len(omids_set) == 1:
            return {
                "mode": "unused_sub_candidate",
                "omid": next(iter(omids_set)),
                "needs_ma": False,
                "needs_ev": has_c_ev,
                "needs_sh": False,
                "unused_sub_check": True,
            }
        return {"mode": "unseparable", "reason": "same_team_keeper_id"}

    omid = next(iter(omids_set))
    if joint_pq_data is None:
        return {
            "mode": "parquet_candidate",
            "omid": omid,
            "needs_ma": has_c_ma,
            "needs_ev": has_c_ev,
            "needs_sh": has_c_sh,
            "unused_sub_check": unused_sub_check,
        }

    pq_ma: list[tuple] = []
    pq_ev: list[tuple] = []
    pq_sh: list[tuple] = []
    pair_pids = [c_pid, d_pid]
    if has_c_ma:
        if omid not in joint_pq_data["ma_present"]:
            return {"mode": "unseparable", "reason": "missing_actions_parquet"}
        pq_ma = [r for r in joint_pq_data["ma_rows"].get(omid, ()) if r[2] in pair_okeys]
        if not pq_ma:
            return {"mode": "unseparable", "reason": "empty_pair_actions_parquet"}
        ma_owners = joint_pq_data["ma_ev_owners"].get(omid, {})
        if not ma_owners:
            return {"mode": "unseparable", "reason": "missing_actions_event_owners"}
        # P1-7a: Fail closed if ANY pair core.match_actions row has event_id IS NULL or is missing from ma_owners!
        db_ma_evids = [
            r[0]
            for r in cur.execute(
                "SELECT event_id FROM core.match_actions WHERE season_id=%s AND match_id=%s AND player_id = ANY(%s)",
                (j_sid, j_mid, pair_pids),
            ).fetchall()
        ]
        for eid in db_ma_evids:
            if eid is None:
                return {"mode": "unseparable", "reason": "null_action_event_id"}
            eid_i = int(eid)
            if eid_i not in ma_owners:
                return {"mode": "unseparable", "reason": "missing_action_event_id_in_parquet"}
            own = ma_owners.get(eid_i)
            if own is not None and own not in pair_okeys:
                return {"mode": "unseparable", "reason": "third_party_action_event_id"}
    if has_c_ev:
        if omid not in joint_pq_data["ev_present"]:
            return {"mode": "unseparable", "reason": "missing_events_parquet"}
        pq_ev = [r for r in joint_pq_data["ev_rows"].get(omid, ()) if (r[6] in pair_okeys or r[7] in pair_okeys)]
        if not pq_ev:
            return {"mode": "unseparable", "reason": "empty_pair_events_parquet"}
    if has_c_sh:
        if omid not in joint_pq_data["sh_present"]:
            return {"mode": "unseparable", "reason": "missing_shots_parquet"}
        pq_sh = [r for r in joint_pq_data["sh_rows"].get(omid, ()) if r[6] in pair_okeys]
        if not pq_sh:
            return {"mode": "unseparable", "reason": "empty_pair_shots_parquet"}
        sh_owners = joint_pq_data["sh_ev_owners"].get(omid, {})
        if sh_owners:
            db_sh_keys = [
                str(r[0])
                for r in cur.execute(
                    "SELECT provider_shot_key FROM core.shots WHERE season_id=%s AND match_id=%s AND player_id = ANY(%s) AND provider_shot_key IS NOT NULL",
                    (j_sid, j_mid, pair_pids),
                ).fetchall()
            ]
            for sk in db_sh_keys:
                own = sh_owners.get(sk)
                if own is not None and own not in pair_okeys:
                    return {"mode": "unseparable", "reason": "third_party_shot_key"}

    return {
        "mode": "opta_parquet",
        "omid": omid,
        "needs_ma": has_c_ma,
        "needs_ev": has_c_ev,
        "needs_sh": has_c_sh,
        "dual_pitch_opta_owned": dual_pitch_opta_owned,
        "pq_ma": pq_ma,
        "pq_ev": pq_ev,
        "pq_sh": pq_sh,
    }


def _apply_joint_opposing_teams_tx(
    cur,
    joint_sep_plans: list[tuple[int, int, dict]],
    c_pid: int,
    h_pid: int,
) -> list[tuple[int, int]]:
    """Apply Pass 1 Case 2 opposing-team separation in SQL BEFORE `_merge_player_full` (PN-70)."""
    touched: list[tuple[int, int]] = []
    for j_sid, j_mid, jp in joint_sep_plans:
        if jp["mode"] != "opposing_teams":
            continue
        team_h = jp["team_h"]
        team_v = jp["team_v"]
        if jp["needs_ma"]:
            cur.execute(
                "UPDATE core.match_actions SET player_id = %s WHERE season_id = %s AND match_id = %s AND player_id = %s AND team_id = %s",
                (h_pid, j_sid, j_mid, c_pid, team_h),
            )
        if jp["needs_ev"]:
            cur.execute(
                "UPDATE core.match_events SET player_id = %s WHERE season_id = %s AND match_id = %s AND player_id = %s AND team_id = %s",
                (h_pid, j_sid, j_mid, c_pid, team_h),
            )
            cur.execute(
                "UPDATE core.match_events SET related_player_id = %s WHERE season_id = %s AND match_id = %s AND related_player_id = %s AND team_id = %s",
                (h_pid, j_sid, j_mid, c_pid, team_h),
            )
        if jp["needs_sh"]:
            cur.execute(
                "UPDATE core.shots SET player_id = %s WHERE season_id = %s AND match_id = %s AND player_id = %s AND team_id = %s",
                (h_pid, j_sid, j_mid, c_pid, team_h),
            )
            # keeper_id belongs to the OPPOSING team (shots.team_id = team_v -> keeper is on team_h -> h_pid!)
            cur.execute(
                "UPDATE core.shots SET keeper_id = %s WHERE season_id = %s AND match_id = %s AND keeper_id = %s AND team_id = %s",
                (h_pid, j_sid, j_mid, c_pid, team_v),
            )
        touched.append((j_sid, j_mid))
    return touched


def _apply_joint_unused_sub_tx(
    cur,
    joint_sep_plans: list[tuple[int, int, dict]],
    c_pid: int,
    h_pid: int,
    *,
    shots_touched_out: set[tuple[int, int]] | None = None,
) -> list[tuple[int, int]]:
    """Apply Pass 1 PN-88 Upgrade A `unused_sub_side` separation BEFORE `_merge_player_full`.

    - When `unused_side == 'kh'`: ALL match_actions / match_events / shots on `c_pid` belong to `kv` and STAY on `c_pid`!
    - When `unused_side == 'kv'`: move `c_pid`'s `match_actions` and ONLY Opta-owned (`needs_ev` / `needs_sh`)
      `match_events` / Opta-keyed (`provider_shot_key ~ '^[0-9]+$'`) `shots` to `h_pid` (NEVER touching PitchAPI-owned
      events or `s_%` shots!), and bump `core.matches.revision` whenever rows mutate (P1-6b + P2-4).
    """
    touched: list[tuple[int, int]] = []
    for j_sid, j_mid, jp in joint_sep_plans:
        if jp["mode"] != "unused_sub_side":
            continue
        mutated = False
        if jp.get("unused_side") == "kv":
            if jp["needs_ma"]:
                r_ma = cur.execute(
                    "UPDATE core.match_actions SET player_id = %s WHERE season_id = %s AND match_id = %s AND player_id = %s",
                    (h_pid, j_sid, j_mid, c_pid),
                )
                mutated = mutated or ((r_ma.rowcount or 0) > 0)
            if jp["needs_ev"]:
                r_e1 = cur.execute(
                    "UPDATE core.match_events SET player_id = %s WHERE season_id = %s AND match_id = %s AND player_id = %s",
                    (h_pid, j_sid, j_mid, c_pid),
                )
                r_e2 = cur.execute(
                    "UPDATE core.match_events SET related_player_id = %s WHERE season_id = %s AND match_id = %s AND related_player_id = %s",
                    (h_pid, j_sid, j_mid, c_pid),
                )
                mutated = mutated or ((r_e1.rowcount or 0) > 0) or ((r_e2.rowcount or 0) > 0)
            if jp["needs_sh"]:
                r_s1 = cur.execute(
                    """UPDATE core.shots SET player_id = %s
                       WHERE season_id = %s AND match_id = %s AND player_id = %s
                         AND provider_shot_key ~ '^[0-9]+$'""",
                    (h_pid, j_sid, j_mid, c_pid),
                )
                r_s2 = cur.execute(
                    """UPDATE core.shots SET keeper_id = %s
                       WHERE season_id = %s AND match_id = %s AND keeper_id = %s
                         AND provider_shot_key ~ '^[0-9]+$'""",
                    (h_pid, j_sid, j_mid, c_pid),
                )
                if (r_s1.rowcount or 0) > 0 or (r_s2.rowcount or 0) > 0:
                    mutated = True
                    if shots_touched_out is not None:
                        shots_touched_out.add((j_sid, j_mid))
        if mutated:
            cur.execute("UPDATE core.matches SET revision = revision + 1, updated_at = now() WHERE id = %s", (j_mid,))
        touched.append((j_sid, j_mid))
    return touched


def _apply_joint_opta_parquet_tx(
    cur,
    joint_sep_plans: list[tuple[int, int, dict]],
    c_pid: int,
    d_pid: int,
    h_pid: int,
    k_h: str,
    victim_okeys: list[str],
    opta_teams: dict[str, int],
    *,
    is_po_vs_po: bool,
    c_hist_okeys: set[str] | None = None,
    shots_touched_out: set[tuple[int, int]] | None = None,
) -> list[tuple[int, int]]:
    """Atomically re-attribute Pass 1 Case 3 same-team Opta-owned joint-match rows touching `{c_pid, d_pid}`
    from exact Opta Parquets inside the pair transaction, preserving 100% of other players' rows (PN-70)."""
    pq_plans = [(s, m, jp) for s, m, jp in joint_sep_plans if jp["mode"] == "opta_parquet"]
    if not pq_plans:
        return []

    victim_set = set(victim_okeys)
    pair_okeys = {k_h} | victim_set
    victim_target_pid = d_pid if is_po_vs_po else c_pid
    pair_pids = sorted({c_pid, d_pid})

    # Collect and resolve any 3rd-party Opta player keys referenced in pair-touching match_events (e.g. assister/sub partner)
    third_okeys = sorted({
        opk
        for _s, _m, jp in pq_plans
        for r in jp.get("pq_ev", ())
        for opk in (r[6], r[7])
        if opk and opk not in pair_okeys
    })
    third_pid_map: dict[str, int] = {}
    if third_okeys:
        from .reep import load_quarantined_reep_keys

        q_keys = load_quarantined_reep_keys(cur, "player", "opta")
        raw_hits: dict[str, int] = {}
        for pkey, eid in cur.execute(
            """SELECT provider_key, entity_id
               FROM core.provider_ids
               WHERE entity_type = 'player' AND provider = 'opta' AND provider_key = ANY(%s)
               ORDER BY is_current DESC, updated_at DESC""",
            (third_okeys,),
        ).fetchall():
            if pkey not in q_keys and pkey not in raw_hits:
                raw_hits[str(pkey)] = int(eid)
        if raw_hits:
            # Follow merged_into transitively to active root
            to_check = set(raw_hits.values())
            merged_lookup: dict[int, int] = {}
            while to_check:
                rows_m = cur.execute(
                    "SELECT id, merged_into FROM core.players WHERE id = ANY(%s) AND merged_into IS NOT NULL",
                    (sorted(to_check),),
                ).fetchall()
                next_check: set[int] = set()
                for rid, tgt in rows_m:
                    merged_lookup[int(rid)] = int(tgt)
                    if int(tgt) not in merged_lookup:
                        next_check.add(int(tgt))
                to_check = next_check
            for pkey, eid in raw_hits.items():
                cur_p = eid
                seen_p = set()
                while cur_p in merged_lookup and cur_p not in seen_p:
                    seen_p.add(cur_p)
                    cur_p = merged_lookup[cur_p]
                third_pid_map[pkey] = cur_p

    def _resolve_pid(opk: str | None) -> int | None:
        if not opk:
            return None
        if opk == k_h:
            return h_pid
        if is_po_vs_po and c_hist_okeys and opk in c_hist_okeys:
            return c_pid
        if opk in victim_set:
            return victim_target_pid
        return third_pid_map.get(opk)

    def _opt_str(v) -> str:
        return "" if v is None else str(v)

    def _opt_num(v) -> tuple[int, float]:
        return (1, 0.0) if v is None else (0, float(v))

    touched: list[tuple[int, int]] = []
    for j_sid, j_mid, jp in pq_plans:
        # 1. core.match_actions: replace ONLY rows touching {c_pid, d_pid}, preserving chronological ordinals (P2-1)
        if jp["needs_ma"]:
            prior_ev_ordinals: dict[int, int] = {}
            freed_ordinals: list[int] = []
            for p_ev, p_ord in cur.execute(
                """SELECT event_id, ordinal
                   FROM core.match_actions
                   WHERE season_id = %s AND match_id = %s AND player_id = ANY(%s)
                   ORDER BY ordinal ASC""",
                (j_sid, j_mid, pair_pids),
            ).fetchall():
                if p_ord is not None:
                    freed_ordinals.append(int(p_ord))
                    if p_ev is not None:
                        prior_ev_ordinals[int(p_ev)] = int(p_ord)
            cur.execute(
                "DELETE FROM core.match_actions WHERE season_id = %s AND match_id = %s AND player_id = ANY(%s)",
                (j_sid, j_mid, pair_pids),
            )
            existing_evids: set[int] = set()
            used_ordinals: set[int] = set()
            anchor_chron: list[tuple[tuple[int, int, int], int]] = []
            max_ord = -1
            for e_ev, e_ord, e_per, e_min, e_sec in cur.execute(
                "SELECT event_id, ordinal, period_code, minute, second FROM core.match_actions WHERE season_id = %s AND match_id = %s",
                (j_sid, j_mid),
            ).fetchall():
                if e_ev is not None:
                    existing_evids.add(int(e_ev))
                if e_ord is not None:
                    o_i = int(e_ord)
                    used_ordinals.add(o_i)
                    if o_i > max_ord:
                        max_ord = o_i
                    if e_per is not None or e_min is not None:
                        anchor_chron.append(((_opt_num(e_per), _opt_num(e_min), _opt_num(e_sec)), o_i))
            # Chronologically sort candidate rows and preserve exact prior ordinal per matched event_id
            sorted_pq_ma = sorted(
                jp["pq_ma"],
                key=lambda r: (
                    _opt_num(r[8]),   # period_code
                    _opt_num(r[9]),   # minute
                    _opt_num(r[10]),  # second
                    _opt_num(r[0]),   # event_id
                ),
            )
            filtered_pq_ma: list[tuple] = []
            seen_new_evids: set[int] = set()
            reserved_ordinals: set[int] = set()
            for r in sorted_pq_ma:
                ev_id = r[0]
                if ev_id is not None:
                    if ev_id in existing_evids or ev_id in seen_new_evids:
                        continue
                    seen_new_evids.add(ev_id)
                    p_ord = prior_ev_ordinals.get(int(ev_id))
                    if p_ord is not None and p_ord not in used_ordinals and p_ord not in reserved_ordinals:
                        reserved_ordinals.add(p_ord)
                        anchor_chron.append(((_opt_num(r[8]), _opt_num(r[9]), _opt_num(r[10])), p_ord))
                filtered_pq_ma.append(r)
            spare_freed = sorted(o for o in freed_ordinals if o not in used_ordinals and o not in reserved_ordinals)
            ma_insert_rows: list[tuple] = []
            for r in filtered_pq_ma:
                ev_id, otid, op_pid, x, y, end_x, end_y, type_code, period_code, minute, second, outcome_code, qualifiers = r
                vtid = opta_teams.get(otid) if otid else None
                vpid = _resolve_pid(op_pid)
                ord_val = None
                if ev_id is not None:
                    p_ord = prior_ev_ordinals.get(int(ev_id))
                    if p_ord is not None and p_ord not in used_ordinals:
                        ord_val = p_ord
                if ord_val is None:
                    # R2-P2-3: Match freed slot chronologically against surrounding 3rd-party/matched anchors!
                    r_ck = (_opt_num(period_code), _opt_num(minute), _opt_num(second))
                    lo_ord = max((ao for ack, ao in anchor_chron if ack <= r_ck), default=-1)
                    hi_ord = min((ao for ack, ao in anchor_chron if ack > r_ck), default=None)
                    for cand_o in spare_freed:
                        if cand_o in used_ordinals:
                            continue
                        if cand_o > lo_ord and (hi_ord is None or cand_o < hi_ord):
                            ord_val = cand_o
                            break
                    if ord_val is None:
                        max_ord += 1
                        while max_ord in used_ordinals or max_ord in reserved_ordinals:
                            max_ord += 1
                        ord_val = max_ord
                used_ordinals.add(ord_val)
                anchor_chron.append(((_opt_num(period_code), _opt_num(minute), _opt_num(second)), ord_val))
                ma_insert_rows.append((
                    ev_id, j_mid, ord_val, vtid, vpid, x, y, end_x, end_y,
                    j_sid, type_code, period_code, minute, second, outcome_code,
                    qualifiers, None if vtid else otid, None if vpid else op_pid,
                ))
            if ma_insert_rows:
                with cur.copy(
                    """COPY core.match_actions (
                         event_id, match_id, ordinal, team_id, player_id, x, y, end_x, end_y,
                         season_id, type_code, period_code, minute, second, outcome_code,
                         qualifiers, source_team_key, source_player_key
                       ) FROM STDIN"""
                ) as copy:
                    for row in ma_insert_rows:
                        copy.write_row(row)

        # 2. core.match_events: replace ONLY rows touching {c_pid, d_pid} in player_id OR related_player_id
        et_row_j = cur.execute(
            """SELECT home_score_et IS NOT NULL OR away_score_et IS NOT NULL
                      OR home_penalty_score IS NOT NULL OR away_penalty_score IS NOT NULL
               FROM core.matches WHERE id = %s""",
            (j_mid,),
        ).fetchone()
        has_et_j = bool(et_row_j[0]) if et_row_j else False
        rev_bumped = False
        if jp["needs_ev"]:
            # PN-94 R1 P1: Strip legacy leaked assist_player_id on 3rd-party non-substitution rows instead of deleting
            # 3rd-party goals (whose Parquet scan now has op_rel = None), and restrict related_player_id DELETE to substitutions!
            cur.execute(
                """UPDATE core.match_events
                   SET related_player_id = NULL
                   WHERE season_id = %s AND match_id = %s
                     AND event_type <> 'substitution'
                     AND related_player_id = ANY(%s)
                     AND (player_id IS NULL OR NOT (player_id = ANY(%s)))""",
                (j_sid, j_mid, pair_pids, pair_pids),
            )
            cur.execute(
                """DELETE FROM core.match_events
                   WHERE season_id = %s AND match_id = %s
                     AND (player_id = ANY(%s) OR (event_type = 'substitution' AND related_player_id = ANY(%s)))""",
                (j_sid, j_mid, pair_pids, pair_pids),
            )
            used_seqs: set[int] = set()
            existing_ev_sigs: Counter = Counter()
            for r_ex in cur.execute(
                """SELECT seq, team_id, event_type::text, minute, player_id, related_player_id, is_own_goal, is_penalty
                   FROM core.match_events WHERE season_id = %s AND match_id = %s""",
                (j_sid, j_mid),
            ).fetchall():
                used_seqs.add(int(r_ex[0]))
                existing_ev_sigs[(r_ex[1], r_ex[2], r_ex[3], r_ex[4], r_ex[5], bool(r_ex[6]), bool(r_ex[7]))] += 1
            resolved_evs = []
            for m_ord, sec, otid, ev_type, minute, _period_raw, op_pid, op_rel, is_og, is_pen, ev_id in jp["pq_ev"]:
                vtid = opta_teams.get(otid) if otid else None
                vpid = _resolve_pid(op_pid)
                vrel = _resolve_pid(op_rel)
                period = infer_opta_shot_period(minute, has_et=has_et_j)
                ev_sig = (vtid, ev_type, minute, vpid, vrel, bool(is_og), bool(is_pen))
                # Never duplicate an identical event already present on an adopted existing h_pid!
                if existing_ev_sigs.get(ev_sig, 0) > 0:
                    existing_ev_sigs[ev_sig] -= 1
                    continue
                resolved_evs.append((m_ord, sec, vtid, ev_type, minute, period, vpid, vrel, is_og, is_pen, ev_id))
            resolved_evs.sort(
                key=lambda x: (
                    x[0], x[1], _opt_str(x[3]), _opt_str(x[10]),
                    _opt_num(x[2]), _opt_num(x[4]), _opt_str(x[5]),
                    _opt_num(x[6]), _opt_num(x[7]), bool(x[8]), bool(x[9]),
                )
            )
            free_seqs = _allocate_smallint_slots(used_seqs, len(resolved_evs))
            for seq_val, (_m_ord, _sec, vtid, ev_type, minute, period, vpid, vrel, is_og, is_pen, _ev_id) in zip(free_seqs, resolved_evs):
                cur.execute(
                    """INSERT INTO core.match_events(
                         season_id, match_id, team_id, seq, event_type, minute, period,
                         player_id, related_player_id, is_own_goal, is_penalty
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (j_sid, j_mid, vtid, seq_val, ev_type, minute, period, vpid, vrel, is_og, is_pen),
                )

        # 3. core.shots: replace ONLY rows with player_id IN {c_pid, d_pid}
        if jp["needs_sh"]:
            if jp.get("dual_pitch_opta_owned"):
                cur.execute(
                    """DELETE FROM core.shots
                       WHERE season_id = %s AND match_id = %s AND player_id = ANY(%s)
                         AND provider_shot_key ~ '^[0-9]+$'""",
                    (j_sid, j_mid, pair_pids),
                )
            else:
                cur.execute(
                    """DELETE FROM core.shots
                       WHERE season_id = %s AND match_id = %s AND player_id = ANY(%s)
                         AND provider_shot_key IS NOT NULL
                         AND provider_shot_key !~ '^s_'""",
                    (j_sid, j_mid, pair_pids),
                )
            used_shot_nos: set[int] = set()
            existing_shot_keys: set[str] = set()
            for sn, sk in cur.execute(
                "SELECT shot_no, provider_shot_key FROM core.shots WHERE season_id = %s AND match_id = %s",
                (j_sid, j_mid),
            ).fetchall():
                used_shot_nos.add(int(sn))
                if sk is not None:
                    existing_shot_keys.add(str(sk))
            resolved_shots = []
            seen_new_skeys: set[str] = set()
            for r in jp["pq_sh"]:
                m_ord, sec, ev_id, otid, _period_raw, minute, op_pid, x, y, xg, xgot, is_ot, gy, gz, outcome, situation, body_part, is_blk, is_og = r
                if ev_id is not None:
                    if ev_id in existing_shot_keys or ev_id in seen_new_skeys:
                        continue
                    seen_new_skeys.add(ev_id)
                vtid = opta_teams.get(otid) if otid else None
                vpid = _resolve_pid(op_pid)
                period = infer_opta_shot_period(minute, has_et=has_et_j)
                resolved_shots.append((
                    m_ord, sec, ev_id, vtid, period, minute, vpid, x, y, xg, xgot,
                    is_ot, gy, gz, outcome, situation, body_part, is_blk, is_og,
                ))
            resolved_shots.sort(
                key=lambda s: (
                    s[0], s[1], _opt_str(s[2]), _opt_num(s[3]), _opt_str(s[4]), _opt_num(s[5]),
                    _opt_num(s[6]), _opt_num(s[7]), _opt_num(s[8]), _opt_num(s[9]), _opt_num(s[10]),
                    bool(s[11]), _opt_num(s[12]), _opt_num(s[13]), _opt_str(s[14]), _opt_str(s[15]),
                    _opt_str(s[16]), bool(s[17]), bool(s[18]),
                )
            )
            free_sns = _allocate_smallint_slots(used_shot_nos, len(resolved_shots))
            for sn_val, s in zip(free_sns, resolved_shots):
                cur.execute(
                    """INSERT INTO core.shots(
                         season_id, match_id, team_id, shot_no, provider_shot_key, period, minute,
                         player_id, x, y, xg, xgot, is_on_target, goal_crossed_y, goal_crossed_z,
                         outcome, situation, body_part, is_blocked, is_own_goal
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (j_sid, j_mid, s[3], sn_val, s[2], s[4], s[5], s[6], s[7], s[8], s[9], s[10], s[11], s[12], s[13], s[14], s[15], s[16], s[17], s[18]),
                )
            cur.execute("UPDATE core.matches SET revision = revision + 1, updated_at = now() WHERE id = %s", (j_mid,))
            rev_bumped = True
            if shots_touched_out is not None:
                shots_touched_out.add((int(j_sid), int(j_mid)))

        # PN-98 (PN-88 Upgrade B): Bump core.matches.revision even on actions/events-only separation!
        if not rev_bumped and (jp.get("needs_ma") or jp.get("needs_ev")):
            cur.execute("UPDATE core.matches SET revision = revision + 1, updated_at = now() WHERE id = %s", (j_mid,))
        touched.append((j_sid, j_mid))
    return touched


def _chunked(seq, size: int):
    step = max(1, int(size))
    for i in range(0, len(seq), step):
        yield seq[i:i + step]


def _chunk_merged_by_canon(merged_root_map: dict[int, int], size: int) -> list[list[int]]:
    """Group merged losers by canonical root so all siblings of a canonical root land in one Pass 6 chunk (PN-71)."""
    by_canon: dict[int, list[int]] = defaultdict(list)
    for d_pid in sorted(merged_root_map.keys()):
        by_canon[merged_root_map[d_pid]].append(d_pid)
    step = max(1, int(size))
    chunks: list[list[int]] = []
    cur_chunk: list[int] = []
    for canon_pid in sorted(by_canon.keys()):
        siblings = by_canon[canon_pid]
        if cur_chunk and len(cur_chunk) + len(siblings) > step:
            chunks.append(cur_chunk)
            cur_chunk = []
        cur_chunk.extend(siblings)
    if cur_chunk:
        chunks.append(cur_chunk)
    return chunks


def _load_agg_table_pks(agg_target) -> dict[str, list[str]]:
    """Inspect actual primary key column orders for all `agg.*` base tables (PN-71)."""
    out: dict[str, list[str]] = {}
    for tname, cols in agg_target.execute(
        """SELECT c.relname, array_agg(a.attname::text ORDER BY u.ord)
           FROM pg_index ix
           JOIN pg_class c ON c.oid = ix.indrelid
           JOIN pg_namespace n ON n.oid = c.relnamespace
           JOIN unnest(ix.indkey) WITH ORDINALITY u(attnum, ord) ON u.ord <= ix.indnkeyatts
           JOIN pg_attribute a ON a.attrelid = ix.indrelid AND a.attnum = u.attnum
           WHERE n.nspname = 'agg' AND ix.indisprimary
           GROUP BY c.relname"""
    ).fetchall():
        out[str(tname)] = [str(c) for c in cols]
    return out


def _pk_order_sql(pk_cols: list[str] | None, alias: str = "t") -> sql.Composed:
    if pk_cols:
        return sql.SQL(", ").join(
            sql.SQL("{a}.{c}").format(a=sql.Identifier(alias), c=sql.Identifier(c)) for c in pk_cols
        )
    return sql.SQL("{a}.tableoid, {a}.ctid").format(a=sql.Identifier(alias))


def _delete_agg_pk_ordered(
    agg_target,
    sch_id: sql.Identifier,
    tbl_id: sql.Identifier,
    alias: str,
    pk_cols: list[str] | None,
    where_sql: sql.Composable,
    params: tuple,
    *,
    for_update_of: bool = False,
    returning_season: bool = False,
):
    """Execute a PK-ordered FOR UPDATE + DELETE on `agg.{tbl}` joining by actual PK columns
    (immune to PostgreSQL EPQ ctid movement under concurrent UPDATE / ON CONFLICT DO UPDATE — PN-71).
    For any unkeyed fallback (`not pk_cols`), issues two separate statements in the active transaction
    so the DELETE executes on a fresh post-lock snapshot.
    """
    a_id = sql.Identifier(alias)
    lock_clause = sql.SQL("FOR UPDATE OF {a}").format(a=a_id) if for_update_of else sql.SQL("FOR UPDATE")
    if pk_cols:
        pk_sel = sql.SQL(", ").join(
            sql.SQL("{a}.{c}").format(a=a_id, c=sql.Identifier(c)) for c in pk_cols
        )
        pk_join = sql.SQL(" AND ").join(
            sql.SQL("tgt.{c} = d.{c}").format(c=sql.Identifier(c)) for c in pk_cols
        )
        ret_sql = sql.SQL(" RETURNING tgt.season_id") if returning_season else sql.SQL("")
        res = agg_target.execute(
            sql.SQL(
                """WITH doomed AS (
                     SELECT {pk_sel}
                     FROM {s}.{t} {a}
                     WHERE {w}
                     ORDER BY {pk_sel}
                     {lock}
                   )
                   DELETE FROM {s}.{t} tgt
                   USING doomed d
                   WHERE {pk_join}{ret}"""
            ).format(pk_sel=pk_sel, s=sch_id, t=tbl_id, a=a_id, w=where_sql, lock=lock_clause, pk_join=pk_join, ret=ret_sql),
            params,
        )
        if returning_season:
            rows = res.fetchall()
            return len(rows), [int(ds) for (ds,) in rows if ds is not None]
        return res.rowcount or 0
    # Unkeyed fallback: lock first, then DELETE in a fresh statement snapshot!
    agg_target.execute(
        sql.SQL(
            """SELECT 1
               FROM {s}.{t} {a}
               WHERE {w}
               ORDER BY {a}.tableoid, {a}.ctid
               {lock}"""
        ).format(s=sch_id, t=tbl_id, a=a_id, w=where_sql, lock=lock_clause),
        params,
    )
    ret_sql = sql.SQL(" RETURNING {a}.season_id").format(a=a_id) if returning_season else sql.SQL("")
    res = agg_target.execute(
        sql.SQL("DELETE FROM {s}.{t} {a} WHERE {w}{ret}").format(s=sch_id, t=tbl_id, a=a_id, w=where_sql, ret=ret_sql),
        params,
    )
    if returning_season:
        rows = res.fetchall()
        return len(rows), [int(ds) for (ds,) in rows if ds is not None]
    return res.rowcount or 0


def _run_agg_tx_with_retry(agg_target, fn, *, label: str, max_attempts: int | None = None):
    """Run one per-table PK-sorted Pass 6 chunk transaction on `agg_target` with jittered exponential
    backoff retry on DeadlockDetected (40P01) and SerializationFailure (40001) (PN-71).
    Returns `(True, result)` on commit or `(False, None)` if retry budget is exhausted.
    """
    attempts = int(max_attempts if max_attempts is not None else _PASS6_MAX_RETRIES)
    for attempt in range(attempts):
        try:
            with agg_target.transaction():
                res = fn()
            return True, res
        except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure) as exc:
            if attempt + 1 < attempts:
                base = min(0.05 * (2 ** attempt), 1.0)
                time.sleep(base + random.uniform(0.0, base * 0.5))
                continue
            _olog("pass6_agg_chunk_lock_retry_failed", label=label, attempts=attempts, error=type(exc).__name__)
            return False, None
    return False, None


def _sweep_residual_unindexed_refs(
    conn,
    merged_pairs: list[tuple[int, int]],
    *,
    summary: dict | None = None,
) -> dict:
    """Safely sweep residual player-fact rows across ALL merged players (this run + previously merged),
    grouped by final root `canon_pid` and processed sequentially per sibling loser `dup_pid` so sibling
    collisions (`a, b -> c` on an initially empty root) NEVER raise `23505`, conflicting external stats
    are preserved with review (Astra P0-7 + P1-2), each root is transactionally isolated (never aborting
    Pass 6), and swept scopes are queued in `ops.dirty_scopes` + `_ownership_agg_pending` (Fable P2).
    """
    out = {
        "pids": set(),
        "eds": set(),
        "mids": set(),
        "seasons": set(),
        "recent": set(),
        "pid_seasons": set(),
        "pid_mids": set(),
        "player_scopes": set(),
        "team_scopes": set(),
        "errors": 0,
    }
    db_merged = dict(conn.execute("SELECT id, merged_into FROM core.players WHERE merged_into IS NOT NULL").fetchall())
    merge_map: dict[int, int] = {}

    def _root(pid: int) -> int:
        cur_p = pid
        seen = set()
        while cur_p in db_merged and cur_p not in seen:
            seen.add(cur_p)
            cur_p = db_merged[cur_p]
        return cur_p

    for d_pid, c_pid in db_merged.items():
        r = _root(c_pid)
        if r != d_pid:
            merge_map[d_pid] = r
    for d_pid, c_pid in merged_pairs:
        r = _root(c_pid)
        if r != d_pid:
            merge_map[d_pid] = r
    if not merge_map:
        return out

    dups = sorted(merge_map.keys())
    # PN-74 (Residual #2): Self-healing sweep of residual core.entity_names on ALL merged players -> final root canon_pid
    stale_en_dups = [
        int(r[0])
        for r in conn.execute(
            "SELECT DISTINCT entity_id FROM core.entity_names WHERE entity_type = 'player' AND entity_id = ANY(%s)",
            (dups,),
        ).fetchall()
    ]
    if stale_en_dups:
        en_by_canon: dict[int, list[int]] = defaultdict(list)
        for d_pid in sorted(stale_en_dups):
            en_by_canon[merge_map[d_pid]].append(d_pid)
        for canon_pid, en_dups in sorted(en_by_canon.items()):
            # R2-P2-1: Include ALL intermediate hops B along A -> B -> C so live chain verification never stops early!
            hop_pids: set[int] = {canon_pid, *en_dups}
            for d_p in en_dups:
                cur_hop = db_merged.get(d_p)
                seen_h = {d_p}
                while cur_hop is not None and cur_hop not in seen_h:
                    hop_pids.add(int(cur_hop))
                    seen_h.add(int(cur_hop))
                    cur_hop = db_merged.get(int(cur_hop))
            lock_en_pids = sorted(hop_pids)
            for attempt in range(2):
                try:
                    with conn.transaction():
                        with conn.cursor() as cur:
                            live_en = {
                                int(r[0]): r[1]
                                for r in cur.execute(
                                    "SELECT id, merged_into FROM core.players WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                                    (lock_en_pids,),
                                ).fetchall()
                            }
                            if live_en.get(canon_pid) is not None:
                                break
                            # P2-3: Re-verify under lock that each loser's live merged_into chain still resolves to canon_pid!
                            valid_en_dups: list[int] = []
                            for d_p in en_dups:
                                nxt = live_en.get(d_p)
                                seen_c = {d_p}
                                while nxt is not None and nxt != canon_pid and nxt in live_en and nxt not in seen_c:
                                    seen_c.add(nxt)
                                    nxt = live_en.get(nxt)
                                if nxt == canon_pid:
                                    valid_en_dups.append(d_p)
                            if not valid_en_dups:
                                break
                            cur.execute(
                                """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, valid_from, valid_to, source)
                                   SELECT 'player', %s, name, normalized, kind, valid_from, valid_to, source
                                   FROM core.entity_names
                                   WHERE entity_type = 'player' AND entity_id = ANY(%s)
                                   ON CONFLICT (entity_type, entity_id, normalized) DO NOTHING""",
                                (canon_pid, valid_en_dups),
                            )
                            cur.execute(
                                "DELETE FROM core.entity_names WHERE entity_type = 'player' AND entity_id = ANY(%s)",
                                (valid_en_dups,),
                            )
                            _bump_invalidation_tx(cur, pids={canon_pid}, queue_dirty=False)
                    break
                except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure) as exc:
                    if attempt == 0:
                        time.sleep(0.05)
                        continue
                    _olog("residual_en_sweep_lock_retry_skipped", canon_pid=canon_pid, error=type(exc).__name__)
                    out["errors"] += 1
                    if summary is not None:
                        summary["pairs_skipped_on_error"] = summary.get("pairs_skipped_on_error", 0) + 1
                        summary["status"] = "incomplete"
                    break
                except psycopg.Error as exc:
                    _olog("residual_en_sweep_error", canon_pid=canon_pid, error=type(exc).__name__, detail=str(exc)[:300])
                    out["errors"] += 1
                    if summary is not None:
                        summary["pairs_skipped_on_error"] = summary.get("pairs_skipped_on_error", 0) + 1
                        summary["status"] = "incomplete"
                    break

    # Single discovery query: find ONLY (dup_pid, season_id, match_id) pairs that actually exist in residual tables!
    active_by_dup: dict[int, set[tuple[int, int]]] = defaultdict(set)
    for d_pid, sid, mid in conn.execute(
        """SELECT player_id, season_id, match_id FROM core.fbref_player_match_stats WHERE player_id = ANY(%s)
           UNION
           SELECT player_id, season_id, match_id FROM core.understat_player_match_stats WHERE player_id = ANY(%s)
           UNION
           SELECT player_id, season_id, match_id FROM core.player_match_advanced WHERE player_id = ANY(%s)
           UNION
           SELECT player_id, season_id, match_id FROM core.player_physical_match WHERE player_id = ANY(%s)
           UNION
           SELECT player_id, season_id, match_id FROM core.pass_network_nodes WHERE player_id = ANY(%s)
           UNION
           SELECT player_id, season_id, match_id FROM core.opta_shot_aggregates WHERE player_id = ANY(%s)
           UNION
           SELECT player_id, season_id, match_id FROM core.player_match_half_stats WHERE player_id = ANY(%s)
           UNION
           SELECT from_player_id, season_id, match_id FROM core.pass_network_edges WHERE from_player_id = ANY(%s)
           UNION
           SELECT to_player_id, season_id, match_id FROM core.pass_network_edges WHERE to_player_id = ANY(%s)
           UNION
           SELECT related_player_id, season_id, match_id FROM core.match_events WHERE related_player_id = ANY(%s)
           UNION
           SELECT player_id, season_id, match_id FROM core.fbref_shots WHERE player_id = ANY(%s)
           UNION
           SELECT player_id, season_id, match_id FROM core.understat_shots WHERE player_id = ANY(%s)""",
        (dups,) * 12,
    ).fetchall():
        active_by_dup[int(d_pid)].add((int(sid), int(mid)))

    if not active_by_dup:
        return out

    by_canon: dict[int, list[int]] = defaultdict(list)
    for d_pid in sorted(active_by_dup.keys()):
        by_canon[merge_map[d_pid]].append(d_pid)

    for canon_pid, sibling_dups in sorted(by_canon.items()):
        root_sid_mids = sorted({sm for d_pid in sibling_dups for sm in active_by_dup[d_pid]})
        root_mids = sorted({m for _s, m in root_sid_mids})
        # R3-P1-2: Lock ALL intermediate A -> B -> C hops so live merged_into chain verification never stops early!
        fact_hops: set[int] = {canon_pid, *sibling_dups}
        for d_p in sibling_dups:
            cur_hop = db_merged.get(d_p)
            seen_h = {d_p}
            while cur_hop is not None and cur_hop not in seen_h:
                fact_hops.add(int(cur_hop))
                seen_h.add(int(cur_hop))
                cur_hop = db_merged.get(int(cur_hop))
        lock_pids = sorted(fact_hops)
        for attempt in range(2):
            try:
                moved_any = False
                eds_tx: set[int] = set()
                seasons_tx: set[int] = set()
                recent_tx: set[tuple[int, int]] = set()
                sw_p_scopes: set[tuple[int, int, int]] = set()
                sw_t_scopes: set[tuple[int, int]] = set()
                with conn.transaction():
                    with conn.cursor() as cur:
                        if root_mids:
                            cur.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (root_mids,))
                        live_p = {
                            int(r[0]): r[1]
                            for r in cur.execute(
                                "SELECT id, merged_into FROM core.players WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                                (lock_pids,),
                            ).fetchall()
                        }
                        if live_p.get(canon_pid) is not None:
                            break
                        valid_sibling_dups: list[int] = []
                        for d_p in sorted(sibling_dups):
                            nxt_p = live_p.get(d_p)
                            seen_p = {d_p}
                            while nxt_p is not None and nxt_p != canon_pid and nxt_p in live_p and nxt_p not in seen_p:
                                seen_p.add(int(nxt_p))
                                nxt_p = live_p.get(int(nxt_p))
                            if nxt_p == canon_pid:
                                valid_sibling_dups.append(d_p)
                        if not valid_sibling_dups:
                            break

                        for d_pid in valid_sibling_dups:
                            d_by_s = _group_by_season(sorted(active_by_dup[d_pid]))
                            if not d_by_s:
                                continue
                            # External stats: payload-comparing conflict-preserving merge (Astra P0-7 + P1-2)!
                            for ext_tbl in ("fbref_player_match_stats", "understat_player_match_stats"):
                                if _merge_match_fact_table_preserving_conflicts(cur, ext_tbl, d_pid, canon_pid, d_by_s) > 0:
                                    moved_any = True
                            # Internal match-scoped tables: sequential sibling dedup -> update (zero 23505!)
                            for int_tbl in ("player_match_advanced", "player_physical_match", "pass_network_nodes", "opta_shot_aggregates"):
                                for sid, mids in d_by_s.items():
                                    r_d = cur.execute(
                                        sql.SQL(
                                            """DELETE FROM core.{t} d
                                               WHERE d.season_id = %s AND d.match_id = ANY(%s) AND d.player_id = %s
                                                 AND EXISTS (
                                                   SELECT 1 FROM core.{t} c
                                                   WHERE c.season_id = d.season_id AND c.match_id = d.match_id AND c.player_id = %s
                                                 )"""
                                        ).format(t=sql.Identifier(int_tbl)),
                                        (sid, mids, d_pid, canon_pid),
                                    )
                                    r_u = cur.execute(
                                        sql.SQL("UPDATE core.{t} SET player_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s").format(
                                            t=sql.Identifier(int_tbl)
                                        ),
                                        (canon_pid, sid, mids, d_pid),
                                    )
                                    if (r_d.rowcount or 0) + (r_u.rowcount or 0) > 0:
                                        moved_any = True
                            for sid, mids in d_by_s.items():
                                r_hd = cur.execute(
                                    """DELETE FROM core.player_match_half_stats d
                                       WHERE d.season_id = %s AND d.match_id = ANY(%s) AND d.player_id = %s
                                         AND EXISTS (
                                           SELECT 1 FROM core.player_match_half_stats c
                                           WHERE c.season_id = d.season_id AND c.match_id = d.match_id
                                             AND c.period = d.period AND c.player_id = %s
                                         )""",
                                    (sid, mids, d_pid, canon_pid),
                                )
                                r_hu = cur.execute(
                                    "UPDATE core.player_match_half_stats SET player_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s",
                                    (canon_pid, sid, mids, d_pid),
                                )
                                if (r_hd.rowcount or 0) + (r_hu.rowcount or 0) > 0:
                                    moved_any = True
                            if _move_pass_edges_slices(cur, d_pid, canon_pid, d_by_s):
                                moved_any = True
                            for sid, mids in d_by_s.items():
                                for tbl, col in (
                                    ("match_events", "related_player_id"),
                                    ("fbref_shots", "player_id"),
                                    ("understat_shots", "player_id"),
                                ):
                                    r_act = cur.execute(
                                        sql.SQL("UPDATE core.{t} SET {c} = %s WHERE season_id = %s AND match_id = ANY(%s) AND {c} = %s").format(
                                            t=sql.Identifier(tbl), c=sql.Identifier(col)
                                        ),
                                        (canon_pid, sid, mids, d_pid),
                                    )
                                    if (r_act.rowcount or 0) > 0:
                                        moved_any = True

                        if moved_any and root_mids:
                            m_info = cur.execute(
                                "SELECT season_id, id, competition_season_id, home_team_id, away_team_id FROM core.matches WHERE id = ANY(%s)",
                                (root_mids,),
                            ).fetchall()
                            for m_sid, m_id, m_ed, _h, _a in m_info:
                                seasons_tx.add(int(m_sid))
                                if m_ed is not None:
                                    eds_tx.add(int(m_ed))
                                if int(m_sid) >= 2025:
                                    recent_tx.add((int(m_sid), int(m_id)))
                            # R7-P0-1 + R8-P1-1: Enqueue scoped 'player_season'/'team_season' dirty scopes (incl. player_match_advanced!)
                            if eds_tx and seasons_tx:
                                covered_sw_mids: set[int] = set()
                                for p_mid, p_ed, p_tid in cur.execute(
                                    """SELECT DISTINCT u.match_id, m.competition_season_id, u.team_id
                                       FROM (
                                         SELECT match_id, team_id FROM core.player_match_stats
                                         WHERE season_id = ANY(%s) AND match_id = ANY(%s) AND player_id = %s AND team_id IS NOT NULL
                                         UNION
                                         SELECT match_id, team_id FROM core.lineup_players
                                         WHERE season_id = ANY(%s) AND match_id = ANY(%s) AND player_id = %s AND team_id IS NOT NULL
                                         UNION
                                         SELECT match_id, team_id FROM core.player_match_advanced
                                         WHERE season_id = ANY(%s) AND match_id = ANY(%s) AND player_id = %s AND team_id IS NOT NULL
                                       ) u
                                       JOIN core.matches m ON m.id = u.match_id AND m.competition_season_id IS NOT NULL""",
                                    (
                                        sorted(seasons_tx), root_mids, canon_pid,
                                        sorted(seasons_tx), root_mids, canon_pid,
                                        sorted(seasons_tx), root_mids, canon_pid,
                                    ),
                                ).fetchall():
                                    sw_p_scopes.add((int(p_ed), canon_pid, int(p_tid)))
                                    covered_sw_mids.add(int(p_mid))
                                for _ms, m_id, m_ed, h_tid, a_tid in m_info:
                                    if m_ed is not None and int(m_id) not in covered_sw_mids:
                                        for tid_ in (h_tid, a_tid):
                                            if tid_ is not None:
                                                sw_t_scopes.add((int(m_ed), int(tid_)))
                            pid_seasons_tx = {(p, s) for p in lock_pids for s in seasons_tx}
                            pid_mids_tx = {(p, m) for p in lock_pids for m in root_mids}
                            _bump_invalidation_tx(
                                cur, pids=set(lock_pids), mids=set(root_mids), eds=eds_tx,
                                queue_dirty=False, player_scopes=sw_p_scopes, team_scopes=sw_t_scopes,
                            )
                            _record_agg_pending_tx(
                                cur,
                                f"sweep:{canon_pid}:{uuid.uuid4().hex[:8]}",
                                pids=set(lock_pids),
                                eds=eds_tx,
                                mids=set(root_mids),
                                seasons=seasons_tx,
                                recent=recent_tx,
                                pid_seasons=pid_seasons_tx,
                                pid_mids=pid_mids_tx,
                                scoped_only=True,
                                player_scopes=sw_p_scopes,
                                team_scopes=sw_t_scopes,
                            )
                if moved_any:
                    out["pids"].update(lock_pids)
                    out["eds"].update(eds_tx)
                    out["mids"].update(root_mids)
                    out["seasons"].update(seasons_tx)
                    out["recent"].update(recent_tx)
                    out["pid_seasons"].update((p, s) for p in lock_pids for s in seasons_tx)
                    out["pid_mids"].update((p, m) for p in lock_pids for m in root_mids)
                    out["player_scopes"].update(sw_p_scopes)
                    out["team_scopes"].update(sw_t_scopes)
                break
            except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure) as exc:
                if attempt == 0:
                    time.sleep(0.05)
                    continue
                _olog("residual_sweep_lock_retry_skipped", canon_pid=canon_pid, error=type(exc).__name__)
                out["errors"] += 1
                if summary is not None:
                    summary["pairs_skipped_on_error"] = summary.get("pairs_skipped_on_error", 0) + 1
                    summary["status"] = "incomplete"
                break
            except psycopg.Error as exc:
                _olog("residual_sweep_error", canon_pid=canon_pid, error=type(exc).__name__, detail=str(exc)[:300])
                out["errors"] += 1
                if summary is not None:
                    summary["pairs_skipped_on_error"] = summary.get("pairs_skipped_on_error", 0) + 1
                    summary["status"] = "incomplete"
                break
    return out


def repair_player_ownership(
    conn,
    *,
    opta_players_path: Path | None = None,
    opta_lineups_path: Path | None = None,
    opta_events_path: Path | None = None,
    opta_shot_events_path: Path | None = None,
    opta_player_stats_path: Path | None = None,
    opta_actions_dir: Path | None = None,
    opta_fixtures_path: Path | None = None,
    scratch_dir: Path | None = None,
    calc_conn=None,
    reep_index=None,
    dry_run: bool = False,
) -> dict:
    """Parquet-authoritative player ownership repair & decontamination (PN-51..PN-53, PN-69..PN-76, PN-88)."""
    got_lock = False
    if not dry_run:
        got_lock = bool(
            conn.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0]
        )
        if not got_lock:
            return {"status": "locked", "dry_run": False, "hijacks_repaired": 0, "contaminated_rows_purged": 0, "dual_pitchapi_merged": 0}
    try:
        return _repair_player_ownership_impl(
            conn,
            opta_players_path=opta_players_path,
            opta_lineups_path=opta_lineups_path,
            opta_events_path=opta_events_path,
            opta_shot_events_path=opta_shot_events_path,
            opta_player_stats_path=opta_player_stats_path,
            opta_actions_dir=opta_actions_dir,
            opta_fixtures_path=opta_fixtures_path,
            scratch_dir=scratch_dir,
            calc_conn=calc_conn,
            reep_index=reep_index,
            dry_run=dry_run,
        )
    finally:
        if got_lock:
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")
            except Exception:
                pass


def _repair_player_ownership_impl(
    conn,
    *,
    opta_players_path: Path | None = None,
    opta_lineups_path: Path | None = None,
    opta_events_path: Path | None = None,
    opta_shot_events_path: Path | None = None,
    opta_player_stats_path: Path | None = None,
    opta_actions_dir: Path | None = None,
    opta_fixtures_path: Path | None = None,
    scratch_dir: Path | None = None,
    calc_conn=None,
    reep_index=None,
    dry_run: bool = False,
) -> dict:
    t0 = time.monotonic()
    has_opta_player_key = bool(
        conn.execute(
            """SELECT EXISTS (
                 SELECT 1 FROM information_schema.columns
                 WHERE table_schema = 'core' AND table_name = 'opta_lineup_details' AND column_name = 'opta_player_key'
               )"""
        ).fetchone()[0]
    )
    has_native_aliases = bool(conn.execute("SELECT to_regclass('core.player_native_aliases') IS NOT NULL").fetchone()[0])
    if not dry_run and not (has_opta_player_key and has_native_aliases):
        raise RuntimeError("MIGRATION_197_REQUIRED: opta_player_key and core.player_native_aliases must exist")

    agg_target = calc_conn or conn
    _can_del_agg_cache: list[bool] = []

    def _can_del_agg_lazy() -> bool:
        if dry_run:
            return False
        if not _can_del_agg_cache:
            _can_del_agg_cache.append(_can_delete_agg(agg_target))
        return _can_del_agg_cache[0]

    summary = {
        "status": "ok",
        "dry_run": dry_run,
        "candidate_pairs_scanned": 0,
        "attested_matches": 0,
        "hijacks_found": 0,
        "hijacks_repaired": 0,
        "hijacks_adopted_existing": 0,
        "hijacks_po_detached": 0,
        "hijacks_deferred_joint_facts": 0,
        "hijacks_joint_resolved_sql": 0,
        "hijacks_joint_resolved_parquet": 0,
        "po_vs_po_detached_pending_pass3": 0,
        "contaminated_players_found": 0,
        "contaminated_rows_found": 0,
        "contaminated_rows_purged": 0,
        "shirts_corrected": 0,
        "dual_pitchapi_found": 0,
        "dual_pitchapi_merged": 0,
        "dual_opta_aliases_found": 0,
        "dual_opta_aliases_merged": 0,
        "names_restored": 0,
        "soft_hyphens_cleaned": 0,
        "dobs_repaired": 0,
        "agg_rows_deleted": 0,
        "dirty_editions_queued": 0,
        "pairs_skipped_on_error": 0,
        "sample_hijacks": [],
        "sample_contaminated": [],
        "sample_dual_pitchapi": [],
        "sample_profile_fixes": [],
    }

    allow_remote_joint = (opta_players_path is None and opta_lineups_path is None)
    temp_cleanup: list[Path] = []
    ephemeral_scratch: Path | None = None
    scratch: Path | None = Path(scratch_dir) if scratch_dir else None

    def _get_scratch() -> Path:
        nonlocal scratch, ephemeral_scratch
        if scratch is None:
            scratch = Path(tempfile.mkdtemp(prefix="vega-panna-own-"))
            ephemeral_scratch = scratch
        return scratch

    try:
        if opta_players_path is None:
            p_path, should_del = _materialize_asset_if_needed("opta_players", _get_scratch(), None)
            opta_players_path = p_path
            if should_del:
                temp_cleanup.append(p_path)
        if opta_lineups_path is None:
            l_path, should_del = _materialize_asset_if_needed("opta_lineups", _get_scratch(), None)
            opta_lineups_path = l_path
            if should_del:
                temp_cleanup.append(l_path)

        bio_by_okey = _read_opta_players_verified(Path(opta_players_path))
        _olog("bios_loaded", count=len(bio_by_okey), seconds=round(time.monotonic() - t0, 1))

        # Step 1: Discover active same-shirt player pairs (season >= 2021, shirt > 0, same_sh >= 2)
        pair_rows = conn.execute(
            """WITH active_lp AS (
                 SELECT lp.season_id, lp.match_id, lp.team_id, lp.player_id, lp.shirt_number, lp.is_starter
                 FROM core.lineup_players lp
                 JOIN core.players p ON p.id = lp.player_id
                 WHERE p.merged_into IS NULL AND lp.shirt_number > 0 AND lp.season_id >= 2021
               )
               SELECT a.player_id AS p1, b.player_id AS p2,
                      count(*)::int AS same_sh,
                      count(*) FILTER (WHERE a.is_starter IS NOT NULL AND b.is_starter IS NOT NULL AND a.is_starter = b.is_starter)::int AS slot_eq
               FROM active_lp a
               JOIN active_lp b
                 ON a.season_id = b.season_id AND a.match_id = b.match_id
                AND a.team_id = b.team_id AND a.shirt_number = b.shirt_number
                AND a.player_id < b.player_id
               GROUP BY 1, 2
               HAVING count(*) >= 2
               ORDER BY 3 DESC, 1, 2"""
        ).fetchall()
        summary["candidate_pairs_scanned"] = len(pair_rows)

        cand_pids = sorted({pid for p1, p2, _s, _q in pair_rows for pid in (p1, p2)})
        anchors = _load_player_anchors(conn, cand_pids)
        watched_okeys = {k for rec in anchors.values() for k in rec.get("all_opta_keys", ())}

        # Load current Opta match (with actual home/away teams + season_id!) & team maps
        current_opta_matches: dict[str, tuple[int, int, int | None, int | None]] = {}
        mid_to_sid: dict[int, int] = {}
        mid_to_planned_match: dict[int, tuple[set[str], int | None, int | None]] = {}
        for pkey, mid, sid, htid, atid in conn.execute(
            """SELECT pi.provider_key, m.id, m.season_id, m.home_team_id, m.away_team_id
               FROM core.provider_ids pi
               JOIN core.matches m ON m.id = pi.entity_id
               WHERE pi.entity_type = 'match' AND pi.provider = 'opta' AND pi.is_current"""
        ).fetchall():
            current_opta_matches[pkey] = (mid, sid, htid, atid)
            mid_to_sid[mid] = sid
            prev_pm = mid_to_planned_match.get(int(mid))
            if prev_pm is None:
                mid_to_planned_match[int(mid)] = ({pkey}, htid, atid)
            else:
                prev_pm[0].add(pkey)
        merged_teams = dict(conn.execute("SELECT id, merged_into FROM core.teams WHERE merged_into IS NOT NULL").fetchall())
        opta_teams: dict[str, int] = {}
        for pkey, tid in conn.execute(
            "SELECT provider_key, entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' ORDER BY is_current DESC, updated_at DESC"
        ).fetchall():
            if pkey not in opta_teams:
                seen = set()
                while tid in merged_teams and tid not in seen:
                    seen.add(tid)
                    tid = merged_teams[tid]
                opta_teams[pkey] = tid
        merged_teams.clear()

        attested_mids, okey_apps, raw_colisted_okeys, mt_has_sub, mt_complete_starters = _scan_opta_lineups_verified(
            Path(opta_lineups_path), current_opta_matches, opta_teams, watched_okeys, return_starter_coverage=True,
        )
        okey_mids: dict[str, set[int]] = {ok: {vmid for (vmid, _vt) in apps} for ok, apps in okey_apps.items()}
        # PN-65: Independent PitchAPI match membership (current pitchapi match key UNION PitchAPI lineups provenance,
        # intentionally independent of Opta family_provenance overwrite during ingest.py dual-provider sync!).
        pitch_mids_all: set[int] = {
            int(r[0])
            for r in conn.execute(
                """SELECT entity_id FROM core.provider_ids
                   WHERE entity_type = 'match' AND provider = 'pitchapi' AND is_current
                   UNION
                   SELECT match_id FROM ops.family_provenance
                   WHERE family = 'lineups' AND provider = 'pitchapi'"""
            ).fetchall()
        }

        def _load_player_pitch_slots(db, pids: list[int], pitch_mids_set: set[int]) -> dict[int, list[tuple[int, int, int]]]:
            out: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
            if not pids or not pitch_mids_set:
                return out
            for pid_r, mid_r, tid_r, sh_r in db.execute(
                """SELECT player_id, match_id, team_id, shirt_number
                   FROM core.lineup_players
                   WHERE player_id = ANY(%s) AND shirt_number > 0 AND season_id >= 2021""",
                (pids,),
            ).fetchall():
                if int(mid_r) in pitch_mids_set:
                    out[int(pid_r)].append((int(mid_r), int(tid_r), int(sh_r)))
            return out

        def _count_pitch_match_overlap(
            slots_p: list[tuple[int, int, int]],
            k_h_c: str,
            k_v_c: str,
            *,
            allowed_mids: set[int] | None = None,
            live_match_map: dict[int, tuple[int | None, int | None, set[str]]] | None = None,
        ) -> tuple[int, int]:
            """Count distinct attested PitchAPI matches where a player's (mid, tid, sh) matches raw Opta k_h vs k_v."""
            kh_a = okey_apps.get(k_h_c, {})
            kv_a = okey_apps.get(k_v_c, {})
            pm_kh_m: set[int] = set()
            pm_kv_m: set[int] = set()
            for mid_r, tid_r, sh_r in slots_p:
                if mid_r not in attested_mids or sh_r <= 0:
                    continue
                if allowed_mids is not None and mid_r not in allowed_mids:
                    continue
                if live_match_map is not None:
                    mi_l = live_match_map.get(mid_r)
                    if mi_l is None or tid_r not in (mi_l[0], mi_l[1]):
                        continue
                else:
                    pm_i = mid_to_planned_match.get(mid_r)
                    if pm_i is None or tid_r not in (pm_i[1], pm_i[2]):
                        continue
                kh_m = kh_a.get((mid_r, tid_r))
                kv_m = kv_a.get((mid_r, tid_r))
                if kh_m is not None and kh_m != _CONFLICT_RAW_APP and kh_m[0] == sh_r:
                    pm_kh_m.add(mid_r)
                if kv_m is not None and kv_m != _CONFLICT_RAW_APP and kv_m[0] == sh_r:
                    pm_kv_m.add(mid_r)
            return len(pm_kh_m), len(pm_kv_m)

        def _classify_pass1_hijack(
            c_rec_p: dict,
            d_rec_p: dict,
            k_h_p: str,
            k_v_p: str,
            is_po_vs_po_p: bool,
            same_sh_p: int,
            attested_kv_p: int,
            pm_kh_p: int,
            pm_kv_p: int,
        ) -> str | None:
            """Classify a Pass 1 hijack candidate into anchor_contradiction, pitch_overlap_tiebreak, or wrong_tm_homonym (PN-65 / PN-76)."""
            if attested_kv_p < 3:
                return None
            allow_mono_kv = (pm_kh_p == 0 and pm_kv_p >= 5)
            ckh = _anchor_bio_compat(c_rec_p, k_h_p, bio_by_okey)
            ckv = _anchor_bio_compat(c_rec_p, k_v_p, bio_by_okey, allow_mononym_disp=allow_mono_kv)
            d_kv_ok = (not is_po_vs_po_p) or (_anchor_bio_compat(d_rec_p, k_v_p, bio_by_okey, allow_mononym_disp=allow_mono_kv) is True)

            # Mode A: Classic anchor contradiction (covers PN-63 patronymic fix + PN-64 abbreviated PA fix + PN-76 bio_disp/prefix!)
            if ckh is False and ckv is True and d_kv_ok:
                return "anchor_contradiction"

            bio_h_p = bio_by_okey.get(k_h_p) or {}
            bio_v_p = bio_by_okey.get(k_v_p) or {}

            # Mode B: PitchAPI-match overlap tie-breaker for exact homonyms / NULL-DOB subsets (e.g. 44136, 30362, 11072)
            # PO_vs_O only (`not is_po_vs_po_p`): never detach a valid k_h on PO_vs_PO homonyms whose d_pid contaminated
            # c_pid on PitchAPI matches; also guard against splitting same-person dual-Opta aliases in Opta-only cups!
            if not is_po_vs_po_p and ckh is not False and ckv is True and pm_kh_p == 0:
                if (pm_kv_p >= 3 and attested_kv_p == same_sh_p) or pm_kv_p >= 5:
                    same_person_dual_opta = (
                        bio_h_p.get("dob") is not None
                        and bio_v_p.get("dob") is not None
                        and abs((bio_h_p["dob"] - bio_v_p["dob"]).days) <= 1
                        and _names_match_strict(
                            bio_h_p.get("full_name") or bio_h_p.get("player_name"),
                            bio_v_p.get("full_name") or bio_v_p.get("player_name"),
                        )
                        and (min(k_h_p, k_v_p), max(k_h_p, k_v_p)) not in raw_colisted_okeys
                    )
                    if not same_person_dual_opta:
                        return "pitch_overlap_tiebreak"

            # Mode C: Both TM AND Opta k_h attached to a wrong older/younger homonym (e.g. 13713 Gonzalo García 1983 vs 2004,
            # or PN-76 bv_dob IS NULL cases like 50966 Gualda/Jipa & 1406 Lopes/Merloi), while full non-abbreviated
            # PitchAPI name matches k_v AND >= 10 independent PitchAPI matches exclusively attest k_v!
            tm_dob_p = c_rec_p.get("tm_dob")
            bh_dob_p = bio_h_p.get("dob")
            bv_dob_p = bio_v_p.get("dob")
            tm_strong_h_p = _has_strong_name_pair([c_rec_p.get("tm_name")], _bio_match_names(bio_h_p))
            if (
                not is_po_vs_po_p
                and pm_kh_p == 0
                and pm_kv_p >= 10
                and attested_kv_p >= 10
                and _pa_name_matches_bio(c_rec_p, k_v_p, bio_by_okey, require_full=True, allow_mononym_disp=True)
                and tm_dob_p is not None
                and (bh_dob_p is None or _dobs_compatible(tm_dob_p, bh_dob_p, strong_name=tm_strong_h_p))
            ):
                if bv_dob_p is not None and abs((tm_dob_p - bv_dob_p).days) > 730:
                    return "wrong_tm_homonym"
                if bv_dob_p is None:
                    tm_n_c = c_rec_p.get("tm_name")
                    bh_names_c = _bio_match_names(bio_h_p)
                    bv_names_c = _bio_match_names(bio_v_p)
                    if (
                        tm_n_c
                        and bh_names_c
                        and bv_names_c
                        and any(_names_match_strict(tm_n_c, bn) for bn in bh_names_c)
                        and not any(_names_match_strict(tm_n_c, bn) for bn in bv_names_c)
                        and not _pa_name_matches_bio(c_rec_p, k_h_p, bio_by_okey, require_full=True)
                    ):
                        return "wrong_tm_homonym"
            return None

        def _pass2_pitch_overlap_blocks(
            cand_rec_p: dict,
            ckey_p: str,
            wkey_p: str,
            pm_kh_p: int,
            pm_kv_p: int,
        ) -> bool:
            """Fail-closed Pass 2 safety belt (PN-65): NEVER purge Opta rows when independent PitchAPI-match overlap
            points to witness `wkey_p` (unhandled hijack or dual-Opta alias), unless `wkey_p` is bio-incompatible with
            the candidate's anchors (true contamination like 48569 A. Talal, 63161 twins, or DOB-distinct homonyms)."""
            if pm_kv_p <= 0:
                return False
            bio_c_p = bio_by_okey.get(ckey_p) or {}
            bio_w_p = bio_by_okey.get(wkey_p) or {}
            # If candidate has positive PitchAPI overlap on k_h AND candidate's own DOB agrees with k_h (<=1d)
            # while contradicting witness k_v (>1d), witness is a different person (true Pass 2 contamination).
            cand_dob_p = cand_rec_p.get("tm_dob") or cand_rec_p.get("dob")
            if (
                pm_kh_p > 0
                and cand_dob_p is not None
                and bio_c_p.get("dob") is not None
                and bio_w_p.get("dob") is not None
                and abs((cand_dob_p - bio_c_p["dob"]).days) <= 1
                and abs((cand_dob_p - bio_w_p["dob"]).days) > 1
            ):
                return False
            ckv = _anchor_bio_compat(cand_rec_p, wkey_p, bio_by_okey)
            wrong_tm_homonym_shape = (
                pm_kh_p == 0
                and cand_rec_p.get("tm_dob") is not None
                and _pa_name_matches_bio(cand_rec_p, wkey_p, bio_by_okey, require_full=True)
            )
            kv_bio_plausible = (ckv is not False) or wrong_tm_homonym_shape
            if not kv_bio_plausible:
                return False
            if pm_kv_p > pm_kh_p or (pm_kv_p > 0 and pm_kh_p == 0):
                return True
            if pm_kh_p > 0 and pm_kv_p > 0:
                if (
                    _names_match_strict(
                        bio_c_p.get("full_name") or bio_c_p.get("player_name"),
                        bio_w_p.get("full_name") or bio_w_p.get("player_name"),
                    )
                    and not (
                        bio_c_p.get("dob") is not None
                        and bio_w_p.get("dob") is not None
                        and abs((bio_c_p["dob"] - bio_w_p["dob"]).days) > 1
                    )
                ):
                    return True
            return False

        summary["attested_matches"] = len(attested_mids)
        _olog(
            "lineups_scanned",
            candidate_pairs=len(pair_rows),
            watched_okeys=len(watched_okeys),
            attested_matches=len(attested_mids),
            colisted_okeys=len(raw_colisted_okeys),
            seconds=round(time.monotonic() - t0, 1),
        )

        all_fks = _load_player_fks(conn)
        handled_core = {
            ("core", "players", "merged_into"),
            ("core", "lineup_players", "player_id"),
            ("core", "opta_lineup_details", "player_id"),
            ("core", "opta_player_match_extra", "player_id"),
            ("core", "opta_player_xmetrics", "player_id"),
            ("core", "opta_shot_aggregates", "player_id"),
            ("core", "player_match_stats", "player_id"),
            ("core", "player_match_advanced", "player_id"),
            ("core", "player_match_half_stats", "player_id"),
            ("core", "player_physical_match", "player_id"),
            ("core", "player_heatmaps", "player_id"),
            ("core", "pass_network_nodes", "player_id"),
            ("core", "pass_network_edges", "from_player_id"),
            ("core", "pass_network_edges", "to_player_id"),
            ("core", "match_events", "player_id"),
            ("core", "match_events", "related_player_id"),
            ("core", "shots", "player_id"),
            ("core", "shots", "keeper_id"),
            ("core", "match_actions", "player_id"),
            ("core", "fbref_player_match_stats", "player_id"),
            ("core", "fbref_shots", "player_id"),
            ("core", "understat_player_match_stats", "player_id"),
            ("core", "understat_shots", "player_id"),
            ("core", "international_goals", "player_id"),
            ("core", "league_player_seasons", "player_id"),
        }
        other_core_ops_fks = [(s, t, c) for s, t, c in all_fks if s in ("core", "ops") and (s, t, c) not in handled_core]

        # Track fact-changed players & exact changed player-match / season scopes SEPARATELY from Pass 5 profile-only fixes!
        fact_changed_pids: set[int] = set()
        fact_changed_pids_full: set[int] = set()
        fact_touched_mids: set[int] = set()
        fact_touched_seasons: set[int] = set()
        fact_touched_recent_sid_mids: set[tuple[int, int]] = set()
        fact_touched_shot_sid_mids: set[tuple[int, int]] = set()
        fact_changed_pm: set[tuple[int, int, int]] = set()
        fact_migrated_pm: set[tuple[int, int, int, int]] = set()
        fact_changed_pid_seasons: set[tuple[int, int]] = set()
        fact_changed_pid_seasons_full: set[tuple[int, int]] = set()
        editionless_full_pid_seasons: set[tuple[int, int]] = set()
        fact_changed_pid_eds_full: set[tuple[int, int]] = set()
        fact_changed_pid_mids: set[tuple[int, int]] = set()
        dirty_eds_all: set[int] = set()
        dirty_eds_full: set[int] = set()
        dirty_player_scopes: set[tuple[int, int, int]] = set()
        dirty_team_scopes: set[tuple[int, int]] = set()
        all_merged_pairs: list[tuple[int, int]] = []

        def _collect_local_scopes(pids_list: list[int]) -> tuple[set[int], set[int], set[int], set[tuple[int, int]], set[int]]:
            l_mids: set[int] = set()
            l_eds: set[int] = set()
            l_teams: set[int] = set()
            l_recent: set[tuple[int, int]] = set()
            l_seasons: set[int] = set()
            if not pids_list:
                return l_mids, l_eds, l_teams, l_recent, l_seasons
            for sid, mid, ed, tid in conn.execute(
                """SELECT DISTINCT x.season_id, x.match_id, m.competition_season_id, x.team_id
                   FROM (
                     SELECT season_id, match_id, team_id FROM core.lineup_players WHERE player_id = ANY(%s)
                     UNION
                     SELECT season_id, match_id, team_id FROM core.player_match_stats WHERE player_id = ANY(%s)
                     UNION
                     SELECT season_id, match_id, team_id FROM core.fbref_player_match_stats WHERE player_id = ANY(%s)
                     UNION
                     SELECT season_id, match_id, team_id FROM core.understat_player_match_stats WHERE player_id = ANY(%s)
                   ) x
                   JOIN core.matches m ON m.id = x.match_id AND m.season_id = x.season_id""",
                (pids_list, pids_list, pids_list, pids_list),
            ).fetchall():
                l_mids.add(int(mid))
                l_seasons.add(int(sid))
                if ed:
                    l_eds.add(int(ed))
                if tid:
                    l_teams.add(int(tid))
                if int(sid) >= 2025:
                    l_recent.add((int(sid), int(mid)))
            return l_mids, l_eds, l_teams, l_recent, l_seasons

        # =====================================================================
        # PASS 1 (Sub-case A): TRUE HIJACKS (PO_vs_O full swap + PO_vs_PO detach)
        # =====================================================================
        # Preload exact shared positive-shirt (mid, tid, sh, is_starter) tuples for candidate hijack pairs!
        p1_cand_pairs = [
            (p1, p2)
            for p1, p2, same_sh, _sq in pair_rows
            if same_sh >= 3
            and anchors.get(p1) and anchors.get(p2)
            and anchors[p1]["opta_key"] and anchors[p2]["opta_key"]
            and anchors[p1]["opta_key"] != anchors[p2]["opta_key"]
        ]
        shared_db_slots: dict[tuple[int, int], list[tuple[int, int, int, bool | None, bool | None]]] = defaultdict(list)
        p1_pitch_slots: dict[int, list[tuple[int, int, int]]] = {}
        if p1_cand_pairs:
            p1_a = [a for a, _b in p1_cand_pairs]
            p1_b = [b for _a, b in p1_cand_pairs]
            for pa, pb, mid, tid, sh, sta, stb in conn.execute(
                """SELECT u.p1, u.p2, a.match_id, a.team_id, a.shirt_number, a.is_starter, b.is_starter
                   FROM unnest(%s::integer[], %s::integer[]) AS u(p1, p2)
                   JOIN core.lineup_players a ON a.player_id = u.p1 AND a.shirt_number > 0 AND a.season_id >= 2021
                   JOIN core.lineup_players b
                     ON b.player_id = u.p2 AND b.season_id = a.season_id
                    AND b.match_id = a.match_id AND b.team_id = a.team_id AND b.shirt_number = a.shirt_number""",
                (p1_a, p1_b),
            ).fetchall():
                shared_db_slots[(pa, pb)].append((mid, tid, sh, sta, stb))
            p1_pitch_pids = sorted({pid for a, b in p1_cand_pairs for pid in (a, b) if anchors[pid]["pitch_keys"]})
            p1_pitch_slots = _load_player_pitch_slots(conn, p1_pitch_pids, pitch_mids_all)

        hijack_plans: list[dict] = []
        used_hijack_c: set[int] = set()
        used_hijack_d: set[int] = set()

        for p1, p2, same_sh, _slot_eq in pair_rows:
            if same_sh < 3:
                continue
            r1 = anchors.get(p1)
            r2 = anchors.get(p2)
            if not r1 or not r2 or not r1["opta_key"] or not r2["opta_key"] or r1["opta_key"] == r2["opta_key"]:
                continue
            slots = shared_db_slots.get((p1, p2), ())
            if len(slots) < 3:
                continue
            for c_rec, d_rec, c_is_first in ((r1, r2, True), (r2, r1, False)):
                c_pid, d_pid = c_rec["id"], d_rec["id"]
                if not c_rec["pitch_keys"]:
                    continue
                if c_pid in used_hijack_c or d_pid in used_hijack_d or c_pid in used_hijack_d:
                    continue
                k_h = c_rec["opta_key"]
                k_v = d_rec["opta_key"]
                is_po_vs_po = bool(d_rec["pitch_keys"])
                # Intersect the EXACT DB shared-shirt (mid, tid, sh, slot) matches with k_v's attested parquet rows!
                kv_apps = okey_apps.get(k_v, {})
                kh_apps = okey_apps.get(k_h, {})
                attested_kv_mids: set[int] = set()
                for mid, tid, sh, sta, stb in slots:
                    if mid not in attested_mids or not sh or sh <= 0:
                        continue
                    pm_info = mid_to_planned_match.get(int(mid))
                    if pm_info is None or tid not in (pm_info[1], pm_info[2]):
                        continue
                    kv_mt = kv_apps.get((mid, tid))
                    if kv_mt is None or kv_mt == _CONFLICT_RAW_APP or kv_mt[0] != sh:
                        continue
                    kh_mt = kh_apps.get((mid, tid))
                    if kh_mt is not None and (kh_mt == _CONFLICT_RAW_APP or kh_mt[0] == sh):
                        continue
                    c_st = sta if c_is_first else stb
                    d_st = stb if c_is_first else sta
                    kv_st = kv_mt[1]
                    # Astra P1-8: count ONLY measured, agreeing starter slots (never NULLs!)
                    if c_st is None or d_st is None or kv_st is None:
                        continue
                    if c_st != d_st or kv_st != d_st:
                        continue
                    attested_kv_mids.add(int(mid))
                attested_kv_exact = len(attested_kv_mids)
                if attested_kv_exact < 3:
                    continue
                pm_kh, pm_kv = _count_pitch_match_overlap(p1_pitch_slots.get(c_pid, []), k_h, k_v)
                hijack_mode = _classify_pass1_hijack(
                    c_rec, d_rec, k_h, k_v, is_po_vs_po, same_sh, attested_kv_exact, pm_kh, pm_kv,
                )
                if hijack_mode is None:
                    continue
                hijack_plans.append({
                    "c_pid": c_pid,
                    "d_pid": d_pid,
                    "k_h": k_h,
                    "k_v": k_v,
                    "is_po_vs_po": is_po_vs_po,
                    "hijack_mode": hijack_mode,
                    "pm_kh": pm_kh,
                    "pm_kv": pm_kv,
                    "same_sh": same_sh,
                    "attested_kv": attested_kv_exact,
                    "c_name": c_rec["name"],
                    "d_name": d_rec["name"],
                    "kh_name": (bio_by_okey.get(k_h) or {}).get("full_name"),
                    "kv_name": (bio_by_okey.get(k_v) or {}).get("full_name"),
                })
                used_hijack_c.add(c_pid)
                if not is_po_vs_po:
                    used_hijack_d.add(d_pid)
                break

        summary["hijacks_found"] = len(hijack_plans)
        summary["po_vs_po_detached_pending_pass3"] = sum(1 for p in hijack_plans if p["is_po_vs_po"])
        summary["sample_hijacks"] = hijack_plans[:30]

        projected_detached_c_pids: list[int] = []
        projected_restored_names: dict[int, str] = {}

        # PN-70 + PN-88: Pre-classify planned Pass 1 joint matches OUTSIDE any DB transaction and stream ONLY
        # the exact needed Opta Parquets once via C++ predicate pushdown (`match_id IN (...)`).
        joint_pq_data: dict = {
            "ev_present": set(),
            "ev_rows": defaultdict(list),
            "sh_present": set(),
            "sh_rows": defaultdict(list),
            "sh_ev_owners": defaultdict(dict),
            "ma_present": set(),
            "ma_rows": defaultdict(list),
            "ma_ev_owners": defaultdict(dict),
            "lu_present_omids": set(),
            "lu_unused_by_omid": defaultdict(set),
            "lu_non_unused_by_omid": defaultdict(set),
            "lu_played_mins_by_omid": defaultdict(dict),
            "ps_present_omids": set(),
            "ps_has_touches_col": False,
            "ps_played_mins_by_omid": defaultdict(dict),
            "ps_pos_stat_no_mins_by_omid": defaultdict(set),
            "ps_zero_stat_null_mins_by_omid": defaultdict(set),
            "ps_explicit_zero_by_omid": defaultdict(set),
        }
        plan_joint_meta: list[tuple[dict, list[str], set[int], set[int], list[tuple[int, int]]]] = []
        if hijack_plans:
            all_planned_joint_mids: set[int] = set()
            for plan in hijack_plans:
                c_pid = plan["c_pid"]
                d_pid = plan["d_pid"]
                k_h = plan["k_h"]
                k_v = plan["k_v"]
                c_rec = anchors[c_pid]
                d_rec = anchors[d_pid]
                kh_apps = okey_apps.get(k_h, {})
                victim_okeys = [k_v] + sorted(
                    k for k in (set(d_rec.get("all_opta_keys") or ()) | set(c_rec.get("all_opta_keys") or ()))
                    if k not in (k_h, k_v)
                )
                kh_attested_mids = {
                    vmid
                    for (vmid, vt) in kh_apps
                    if vmid in attested_mids
                    and int(vmid) in mid_to_planned_match
                    and vt in (mid_to_planned_match[int(vmid)][1], mid_to_planned_match[int(vmid)][2])
                }
                kv_raw_mids = {vmid for vk in victim_okeys for (vmid, _vt) in okey_apps.get(vk, {})}
                victim_attested_mids = {vmid for vk in victim_okeys for (vmid, _vt) in okey_apps.get(vk, {}) if vmid in attested_mids}
                kh_only_sid_mids = [(mid_to_sid[m], m) for m in sorted(kh_attested_mids - kv_raw_mids) if m in mid_to_sid]
                joint_sid_mids = [(mid_to_sid[m], m) for m in sorted(kh_attested_mids & kv_raw_mids) if m in mid_to_sid]
                if kh_only_sid_mids and has_opta_player_key:
                    recl = {
                        (int(r[0]), int(r[1]))
                        for r in conn.execute(
                            """SELECT d.season_id, d.match_id
                               FROM core.opta_lineup_details d
                               JOIN unnest(%s::smallint[], %s::integer[]) AS u(sid, mid)
                                 ON d.season_id = u.sid AND d.match_id = u.mid
                               WHERE d.player_id = %s
                                 AND d.opta_player_key IS NOT NULL AND d.opta_player_key <> %s""",
                            ([s for s, _m in kh_only_sid_mids], [m for _s, m in kh_only_sid_mids], c_pid, k_h),
                        ).fetchall()
                    }
                    if recl:
                        joint_sid_mids = sorted(set(joint_sid_mids) | recl)
                plan_joint_meta.append((plan, victim_okeys, kh_attested_mids, victim_attested_mids, joint_sid_mids))
                for _js, jm in joint_sid_mids:
                    all_planned_joint_mids.add(int(jm))

            plan_match_source: dict[int, str] = {}
            plan_match_comp_codes: dict[int, list[str]] = defaultdict(list)
            plan_fam_prov: dict[tuple[int, str], str] = {}
            plan_pitch: set[int] = set()
            if all_planned_joint_mids:
                pj_list = sorted(all_planned_joint_mids)
                for m_id_j, m_src_j, cs_comp_id in conn.execute(
                    """SELECT m.id, m.source::text, cs.competition_id
                       FROM core.matches m
                       LEFT JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                       WHERE m.id = ANY(%s)""",
                    (pj_list,),
                ).fetchall():
                    plan_match_source[int(m_id_j)] = str(m_src_j) if m_src_j is not None else ""
                comp_rows = conn.execute(
                    """SELECT m.id, pi.provider_key
                       FROM core.matches m
                       JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                       JOIN core.provider_ids pi
                         ON pi.entity_type = 'competition' AND pi.provider = 'opta'
                        AND pi.entity_id = cs.competition_id
                       WHERE m.id = ANY(%s)
                       ORDER BY pi.is_current DESC, pi.updated_at DESC""",
                    (pj_list,),
                ).fetchall()
                for m_id_j, comp_k in comp_rows:
                    if comp_k and str(comp_k) not in plan_match_comp_codes[int(m_id_j)]:
                        plan_match_comp_codes[int(m_id_j)].append(str(comp_k))
                plan_fam_prov, plan_pitch = _load_match_family_provenance(conn, pj_list)

                needed_ev_omids: dict[str, set[str]] = defaultdict(set)
                needed_sh_omids: dict[str, set[str]] = defaultdict(set)
                needed_ma_reqs: list[tuple[int, str, set[str]]] = []
                needed_ma_omids_by_comp: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
                needed_unused_sub_omids: dict[str, set[str]] = defaultdict(set)
                parquet_cand_items: list[tuple[dict, list[str], int, int, dict, set[str]]] = []
                for plan, victim_okeys, _kh_att, _v_att, joint_sid_mids in plan_joint_meta:
                    if not joint_sid_mids:
                        continue
                    c_pid = plan["c_pid"]
                    d_pid = plan["d_pid"]
                    k_h = plan["k_h"]
                    kh_apps = okey_apps.get(k_h, {})
                    watch_okeys = {k_h} | set(victim_okeys)
                    for j_sid, j_mid in joint_sid_mids:
                        pm_j = mid_to_planned_match.get(int(j_mid))
                        if pm_j is None:
                            continue
                        omids_j, ht_j, at_j = pm_j
                        pre = _classify_joint_match_separation(
                            conn, j_sid, j_mid, c_pid, d_pid, k_h, victim_okeys, kh_apps, okey_apps,
                            ht_j, at_j, omids_j, plan_match_source.get(int(j_mid)),
                            plan_fam_prov, plan_pitch, has_opta_player_key=has_opta_player_key, joint_pq_data=None,
                        )
                        if pre.get("unused_sub_check") and pre.get("omid"):
                            needed_unused_sub_omids[pre["omid"]].update(watch_okeys)
                        if pre["mode"] == "parquet_candidate":
                            parquet_cand_items.append((plan, victim_okeys, j_sid, j_mid, pre, watch_okeys))

                remote_opta_cache: dict = {}
                scanned_ev_okeys_by_omid: dict[str, set[str]] = defaultdict(set)
                if needed_unused_sub_omids:
                    # PN-88 Upgrade A: Verify candidate unused-sub joint matches via opta_lineups + opta_player_stats
                    # + opta_events (bench-card guard) BEFORE requesting heavy competition actions parquets!
                    u_omid_set = set(needed_unused_sub_omids.keys())
                    try:
                        lu_u = _scan_opta_lineups_unused_sub_info(Path(opta_lineups_path), u_omid_set)
                        joint_pq_data["lu_present_omids"].update(lu_u["lu_present_omids"])
                        for k_u, v_u in lu_u["lu_unused_by_omid"].items():
                            joint_pq_data["lu_unused_by_omid"][k_u].update(v_u)
                        for k_u, v_u in lu_u["lu_non_unused_by_omid"].items():
                            joint_pq_data["lu_non_unused_by_omid"][k_u].update(v_u)
                        for k_u, v_u in lu_u["lu_played_mins_by_omid"].items():
                            joint_pq_data["lu_played_mins_by_omid"][k_u].update(v_u)
                    except Exception as exc:
                        _olog("joint_unused_sub_lineups_warn", error=type(exc).__name__, detail=str(exc)[:200])

                    def _do_ps_u(p: Path, _u_set=u_omid_set):
                        ps_u = _scan_opta_player_stats_presence(p, _u_set)
                        joint_pq_data["ps_has_touches_col"] = bool(ps_u["has_touches_col"])
                        joint_pq_data["ps_present_omids"].update(ps_u["present_omids"])
                        for k_u, v_u in ps_u["played_mins_by_omid"].items():
                            joint_pq_data["ps_played_mins_by_omid"][k_u].update(v_u)
                        for k_u, v_u in ps_u["pos_stat_no_mins_by_omid"].items():
                            joint_pq_data["ps_pos_stat_no_mins_by_omid"][k_u].update(v_u)
                        for k_u, v_u in ps_u["zero_stat_null_mins_by_omid"].items():
                            joint_pq_data["ps_zero_stat_null_mins_by_omid"][k_u].update(v_u)
                        for k_u, v_u in ps_u["explicit_zero_by_omid"].items():
                            joint_pq_data["ps_explicit_zero_by_omid"][k_u].update(v_u)

                    _resolve_and_scan_opta_parquet(
                        "opta_player_stats.parquet",
                        _do_ps_u,
                        scratch=_get_scratch(),
                        allow_remote=allow_remote_joint,
                        token=os.environ.get("GITHUB_TOKEN"),
                        remote_cache=remote_opta_cache,
                        explicit_path=opta_player_stats_path,
                        alt_dir=(Path(opta_actions_dir) if opta_actions_dir is not None else None),
                    )

                    def _do_ev_u(p: Path, _u_map=needed_unused_sub_omids):
                        pres, rmap = _scan_opta_events_for_omids(p, _u_map)
                        joint_pq_data["ev_present"].update(pres)
                        for k_u, v_u in rmap.items():
                            joint_pq_data["ev_rows"][k_u].extend(v_u)
                        for k_u, ok_u in _u_map.items():
                            scanned_ev_okeys_by_omid[k_u].update(ok_u)

                    _resolve_and_scan_opta_parquet(
                        "opta_events.parquet",
                        _do_ev_u,
                        scratch=_get_scratch(),
                        allow_remote=allow_remote_joint,
                        token=os.environ.get("GITHUB_TOKEN"),
                        remote_cache=remote_opta_cache,
                        explicit_path=opta_events_path,
                    )

                for plan, victim_okeys, j_sid, j_mid, pre, watch_okeys in parquet_cand_items:
                    if pre.get("unused_sub_check") and needed_unused_sub_omids:
                        pm_j = mid_to_planned_match.get(int(j_mid))
                        if pm_j is not None:
                            omids_j, ht_j, at_j = pm_j
                            re_u = _classify_joint_match_separation(
                                conn, j_sid, j_mid, plan["c_pid"], plan["d_pid"], plan["k_h"],
                                victim_okeys, okey_apps.get(plan["k_h"], {}), okey_apps,
                                ht_j, at_j, omids_j, plan_match_source.get(int(j_mid)),
                                plan_fam_prov, plan_pitch, has_opta_player_key=has_opta_player_key,
                                joint_pq_data=joint_pq_data,
                            )
                            if re_u["mode"] == "unused_sub_side":
                                continue
                    omid = pre["omid"]
                    missing_ev_ok = watch_okeys - scanned_ev_okeys_by_omid.get(omid, set())
                    if pre["needs_ev"] and missing_ev_ok:
                        needed_ev_omids[omid].update(missing_ev_ok)
                    if pre["needs_sh"]:
                        needed_sh_omids[omid].update(watch_okeys)
                    if pre["needs_ma"]:
                        needed_ma_reqs.append((int(j_mid), omid, watch_okeys))

                if needed_ma_reqs:
                    # PN-72: Union (match_id, competition) from opta_fixtures.parquet (predicate-pushed to needed_omids)
                    # alongside core.provider_ids so PitchAPI competitions with 0 Opta provider_ids (e.g. AFCON) resolve.
                    fx_comp_by_omid: dict[str, list[str]] = {}
                    fx_omids = {omid for _jm, omid, _wk in needed_ma_reqs}
                    _resolve_and_scan_opta_parquet(
                        "opta_fixtures.parquet",
                        lambda p: fx_comp_by_omid.update(_scan_opta_fixtures_comp_codes(p, fx_omids)),
                        scratch=_get_scratch(),
                        allow_remote=allow_remote_joint,
                        token=os.environ.get("GITHUB_TOKEN"),
                        remote_cache=remote_opta_cache,
                        explicit_path=opta_fixtures_path,
                        alt_dir=(Path(opta_actions_dir) if opta_actions_dir is not None else None),
                    )
                    for j_mid, omid, _wk in needed_ma_reqs:
                        existing_codes = plan_match_comp_codes[j_mid]
                        existing_lower = {c.lower() for c in existing_codes}
                        for cc in fx_comp_by_omid.get(omid, ()):
                            if cc.lower() not in existing_lower:
                                existing_codes.append(cc)
                                existing_lower.add(cc.lower())
                    for j_mid, omid, watch_okeys in needed_ma_reqs:
                        for cc in plan_match_comp_codes.get(j_mid, ()):
                            needed_ma_omids_by_comp[cc][omid].update(watch_okeys)

                if needed_ev_omids or needed_sh_omids or needed_ma_omids_by_comp:
                    loaded_pq = _load_joint_opta_parquets(
                        scratch=_get_scratch(),
                        allow_remote=allow_remote_joint,
                        needed_ev_omids=needed_ev_omids,
                        needed_sh_omids=needed_sh_omids,
                        needed_ma_omids_by_comp=needed_ma_omids_by_comp,
                        opta_events_path=opta_events_path,
                        opta_shot_events_path=opta_shot_events_path,
                        opta_actions_dir=opta_actions_dir,
                        remote_cache=remote_opta_cache,
                    )
                    joint_pq_data["ev_present"].update(loaded_pq["ev_present"])
                    for k_p, v_p in loaded_pq["ev_rows"].items():
                        joint_pq_data["ev_rows"][k_p].extend(v_p)
                    joint_pq_data["sh_present"].update(loaded_pq["sh_present"])
                    for k_p, v_p in loaded_pq["sh_rows"].items():
                        joint_pq_data["sh_rows"][k_p].extend(v_p)
                    for k_p, v_p in loaded_pq["sh_ev_owners"].items():
                        joint_pq_data["sh_ev_owners"][k_p].update(v_p)
                    joint_pq_data["ma_present"].update(loaded_pq["ma_present"])
                    for k_p, v_p in loaded_pq["ma_rows"].items():
                        joint_pq_data["ma_rows"][k_p].extend(v_p)
                    for k_p, v_p in loaded_pq["ma_ev_owners"].items():
                        joint_pq_data["ma_ev_owners"][k_p].update(v_p)
                    del loaded_pq
                    gc.collect()
                    import pyarrow as _pa_mem
                    _pa_mem.default_memory_pool().release_unused()
                    _olog(
                        "joint_parquets_loaded",
                        ev_omids=len(joint_pq_data["ev_present"]),
                        sh_omids=len(joint_pq_data["sh_present"]),
                        ma_omids=len(joint_pq_data["ma_present"]),
                        seconds=round(time.monotonic() - t0, 1),
                    )

        if dry_run and hijack_plans:
            # Project accurate dry-run joint-match unblocking vs genuine deferrals across ALL plans,
            # AND clean PO_vs_PO detaches so dry-run Pass 3 preview includes their dependent merges (Astra P2, PN-70).
            for plan, victim_okeys, kh_attested_mids, victim_attested_mids, joint_sid_mids in plan_joint_meta:
                c_pid = plan["c_pid"]
                d_pid = plan["d_pid"]
                k_h = plan["k_h"]
                k_v = plan["k_v"]
                c_rec = anchors[c_pid]
                bio_v = bio_by_okey.get(k_v) or {}
                kh_apps = okey_apps.get(k_h, {})
                unsep = False
                used_pq_dry = False
                used_sql_dry = False
                if joint_sid_mids:
                    for j_sid, j_mid in joint_sid_mids:
                        pm_j = mid_to_planned_match.get(int(j_mid))
                        if pm_j is None:
                            unsep = True
                            break
                        omids_j, ht_j, at_j = pm_j
                        sep = _classify_joint_match_separation(
                            conn, j_sid, j_mid, c_pid, d_pid, k_h, victim_okeys, kh_apps, okey_apps,
                            ht_j, at_j, omids_j, plan_match_source.get(int(j_mid)),
                            plan_fam_prov, plan_pitch, has_opta_player_key=has_opta_player_key,
                            joint_pq_data=joint_pq_data,
                        )
                        if sep["mode"] == "unseparable":
                            unsep = True
                            break
                        if sep["mode"] in ("opta_parquet", "unused_sub_side"):
                            used_pq_dry = True
                        else:
                            used_sql_dry = True
                if unsep:
                    summary["hijacks_deferred_joint_facts"] += 1
                    continue
                if used_pq_dry:
                    summary["hijacks_joint_resolved_parquet"] += 1
                elif used_sql_dry:
                    summary["hijacks_joint_resolved_sql"] += 1
                if not plan["is_po_vs_po"]:
                    continue
                known_mids = sorted(kh_attested_mids | victim_attested_mids)
                unatt_cnt = conn.execute(
                    "SELECT count(*) FROM core.opta_lineup_details WHERE player_id = %s AND NOT (match_id = ANY(%s))",
                    (c_pid, known_mids or [-1]),
                ).fetchone()[0]
                if unatt_cnt == 0:
                    projected_detached_c_pids.append(c_pid)
                    rname = _best_canonical_name(c_rec, bio_v)
                    if rname:
                        projected_restored_names[c_pid] = rname

        if not dry_run and hijack_plans:
            for plan in hijack_plans:
                c_pid = plan["c_pid"]
                d_pid = plan["d_pid"]
                k_h = plan["k_h"]
                k_v = plan["k_v"]
                c_rec = anchors[c_pid]
                d_rec = anchors[d_pid]
                bio_h = bio_by_okey.get(k_h) or {}
                bio_v = bio_by_okey.get(k_v) or {}
                kh_apps = okey_apps.get(k_h, {})
                kv_apps = okey_apps.get(k_v, {})
                # R2-P0-1: include ALL current + historical Opta keys of d_rec and c_rec (minus k_h) in victim_okeys!
                d_own_okeys = {k_v} | {k for k in (d_rec.get("all_opta_keys") or ()) if k != k_h}
                c_own_hist_okeys = {k for k in (c_rec.get("all_opta_keys") or ()) if k not in (k_h, k_v) and k not in d_own_okeys}
                victim_okeys = [k_v] + sorted((d_own_okeys | c_own_hist_okeys) - {k_v})
                kh_attested_mids = {
                    vmid
                    for (vmid, vt) in kh_apps
                    if vmid in attested_mids
                    and int(vmid) in mid_to_planned_match
                    and vt in (mid_to_planned_match[int(vmid)][1], mid_to_planned_match[int(vmid)][2])
                }
                kv_raw_mids = {vmid for vk in victim_okeys for (vmid, _vt) in okey_apps.get(vk, {})}
                kv_cur_attested_mids = {vmid for (vmid, _vt) in kv_apps if vmid in attested_mids}
                victim_attested_mids = {vmid for vk in victim_okeys for (vmid, _vt) in okey_apps.get(vk, {}) if vmid in attested_mids}
                d_only_attested_mids = (
                    {vmid for dk in d_own_okeys for (vmid, _vt) in okey_apps.get(dk, {}) if vmid in attested_mids}
                    - kh_attested_mids
                    - {vmid for ck in c_own_hist_okeys for (vmid, _vt) in okey_apps.get(ck, {})}
                )
                kh_only_mids = sorted(kh_attested_mids - kv_raw_mids)
                joint_mids = sorted(kh_attested_mids & kv_raw_mids)
                kh_only_sid_mids = [(mid_to_sid[m], m) for m in kh_only_mids if m in mid_to_sid]
                joint_sid_mids = [(mid_to_sid[m], m) for m in joint_mids if m in mid_to_sid]
                kv_attested_sid_mids = [(mid_to_sid[m], m) for m in sorted(kv_cur_attested_mids) if m in mid_to_sid]
                detach_kv_sid_mids = [(mid_to_sid[m], m) for m in sorted(d_only_attested_mids) if m in mid_to_sid]

                joint_kh_shirts: dict[int, tuple[int | None, int | None]] = {}
                for jm in joint_mids:
                    kh_sh = next((v[0] for (vm, _vt), v in kh_apps.items() if vm == jm), None)
                    kv_sh = next(
                        (v[0] for vk in victim_okeys for (vm, _vt), v in okey_apps.get(vk, {}).items() if vm == jm),
                        None,
                    )
                    joint_kh_shirts[jm] = (kh_sh, kv_sh)

                l_mids, l_eds, l_teams, l_recent, l_seasons = _collect_local_scopes([c_pid, d_pid])
                adopt_cand_pid = (
                    _find_hijacker_adoption_candidate(
                        conn, bio_h, {c_pid, d_pid},
                        okey=k_h, reep_index=reep_index, kh_mids=kh_attested_mids,
                    )
                    if reep_index is not None
                    else _find_hijacker_adoption_candidate(conn, bio_h, {c_pid, d_pid})
                )
                adopt_mids, adopt_eds, adopt_teams, adopt_recent, adopt_seasons = (
                    _collect_local_scopes([adopt_cand_pid])
                    if adopt_cand_pid is not None
                    else (set(), set(), set(), set(), set())
                )
                lock_mids = sorted(l_mids | adopt_mids | kh_attested_mids | victim_attested_mids)
                lock_pids = sorted({p for p in (c_pid, d_pid, adopt_cand_pid) if p is not None})

                for attempt in range(2):
                    try:
                        outcome = None
                        adopted_tx = False
                        h_pid_tx = None
                        joint_resolution_kind: str | None = None
                        eff_eds_tx: set[int] = set()
                        changed_mids_tx: set[int] = set()
                        changed_seasons_tx: set[int] = set()
                        changed_recent_tx: set[tuple[int, int]] = set()
                        changed_shot_sid_mids_tx: set[tuple[int, int]] = set()
                        changed_pm_tx: set[tuple[int, int, int]] = set()
                        migrated_pm_tx: set[tuple[int, int, int, int]] = set()
                        pid_seasons_tx: set[tuple[int, int]] = set()
                        pid_mids_tx: set[tuple[int, int]] = set()
                        with conn.transaction():
                            with conn.cursor() as cur:
                                # Consistent lock order: sorted core.matches FOR NO KEY UPDATE -> sorted core.players FOR NO KEY UPDATE!
                                live_match_info: dict[int, tuple[int | None, int | None, set[str]]] = {}
                                live_match_source: dict[int, str] = {}
                                live_pitch_mids_p1: set[int] = set()
                                if lock_mids:
                                    cur.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (lock_mids,))
                                    for m_id_l, h_id_l, a_id_l, om_key_l, m_src_l in cur.execute(
                                        """SELECT m.id, m.home_team_id, m.away_team_id, pi.provider_key, m.source::text
                                           FROM core.matches m
                                           JOIN core.provider_ids pi
                                             ON pi.entity_type = 'match' AND pi.provider = 'opta'
                                            AND pi.entity_id = m.id AND pi.is_current
                                           WHERE m.id = ANY(%s)""",
                                        (lock_mids,),
                                    ).fetchall():
                                        live_match_source[int(m_id_l)] = str(m_src_l) if m_src_l is not None else ""
                                        prev_mi = live_match_info.get(int(m_id_l))
                                        if prev_mi is None:
                                            live_match_info[int(m_id_l)] = (h_id_l, a_id_l, {om_key_l})
                                        else:
                                            prev_mi[2].add(om_key_l)
                                    for (pm_id_l,) in cur.execute(
                                        """SELECT entity_id FROM core.provider_ids
                                           WHERE entity_type = 'match' AND provider = 'pitchapi' AND is_current AND entity_id = ANY(%s)
                                           UNION
                                           SELECT match_id FROM ops.family_provenance
                                           WHERE family = 'lineups' AND provider = 'pitchapi' AND match_id = ANY(%s)""",
                                        (lock_mids, lock_mids),
                                    ).fetchall():
                                        live_pitch_mids_p1.add(int(pm_id_l))
                                live = {
                                    r[0]: r[1]
                                    for r in cur.execute(
                                        "SELECT id, merged_into FROM core.players WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                                        (lock_pids,),
                                    ).fetchall()
                                }
                                if live.get(c_pid) is not None or live.get(d_pid) is not None:
                                    outcome = "skip"
                                else:
                                    cur_kh = cur.execute(
                                        "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key=%s AND is_current",
                                        (k_h,),
                                    ).fetchone()
                                    cur_kv = cur.execute(
                                        "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key=%s AND is_current",
                                        (k_v,),
                                    ).fetchone()
                                    if not cur_kh or cur_kh[0] != c_pid or not cur_kv or cur_kv[0] != d_pid:
                                        outcome = "skip"
                                    else:
                                        live_cd = _load_player_anchors(cur, [c_pid, d_pid])
                                        lc_rec = live_cd.get(c_pid)
                                        ld_rec = live_cd.get(d_pid)
                                        if (
                                            not lc_rec or not ld_rec or not lc_rec["pitch_keys"]
                                            or bool(ld_rec["pitch_keys"]) != bool(plan["is_po_vs_po"])
                                        ):
                                            outcome = "skip"
                                        else:
                                            c_rec = lc_rec
                                            d_rec = ld_rec
                                            # Astra P0-1 + R5 P0-1 + PN-65: Re-verify live Opta match key binding, participating teams,
                                            # >= 3 distinct qualifying raw-attested (team_id, shirt_number, is_starter) agreements,
                                            # AND live PitchAPI-match overlap hijack classification UNDER the match & player locks!
                                            live_attested_lock_mids = {
                                                int(mid_l)
                                                for mid_l in lock_mids
                                                if mid_l in attested_mids
                                                and int(mid_l) in mid_to_planned_match
                                                and int(mid_l) in live_match_info
                                                and mid_to_planned_match[int(mid_l)][0].issubset(live_match_info[int(mid_l)][2])
                                                and (live_match_info[int(mid_l)][0], live_match_info[int(mid_l)][1])
                                                    == (mid_to_planned_match[int(mid_l)][1], mid_to_planned_match[int(mid_l)][2])
                                            }
                                            live_slots = (
                                                cur.execute(
                                                    """SELECT a.match_id, a.team_id, a.shirt_number, a.is_starter, b.is_starter
                                                       FROM core.lineup_players a
                                                       JOIN core.lineup_players b
                                                         ON b.player_id = %s AND b.season_id = a.season_id
                                                        AND b.match_id = a.match_id AND b.team_id = a.team_id AND b.shirt_number = a.shirt_number
                                                       WHERE a.player_id = %s AND a.shirt_number > 0 AND a.season_id >= 2021
                                                         AND a.match_id = ANY(%s)""",
                                                    (d_pid, c_pid, lock_mids),
                                                ).fetchall()
                                                if lock_mids
                                                else []
                                            )
                                            live_attested_kv_mids: set[int] = set()
                                            for lm_id, lt_id, lsh, lc_st, ld_st in live_slots:
                                                if int(lm_id) not in live_attested_lock_mids or not lsh or lsh <= 0:
                                                    continue
                                                lm_ht, lm_at, _lm_keys = live_match_info[int(lm_id)]
                                                if lt_id not in (lm_ht, lm_at):
                                                    continue
                                                kv_mt = kv_apps.get((lm_id, lt_id))
                                                if kv_mt is None or kv_mt == _CONFLICT_RAW_APP or kv_mt[0] != lsh:
                                                    continue
                                                kh_mt = kh_apps.get((lm_id, lt_id))
                                                if kh_mt is not None and (kh_mt == _CONFLICT_RAW_APP or kh_mt[0] == lsh):
                                                    continue
                                                kv_st = kv_mt[1]
                                                if lc_st is None or ld_st is None or kv_st is None:
                                                    continue
                                                if lc_st != ld_st or kv_st != ld_st:
                                                    continue
                                                live_attested_kv_mids.add(int(lm_id))
                                            live_c_pitch_slots = (
                                                [
                                                    (int(rm), int(rt), int(rsh))
                                                    for rm, rt, rsh in cur.execute(
                                                        """SELECT match_id, team_id, shirt_number
                                                           FROM core.lineup_players
                                                           WHERE player_id = %s AND shirt_number > 0 AND season_id >= 2021
                                                             AND match_id = ANY(%s)""",
                                                        (c_pid, lock_mids),
                                                    ).fetchall()
                                                    if int(rm) in live_pitch_mids_p1
                                                ]
                                                if lock_mids and live_pitch_mids_p1
                                                else []
                                            )
                                            live_pm_kh, live_pm_kv = _count_pitch_match_overlap(
                                                live_c_pitch_slots,
                                                k_h,
                                                k_v,
                                                allowed_mids=live_attested_lock_mids,
                                                live_match_map=live_match_info,
                                            )
                                            live_hijack_mode = _classify_pass1_hijack(
                                                lc_rec,
                                                ld_rec,
                                                k_h,
                                                k_v,
                                                bool(plan["is_po_vs_po"]),
                                                len(live_slots),
                                                len(live_attested_kv_mids),
                                                live_pm_kh,
                                                live_pm_kv,
                                            )
                                            if len(live_attested_kv_mids) < 3 or live_hijack_mode != plan["hijack_mode"]:
                                                outcome = "skip"
                                            else:
                                                # Astra P0-2 + R5 P0-1: Rebuild BOTH players' current & historical Opta key sets and
                                                # eligible split/detach matches UNDER lock (restricted to live_attested_lock_mids)!
                                                live_d_own_okeys = {k_v} | {k for k in (ld_rec.get("all_opta_keys") or ()) if k != k_h}
                                                live_c_own_hist_okeys = {
                                                    k for k in (lc_rec.get("all_opta_keys") or ())
                                                    if k not in (k_h, k_v) and k not in live_d_own_okeys
                                                }
                                                if (live_d_own_okeys | live_c_own_hist_okeys) - watched_okeys:
                                                    outcome = "skip"
                                                else:
                                                    live_victim_okeys = [k_v] + sorted((live_d_own_okeys | live_c_own_hist_okeys) - {k_v})
                                                    # Astra R6 edges.py #2: Only count k_h raw rows on teams actually participating in vmid!
                                                    live_kh_teams_by_mid: dict[int, set[int]] = defaultdict(set)
                                                    for (vmid, vt) in kh_apps:
                                                        vm_i = int(vmid)
                                                        if vm_i in live_attested_lock_mids and vt in (live_match_info[vm_i][0], live_match_info[vm_i][1]):
                                                            live_kh_teams_by_mid[vm_i].add(int(vt))
                                                    live_kh_att_mids = set(live_kh_teams_by_mid.keys())
                                                    live_kv_raw_mids = {vmid for vk in live_victim_okeys for (vmid, _vt) in okey_apps.get(vk, {})}
                                                    live_victim_att_mids = {
                                                        vmid for vk in live_victim_okeys
                                                        for (vmid, vt) in okey_apps.get(vk, {})
                                                        if int(vmid) in live_attested_lock_mids and vt in (live_match_info[int(vmid)][0], live_match_info[int(vmid)][1])
                                                    }
                                                    live_c_hist_mids = {
                                                        vmid for ck in live_c_own_hist_okeys
                                                        for (vmid, _vt) in okey_apps.get(ck, {})
                                                    }
                                                    live_d_only_att_mids = (
                                                        {
                                                            vmid for dk in live_d_own_okeys
                                                            for (vmid, vt) in okey_apps.get(dk, {})
                                                            if int(vmid) in live_attested_lock_mids and vt in (live_match_info[int(vmid)][0], live_match_info[int(vmid)][1])
                                                        }
                                                        - live_kh_att_mids
                                                        - live_c_hist_mids
                                                    )
                                                    eff_kh_only_mids = sorted(live_kh_att_mids - live_kv_raw_mids)
                                                    eff_joint_mids = sorted(live_kh_att_mids & live_kv_raw_mids)
                                                    eff_kh_only_sid_mids = [(mid_to_sid[m], m) for m in eff_kh_only_mids if m in mid_to_sid]
                                                    eff_joint_sid_mids = [(mid_to_sid[m], m) for m in eff_joint_mids if m in mid_to_sid]
                                                    eff_kv_attested_sid_mids = [
                                                        (mid_to_sid[m], m)
                                                        for m in sorted(kv_cur_attested_mids & live_attested_lock_mids)
                                                        if m in mid_to_sid
                                                    ]
                                                    eff_detach_kv_sid_mids = [
                                                        (mid_to_sid[m], m)
                                                        for m in sorted(live_d_only_att_mids)
                                                        if m in mid_to_sid
                                                    ]
                                                    eff_joint_kh_shirts: dict[int, tuple[int | None, int | None]] = {}
                                                    eff_joint_kh_mins: dict[int, int | None] = {}
                                                    eff_joint_kv_mins: dict[int, int | None] = {}
                                                    for jm in eff_joint_mids:
                                                        jm_teams = (live_match_info[int(jm)][0], live_match_info[int(jm)][1])
                                                        kh_sh_j = next((v[0] for (vm, vt), v in kh_apps.items() if vm == jm and vt in jm_teams and v != _CONFLICT_RAW_APP), None)
                                                        kv_sh_j = next(
                                                            (v[0] for vk in live_victim_okeys for (vm, vt), v in okey_apps.get(vk, {}).items() if vm == jm and vt in jm_teams and v != _CONFLICT_RAW_APP),
                                                            None,
                                                        )
                                                        eff_joint_kh_shirts[jm] = (kh_sh_j, kv_sh_j)
                                                        kh_mins_vals = [v[2] for (vm, vt), v in kh_apps.items() if vm == jm and vt in jm_teams and v != _CONFLICT_RAW_APP and v[2] is not None]
                                                        kv_mins_vals = [
                                                            v[2]
                                                            for vk in live_victim_okeys
                                                            for (vm, vt), v in okey_apps.get(vk, {}).items()
                                                            if vm == jm and vt in jm_teams and v != _CONFLICT_RAW_APP and v[2] is not None
                                                        ]
                                                        eff_joint_kh_mins[jm] = max(kh_mins_vals) if kh_mins_vals else None
                                                        eff_joint_kv_mins[jm] = max(kv_mins_vals) if kv_mins_vals else None

                                # R2-P0-1 + Astra R6 edges.py #2: Verify DB team_id matches k_h's attested participating team
                                # AND treat any kh_only_mid where c_pid holds opta_lineup_details.opta_player_key <> k_h as joint!
                                if outcome is None:
                                    if eff_kh_only_sid_mids:
                                        c_db_teams: dict[tuple[int, int], set[int]] = defaultdict(set)
                                        for r_s, r_m, r_t in cur.execute(
                                            """SELECT x.season_id, x.match_id, x.team_id
                                               FROM (
                                                 SELECT season_id, match_id, team_id FROM core.lineup_players WHERE player_id = %s AND team_id IS NOT NULL
                                                 UNION
                                                 SELECT season_id, match_id, team_id FROM core.player_match_stats WHERE player_id = %s AND team_id IS NOT NULL
                                               ) x
                                               JOIN unnest(%s::smallint[], %s::integer[]) AS u(sid, mid)
                                                 ON x.season_id = u.sid AND x.match_id = u.mid""",
                                            (c_pid, c_pid, [s for s, _m in eff_kh_only_sid_mids], [m for _s, m in eff_kh_only_sid_mids]),
                                        ).fetchall():
                                            c_db_teams[(int(r_s), int(r_m))].add(int(r_t))
                                        eff_kh_only_sid_mids = [
                                            (s, m)
                                            for s, m in eff_kh_only_sid_mids
                                            if not c_db_teams.get((s, m)) or bool(c_db_teams[(s, m)] & live_kh_teams_by_mid.get(int(m), set()))
                                        ]
                                    if eff_kh_only_sid_mids:
                                        reclassified = {
                                            (int(r[0]), int(r[1]))
                                            for r in cur.execute(
                                                """SELECT d.season_id, d.match_id
                                                   FROM core.opta_lineup_details d
                                                   JOIN unnest(%s::smallint[], %s::integer[]) AS u(sid, mid)
                                                     ON d.season_id = u.sid AND d.match_id = u.mid
                                                   WHERE d.player_id = %s
                                                     AND d.opta_player_key IS NOT NULL
                                                     AND d.opta_player_key <> %s""",
                                                ([s for s, _m in eff_kh_only_sid_mids], [m for _s, m in eff_kh_only_sid_mids], c_pid, k_h),
                                            ).fetchall()
                                        }
                                        if reclassified:
                                            eff_kh_only_sid_mids = [sm for sm in eff_kh_only_sid_mids if sm not in reclassified]
                                            eff_joint_sid_mids = sorted(set(eff_joint_sid_mids) | reclassified)

                                    # PN-70 locked joint-match classifier:
                                    #   Case 1 (zero_facts): 0 c_pid rows in match_actions / Opta events / Opta shots -> SQL only
                                    #   Case 2 (opposing_teams): distinct teams -> exact team_id separation in SQL (incl. opposing keeper_id)
                                    #   Case 3 (opta_parquet): same-team Opta-owned (`has_pa=false`) -> exact Opta-Parquet re-attribution
                                    #   Otherwise: fail closed -> DEFER entire pair under UNSEPARABLE_JOINT_MATCH_FACTS with 0 mutations!
                                    joint_sep_plans: list[tuple[int, int, dict]] = []
                                    joint_kh_teams_map: dict[int, tuple[int, int]] = {}
                                    if eff_joint_sid_mids:
                                        j_mids_list = [m for _s, m in eff_joint_sid_mids]
                                        j_fam_prov, j_pitch = _load_match_family_provenance(cur, j_mids_list)
                                        unsep_reason: str | None = None
                                        used_pq_tx = False
                                        used_sql_tx = False
                                        for j_sid, j_mid in eff_joint_sid_mids:
                                            lmi_j = live_match_info.get(int(j_mid))
                                            if lmi_j is None:
                                                unsep_reason = "missing_live_match_info"
                                                break
                                            ht_l, at_l, omids_l = lmi_j
                                            sep = _classify_joint_match_separation(
                                                cur, j_sid, j_mid, c_pid, d_pid, k_h, live_victim_okeys, kh_apps, okey_apps,
                                                ht_l, at_l, omids_l, live_match_source.get(int(j_mid)),
                                                j_fam_prov, j_pitch, has_opta_player_key=has_opta_player_key,
                                                joint_pq_data=joint_pq_data,
                                            )
                                            if sep["mode"] == "unseparable":
                                                unsep_reason = sep.get("reason") or "unseparable"
                                                break
                                            joint_sep_plans.append((j_sid, j_mid, sep))
                                            if sep["mode"] == "opposing_teams":
                                                joint_kh_teams_map[int(j_mid)] = (sep["team_h"], sep["team_v"])
                                                used_sql_tx = True
                                            elif sep["mode"] in ("opta_parquet", "unused_sub_side"):
                                                used_pq_tx = True
                                            else:
                                                used_sql_tx = True
                                        if unsep_reason is not None:
                                            record_review(
                                                cur, "player", "opta", f"joint_facts:{k_h}:{c_pid}", plan["kh_name"] or k_h,
                                                [c_pid, d_pid], "UNSEPARABLE_JOINT_MATCH_FACTS",
                                                context=f"k_h={k_h};k_v={k_v};reason={unsep_reason};joint_mids={j_mids_list[:5]}",
                                            )
                                            outcome = "deferred"
                                        elif used_pq_tx:
                                            joint_resolution_kind = "parquet"
                                        elif used_sql_tx:
                                            joint_resolution_kind = "sql"

                                # PN-69: Confirmed same-player Pass 1 PO_vs_O merge (d_pid -> c_pid) no longer defers on
                                # conflicting published first_z grades; survivor c_pid's first_z wins in Pass 6!
                                # (Pass 1 migrated_pm cross-identity splits c_pid -> h_pid strictly retain protection.)

                                if outcome is None:
                                    # 1. Re-verify locked adoption target (merged_into, no current opta key, AND live name/DOB/TM/PitchAPI or Reep anchors!)
                                    adopted_tx = False
                                    adopted_reep_meta: tuple[str, str] | None = None
                                    if adopt_cand_pid is not None and live.get(adopt_cand_pid) is None:
                                        has_opta_now = cur.execute(
                                            "SELECT EXISTS (SELECT 1 FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND entity_id=%s AND is_current)",
                                            (adopt_cand_pid,),
                                        ).fetchone()[0]
                                        if not has_opta_now:
                                            if bio_h.get("dob") is not None:
                                                a_row = cur.execute(
                                                    """SELECT p.name, p.birth_date, pp.name AS tm_name, pp.birth_date AS tm_dob,
                                                              (SELECT array_agg(en.name) FROM core.entity_names en
                                                               WHERE en.entity_type = 'player' AND en.entity_id = p.id AND en.source = 'pitchapi') AS pa_names
                                                       FROM core.players p
                                                       LEFT JOIN core.provider_ids pi_tm
                                                         ON pi_tm.entity_type = 'player' AND pi_tm.entity_id = p.id AND pi_tm.provider = 'transfermarkt' AND pi_tm.is_current
                                                       LEFT JOIN core.provider_players pp
                                                         ON pp.provider = 'transfermarkt' AND pp.provider_key = pi_tm.provider_key
                                                       WHERE p.id = %s AND p.merged_into IS NULL""",
                                                    (adopt_cand_pid,),
                                                ).fetchone()
                                                if a_row and _adoption_profile_compatible(bio_h, a_row[0], a_row[1], a_row[2], a_row[3], a_row[4]):
                                                    h_pid_tx = adopt_cand_pid
                                                    adopted_tx = True
                                            elif reep_index is not None and _adoption_reep_compatible(
                                                cur, adopt_cand_pid, k_h, bio_h, reep_index, kh_mids=live_kh_att_mids,
                                            ):
                                                r_id_ad, tm_k_ad, _r_err_ad = reep_index.resolve_1to1_detailed("player", "opta", k_h, "transfermarkt")
                                                h_pid_tx = adopt_cand_pid
                                                adopted_tx = True
                                                if r_id_ad and tm_k_ad:
                                                    adopted_reep_meta = (str(r_id_ad), str(tm_k_ad))
                                    if not adopted_tx:
                                        h_pid_tx = _create_hijacker_row(cur, k_h, bio_h)

                                    # 2. Move ONLY hijacker k_h's proven match facts from c_pid -> h_pid (strict provenance + joint guard + P0-3 dual guard + kh_mins=0 guard!)
                                    if eff_kh_only_sid_mids or eff_joint_sid_mids:
                                        actions_only_mids_tx = {
                                            int(j_m)
                                            for _j_s, j_m, jp in joint_sep_plans
                                            if jp["mode"] == "opta_parquet" and jp["needs_ma"] and not jp["needs_ev"] and not jp["needs_sh"]
                                        }
                                        moved_pms_sm, moved_any_sm = _move_match_scoped_player_facts(
                                            cur, c_pid, h_pid_tx, eff_kh_only_sid_mids, eff_joint_sid_mids,
                                            opta_key=k_h, joint_kh_shirts=eff_joint_kh_shirts,
                                            joint_kh_teams=joint_kh_teams_map, victim_d_pid=d_pid,
                                            victim_okeys=live_victim_okeys, actions_only_mids=actions_only_mids_tx,
                                            joint_kh_mins=eff_joint_kh_mins, joint_kv_mins=eff_joint_kv_mins,
                                        )
                                        for s_m, m_m in moved_pms_sm:
                                            migrated_pm_tx.add((int(s_m), int(m_m), c_pid, h_pid_tx))
                                        for s_m, m_m in moved_any_sm:
                                            changed_mids_tx.add(int(m_m))
                                            changed_seasons_tx.add(int(s_m))
                                            if int(s_m) >= 2025:
                                                changed_recent_tx.add((int(s_m), int(m_m)))
                                    # 2b. PN-70 Case 2 & PN-88 Upgrade A: Opposing-team & unused-sub-side joint matches separated BEFORE _merge_player_full!
                                    if joint_sep_plans:
                                        for s_j, m_j in _apply_joint_opposing_teams_tx(cur, joint_sep_plans, c_pid, h_pid_tx):
                                            changed_mids_tx.add(int(m_j))
                                            changed_seasons_tx.add(int(s_j))
                                            if int(s_j) >= 2025:
                                                changed_recent_tx.add((int(s_j), int(m_j)))
                                        for s_j, m_j in _apply_joint_unused_sub_tx(
                                            cur, joint_sep_plans, c_pid, h_pid_tx,
                                            shots_touched_out=changed_shot_sid_mids_tx,
                                        ):
                                            changed_mids_tx.add(int(m_j))
                                            changed_seasons_tx.add(int(s_j))
                                            if int(s_j) >= 2025:
                                                changed_recent_tx.add((int(s_j), int(m_j)))

                                    # 3. Rebind k_h from c_pid -> h_pid (and mirror in ops.reep_links — PN-99 / PN-100!)
                                    cur.execute(
                                        "UPDATE core.provider_ids SET entity_id = %s, is_current = true, updated_at = now() WHERE entity_type='player' AND provider='opta' AND provider_key=%s",
                                        (h_pid_tx, k_h),
                                    )
                                    from .reep import rebind_reep_link_key, record_reep_derived_link

                                    if adopted_reep_meta is not None:
                                        if not record_reep_derived_link(
                                            cur,
                                            entity_type="player",
                                            target_provider="opta",
                                            target_key=k_h,
                                            entity_id=h_pid_tx,
                                            reep_id=adopted_reep_meta[0],
                                            release_stamp=str(getattr(reep_index, "stamp", "unknown")),
                                            release_sha256=str(getattr(reep_index, "release_sha256", "0" * 64)),
                                            direction="forward",
                                            anchor_tier="tier0a",
                                            anchor_provider="transfermarkt",
                                            anchor_key=adopted_reep_meta[1],
                                        ):
                                            raise _AbortPass1Pair("REEP_LEDGER_WRITE_FAILED_ADOPTION")
                                    else:
                                        rebind_reep_link_key(
                                            cur, "player", "opta", k_h, h_pid_tx, is_current=True, reason="player_split",
                                        )

                                    # 3b. PN-65 wrong_tm_homonym (e.g. 13713 Gonzalo García 1983 vs 2004): detach/move the wrong
                                    #     homonym Transfermarkt link onto h_pid_tx, record identity_review, and restore c_pid DOB to k_v!
                                    if plan["hijack_mode"] == "wrong_tm_homonym":
                                        tm_keys_detach = list(c_rec.get("tm_keys") or [])
                                        if tm_keys_detach:
                                            h_has_tm = bool(
                                                cur.execute(
                                                    "SELECT EXISTS (SELECT 1 FROM core.provider_ids WHERE entity_type='player' AND provider='transfermarkt' AND entity_id=%s AND is_current)",
                                                    (h_pid_tx,),
                                                ).fetchone()[0]
                                            )
                                            bh_dob_w = bio_h.get("dob")
                                            bh_names_w = _bio_match_names(bio_h)
                                            tm_strong_h = _has_strong_name_pair([c_rec.get("tm_name")], bh_names_w)
                                            tm_matches_h = (
                                                (bh_dob_w is None or (c_rec.get("tm_dob") is not None and _dobs_compatible(c_rec["tm_dob"], bh_dob_w, strong_name=tm_strong_h)))
                                                and (not c_rec.get("tm_name") or not bh_names_w or any(_names_match_strict(c_rec["tm_name"], bn) for bn in bh_names_w))
                                            )
                                            for tmk in tm_keys_detach:
                                                set_cur_tm = bool(tm_matches_h and not h_has_tm)
                                                cur.execute(
                                                    """UPDATE core.provider_ids
                                                       SET entity_id = %s, is_current = %s, updated_at = now()
                                                       WHERE entity_type = 'player' AND provider = 'transfermarkt'
                                                         AND provider_key = %s AND entity_id = %s""",
                                                    (h_pid_tx, set_cur_tm, tmk, c_pid),
                                                )
                                                rebind_reep_link_key(
                                                    cur, "player", "transfermarkt", tmk, h_pid_tx,
                                                    is_current=set_cur_tm, reason="wrong_homonym_tm_detached",
                                                )
                                                if set_cur_tm:
                                                    h_has_tm = True
                                            # PN-74 / P1-10: Move (when tm_matches_h) or delete wrong-homonym TM observations
                                            # and all 6 TM history tables off c_pid BEFORE _merge_player_full(d_pid -> c_pid)!
                                            _cleanup_wrong_homonym_tm_history_tx(
                                                cur, c_pid, h_pid_tx, tm_keys_detach, move_to_target=bool(tm_matches_h),
                                            )
                                            # PN-103: Clear stale Transfermarkt birth_date_source_url & preferred_foot provenance on victim c_pid!
                                            cur.execute(
                                                """UPDATE core.players
                                                   SET birth_date_source_url = CASE
                                                         WHEN lower(coalesce(birth_date_source_url, '')) LIKE '%%transfermarkt%%' THEN NULL
                                                         ELSE birth_date_source_url
                                                       END,
                                                       preferred_foot = CASE
                                                         WHEN lower(coalesce(preferred_foot_source_url, '')) LIKE '%%transfermarkt%%' THEN NULL
                                                         ELSE preferred_foot
                                                       END,
                                                       preferred_foot_source_url = CASE
                                                         WHEN lower(coalesce(preferred_foot_source_url, '')) LIKE '%%transfermarkt%%' THEN NULL
                                                         ELSE preferred_foot_source_url
                                                       END,
                                                       updated_at = now()
                                                   WHERE id = %s
                                                     AND (lower(coalesce(birth_date_source_url, '')) LIKE '%%transfermarkt%%'
                                                          OR lower(coalesce(preferred_foot_source_url, '')) LIKE '%%transfermarkt%%')""",
                                                (c_pid,),
                                            )
                                            record_review(
                                                cur, "player", "transfermarkt", f"wrong_homonym_tm:{c_pid}:{h_pid_tx}",
                                                plan["c_name"] or str(c_pid), [c_pid, h_pid_tx], "WRONG_HOMONYM_TM_DETACHED",
                                                context=f"k_h={k_h};k_v={k_v};tm_keys={','.join(tm_keys_detach)};tm_dob={c_rec.get('tm_dob')};kv_dob={bio_v.get('dob')}",
                                            )
                                            if c_rec.get("wd_keys"):
                                                record_review(
                                                    cur, "player", "wikidata", f"wrong_homonym_wd:{c_pid}:{h_pid_tx}",
                                                    plan["c_name"] or str(c_pid), [c_pid, h_pid_tx], "WRONG_HOMONYM_WIKIDATA_REVIEW",
                                                    context=f"wd_keys={','.join(c_rec['wd_keys'])};tm_keys={','.join(tm_keys_detach)};k_v={k_v}",
                                                )
                                        if bio_v.get("dob") is not None:
                                            cur.execute(
                                                "UPDATE core.players SET birth_date = %s, birth_date_source_url = NULL, updated_at = now() WHERE id = %s",
                                                (bio_v["dob"], c_pid),
                                            )
                                        elif (
                                            c_rec.get("dob") is not None
                                            and c_rec.get("tm_dob") is not None
                                            and abs((c_rec["dob"] - c_rec["tm_dob"]).days) <= 1
                                        ):
                                            # P1-3 + R2-P1-6: Clear disproved wrong-homonym DOB when k_v has NULL DOB
                                            # ONLY when c_rec.dob matches tm_dob within <=1 day (never Jan-1 heuristic)!
                                            cur.execute(
                                                "UPDATE core.players SET birth_date = NULL, birth_date_source_url = NULL, updated_at = now() WHERE id = %s",
                                                (c_pid,),
                                            )

                                    # 4. Restore victim c_pid name, clean foreign hijacker alias, restore double-anchored DOB
                                    c_rec_for_name = (
                                        {**c_rec, "tm_name": None, "tm_dob": None}
                                        if plan["hijack_mode"] == "wrong_tm_homonym"
                                        else c_rec
                                    )
                                    restored_name = _best_canonical_name(c_rec_for_name, bio_v)
                                    if restored_name and restored_name != c_rec["name"]:
                                        cur.execute("UPDATE core.players SET name = %s, updated_at = now() WHERE id = %s", (restored_name, c_pid))
                                    for bad_alias in list(c_rec.get("opta_enames") or []):
                                        if (
                                            (_names_match_strict(bad_alias, bio_h.get("full_name")) or _names_match_strict(bad_alias, bio_h.get("player_name")))
                                            and not _names_match_strict(bad_alias, restored_name)
                                        ):
                                            cur.execute(
                                                "DELETE FROM core.entity_names WHERE entity_type='player' AND entity_id=%s AND source='opta' AND name=%s",
                                                (c_pid, bad_alias),
                                            )
                                    if c_rec.get("tm_dob") and bio_v.get("dob") and c_rec["tm_dob"] == bio_v["dob"]:
                                        if c_rec["dob"] is None or abs((c_rec["dob"] - c_rec["tm_dob"]).days) > 1:
                                            cur.execute(
                                                "UPDATE core.players SET birth_date = %s, updated_at = now() WHERE id = %s",
                                                (c_rec["tm_dob"], c_pid),
                                            )

                                    # Check for unattested opta_lineup_details remaining on c_pid outside live_kh_att_mids | live_victim_att_mids!
                                    known_mids = sorted(live_kh_att_mids | live_victim_att_mids)
                                    unatt_cnt = cur.execute(
                                        "SELECT count(*) FROM core.opta_lineup_details WHERE player_id = %s AND NOT (match_id = ANY(%s))",
                                        (c_pid, known_mids or [-1]),
                                    ).fetchone()[0]
                                    if unatt_cnt > 0:
                                        record_review(
                                            cur, "player", "opta", f"unattested_hijack:{k_v}:{c_pid}", plan["kv_name"] or k_v,
                                            [c_pid, d_pid], "UNATTESTED_HIJACK_ROWS",
                                            context=f"k_v={k_v};unattested_old_rows={unatt_cnt}",
                                        )

                                    if not plan["is_po_vs_po"]:
                                        # Full PO_vs_O hijack swap: merge d_pid -> c_pid (preferring d_pid's authoritative Opta rows & preserving c_pid's PitchAPI rows!)
                                        dup_by_s = _merge_player_full(
                                            cur, d_pid, c_pid, other_core_ops_fks,
                                            prefer_dup_opta=True, pitch_side="canon",
                                            dup_opta_key=k_v, attested_dup_sid_mids=eff_kv_attested_sid_mids,
                                        )
                                        for s_d, ms_d in (dup_by_s or {}).items():
                                            changed_seasons_tx.add(int(s_d))
                                            for m_d in ms_d:
                                                changed_mids_tx.add(int(m_d))
                                                if int(s_d) >= 2025:
                                                    changed_recent_tx.add((int(s_d), int(m_d)))
                                        outcome = "repaired"
                                    else:
                                        # Astra P0-1 + R4 P0-2: PO_vs_PO detach uses LOCKED live_d_own_okeys &
                                        # live_c_own_hist_okeys and verifies opta_lineup_details.opta_player_key under lock
                                        # before deleting ANY of the 4 Opta tables!
                                        safe_detach_sm: list[tuple[int, int]] = []
                                        if eff_detach_kv_sid_mids:
                                            live_det_keys = {
                                                (int(r[0]), int(r[1])): r[2]
                                                for r in cur.execute(
                                                    """SELECT d.season_id, d.match_id, d.opta_player_key
                                                       FROM core.opta_lineup_details d
                                                       JOIN unnest(%s::smallint[], %s::integer[]) AS u(sid, mid)
                                                         ON d.season_id = u.sid AND d.match_id = u.mid
                                                       WHERE d.player_id = %s""",
                                                    ([s for s, _m in eff_detach_kv_sid_mids], [m for _s, m in eff_detach_kv_sid_mids], c_pid),
                                                ).fetchall()
                                            }
                                            for sid_d, mid_d in eff_detach_kv_sid_mids:
                                                stored_k = live_det_keys.get((sid_d, mid_d))
                                                if stored_k is not None and (stored_k not in live_d_own_okeys or stored_k in live_c_own_hist_okeys):
                                                    record_review(
                                                        cur, "player", "opta", f"detach_stamp_conflict:{c_pid}:{mid_d}",
                                                        plan["c_name"] or str(c_pid),
                                                        [c_pid, d_pid], "AFFIRMATIVE_SOURCE_KEY_CONFLICT",
                                                        context=f"stored_key={stored_k};expected_victim_key={k_v};mid={mid_d}",
                                                    )
                                                    continue
                                                safe_detach_sm.append((sid_d, mid_d))
                                        allowed_det_list = sorted(live_d_own_okeys)
                                        for sid_k, mids_k in _group_by_season(safe_detach_sm).items():
                                            cur.execute(
                                                """DELETE FROM core.opta_lineup_details
                                                   WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s
                                                     AND (opta_player_key IS NULL OR opta_player_key = ANY(%s))""",
                                                (sid_k, mids_k, c_pid, allowed_det_list),
                                            )
                                            for otbl in ("opta_player_match_extra", "opta_player_xmetrics", "opta_shot_aggregates"):
                                                cur.execute(
                                                    sql.SQL("DELETE FROM core.{t} WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s").format(
                                                        t=sql.Identifier(otbl)
                                                    ),
                                                    (sid_k, mids_k, c_pid),
                                                )
                                            changed_seasons_tx.add(int(sid_k))
                                            for m_k in mids_k:
                                                changed_mids_tx.add(int(m_k))
                                                if int(sid_k) >= 2025:
                                                    changed_recent_tx.add((int(sid_k), int(m_k)))
                                        outcome = "detached"

                                    # 5b. PN-70 Case 3: Exact Opta-Parquet re-attribution for same-team Opta-owned joint matches
                                    #     inside the SAME atomic pair transaction (preserving all 3rd-party rows untouched)!
                                    if joint_sep_plans:
                                        for s_p, m_p in _apply_joint_opta_parquet_tx(
                                            cur, joint_sep_plans, c_pid, d_pid, h_pid_tx, k_h, live_victim_okeys,
                                            opta_teams, is_po_vs_po=bool(plan["is_po_vs_po"]),
                                            c_hist_okeys=live_c_own_hist_okeys,
                                            shots_touched_out=changed_shot_sid_mids_tx,
                                        ):
                                            changed_mids_tx.add(int(m_p))
                                            changed_seasons_tx.add(int(s_p))
                                            if int(s_p) >= 2025:
                                                changed_recent_tx.add((int(s_p), int(m_p)))

                                    eff_mids_tx = l_mids | (adopt_mids if adopted_tx else set()) | changed_mids_tx
                                    eff_eds_tx = l_eds | (adopt_eds if adopted_tx else set())
                                    eff_teams_tx = l_teams | (adopt_teams if adopted_tx else set())
                                    eff_seasons_tx = changed_seasons_tx | (adopt_seasons if adopted_tx else set())
                                    if not eff_seasons_tx:
                                        eff_seasons_tx = l_seasons
                                    changed_seasons_tx = eff_seasons_tx
                                    for s_c in changed_seasons_tx:
                                        for p_c in (c_pid, d_pid, h_pid_tx):
                                            pid_seasons_tx.add((p_c, s_c))
                                    if adopted_tx:
                                        for s_a in adopt_seasons:
                                            pid_seasons_tx.add((h_pid_tx, s_a))
                                    for m_c in changed_mids_tx:
                                        for p_c in (c_pid, d_pid, h_pid_tx):
                                            pid_mids_tx.add((p_c, int(m_c)))
                                    _bump_invalidation_tx(
                                        cur, pids={c_pid, d_pid, h_pid_tx}, mids=eff_mids_tx, eds=eff_eds_tx, teams=eff_teams_tx, queue_dirty=True,
                                    )
                                    _record_agg_pending_tx(
                                        cur, f"p1:{c_pid}:{d_pid}:{h_pid_tx}:{uuid.uuid4().hex[:8]}",
                                        pids={c_pid, d_pid, h_pid_tx},
                                        eds=eff_eds_tx,
                                        mids=changed_mids_tx,
                                        seasons=changed_seasons_tx,
                                        recent=changed_recent_tx,
                                        changed_pm=changed_pm_tx,
                                        migrated_pm=migrated_pm_tx,
                                        pid_seasons=pid_seasons_tx,
                                        pid_mids=pid_mids_tx,
                                        shot_sid_mids=changed_shot_sid_mids_tx,
                                    )

                        if outcome == "deferred":
                            summary["hijacks_deferred_joint_facts"] += 1
                        elif outcome in ("repaired", "detached"):
                            if adopted_tx:
                                summary["hijacks_adopted_existing"] += 1
                            if joint_resolution_kind == "parquet":
                                summary["hijacks_joint_resolved_parquet"] += 1
                            elif joint_resolution_kind == "sql":
                                summary["hijacks_joint_resolved_sql"] += 1
                            if outcome == "repaired":
                                all_merged_pairs.append((d_pid, c_pid))
                                summary["hijacks_repaired"] += 1
                            else:
                                summary["hijacks_po_detached"] += 1
                            fact_changed_pids.update((c_pid, d_pid, h_pid_tx))
                            fact_changed_pids_full.update((c_pid, d_pid, h_pid_tx))
                            fact_touched_mids.update(changed_mids_tx)
                            fact_touched_seasons.update(changed_seasons_tx)
                            fact_touched_recent_sid_mids.update(changed_recent_tx)
                            fact_touched_shot_sid_mids.update(changed_shot_sid_mids_tx)
                            fact_changed_pm.update(changed_pm_tx)
                            fact_migrated_pm.update(migrated_pm_tx)
                            fact_changed_pid_seasons.update(pid_seasons_tx)
                            fact_changed_pid_seasons_full.update(pid_seasons_tx)
                            if not eff_eds_tx:
                                editionless_full_pid_seasons.update(pid_seasons_tx)
                            for _fp in (c_pid, d_pid, h_pid_tx):
                                for _fe in eff_eds_tx:
                                    fact_changed_pid_eds_full.add((int(_fp), int(_fe)))
                            fact_changed_pid_mids.update(pid_mids_tx)
                            dirty_eds_all.update(eff_eds_tx)
                            dirty_eds_full.update(eff_eds_tx)
                        break
                    except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure) as exc:
                        if attempt == 0:
                            time.sleep(0.05)
                            continue
                        _olog("pass1_lock_retry_skipped", c_pid=c_pid, d_pid=d_pid, error=type(exc).__name__)
                        summary["pairs_skipped_on_error"] += 1
                        summary["status"] = "incomplete"
                        break
                    except _AbortPass1Pair as exc:
                        _olog("pass1_reep_adoption_aborted", c_pid=c_pid, d_pid=d_pid, detail=str(exc)[:200])
                        summary["pairs_skipped_on_error"] += 1
                        summary["status"] = "incomplete"
                        break
                    except psycopg.Error as exc:
                        _olog("pass1_pair_error", c_pid=c_pid, d_pid=d_pid, error=type(exc).__name__, detail=str(exc)[:300])
                        summary["pairs_skipped_on_error"] += 1
                        summary["status"] = "incomplete"
                        break
            _olog("pass1_hijacks_done", repaired=summary["hijacks_repaired"], po_detached=summary["hijacks_po_detached"], deferred=summary["hijacks_deferred_joint_facts"], seconds=round(time.monotonic() - t0, 1))

        # Free Pass 1 data structures not needed downstream
        shared_db_slots.clear()
        p1_pitch_slots.clear()
        pair_rows.clear()
        anchors.clear()
        plan_joint_meta.clear()
        joint_pq_data.clear()

        # =====================================================================
        # PASS 2 (Sub-case B): STALE COPIED CONTAMINATION PURGE (ZERO MERGES!)
        # Purge ONLY attested matches where ALL of p's current & historical Opta keys are
        # COMPLETELY ABSENT from EVERY team of the match, witness w owns exact (mid, tid, sh)
        # on a COMPLETE starting XI (>= 11 explicit starters), AND p's live DB row is a starter
        # (`is_starter IS TRUE` — NEVER purging substitutes or `is_starter IS NULL`: Astra P0-2)!
        # Locks `core.matches FOR NO KEY UPDATE` -> `core.players FOR UPDATE` (Astra P0-3),
        # re-verifies live team/shirt/starter/key/provider bindings + authoritative `ops.family_provenance`
        # under lock (Astra P0-3 & P0-4), and repairs Opta-owned different-shirt collisions!
        # =====================================================================
        okey_col_sql = "o.opta_player_key" if has_opta_player_key else "NULL::text AS opta_player_key"
        recheck_rows = conn.execute(
            f"""WITH active_old AS (
                 SELECT o.season_id, o.match_id, o.team_id, o.player_id, lp.shirt_number, lp.is_starter, {okey_col_sql}
                 FROM core.opta_lineup_details o
                 JOIN core.lineup_players lp
                   ON lp.season_id = o.season_id AND lp.match_id = o.match_id AND lp.player_id = o.player_id
                 JOIN core.players p ON p.id = o.player_id AND p.merged_into IS NULL
                 WHERE lp.shirt_number > 0 AND o.season_id >= 2021
               )
               SELECT a.season_id, a.match_id, a.team_id, a.shirt_number,
                      a.player_id, a.is_starter, a.opta_player_key,
                      b.player_id, b.is_starter, b.opta_player_key
               FROM active_old a
               JOIN active_old b
                 ON a.season_id = b.season_id AND a.match_id = b.match_id
                AND a.team_id = b.team_id AND a.shirt_number = b.shirt_number
                AND a.player_id < b.player_id"""
        ).fetchall()

        recheck_pids = sorted({pid for _s, _m, _t, _sh, p1, _st1, _ok1, p2, _st2, _ok2 in recheck_rows for pid in (p1, p2)})
        recheck_anchors = _load_player_anchors(conn, recheck_pids) if recheck_pids else {}
        missing_okeys = {k for r in recheck_anchors.values() for k in r.get("all_opta_keys", ())} - watched_okeys
        if missing_okeys:
            watched_okeys |= missing_okeys
            attested_mids, okey_apps, raw_colisted_okeys, mt_has_sub, mt_complete_starters = _scan_opta_lineups_verified(
                Path(opta_lineups_path), current_opta_matches, opta_teams, watched_okeys, return_starter_coverage=True,
            )
            okey_mids = {ok: {vmid for (vmid, _vt) in apps} for ok, apps in okey_apps.items()}
        recheck_pitch_pids = sorted(pid for pid, rec in recheck_anchors.items() if rec.get("pitch_keys"))
        # P1-3: Keep ALL PitchAPI-linked matches for the conservative Pass 2 safety-belt veto (`pm_kv_all`),
        # while restricting positive corroboration (`pm_kh_indep >= 3` in Bucket 4C wrong-TM override) strictly
        # to independent non-Opta-owned lineups so Opta writes can never circularly self-corroborate `ckey_c`!
        opta_owned_lu_mids: set[int] = {
            int(r[0])
            for r in conn.execute(
                "SELECT match_id FROM ops.family_provenance WHERE family = 'lineups' AND provider = 'opta'"
            ).fetchall()
        }
        recheck_pitch_slots = _load_player_pitch_slots(conn, recheck_pitch_pids, pitch_mids_all) if recheck_pitch_pids else {}
        p2_plan_ov_cache: dict[tuple[int, str, str], tuple[int, int, int]] = {}

        def _p2_plan_pitch_overlap(cand_pid: int, cand_rec: dict, ckey_c: str, wkey_c: str) -> tuple[int, int, int]:
            if not cand_rec.get("pitch_keys"):
                return 0, 0, 0
            c_slots = recheck_pitch_slots.get(cand_pid)
            if not c_slots:
                return 0, 0, 0
            ck = (cand_pid, ckey_c, wkey_c)
            pm_ov = p2_plan_ov_cache.get(ck)
            if pm_ov is None:
                pm_kh_all, pm_kv_all = _count_pitch_match_overlap(c_slots, ckey_c, wkey_c)
                indep_slots = [s for s in c_slots if s[0] not in opta_owned_lu_mids]
                pm_kh_indep = _count_pitch_match_overlap(indep_slots, ckey_c, wkey_c)[0] if indep_slots else 0
                pm_ov = (pm_kh_all, pm_kv_all, pm_kh_indep)
                p2_plan_ov_cache[ck] = pm_ov
            return pm_ov

        def _p2_cand_owns_ckey(cand_rec: dict, ckey_c: str, wkey_c: str, pm_kh_c: int, pm_kv_c: int) -> tuple[bool, bool]:
            """Verify candidate genuinely owns `ckey_c` (returning `(ok, wrong_tm_matches_witness)` — PN-76 Bucket 4C).
            Rejects contradictory TM-vs-PitchAPI anchors on the normal path (keeping them pending unless independent
            PitchAPI-owned overlap `pm_kh >= 3, pm_kv == 0` AND non-contradicted PA/core identity confirm `ckey_c`).
            """
            compat = _anchor_bio_compat(cand_rec, ckey_c, bio_by_okey)
            dob_conflict = _has_bio_dob_conflict(cand_rec, ckey_c, bio_by_okey)
            if compat is True and not dob_conflict:
                return True, False
            if compat is None and not dob_conflict:
                # Only treat compat=None as confirmed when anchors are genuinely absent (e.g. Opta-only player),
                # NEVER when independent TM & PitchAPI anchors actively disagree!
                bio_n = bio_by_okey.get(ckey_c)
                bio_n_names = _bio_match_names(bio_n) if bio_n else []
                tm_n = cand_rec.get("tm_name")
                pa_chk, _pa_full = _pa_check_names(cand_rec)
                if not bio_n_names or (not tm_n and not pa_chk):
                    return True, False
                tm_disagrees = bool(tm_n and not any(_names_match_strict(tm_n, bn) for bn in bio_n_names))
                pa_disagrees = bool(pa_chk and not any(_names_match_strict(pn, bn) for pn in pa_chk for bn in bio_n_names))
                if not tm_disagrees and not pa_disagrees:
                    return True, False
            if pm_kh_c >= 3 and pm_kv_c == 0:
                bio_c = bio_by_okey.get(ckey_c) or {}
                bio_c_names = _bio_match_names(bio_c, allow_mononym_disp=True)
                pa_full_c = _reliable_full_names(cand_rec.get("pa_names") or [])
                if pa_full_c and bio_c_names and not any(_names_match_strict(pn, bn) for pn in pa_full_c for bn in bio_c_names):
                    return False, False
                pa_ok_c = _pa_name_matches_bio(cand_rec, ckey_c, bio_by_okey, allow_mononym_disp=True)
                core_ok_c = bool(cand_rec.get("name") and bio_c_names and any(_names_match_strict(cand_rec["name"], bn) for bn in bio_c_names))
                core_dob_c = cand_rec.get("dob")
                bio_c_dob = bio_c.get("dob")
                strong_c = _has_strong_name_pair([cand_rec.get("name"), *pa_full_c], bio_c_names)
                core_dob_ok = (core_dob_c is None or bio_c_dob is None or _dobs_compatible(core_dob_c, bio_c_dob, strong_name=strong_c))
                dob_pos_c = bool(core_dob_c is not None and bio_c_dob is not None and _dobs_compatible(core_dob_c, bio_c_dob, strong_name=strong_c))
                if core_dob_ok and (pa_ok_c or core_ok_c or dob_pos_c):
                    bio_w = bio_by_okey.get(wkey_c) or {}
                    bio_w_names = _bio_match_names(bio_w, allow_mononym_disp=True)
                    tm_matches_w = bool(
                        cand_rec.get("tm_keys")
                        and (
                            (cand_rec.get("tm_name") and bio_w_names and any(_names_match_strict(cand_rec["tm_name"], bn) for bn in bio_w_names))
                            or (
                                cand_rec.get("tm_dob") is not None
                                and bio_w.get("dob") is not None
                                and abs((cand_rec["tm_dob"] - bio_w["dob"]).days) <= 1
                            )
                        )
                    )
                    return True, tm_matches_w
            return False, False

        def _p2_distinct_person_proof(cand_rec: dict, ckey_c: str, wkey_c: str) -> bool:
            """Guard 4 of Pass 2 Sub-Contamination Rule (PN-76): positive distinct-person proof between candidate and witness."""
            if (min(ckey_c, wkey_c), max(ckey_c, wkey_c)) in raw_colisted_okeys:
                return True
            if _anchor_bio_compat(cand_rec, wkey_c, bio_by_okey) is False:
                return True
            bio_c = bio_by_okey.get(ckey_c) or {}
            bio_w = bio_by_okey.get(wkey_c) or {}
            w_dob = bio_w.get("dob")
            if w_dob is not None:
                for c_dob in (cand_rec.get("dob"), cand_rec.get("tm_dob"), bio_c.get("dob")):
                    if c_dob is not None and abs((c_dob - w_dob).days) > 1 and not _is_jan1_placeholder_match(c_dob, w_dob):
                        return True
            return False

        def _player_absent_from_match(rec: dict, mid: int) -> bool:
            """True ONLY when NONE of the player's current OR historical Opta keys appear on ANY team of `mid`."""
            keys = rec.get("all_opta_keys") or ()
            if not keys:
                return False
            return all(mid not in okey_mids.get(k, ()) for k in keys)

        def _player_raw_shirt_on_team(rec: dict, mid: int, tid: int) -> int | None:
            found_sh: int | None = None
            for k in rec.get("all_opta_keys") or ():
                app = okey_apps.get(k, {}).get((mid, tid))
                if app == _CONFLICT_RAW_APP:
                    return None
                if app is not None and app[0] is not None and app[0] > 0:
                    if found_sh is not None and found_sh != int(app[0]):
                        return None
                    found_sh = int(app[0])
            return found_sh

        purge_by_pid: dict[int, dict[tuple[int, int], tuple[int, str, str, int, int, bool]]] = defaultdict(dict)
        stamp_by_pid: dict[int, tuple[str, set[tuple[int, int]]]] = {}
        affirmative_key_conflicts: dict[tuple[int, int], tuple[int, str, str]] = {}
        shirt_fixes_by_pid: dict[int, dict[tuple[int, int, int], tuple[int, int, int, str, str]]] = defaultdict(dict)
        purged_witness_dobs_by_pid: dict[int, set[date]] = defaultdict(set)

        for sid, mid, tid, sh, p1, st1, okey1, p2, st2, okey2 in recheck_rows:
            if mid not in attested_mids:
                continue
            pm_info = mid_to_planned_match.get(int(mid))
            if pm_info is None or tid not in (pm_info[1], pm_info[2]):
                continue
            r1 = recheck_anchors.get(p1)
            r2 = recheck_anchors.get(p2)
            if not r1 or not r2:
                continue
            k1, k2 = r1.get("opta_key"), r2.get("opta_key")
            if not k1 or not k2 or k1 == k2:
                continue
            app1 = okey_apps.get(k1, {}).get((mid, tid))
            app2 = okey_apps.get(k2, {}).get((mid, tid))
            p1_owns = app1 is not None and app1 != _CONFLICT_RAW_APP and app1[0] == sh
            p2_owns = app2 is not None and app2 != _CONFLICT_RAW_APP and app2[0] == sh
            if p1_owns and not p2_owns:
                if dry_run and p2 in used_hijack_c:
                    continue
                _pm_kh2_all, pm_kv2, pm_kh2_indep = _p2_plan_pitch_overlap(p2, r2, k2, k1)
                if _pass2_pitch_overlap_blocks(r2, k2, k1, pm_kh2_indep, pm_kv2):
                    continue
                cand_ok2, _wrong_tm2 = _p2_cand_owns_ckey(r2, k2, k1, pm_kh2_indep, pm_kv2)
                if _player_absent_from_match(r2, mid):
                    is_starter_p = (st2 is True and app1[1] is True and (mid, tid) in mt_complete_starters)
                    is_sub_p = (
                        st2 is False and app1[1] is False and (mid, tid) in mt_has_sub
                        and sh > 0 and _p2_distinct_person_proof(r2, k2, k1)
                    )
                    if not (is_starter_p or is_sub_p):
                        continue
                    if cand_ok2:
                        if okey2 is not None and okey2 != k1:
                            affirmative_key_conflicts[(p2, mid)] = (p1, okey2, k1)
                            continue
                        purge_by_pid[p2][(sid, mid)] = (p1, k1, k2, tid, sh, is_sub_p)
                        stamp_by_pid.setdefault(p1, (k1, set()))[1].add((sid, mid))
                else:
                    raw_sh2 = _player_raw_shirt_on_team(r2, mid, tid)
                    if raw_sh2 is not None and raw_sh2 != sh and cand_ok2:
                        shirt_fixes_by_pid[p2][(sid, mid, tid)] = (sh, raw_sh2, p1, k2, k1)
            elif p2_owns and not p1_owns:
                if dry_run and p1 in used_hijack_c:
                    continue
                _pm_kh1_all, pm_kv1, pm_kh1_indep = _p2_plan_pitch_overlap(p1, r1, k1, k2)
                if _pass2_pitch_overlap_blocks(r1, k1, k2, pm_kh1_indep, pm_kv1):
                    continue
                cand_ok1, _wrong_tm1 = _p2_cand_owns_ckey(r1, k1, k2, pm_kh1_indep, pm_kv1)
                if _player_absent_from_match(r1, mid):
                    is_starter_p = (st1 is True and app2[1] is True and (mid, tid) in mt_complete_starters)
                    is_sub_p = (
                        st1 is False and app2[1] is False and (mid, tid) in mt_has_sub
                        and sh > 0 and _p2_distinct_person_proof(r1, k1, k2)
                    )
                    if not (is_starter_p or is_sub_p):
                        continue
                    if cand_ok1:
                        if okey1 is not None and okey1 != k2:
                            affirmative_key_conflicts[(p1, mid)] = (p2, okey1, k2)
                            continue
                        purge_by_pid[p1][(sid, mid)] = (p2, k2, k1, tid, sh, is_sub_p)
                        stamp_by_pid.setdefault(p2, (k2, set()))[1].add((sid, mid))
                else:
                    raw_sh1 = _player_raw_shirt_on_team(r1, mid, tid)
                    if raw_sh1 is not None and raw_sh1 != sh and cand_ok1:
                        shirt_fixes_by_pid[p1][(sid, mid, tid)] = (sh, raw_sh1, p2, k1, k2)

        recheck_pitch_slots.clear()
        p2_plan_ov_cache.clear()

        if dry_run and purge_by_pid:
            for cpid, entries in purge_by_pid.items():
                for _wpid, wkey, _ckey, _tid, _sh, _is_sub in entries.values():
                    w_dob = (bio_by_okey.get(wkey) or {}).get("dob")
                    if w_dob is not None:
                        purged_witness_dobs_by_pid[cpid].add(w_dob)

        summary["contaminated_players_found"] = len(purge_by_pid)
        summary["contaminated_rows_found"] = sum(len(v) for v in purge_by_pid.values())
        for cpid, entries in sorted(purge_by_pid.items(), key=lambda kv: -len(kv[1]))[:30]:
            w_counts = Counter(w for w, _wk, _ck, _tid, _sh, _is_sub in entries.values())
            top_w = w_counts.most_common(1)[0][0]
            summary["sample_contaminated"].append({
                "contaminated_pid": cpid,
                "contaminated_name": recheck_anchors[cpid]["name"],
                "witness_pid": top_w,
                "witness_name": recheck_anchors[top_w]["name"],
                "matches_to_purge": len(entries),
            })

        if not dry_run and affirmative_key_conflicts:
            with conn.transaction():
                with conn.cursor() as cur:
                    for (cpid, mid), (wpid, stored_key, wkey) in sorted(affirmative_key_conflicts.items()):
                        record_review(
                            cur, "player", "opta", f"affirmative_key_conflict:{cpid}:{mid}",
                            recheck_anchors[cpid]["name"] or str(cpid),
                            [cpid, wpid], "AFFIRMATIVE_SOURCE_KEY_CONFLICT",
                            context=f"stored_key={stored_key};witness_key={wkey};mid={mid}",
                        )

        if not dry_run and purge_by_pid:
            verified_stamps_by_pid: dict[int, tuple[str, set[tuple[int, int]]]] = {}
            for cpid, entries in sorted(purge_by_pid.items()):
                sid_mids = sorted(entries.keys())
                mids = [int(m) for _s, m in sid_mids]
                w_pids = [int(entries[(s, m)][0]) for s, m in sid_mids]
                lock_mids = sorted(set(mids))
                lock_pids = sorted({cpid, *w_pids})
                l_mids, l_eds, l_teams, _l_recent, _l_seasons = _collect_local_scopes(lock_pids)

                for attempt in range(2):
                    try:
                        purged_lp_tx = 0
                        mutated_tx = False
                        eff_pids_tx: set[int] = set()
                        eff_mids_tx: set[int] = set()
                        changed_mids_tx: set[int] = set()
                        changed_seasons_tx: set[int] = set()
                        changed_recent_tx: set[tuple[int, int]] = set()
                        changed_pm_tx: set[tuple[int, int, int]] = set()
                        pid_seasons_tx: set[tuple[int, int]] = set()
                        pid_mids_tx: set[tuple[int, int]] = set()
                        verified_active_tx: list[tuple[int, int, int, str]] = []
                        with conn.transaction():
                            with conn.cursor() as cur:
                                # Astra P0-3 + Fable P2: Consistent mutually-conflicting lock order:
                                # sorted core.matches FOR NO KEY UPDATE -> sorted core.players FOR NO KEY UPDATE!
                                cur.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (lock_mids,))
                                live_match_info2: dict[int, tuple[int | None, int | None, set[str]]] = {}
                                for m_id_l, h_id_l, a_id_l, om_key_l in cur.execute(
                                    """SELECT m.id, m.home_team_id, m.away_team_id, pi.provider_key
                                       FROM core.matches m
                                       JOIN core.provider_ids pi
                                         ON pi.entity_type = 'match' AND pi.provider = 'opta'
                                        AND pi.entity_id = m.id AND pi.is_current
                                       WHERE m.id = ANY(%s)""",
                                    (lock_mids,),
                                ).fetchall():
                                    prev_mi2 = live_match_info2.get(int(m_id_l))
                                    if prev_mi2 is None:
                                        live_match_info2[int(m_id_l)] = (h_id_l, a_id_l, {om_key_l})
                                    else:
                                        prev_mi2[2].add(om_key_l)
                                live_players = {
                                    r[0]: r[1]
                                    for r in cur.execute(
                                        "SELECT id, merged_into FROM core.players WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                                        (lock_pids,),
                                    ).fetchall()
                                }
                                if live_players.get(cpid) is not None:
                                    break

                                # Astra P0-3 + R5 P0-2: Re-read live provider bindings, candidate bio anchor,
                                # AND BOTH players' live lineup_players & opta_lineup_details under lock!
                                live_opta_cur: dict[int, set[str]] = defaultdict(set)
                                live_opta_all: dict[int, set[str]] = defaultdict(set)
                                for eid_p, pkey_p, is_cur_p in cur.execute(
                                    "SELECT entity_id, provider_key, is_current FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND entity_id = ANY(%s)",
                                    (lock_pids,),
                                ).fetchall():
                                    live_opta_all[int(eid_p)].add(pkey_p)
                                    if is_cur_p:
                                        live_opta_cur[int(eid_p)].add(pkey_p)
                                live_c_anc = _load_player_anchors(cur, [cpid]).get(cpid)
                                live_c_pitch_slots_all2: list[tuple[int, int, int]] = []
                                live_c_pitch_slots_indep2: list[tuple[int, int, int]] = []
                                if live_c_anc and live_c_anc.get("pitch_keys"):
                                    for rm, rt, rsh, is_indep in cur.execute(
                                        """SELECT lp.match_id, lp.team_id, lp.shirt_number,
                                                  NOT EXISTS (
                                                    SELECT 1 FROM ops.family_provenance fp_o
                                                    WHERE fp_o.match_id = lp.match_id AND fp_o.family = 'lineups' AND fp_o.provider = 'opta'
                                                  ) AS is_indep
                                           FROM core.lineup_players lp
                                           WHERE lp.player_id = %s AND lp.shirt_number > 0 AND lp.season_id >= 2021
                                             AND (
                                               EXISTS (
                                                 SELECT 1 FROM core.provider_ids pi
                                                 WHERE pi.entity_type = 'match' AND pi.provider = 'pitchapi'
                                                   AND pi.entity_id = lp.match_id AND pi.is_current
                                               )
                                               OR EXISTS (
                                                 SELECT 1 FROM ops.family_provenance fp
                                                 WHERE fp.match_id = lp.match_id AND fp.family = 'lineups' AND fp.provider = 'pitchapi'
                                               )
                                             )""",
                                        (cpid,),
                                    ).fetchall():
                                        slot_t = (int(rm), int(rt), int(rsh))
                                        live_c_pitch_slots_all2.append(slot_t)
                                        if is_indep:
                                            live_c_pitch_slots_indep2.append(slot_t)
                                p2_live_ov_cache: dict[tuple[str, str], tuple[int, int, int]] = {}

                                sids_all = [int(s) for s, _m in sid_mids]
                                live_old_rows = {
                                    (int(r[0]), int(r[1]), int(r[2])): (r[3], r[4])
                                    for r in cur.execute(
                                        """SELECT d.season_id, d.match_id, d.player_id, d.team_id, d.opta_player_key
                                           FROM core.opta_lineup_details d
                                           JOIN unnest(%s::smallint[], %s::integer[]) AS u(sid, mid)
                                             ON d.season_id = u.sid AND d.match_id = u.mid
                                           WHERE d.player_id = ANY(%s)""",
                                        (sids_all, mids, lock_pids),
                                    ).fetchall()
                                }
                                live_lp_rows = {
                                    (int(r[0]), int(r[1]), int(r[2])): (r[3], r[4], r[5])
                                    for r in cur.execute(
                                        """SELECT lp.season_id, lp.match_id, lp.player_id, lp.team_id, lp.shirt_number, lp.is_starter
                                           FROM core.lineup_players lp
                                           JOIN unnest(%s::smallint[], %s::integer[]) AS u(sid, mid)
                                             ON lp.season_id = u.sid AND lp.match_id = u.mid
                                           WHERE lp.player_id = ANY(%s)""",
                                        (sids_all, mids, lock_pids),
                                    ).fetchall()
                                }
                                c_live_keys = live_opta_all.get(cpid, set())
                                # Load authoritative live family_provenance INSIDE match lock BEFORE checking sub Guard 5!
                                live_fam_prov, live_pitch_mids = _load_match_family_provenance(cur, lock_mids)
                                active_entries: list[tuple[int, int, int, str]] = []
                                wrong_tm_reviews_tx: set[tuple[int, str, str]] = set()
                                for s, m in sid_mids:
                                    wpid, wkey, ckey, tid, sh, is_sub_planned = entries[(s, m)]
                                    if live_players.get(wpid) is not None:
                                        continue
                                    # Astra R5 P0-1 & P0-2: Verify match Opta key & teams are still live,
                                    # witness STILL holds current wkey, candidate STILL holds current ckey (NOT retired/rebound!),
                                    # candidate bio anchor still valid (incl. PN-76 pm_kh>=3 wrong-TM override), ALL live keys absent!
                                    pm_info2 = mid_to_planned_match.get(int(m))
                                    lmi2 = live_match_info2.get(int(m))
                                    if (
                                        pm_info2 is None or lmi2 is None
                                        or not pm_info2[0].issubset(lmi2[2])
                                        or (lmi2[0], lmi2[1]) != (pm_info2[1], pm_info2[2])
                                        or tid not in (lmi2[0], lmi2[1])
                                    ):
                                        continue
                                    if wkey not in live_opta_cur.get(wpid, ()) or ckey not in live_opta_cur.get(cpid, ()) or not c_live_keys:
                                        continue
                                    if live_c_anc is None:
                                        continue
                                    pm_ov2 = (0, 0, 0)
                                    if live_c_pitch_slots_all2:
                                        ov_k2 = (ckey, wkey)
                                        pm_ov2 = p2_live_ov_cache.get(ov_k2)
                                        if pm_ov2 is None:
                                            l_kh_all, l_kv_all = _count_pitch_match_overlap(live_c_pitch_slots_all2, ckey, wkey)
                                            l_kh_indep = (
                                                _count_pitch_match_overlap(live_c_pitch_slots_indep2, ckey, wkey)[0]
                                                if live_c_pitch_slots_indep2
                                                else 0
                                            )
                                            pm_ov2 = (l_kh_all, l_kv_all, l_kh_indep)
                                            p2_live_ov_cache[ov_k2] = pm_ov2
                                        if _pass2_pitch_overlap_blocks(live_c_anc, ckey, wkey, pm_ov2[2], pm_ov2[1]):
                                            continue
                                    live_cand_ok, live_wrong_tm_w = _p2_cand_owns_ckey(live_c_anc, ckey, wkey, pm_ov2[2], pm_ov2[1])
                                    if not live_cand_ok:
                                        continue
                                    if any(ck not in watched_okeys for ck in c_live_keys):
                                        continue
                                    if any(m in okey_mids.get(ck, ()) for ck in c_live_keys):
                                        continue
                                    w_app = okey_apps.get(wkey, {}).get((m, tid))
                                    if w_app is None or w_app == _CONFLICT_RAW_APP or w_app[0] != sh:
                                        continue
                                    c_old = live_old_rows.get((s, m, cpid))
                                    w_old = live_old_rows.get((s, m, wpid))
                                    c_lp = live_lp_rows.get((s, m, cpid))
                                    w_lp = live_lp_rows.get((s, m, wpid))
                                    if c_old is None or w_old is None or c_lp is None or w_lp is None:
                                        continue
                                    # Astra R4 P0-3: Validate BOTH players' live lineup slots AND opta_lineup_details teams/stamps!
                                    c_tid, c_sh, c_st = c_lp
                                    w_tid, w_sh, w_st = w_lp
                                    c_old_tid, stored_k = c_old
                                    w_old_tid, w_stored_k = w_old
                                    if c_tid != tid or w_tid != tid or c_sh != sh or w_sh != sh:
                                        continue
                                    if c_old_tid != tid or w_old_tid != tid:
                                        continue
                                    # If witness's own stored opta_player_key contradicts wkey, witness is contradicted -> defer!
                                    if w_stored_k is not None and w_stored_k != wkey:
                                        continue
                                    if stored_k is not None and stored_k != wkey:
                                        record_review(
                                            cur, "player", "opta", f"affirmative_key_conflict:{cpid}:{m}",
                                            recheck_anchors[cpid]["name"] or str(cpid),
                                            [cpid, wpid], "AFFIRMATIVE_SOURCE_KEY_CONFLICT",
                                            context=f"stored_key={stored_k};witness_key={wkey};mid={m}",
                                        )
                                        continue
                                    live_is_starter = (
                                        c_st is True and w_st is True and w_app[1] is True and (m, tid) in mt_complete_starters
                                    )
                                    live_is_sub = (
                                        c_st is False and w_st is False and w_app[1] is False
                                        and sh > 0 and (m, tid) in mt_has_sub
                                        and _p2_distinct_person_proof(live_c_anc, ckey, wkey)
                                    )
                                    if not (live_is_starter or live_is_sub):
                                        continue
                                    if live_is_sub and not live_is_starter:
                                        # Guard 5: Sub-contamination strictly requires Opta-owned lineups BEFORE deleting opta_lineup_details!
                                        if not _is_opta_owned(m, "lineups", live_fam_prov, live_pitch_mids):
                                            continue
                                        # Guard 6: Zero independent match_actions / match_events / shots on (s, m, cpid)!
                                        has_sub_act = bool(
                                            cur.execute(
                                                """SELECT EXISTS (
                                                     SELECT 1 FROM core.match_actions WHERE season_id=%s AND match_id=%s AND player_id=%s
                                                   ) OR EXISTS (
                                                     SELECT 1 FROM core.match_events WHERE season_id=%s AND match_id=%s AND (player_id=%s OR related_player_id=%s)
                                                   ) OR EXISTS (
                                                     SELECT 1 FROM core.shots WHERE season_id=%s AND match_id=%s AND (player_id=%s OR keeper_id=%s)
                                                   )""",
                                                (s, m, cpid, s, m, cpid, cpid, s, m, cpid, cpid),
                                            ).fetchone()[0]
                                        )
                                        if has_sub_act:
                                            record_review(
                                                cur, "player", "opta", f"sub_contam_has_actions:{cpid}:{m}",
                                                recheck_anchors[cpid]["name"] or str(cpid),
                                                [cpid, wpid], "SUB_CONTAM_HAS_ACTIONS",
                                                context=f"ckey={ckey};wkey={wkey};mid={m}",
                                            )
                                            continue
                                    if live_wrong_tm_w:
                                        wrong_tm_reviews_tx.add((int(wpid), ckey, wkey))
                                    active_entries.append((int(s), int(m), int(wpid), wkey))

                                if not active_entries:
                                    break

                                for w_rev_pid, c_rev_k, w_rev_k in sorted(wrong_tm_reviews_tx):
                                    record_review(
                                        cur, "player", "transfermarkt", f"wrong_contam_tm:{cpid}:{w_rev_pid}",
                                        (live_c_anc.get("name") or str(cpid)),
                                        [cpid, w_rev_pid], "WRONG_CONTAM_TM_REVIEW",
                                        context=f"ckey={c_rev_k};wkey={w_rev_k};tm_keys={','.join(live_c_anc.get('tm_keys') or ())}",
                                    )

                                verified_active_tx = list(active_entries)
                                active_sids = [x[0] for x in active_entries]
                                active_mids = [x[1] for x in active_entries]
                                active_wkeys = [x[3] for x in active_entries]
                                active_mid_set = sorted(set(active_mids))

                                def _p2_fam(fam: str) -> list[tuple[int, int, int]]:
                                    return [
                                        (s, m, w)
                                        for s, m, w, _wk in active_entries
                                        if _is_opta_owned(m, fam, live_fam_prov, live_pitch_mids)
                                    ]

                                # 1. Opta-native tables: delete on verified active slices (defense-in-depth key check on opta_lineup_details!)
                                res_old = cur.execute(
                                    """DELETE FROM core.opta_lineup_details d
                                       USING unnest(%s::smallint[], %s::integer[], %s::text[]) AS u(sid, mid, wkey)
                                       WHERE d.season_id = u.sid AND d.match_id = u.mid AND d.player_id = %s
                                         AND (d.opta_player_key IS NULL OR d.opta_player_key = u.wkey)""",
                                    (active_sids, active_mids, active_wkeys, cpid),
                                )
                                if (res_old.rowcount or 0) > 0:
                                    mutated_tx = True
                                for otbl in ("opta_player_match_extra", "opta_player_xmetrics", "opta_shot_aggregates"):
                                    res_o = cur.execute(
                                        sql.SQL(
                                            """DELETE FROM core.{t} d
                                               USING unnest(%s::smallint[], %s::integer[]) AS u(sid, mid)
                                               WHERE d.season_id = u.sid AND d.match_id = u.mid AND d.player_id = %s"""
                                        ).format(t=sql.Identifier(otbl)),
                                        (active_sids, active_mids, cpid),
                                    )
                                    if (res_o.rowcount or 0) > 0:
                                        mutated_tx = True

                                # 2. ALL shared per-player tables: STRICTLY gated on locked Opta family ownership AND witness row existence!
                                #    Astra R4 P0-5: track ONLY appearances whose lineup_players / player_match_stats row was ACTUALLY removed!
                                removed_appearance_sm: set[tuple[int, int]] = set()
                                for stbl, fam in (
                                    ("lineup_players", "lineups"),
                                    ("player_match_stats", "player_stats"),
                                    ("player_match_advanced", "advanced_players"),
                                    ("player_physical_match", "player_stats"),
                                    ("player_heatmaps", "heatmaps"),
                                    ("pass_network_nodes", "network"),
                                ):
                                    ft = _p2_fam(fam)
                                    if not ft:
                                        continue
                                    if stbl in ("lineup_players", "player_match_stats"):
                                        del_sm = cur.execute(
                                            sql.SQL(
                                                """DELETE FROM core.{t} d
                                                   USING unnest(%s::smallint[], %s::integer[], %s::integer[]) AS u(sid, mid, wpid)
                                                   WHERE d.season_id = u.sid AND d.match_id = u.mid AND d.player_id = %s
                                                     AND EXISTS (
                                                       SELECT 1 FROM core.{t} w
                                                       WHERE w.season_id = u.sid AND w.match_id = u.mid AND w.player_id = u.wpid
                                                     )
                                                   RETURNING d.season_id, d.match_id"""
                                            ).format(t=sql.Identifier(stbl)),
                                            ([x[0] for x in ft], [x[1] for x in ft], [x[2] for x in ft], cpid),
                                        ).fetchall()
                                        if del_sm:
                                            mutated_tx = True
                                            if stbl == "lineup_players":
                                                purged_lp_tx += len(del_sm)
                                            for ds, dm in del_sm:
                                                removed_appearance_sm.add((int(ds), int(dm)))
                                    else:
                                        res = cur.execute(
                                            sql.SQL(
                                                """DELETE FROM core.{t} d
                                                   USING unnest(%s::smallint[], %s::integer[], %s::integer[]) AS u(sid, mid, wpid)
                                                   WHERE d.season_id = u.sid AND d.match_id = u.mid AND d.player_id = %s
                                                     AND EXISTS (
                                                       SELECT 1 FROM core.{t} w
                                                       WHERE w.season_id = u.sid AND w.match_id = u.mid AND w.player_id = u.wpid
                                                     )"""
                                            ).format(t=sql.Identifier(stbl)),
                                            ([x[0] for x in ft], [x[1] for x in ft], [x[2] for x in ft], cpid),
                                        )
                                        if (res.rowcount or 0) > 0:
                                            mutated_tx = True

                                half_t = _p2_fam("player_halves")
                                if half_t:
                                    res_h = cur.execute(
                                        """DELETE FROM core.player_match_half_stats d
                                           USING unnest(%s::smallint[], %s::integer[], %s::integer[]) AS u(sid, mid, wpid)
                                           WHERE d.season_id = u.sid AND d.match_id = u.mid AND d.player_id = %s
                                             AND EXISTS (
                                               SELECT 1 FROM core.player_match_half_stats w
                                               WHERE w.season_id = u.sid AND w.match_id = u.mid AND w.period = d.period AND w.player_id = u.wpid
                                             )""",
                                        ([x[0] for x in half_t], [x[1] for x in half_t], [x[2] for x in half_t], cpid),
                                    )
                                    if (res_h.rowcount or 0) > 0:
                                        mutated_tx = True

                                net_t = _p2_fam("network")
                                if net_t:
                                    ns, nm, nw = [x[0] for x in net_t], [x[1] for x in net_t], [x[2] for x in net_t]
                                    for col, other_col in (("from_player_id", "to_player_id"), ("to_player_id", "from_player_id")):
                                        res_e = cur.execute(
                                            sql.SQL(
                                                """DELETE FROM core.pass_network_edges d
                                                   USING unnest(%s::smallint[], %s::integer[], %s::integer[]) AS u(sid, mid, wpid)
                                                   WHERE d.season_id = u.sid AND d.match_id = u.mid AND d.{col} = %s
                                                     AND (d.{other} = u.wpid OR EXISTS (
                                                       SELECT 1 FROM core.pass_network_edges w
                                                       WHERE w.season_id = u.sid AND w.match_id = u.mid AND w.{col} = u.wpid AND w.{other} = d.{other}
                                                     ))"""
                                            ).format(col=sql.Identifier(col), other=sql.Identifier(other_col)),
                                            (ns, nm, nw, cpid),
                                        )
                                        if (res_e.rowcount or 0) > 0:
                                            mutated_tx = True

                                # 3. NEVER DELETE match_events / shots / match_actions — REPOINT Opta-owned actors to witness wpid (partition-pruned per season)!
                                ev_tuples = _p2_fam("events")
                                if ev_tuples:
                                    by_ev_s: dict[int, list[tuple[int, int]]] = defaultdict(list)
                                    for s, m, w in ev_tuples:
                                        by_ev_s[s].append((m, w))
                                    for s, mw in sorted(by_ev_s.items()):
                                        r1_ev = cur.execute(
                                            """UPDATE core.match_events e
                                               SET player_id = u.wpid
                                               FROM unnest(%s::integer[], %s::integer[]) AS u(mid, wpid)
                                               WHERE e.season_id = %s AND e.match_id = u.mid AND e.player_id = %s""",
                                            ([x[0] for x in mw], [x[1] for x in mw], s, cpid),
                                        )
                                        r2_ev = cur.execute(
                                            """UPDATE core.match_events e
                                               SET related_player_id = u.wpid
                                               FROM unnest(%s::integer[], %s::integer[]) AS u(mid, wpid)
                                               WHERE e.season_id = %s AND e.match_id = u.mid AND e.related_player_id = %s""",
                                            ([x[0] for x in mw], [x[1] for x in mw], s, cpid),
                                        )
                                        if (r1_ev.rowcount or 0) + (r2_ev.rowcount or 0) > 0:
                                            mutated_tx = True

                                sh_tuples = _p2_fam("shots")
                                if sh_tuples:
                                    by_sh_s: dict[int, list[tuple[int, int]]] = defaultdict(list)
                                    for s, m, w in sh_tuples:
                                        by_sh_s[s].append((m, w))
                                    for s, mw in sorted(by_sh_s.items()):
                                        r1_sh = cur.execute(
                                            """UPDATE core.shots sh
                                               SET player_id = u.wpid
                                               FROM unnest(%s::integer[], %s::integer[]) AS u(mid, wpid)
                                               WHERE sh.season_id = %s AND sh.match_id = u.mid AND sh.player_id = %s""",
                                            ([x[0] for x in mw], [x[1] for x in mw], s, cpid),
                                        )
                                        r2_sh = cur.execute(
                                            """UPDATE core.shots sh
                                               SET keeper_id = u.wpid
                                               FROM unnest(%s::integer[], %s::integer[]) AS u(mid, wpid)
                                               WHERE sh.season_id = %s AND sh.match_id = u.mid AND sh.keeper_id = %s""",
                                            ([x[0] for x in mw], [x[1] for x in mw], s, cpid),
                                        )
                                        if (r1_sh.rowcount or 0) + (r2_sh.rowcount or 0) > 0:
                                            mutated_tx = True

                                act_tuples = [(s, m, w) for s, m, w, _wk in active_entries]
                                if act_tuples:
                                    by_act_s: dict[int, list[tuple[int, int]]] = defaultdict(list)
                                    for s, m, w in act_tuples:
                                        by_act_s[s].append((m, w))
                                    for s, mw in sorted(by_act_s.items()):
                                        r_act = cur.execute(
                                            """UPDATE core.match_actions a
                                               SET player_id = u.wpid
                                               FROM unnest(%s::integer[], %s::integer[]) AS u(mid, wpid)
                                               WHERE a.season_id = %s AND a.match_id = u.mid AND a.player_id = %s""",
                                            ([x[0] for x in mw], [x[1] for x in mw], s, cpid),
                                        )
                                        if (r_act.rowcount or 0) > 0:
                                            mutated_tx = True

                                if mutated_tx:
                                    eff_pids_tx = {cpid, *(x[2] for x in active_entries)}
                                    eff_mids_tx = l_mids | set(active_mid_set)
                                    changed_mids_tx = set(active_mid_set)
                                    changed_seasons_tx = {int(s) for s in active_sids}
                                    changed_recent_tx = {(int(s), int(m)) for s, m, _w, _wk in active_entries if int(s) >= 2025}
                                    # Astra R4 P0-5: Journal grade deletion ONLY for appearances whose lineup_players
                                    # or player_match_stats row was ACTUALLY removed (NEVER surviving PitchAPI rows)!
                                    changed_pm_tx = {(int(s), int(m), cpid) for s, m in removed_appearance_sm}
                                    pid_seasons_tx = {
                                        (p_x, int(s))
                                        for s, _m, w_x, _wk in active_entries
                                        for p_x in (cpid, w_x)
                                    }
                                    pid_mids_tx = {
                                        (p_x, int(m_x))
                                        for _s, m_x, w_x, _wk in active_entries
                                        for p_x in (cpid, w_x)
                                    }
                                    tx_witness_dobs = {
                                        w_dob_v
                                        for _s_v, _m_v, _w_v, wk_v in active_entries
                                        for w_dob_v in ((bio_by_okey.get(wk_v) or {}).get("dob"),)
                                        if w_dob_v is not None
                                    }
                                    _bump_invalidation_tx(cur, pids=eff_pids_tx, mids=eff_mids_tx, eds=l_eds, teams=l_teams, queue_dirty=True)
                                    _record_agg_pending_tx(
                                        cur, f"p2:{cpid}:{uuid.uuid4().hex[:8]}",
                                        pids=eff_pids_tx,
                                        eds=l_eds,
                                        mids=changed_mids_tx,
                                        seasons=changed_seasons_tx,
                                        recent=changed_recent_tx,
                                        changed_pm=changed_pm_tx,
                                        pid_seasons=pid_seasons_tx,
                                        pid_mids=pid_mids_tx,
                                        purged_witness_dobs=({cpid: tx_witness_dobs} if tx_witness_dobs else None),
                                    )

                        if mutated_tx:
                            for s_v, m_v, w_v, wk_v in verified_active_tx:
                                verified_stamps_by_pid.setdefault(w_v, (wk_v, set()))[1].add((s_v, m_v))
                                w_dob_v = (bio_by_okey.get(wk_v) or {}).get("dob")
                                if w_dob_v is not None:
                                    purged_witness_dobs_by_pid[cpid].add(w_dob_v)
                            summary["contaminated_rows_purged"] += purged_lp_tx
                            fact_changed_pids.update(eff_pids_tx)
                            fact_changed_pids_full.update(eff_pids_tx)
                            fact_touched_mids.update(changed_mids_tx)
                            fact_touched_seasons.update(changed_seasons_tx)
                            fact_touched_recent_sid_mids.update(changed_recent_tx)
                            fact_changed_pm.update(changed_pm_tx)
                            fact_changed_pid_seasons.update(pid_seasons_tx)
                            fact_changed_pid_seasons_full.update(pid_seasons_tx)
                            if not l_eds:
                                editionless_full_pid_seasons.update(pid_seasons_tx)
                            for _fp in eff_pids_tx:
                                for _fe in l_eds:
                                    fact_changed_pid_eds_full.add((int(_fp), int(_fe)))
                            fact_changed_pid_mids.update(pid_mids_tx)
                            dirty_eds_all.update(l_eds)
                            dirty_eds_full.update(l_eds)
                        break
                    except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure) as exc:
                        if attempt == 0:
                            time.sleep(0.05)
                            continue
                        _olog("pass2_lock_retry_skipped", cpid=cpid, error=type(exc).__name__)
                        summary["pairs_skipped_on_error"] += 1
                        summary["status"] = "incomplete"
                        break
                    except psycopg.Error as exc:
                        _olog("pass2_pair_error", cpid=cpid, error=type(exc).__name__, detail=str(exc)[:300])
                        summary["pairs_skipped_on_error"] += 1
                        summary["status"] = "incomplete"
                        break

            # Stamp witness opta_player_key ONLY on verified active rows (WHERE opta_player_key IS NULL only!)
            if verified_stamps_by_pid:
                with conn.transaction():
                    for wpid, (wkey, sm_set) in verified_stamps_by_pid.items():
                        for sid, mids in _group_by_season(sorted(sm_set)).items():
                            conn.execute(
                                """UPDATE core.opta_lineup_details
                                   SET opta_player_key = %s
                                   WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s AND opta_player_key IS NULL""",
                                (wkey, sid, mids, wpid),
                            )
            _olog("pass2_decontamination_done", purged=summary["contaminated_rows_purged"], seconds=round(time.monotonic() - t0, 1))

        # Astra P2: Different-shirt correction on Opta-owned lineups (e.g. Aapo #8 -> #22 while witness Niilo owns #8)
        if not dry_run and shirt_fixes_by_pid:
            for cpid, fix_map in sorted(shirt_fixes_by_pid.items()):
                fix_mids = sorted({mid for _s, mid, _t in fix_map})
                fix_pids = sorted({cpid, *(wpid for _o, _n, wpid, _ck, _wk in fix_map.values())})
                for attempt in range(2):
                    try:
                        fixed_cnt_tx = 0
                        fixed_mids_tx: set[int] = set()
                        with conn.transaction():
                            with conn.cursor() as cur:
                                cur.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (fix_mids,))
                                live_m_sh: dict[int, tuple[int | None, int | None, set[str]]] = {}
                                for m_id_s, h_id_s, a_id_s, om_key_s in cur.execute(
                                    """SELECT m.id, m.home_team_id, m.away_team_id, pi.provider_key
                                       FROM core.matches m
                                       JOIN core.provider_ids pi
                                         ON pi.entity_type = 'match' AND pi.provider = 'opta'
                                        AND pi.entity_id = m.id AND pi.is_current
                                       WHERE m.id = ANY(%s)""",
                                    (fix_mids,),
                                ).fetchall():
                                    prev_ms = live_m_sh.get(int(m_id_s))
                                    if prev_ms is None:
                                        live_m_sh[int(m_id_s)] = (h_id_s, a_id_s, {om_key_s})
                                    else:
                                        prev_ms[2].add(om_key_s)
                                live_p = {
                                    r[0]: r[1]
                                    for r in cur.execute(
                                        "SELECT id, merged_into FROM core.players WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                                        (fix_pids,),
                                    ).fetchall()
                                }
                                if live_p.get(cpid) is not None:
                                    break
                                live_cur_sh: dict[int, set[str]] = defaultdict(set)
                                for eid_s, pkey_s in cur.execute(
                                    "SELECT entity_id, provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND is_current AND entity_id = ANY(%s)",
                                    (fix_pids,),
                                ).fetchall():
                                    live_cur_sh[int(eid_s)].add(pkey_s)
                                live_c_anc_sh = _load_player_anchors(cur, [cpid]).get(cpid)
                                live_c_pitch_slots_sh: list[tuple[int, int, int]] = []
                                if live_c_anc_sh and live_c_anc_sh.get("pitch_keys"):
                                    live_c_pitch_slots_sh = [
                                        (int(rm), int(rt), int(rsh))
                                        for rm, rt, rsh in cur.execute(
                                            """SELECT lp.match_id, lp.team_id, lp.shirt_number
                                               FROM core.lineup_players lp
                                               WHERE lp.player_id = %s AND lp.shirt_number > 0 AND lp.season_id >= 2021
                                                 AND (
                                                   EXISTS (
                                                     SELECT 1 FROM core.provider_ids pi
                                                     WHERE pi.entity_type = 'match' AND pi.provider = 'pitchapi'
                                                       AND pi.entity_id = lp.match_id AND pi.is_current
                                                   )
                                                   OR EXISTS (
                                                     SELECT 1 FROM ops.family_provenance fp
                                                     WHERE fp.match_id = lp.match_id AND fp.family = 'lineups' AND fp.provider = 'pitchapi'
                                                   )
                                                 )""",
                                            (cpid,),
                                        ).fetchall()
                                    ]
                                sh_live_ov_cache: dict[tuple[str, str], tuple[int, int]] = {}
                                live_fam_prov, live_pitch = _load_match_family_provenance(cur, fix_mids)
                                for (sid, mid, tid), (old_sh, new_sh, wpid, ckey_s, wkey_s) in sorted(fix_map.items()):
                                    if live_p.get(wpid) is not None:
                                        continue
                                    pm_s = mid_to_planned_match.get(int(mid))
                                    lms = live_m_sh.get(int(mid))
                                    if (
                                        pm_s is None or lms is None
                                        or not pm_s[0].issubset(lms[2])
                                        or (lms[0], lms[1]) != (pm_s[1], pm_s[2])
                                        or tid not in (lms[0], lms[1])
                                    ):
                                        continue
                                    if ckey_s not in live_cur_sh.get(cpid, ()) or wkey_s not in live_cur_sh.get(wpid, ()):
                                        continue
                                    if (
                                        live_c_anc_sh is None
                                        or _anchor_bio_compat(live_c_anc_sh, ckey_s, bio_by_okey) is False
                                        or _has_bio_dob_conflict(live_c_anc_sh, ckey_s, bio_by_okey)
                                    ):
                                        continue
                                    if live_c_pitch_slots_sh:
                                        ov_ks = (ckey_s, wkey_s)
                                        pm_ovs = sh_live_ov_cache.get(ov_ks)
                                        if pm_ovs is None:
                                            pm_ovs = _count_pitch_match_overlap(live_c_pitch_slots_sh, ckey_s, wkey_s)
                                            sh_live_ov_cache[ov_ks] = pm_ovs
                                        if _pass2_pitch_overlap_blocks(live_c_anc_sh, ckey_s, wkey_s, pm_ovs[0], pm_ovs[1]):
                                            continue
                                    if not _is_opta_owned(mid, "lineups", live_fam_prov, live_pitch):
                                        continue
                                    w_still = cur.execute(
                                        """SELECT EXISTS (
                                             SELECT 1 FROM core.lineup_players
                                             WHERE season_id = %s AND match_id = %s AND team_id = %s
                                               AND player_id = %s AND shirt_number = %s
                                           )""",
                                        (sid, mid, tid, wpid, old_sh),
                                    ).fetchone()[0]
                                    if not w_still:
                                        continue
                                    res_sh = cur.execute(
                                        """UPDATE core.lineup_players
                                           SET shirt_number = %s, updated_at = now()
                                           WHERE season_id = %s AND match_id = %s AND team_id = %s
                                             AND player_id = %s AND shirt_number = %s""",
                                        (new_sh, sid, mid, tid, cpid, old_sh),
                                    )
                                    if (res_sh.rowcount or 0) > 0:
                                        fixed_cnt_tx += res_sh.rowcount or 0
                                        fixed_mids_tx.add(mid)
                                if fixed_cnt_tx > 0:
                                    _bump_invalidation_tx(cur, pids={cpid}, mids=fixed_mids_tx, queue_dirty=False)
                        summary["shirts_corrected"] += fixed_cnt_tx
                        break
                    except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure) as exc:
                        if attempt == 0:
                            time.sleep(0.05)
                            continue
                        _olog("pass2_shirt_fix_skipped", cpid=cpid, error=type(exc).__name__)
                        summary["pairs_skipped_on_error"] += 1
                        summary["status"] = "incomplete"
                        break
                    except psycopg.Error as exc:
                        _olog("pass2_shirt_fix_error", cpid=cpid, error=type(exc).__name__, detail=str(exc)[:300])
                        summary["pairs_skipped_on_error"] += 1
                        summary["status"] = "incomplete"
                        break

        recheck_rows.clear()
        recheck_anchors.clear()
        purge_by_pid.clear()
        stamp_by_pid.clear()
        affirmative_key_conflicts.clear()
        shirt_fixes_by_pid.clear()

        # =====================================================================
        # PASS 3 (Sub-case C): DUAL PITCHAPI KEYS (P_vs_PO — e.g. Souček, Guðmundsson,
        # and newly detached Postolachi & Lameira!)
        # Strict bidirectional tie-veto, measured non-NULL slot check, match-wide co-appearance
        # veto (incl. opponents), hard veto on contradictory full names, and PitchAPI preservation!
        # =====================================================================
        if dry_run and projected_detached_c_pids:
            p_vs_po_rows = conn.execute(
                """WITH p_only AS (
                     SELECT pi.entity_id AS pid
                     FROM core.provider_ids pi
                     JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
                     WHERE pi.entity_type = 'player' AND pi.provider = 'pitchapi' AND pi.is_current
                       AND (
                         pi.entity_id = ANY(%s)
                         OR (
                           NOT EXISTS (
                             SELECT 1 FROM core.provider_ids po
                             WHERE po.entity_type = 'player' AND po.entity_id = pi.entity_id AND po.provider = 'opta' AND po.is_current
                           )
                           AND NOT EXISTS (
                             SELECT 1 FROM core.opta_lineup_details o WHERE o.player_id = pi.entity_id
                           )
                         )
                       )
                   ),
                   po_both AS (
                     SELECT pi.entity_id AS pid
                     FROM core.provider_ids pi
                     JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
                     WHERE pi.entity_type = 'player' AND pi.provider = 'pitchapi' AND pi.is_current
                       AND NOT (pi.entity_id = ANY(%s))
                       AND EXISTS (
                         SELECT 1 FROM core.provider_ids po
                         WHERE po.entity_type = 'player' AND po.entity_id = pi.entity_id AND po.provider = 'opta' AND po.is_current
                       )
                   )
                   SELECT lp1.player_id AS p_pid, lp2.player_id AS po_pid,
                          count(*)::int AS same_sh,
                          count(*) FILTER (WHERE lp1.is_starter IS NOT NULL AND lp2.is_starter IS NOT NULL)::int AS measured_slots,
                          count(*) FILTER (WHERE lp1.is_starter IS NOT NULL AND lp2.is_starter IS NOT NULL AND lp1.is_starter = lp2.is_starter)::int AS slot_eq
                   FROM p_only p1
                   JOIN core.lineup_players lp1 ON lp1.player_id = p1.pid AND lp1.shirt_number > 0 AND lp1.season_id >= 2021
                   JOIN core.lineup_players lp2
                     ON lp2.season_id = lp1.season_id AND lp2.match_id = lp1.match_id
                    AND lp2.team_id = lp1.team_id AND lp2.shirt_number = lp1.shirt_number
                    AND lp2.player_id <> lp1.player_id
                   JOIN po_both p2 ON p2.pid = lp2.player_id
                   GROUP BY 1, 2
                   HAVING count(*) >= 3
                   ORDER BY 3 DESC, 1, 2""",
                (projected_detached_c_pids, projected_detached_c_pids),
            ).fetchall()
        else:
            p_vs_po_rows = conn.execute(
                """WITH p_only AS (
                     SELECT pi.entity_id AS pid
                     FROM core.provider_ids pi
                     JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
                     WHERE pi.entity_type = 'player' AND pi.provider = 'pitchapi' AND pi.is_current
                       AND NOT EXISTS (
                         SELECT 1 FROM core.provider_ids po
                         WHERE po.entity_type = 'player' AND po.entity_id = pi.entity_id AND po.provider = 'opta' AND po.is_current
                       )
                       AND NOT EXISTS (
                         SELECT 1 FROM core.opta_lineup_details o WHERE o.player_id = pi.entity_id
                       )
                   ),
                   po_both AS (
                     SELECT pi.entity_id AS pid
                     FROM core.provider_ids pi
                     JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
                     WHERE pi.entity_type = 'player' AND pi.provider = 'pitchapi' AND pi.is_current
                       AND EXISTS (
                         SELECT 1 FROM core.provider_ids po
                         WHERE po.entity_type = 'player' AND po.entity_id = pi.entity_id AND po.provider = 'opta' AND po.is_current
                       )
                   )
                   SELECT lp1.player_id AS p_pid, lp2.player_id AS po_pid,
                          count(*)::int AS same_sh,
                          count(*) FILTER (WHERE lp1.is_starter IS NOT NULL AND lp2.is_starter IS NOT NULL)::int AS measured_slots,
                          count(*) FILTER (WHERE lp1.is_starter IS NOT NULL AND lp2.is_starter IS NOT NULL AND lp1.is_starter = lp2.is_starter)::int AS slot_eq
                   FROM p_only p1
                   JOIN core.lineup_players lp1 ON lp1.player_id = p1.pid AND lp1.shirt_number > 0 AND lp1.season_id >= 2021
                   JOIN core.lineup_players lp2
                     ON lp2.season_id = lp1.season_id AND lp2.match_id = lp1.match_id
                    AND lp2.team_id = lp1.team_id AND lp2.shirt_number = lp1.shirt_number
                    AND lp2.player_id <> lp1.player_id
                   JOIN po_both p2 ON p2.pid = lp2.player_id
                   GROUP BY 1, 2
                   HAVING count(*) >= 3
                   ORDER BY 3 DESC, 1, 2"""
            ).fetchall()

        if p_vs_po_rows:
            c3_pids = sorted({pid for a, b, _s, _m, _q in p_vs_po_rows for pid in (a, b)})
            c3_anchors = _load_player_anchors(conn, c3_pids)
            if dry_run and projected_restored_names:
                for p_det, r_name in projected_restored_names.items():
                    if p_det in c3_anchors:
                        c3_anchors[p_det]["name"] = r_name
            # Match-wide co-appearance veto: opponents on different teams OR teammates wearing different positive shirts!
            diff_coapp_pairs: set[tuple[int, int]] = set()
            lp_counts: dict[int, int] = dict(
                conn.execute(
                    "SELECT player_id, count(*)::int FROM core.lineup_players WHERE player_id = ANY(%s) GROUP BY 1",
                    (c3_pids,),
                ).fetchall()
            )
            for p_a, p_b in conn.execute(
                """SELECT DISTINCT a.player_id, b.player_id
                   FROM core.lineup_players a
                   JOIN core.lineup_players b
                     ON a.season_id = b.season_id AND a.match_id = b.match_id AND a.player_id <> b.player_id
                   WHERE a.player_id = ANY(%s) AND b.player_id = ANY(%s)
                     AND (
                       a.team_id IS DISTINCT FROM b.team_id
                       OR (a.shirt_number > 0 AND b.shirt_number > 0 AND a.shirt_number <> b.shirt_number)
                     )""",
                (c3_pids, c3_pids),
            ).fetchall():
                diff_coapp_pairs.add((p_a, p_b))
                diff_coapp_pairs.add((p_b, p_a))

            def _pass3_same_reep(db, ra: dict, rb: dict) -> bool:
                if reep_index is None:
                    return False
                po_okey = rb.get("opta_key")
                if not po_okey or not ra.get("tm_keys"):
                    return False
                _reep_id, tm_k, err = reep_index.resolve_1to1_detailed("player", "opta", po_okey, "transfermarkt")
                if err is not None or not tm_k or tm_k not in ra["tm_keys"]:
                    return False
                from .reep import verify_reep_player_pair_guards

                ok_g, _rid_g, _reason_g = verify_reep_player_pair_guards(
                    db,
                    reep_index,
                    opta_key=po_okey,
                    entity_id=int(ra["id"]),
                    tm_key=str(tm_k),
                    opta_entity_id=int(rb["id"]),
                    corroborated=True,
                    require_ledger=False,
                )
                return bool(ok_g)

            def _pass3_pair_eligible(
                db, ra: dict, rb: dict, same_sh: int, measured_slots: int, slot_eq: int, has_diff_coapp: bool
            ) -> tuple[bool, bool, list[str]]:
                """Return `(eligible, detach_po_wrong_tm, stale_pa_to_drop)` for Pass 3 P+PO dual-PitchAPI merge (PN-51..53 / PN-76)."""
                if has_diff_coapp or same_sh < 3 or measured_slots < 3 or (slot_eq / measured_slots) < 0.85:
                    return False, False, []
                if not _countries_compatible_safe(ra["cc"], rb["cc"]):
                    return False, False, []
                if _has_internal_anchor_conflict(ra):
                    return False, False, []
                po_okey = rb.get("opta_key") or ""
                raw_bio_po = bio_by_okey.get(po_okey) if po_okey else None
                same_reep_p3 = _pass3_same_reep(db, ra, rb)

                # Normal path (zero internal conflict on rb)
                if not _has_internal_anchor_conflict(rb, raw_bio_po):
                    bio_po: dict = {}
                    po_compat_ok = True
                    if po_okey and po_okey in bio_by_okey:
                        po_compat = _anchor_bio_compat(rb, po_okey, bio_by_okey, allow_mononym_disp=same_reep_p3)
                        if po_compat is False:
                            po_compat_ok = False
                        elif po_compat is True:
                            bio_po = bio_by_okey[po_okey]
                    if po_compat_ok:
                        raw_po_names = _bio_match_names(raw_bio_po, allow_mononym_disp=same_reep_p3) if raw_bio_po else []
                        ra_all_n = [ra["name"], ra["tm_name"], *(ra["pa_names"] or [])]
                        rb_all_n = [rb["name"], rb["tm_name"], *(rb["pa_names"] or []), bio_po.get("full_name"), bio_po.get("player_name")]
                        strong_a_b = _has_strong_name_pair(ra_all_n, rb_all_n)
                        strong_a_bio = _has_strong_name_pair(ra_all_n, raw_po_names)
                        strong_b_bio = _has_strong_name_pair([rb["name"], rb["tm_name"], *(rb["pa_names"] or [])], raw_po_names)
                        raw_dob_ok = True
                        if raw_bio_po is not None and raw_bio_po.get("dob") is not None:
                            raw_po_dob = raw_bio_po["dob"]
                            for d_val, is_strong in (
                                (rb["dob"], strong_b_bio),
                                (rb["tm_dob"], strong_b_bio),
                                (ra["dob"], strong_a_bio),
                                (ra["tm_dob"], strong_a_bio),
                            ):
                                if d_val is not None and not _dobs_compatible(d_val, raw_po_dob, strong_name=is_strong):
                                    raw_dob_ok = False
                                    break
                        dobs_a = [d for d in (ra["dob"], ra["tm_dob"]) if d is not None]
                        dobs_b = [d for d in (rb["dob"], rb["tm_dob"], bio_po.get("dob")) if d is not None]
                        dobs_pair_ok = not any(not _dobs_compatible(da, db_v, strong_name=strong_a_b) for da in dobs_a for db_v in dobs_b)
                        if raw_dob_ok and dobs_pair_ok:
                            if _sources_full_names_compatible(ra, rb, None, bio_po or None):
                                full_a = _reliable_full_names([ra["tm_name"], *(ra["pa_names"] or []), ra["name"]])
                                full_b = _reliable_full_names([rb["tm_name"], bio_po.get("full_name"), bio_po.get("player_name"), *(rb["pa_names"] or []), rb["name"]])
                                full_ok = True
                                if full_a and full_b:
                                    if not any(_names_match_strict(fa, fb) for fa in full_a for fb in full_b):
                                        full_ok = False
                                    if full_ok and ra["tm_name"]:
                                        bio_match_b = _bio_match_names(bio_po, allow_mononym_disp=same_reep_p3)
                                        if bio_match_b and not any(_names_match_strict(ra["tm_name"], bn) for bn in bio_match_b):
                                            full_ok = False
                                names_a = [n for n in (ra["name"], ra["tm_name"], *(ra["pa_names"] or [])) if n]
                                names_b = [n for n in (rb["name"], rb["tm_name"], *(rb["pa_names"] or []), bio_po.get("full_name"), bio_po.get("player_name")) if n]
                                if full_ok and any(_names_match_strict(na, nb) for na in names_a for nb in names_b):
                                    # P1-3: Even on the normal path, if rb holds a single extra contradictory PitchAPI
                                    # alias alongside a good alias (e.g. 'Mariano Moreno' next to 'Matías Moreno'),
                                    # drop that stale alias before _merge_player_full so it is never published!
                                    stale_pa_norm: list[str] = []
                                    if raw_bio_po is not None and rb.get("pa_names"):
                                        bn_chk = _bio_match_names(raw_bio_po, allow_mononym_disp=True)
                                        rb_pa_l = [n for n in rb["pa_names"] if n]
                                        good_p = [pn for pn in rb_pa_l if any(_names_match_strict(pn, bn) for bn in bn_chk)]
                                        bad_p = [
                                            pn for pn in rb_pa_l
                                            if pn not in good_p and not any(_names_match_strict(pn, na) for na in names_a)
                                        ]
                                        if good_p and len(bad_p) == 1:
                                            stale_pa_norm = bad_p
                                    return True, False, stale_pa_norm
                            # PN-76 (Aziz Mohammed): Order-insensitive multi-token subset match ONLY at same_sh >= 10, slot_eq >= 95%, zero DOB/country conflict!
                            if same_sh >= 10 and measured_slots >= 10 and (slot_eq / measured_slots) >= 0.95:
                                names_a = [n for n in (ra["name"], ra["tm_name"], *(ra["pa_names"] or [])) if n]
                                names_b = [n for n in (rb["name"], rb["tm_name"], *(rb["pa_names"] or []), (raw_bio_po or {}).get("full_name"), (raw_bio_po or {}).get("player_name")) if n]
                                if any(_tokens_subset_match(na, nb) for na in names_a for nb in names_b):
                                    return True, False, []

                # PN-76 Bucket 4E High-Confidence Override (same_sh >= 10, slot_eq >= 90%, zero diff co-app):
                # Allow merging when `ra` + `raw_bio_po` + `rb`'s core/PA name ALL agree cleanly (zero DOB conflict)
                # despite: (i) ONE stale extra `pa_name` on `rb` (e.g. Matías Moreno + 'Mariano Moreno'), OR
                # (ii) a wrong `tm_key` stuck on `rb` (e.g. Tchanturishvili holding 'Vaclav Prochazka' -> detach wrong TM!).
                if same_sh >= 10 and measured_slots >= 10 and (slot_eq / measured_slots) >= 0.90 and raw_bio_po is not None:
                    bio_po_names = _bio_match_names(raw_bio_po, allow_mononym_disp=True)
                    raw_po_dob = raw_bio_po.get("dob")
                    ra_dobs = [d for d in (ra["dob"], ra["tm_dob"]) if d is not None]
                    ra_names = [n for n in (ra["name"], ra["tm_name"], *(ra["pa_names"] or [])) if n]
                    ra_matches_bio = bool(bio_po_names and any(_names_match_strict(na, bn) for na in ra_names for bn in bio_po_names))
                    rb_core_matches_bio = bool(rb["name"] and bio_po_names and any(_names_match_strict(rb["name"], bn) for bn in bio_po_names))
                    ra_matches_rb_core = bool(rb["name"] and any(_names_match_strict(na, rb["name"]) for na in ra_names))
                    strong_ra_bio = _has_strong_name_pair(ra_names, bio_po_names)
                    strong_rb_bio = _has_strong_name_pair([rb["name"]], bio_po_names)
                    strong_ra_rb = _has_strong_name_pair(ra_names, [rb["name"]])
                    if raw_po_dob is not None:
                        if any(not _dobs_compatible(d, raw_po_dob, strong_name=strong_ra_bio) for d in ra_dobs):
                            return False, False, []
                        if rb["dob"] is not None and not _dobs_compatible(rb["dob"], raw_po_dob, strong_name=strong_rb_bio):
                            return False, False, []
                    if rb["dob"] is not None and any(not _dobs_compatible(d, rb["dob"], strong_name=strong_ra_rb) for d in ra_dobs):
                        return False, False, []
                    if ra_matches_bio and rb_core_matches_bio and ra_matches_rb_core:
                        # Sub-case (i): Single stale extra pa_name on rb (e.g. 'Mariano Moreno')
                        strong_rbtm_bio = _has_strong_name_pair([rb.get("tm_name")], bio_po_names)
                        strong_rbtm_ra = _has_strong_name_pair([rb.get("tm_name")], ra_names)
                        rb_tm_ok = (
                            (not rb["tm_name"] or any(_names_match_strict(rb["tm_name"], bn) for bn in bio_po_names))
                            and (rb["tm_dob"] is None or raw_po_dob is None or _dobs_compatible(rb["tm_dob"], raw_po_dob, strong_name=strong_rbtm_bio))
                            and (rb["tm_dob"] is None or not ra_dobs or all(_dobs_compatible(rb["tm_dob"], d, strong_name=strong_rbtm_ra) for d in ra_dobs))
                        )
                        if rb_tm_ok:
                            rb_pa_list = [n for n in (rb.get("pa_names") or []) if n]
                            good_pa = [pn for pn in rb_pa_list if any(_names_match_strict(pn, bn) for bn in bio_po_names)]
                            bad_pa = [pn for pn in rb_pa_list if pn not in good_pa]
                            if good_pa and len(bad_pa) == 1:
                                clean_rb = {**rb, "pa_names": good_pa}
                                if not _has_internal_anchor_conflict(clean_rb, raw_bio_po) and _sources_full_names_compatible(ra, clean_rb, None, raw_bio_po):
                                    return True, False, bad_pa
                        # Sub-case (ii): Wrong TM link stuck on rb (e.g. Tchanturishvili holding Vaclav Prochazka)
                        if rb.get("tm_keys"):
                            rb_no_tm = {**rb, "tm_keys": [], "tm_name": None, "tm_dob": None}
                            tm_contradicts = (
                                (rb.get("tm_name") and not any(_names_match_strict(rb["tm_name"], bn) for bn in bio_po_names))
                                or (rb.get("tm_dob") is not None and raw_po_dob is not None and not _dobs_compatible(rb["tm_dob"], raw_po_dob, strong_name=strong_rbtm_bio))
                            )
                            if (
                                tm_contradicts
                                and not _has_internal_anchor_conflict(rb_no_tm, raw_bio_po)
                                and _sources_full_names_compatible(ra, rb_no_tm, None, raw_bio_po)
                                and _anchor_bio_compat(rb_no_tm, po_okey, bio_by_okey, allow_mononym_disp=True) is True
                            ):
                                return True, True, []

                return False, False, []

            # Build strict bidirectional unique-best 1-to-1 candidates (TIES ARE VETOED!)
            cands_for_p: dict[int, list[tuple[int, int]]] = defaultdict(list)
            cands_for_po: dict[int, list[tuple[int, int]]] = defaultdict(list)
            valid_c3: dict[tuple[int, int], tuple[int, int, bool, list[str]]] = {}

            for p_pid, po_pid, same_sh, measured_slots, slot_eq in p_vs_po_rows:
                ra = c3_anchors.get(p_pid)
                rb = c3_anchors.get(po_pid)
                if not ra or not rb:
                    continue
                ok_p3, detach_tm_p3, stale_pa_p3 = _pass3_pair_eligible(conn, ra, rb, same_sh, measured_slots, slot_eq, (p_pid, po_pid) in diff_coapp_pairs)
                if not ok_p3:
                    continue
                valid_c3[(p_pid, po_pid)] = (same_sh, slot_eq, detach_tm_p3, stale_pa_p3)
                cands_for_p[p_pid].append((same_sh, po_pid))
                cands_for_po[po_pid].append((same_sh, p_pid))

            def _unique_top(cands: list[tuple[int, int]]) -> int | None:
                if not cands:
                    return None
                cands_s = sorted(cands, key=lambda x: (-x[0], x[1]))
                if len(cands_s) > 1 and cands_s[0][0] == cands_s[1][0]:
                    return None
                return cands_s[0][1]

            best_p = {p: _unique_top(cs) for p, cs in cands_for_p.items()}
            best_po = {po: _unique_top(cs) for po, cs in cands_for_po.items()}

            dual_pitch_plans: list[dict] = []
            for (p_pid, po_pid), (same_sh, slot_eq, detach_tm_p3, _stale_pa_p3) in sorted(valid_c3.items(), key=lambda kv: (-kv[1][0], kv[0])):
                if best_p.get(p_pid) != po_pid or best_po.get(po_pid) != p_pid:
                    continue
                ra, rb = c3_anchors[p_pid], c3_anchors[po_pid]

                def _surv_rank(rec, ignore_tm: bool = False):
                    has_ext = bool(rec["wd_keys"]) if ignore_tm else bool(rec["tm_keys"] or rec["wd_keys"])
                    return (
                        1 if has_ext else 0,
                        1 if not _is_abbreviated_player_name(rec["name"]) else 0,
                        lp_counts.get(rec["id"], 0),
                        -rec["id"],
                    )

                survivor, loser = (ra, rb) if _surv_rank(ra) >= _surv_rank(rb, ignore_tm=detach_tm_p3) else (rb, ra)
                dual_pitch_plans.append({
                    "p_pid": p_pid,
                    "po_pid": po_pid,
                    "loser_pid": loser["id"],
                    "survivor_pid": survivor["id"],
                    "loser_name": loser["name"],
                    "survivor_name": survivor["name"],
                    "same_sh": same_sh,
                    "slot_eq": slot_eq,
                    "opta_key": rb["opta_key"],
                    "prefer_dup_pitch": (loser["id"] == p_pid),
                    "detach_po_wrong_tm": detach_tm_p3,
                })

            summary["dual_pitchapi_found"] = len(dual_pitch_plans)
            summary["sample_dual_pitchapi"] = dual_pitch_plans[:30]

            if not dry_run:
                # Record ambiguous ties for review!
                for po_pid, cs in sorted(cands_for_po.items()):
                    if best_po.get(po_pid) is None and len(cs) >= 2:
                        top_sc = max(x[0] for x in cs)
                        tied = sorted(x[1] for x in cs if x[0] == top_sc)
                        record_review(
                            conn, "player", "pitchapi", f"dual_pa_tie:{po_pid}",
                            c3_anchors[po_pid]["name"] or str(po_pid),
                            [po_pid, *tied], "AMBIGUOUS_DUAL_PITCHAPI",
                        )
                for plan in dual_pitch_plans:
                    p_pid = plan["p_pid"]
                    po_pid = plan["po_pid"]
                    l_pid = plan["loser_pid"]
                    s_pid = plan["survivor_pid"]
                    l_mids, l_eds, l_teams, _l_recent, _l_seasons = _collect_local_scopes([l_pid, s_pid])
                    lock_mids = sorted(l_mids)
                    lock_ids = sorted((l_pid, s_pid))
                    for attempt in range(2):
                        try:
                            merged_tx = False
                            changed_mids_tx: set[int] = set()
                            changed_seasons_tx: set[int] = set()
                            changed_recent_tx: set[tuple[int, int]] = set()
                            pid_seasons_tx: set[tuple[int, int]] = set()
                            pid_mids_tx: set[tuple[int, int]] = set()
                            with conn.transaction():
                                with conn.cursor() as cur:
                                    if lock_mids:
                                        cur.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (lock_mids,))
                                    live = {
                                        r[0]: r[1]
                                        for r in cur.execute(
                                            "SELECT id, merged_into FROM core.players WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                                            (lock_ids,),
                                        ).fetchall()
                                    }
                                    if live.get(l_pid) is None and live.get(s_pid) is None:
                                        # Astra P0-5: Revalidate live identities, bindings, & qualifying appearances under FOR UPDATE!
                                        live_anc = _load_player_anchors(cur, [p_pid, po_pid])
                                        l_ra = live_anc.get(p_pid)
                                        l_rb = live_anc.get(po_pid)
                                        p_has_old = bool(
                                            cur.execute(
                                                "SELECT EXISTS (SELECT 1 FROM core.opta_lineup_details WHERE player_id = %s)",
                                                (p_pid,),
                                            ).fetchone()[0]
                                        )
                                        still_valid = (
                                            l_ra is not None and l_rb is not None
                                            and l_ra["merged_into"] is None and l_rb["merged_into"] is None
                                            and bool(l_ra["pitch_keys"]) and not l_ra["opta_key"] and not p_has_old
                                            and bool(l_rb["pitch_keys"]) and l_rb["opta_key"] == plan["opta_key"]
                                        )
                                        if still_valid:
                                            live_same, live_meas, live_eq = cur.execute(
                                                """SELECT count(*)::int,
                                                          count(*) FILTER (WHERE a.is_starter IS NOT NULL AND b.is_starter IS NOT NULL)::int,
                                                          count(*) FILTER (WHERE a.is_starter IS NOT NULL AND b.is_starter IS NOT NULL AND a.is_starter = b.is_starter)::int
                                                   FROM core.lineup_players a
                                                   JOIN core.lineup_players b
                                                     ON b.season_id = a.season_id AND b.match_id = a.match_id
                                                    AND b.team_id = a.team_id AND b.shirt_number = a.shirt_number
                                                   WHERE a.player_id = %s AND b.player_id = %s
                                                     AND a.shirt_number > 0 AND a.season_id >= 2021""",
                                                (p_pid, po_pid),
                                            ).fetchone()
                                            live_diff = bool(
                                                cur.execute(
                                                    """SELECT EXISTS (
                                                         SELECT 1
                                                         FROM core.lineup_players a
                                                         JOIN core.lineup_players b
                                                           ON a.season_id = b.season_id AND a.match_id = b.match_id
                                                         WHERE a.player_id = %s AND b.player_id = %s
                                                           AND (
                                                             a.team_id IS DISTINCT FROM b.team_id
                                                             OR (a.shirt_number > 0 AND b.shirt_number > 0 AND a.shirt_number <> b.shirt_number)
                                                           )
                                                       )""",
                                                    (p_pid, po_pid),
                                                ).fetchone()[0]
                                            )
                                            still_valid, live_detach_tm, live_stale_pa = _pass3_pair_eligible(cur, l_ra, l_rb, live_same, live_meas, live_eq, live_diff)
                                        else:
                                            live_detach_tm = False
                                            live_stale_pa = []
                                        # PN-69: Confirmed same-player Pass 3 merge no longer defers on conflicting
                                        # first_z grades; survivor s_pid's published first_z wins in Pass 6!
                                        if still_valid:
                                            if live_stale_pa:
                                                # P1-3: Delete the single stale PitchAPI alias (e.g. 'Mariano Moreno') BEFORE merge
                                                # so _merge_player_full does not publish it onto the survivor!
                                                cur.execute(
                                                    """DELETE FROM core.entity_names
                                                       WHERE entity_type = 'player' AND entity_id = %s
                                                         AND source = 'pitchapi' AND name = ANY(%s)""",
                                                    (po_pid, live_stale_pa),
                                                )
                                            if live_detach_tm and l_rb.get("tm_keys"):
                                                cur.execute(
                                                    """UPDATE core.provider_ids
                                                       SET is_current = false, updated_at = now()
                                                       WHERE entity_type = 'player' AND provider = 'transfermarkt'
                                                         AND entity_id = %s AND is_current""",
                                                    (po_pid,),
                                                )
                                                from .reep import rebind_reep_link_key

                                                for tmk_p3 in l_rb["tm_keys"]:
                                                    rebind_reep_link_key(
                                                        cur, "player", "transfermarkt", str(tmk_p3), po_pid,
                                                        is_current=False, reason="dual_pitch_wrong_tm_detached",
                                                    )
                                                _cleanup_wrong_homonym_tm_history_tx(
                                                    cur, po_pid, None, list(l_rb["tm_keys"]), move_to_target=False,
                                                )
                                                record_review(
                                                    cur, "player", "transfermarkt", f"pass3_wrong_tm:{po_pid}:{p_pid}",
                                                    l_rb["name"] or str(po_pid), [p_pid, po_pid], "PASS3_WRONG_TM_DETACHED",
                                                    context=f"tm_keys={','.join(l_rb['tm_keys'])};tm_name={l_rb.get('tm_name')};opta_key={l_rb.get('opta_key')}",
                                                )
                                            dup_by_s = _merge_player_full(
                                                cur, l_pid, s_pid, other_core_ops_fks,
                                                prefer_dup_opta=(not plan["prefer_dup_pitch"]),
                                                pitch_side=("dup" if plan["prefer_dup_pitch"] else "canon"),
                                            )
                                            for s_d, ms_d in (dup_by_s or {}).items():
                                                changed_seasons_tx.add(int(s_d))
                                                for m_d in ms_d:
                                                    changed_mids_tx.add(int(m_d))
                                                    if int(s_d) >= 2025:
                                                        changed_recent_tx.add((int(s_d), int(m_d)))
                                            for s_c in changed_seasons_tx:
                                                pid_seasons_tx.add((l_pid, s_c))
                                                pid_seasons_tx.add((s_pid, s_c))
                                            for m_c in changed_mids_tx:
                                                pid_mids_tx.add((l_pid, int(m_c)))
                                                pid_mids_tx.add((s_pid, int(m_c)))
                                            cur_sname = cur.execute("SELECT name FROM core.players WHERE id = %s", (s_pid,)).fetchone()[0]
                                            clean_sname = _strip_invisible_chars(cur_sname)
                                            if clean_sname and clean_sname != cur_sname:
                                                cur.execute("UPDATE core.players SET name = %s, updated_at = now() WHERE id = %s", (clean_sname, s_pid))
                                            _bump_invalidation_tx(cur, pids={l_pid, s_pid}, mids=l_mids | changed_mids_tx, eds=l_eds, teams=l_teams, queue_dirty=True)
                                            _record_agg_pending_tx(
                                                cur, f"p3:{l_pid}:{s_pid}:{uuid.uuid4().hex[:8]}",
                                                pids={l_pid, s_pid},
                                                eds=l_eds,
                                                mids=changed_mids_tx,
                                                seasons=changed_seasons_tx,
                                                recent=changed_recent_tx,
                                                pid_seasons=pid_seasons_tx,
                                                pid_mids=pid_mids_tx,
                                            )
                                            merged_tx = True
                            if merged_tx:
                                all_merged_pairs.append((l_pid, s_pid))
                                summary["dual_pitchapi_merged"] += 1
                                fact_changed_pids.update((l_pid, s_pid))
                                fact_changed_pids_full.update((l_pid, s_pid))
                                fact_touched_mids.update(changed_mids_tx)
                                fact_touched_seasons.update(changed_seasons_tx)
                                fact_touched_recent_sid_mids.update(changed_recent_tx)
                                fact_changed_pid_seasons.update(pid_seasons_tx)
                                fact_changed_pid_seasons_full.update(pid_seasons_tx)
                                if not l_eds:
                                    editionless_full_pid_seasons.update(pid_seasons_tx)
                                for _fp in (l_pid, s_pid):
                                    for _fe in l_eds:
                                        fact_changed_pid_eds_full.add((int(_fp), int(_fe)))
                                fact_changed_pid_mids.update(pid_mids_tx)
                                dirty_eds_all.update(l_eds)
                                dirty_eds_full.update(l_eds)
                            break
                        except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure) as exc:
                            if attempt == 0:
                                time.sleep(0.05)
                                continue
                            _olog("pass3_lock_retry_skipped", loser=l_pid, survivor=s_pid, error=type(exc).__name__)
                            summary["pairs_skipped_on_error"] += 1
                            summary["status"] = "incomplete"
                            break
                        except psycopg.Error as exc:
                            _olog("pass3_pair_error", loser=l_pid, survivor=s_pid, error=type(exc).__name__, detail=str(exc)[:300])
                            summary["pairs_skipped_on_error"] += 1
                            summary["status"] = "incomplete"
                            break
                _olog("pass3_dual_pitchapi_done", merged=summary["dual_pitchapi_merged"], seconds=round(time.monotonic() - t0, 1))
            c3_anchors.clear()
            diff_coapp_pairs.clear()

        # =====================================================================
        # PASS 4 (Sub-case G): GENUINE UN-HIJACKED DUAL-OPTA ALIASES (O_vs_PO,
        # NEVER co-listed in raw parquet, BOTH bios present & >=1 raw appearance,
        # measured slots >= 3 with >= 85% agreement, corroborated DOB, zero co-appearance, unique best!)
        # =====================================================================
        g_rows = conn.execute(
            """WITH o_only AS (
                 SELECT pi.entity_id AS pid
                 FROM core.provider_ids pi
                 JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
                 WHERE pi.entity_type = 'player' AND pi.provider = 'opta' AND pi.is_current
                   AND NOT EXISTS (
                     SELECT 1 FROM core.provider_ids pa
                     WHERE pa.entity_type = 'player' AND pa.entity_id = pi.entity_id AND pa.provider = 'pitchapi' AND pa.is_current
                   )
               ),
               po_both AS (
                 SELECT pi.entity_id AS pid
                 FROM core.provider_ids pi
                 JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
                 WHERE pi.entity_type = 'player' AND pi.provider = 'pitchapi' AND pi.is_current
                   AND EXISTS (
                     SELECT 1 FROM core.provider_ids po
                     WHERE po.entity_type = 'player' AND po.entity_id = pi.entity_id AND po.provider = 'opta' AND po.is_current
                   )
               )
               SELECT lp1.player_id AS o_pid, lp2.player_id AS po_pid,
                      count(*)::int AS same_sh,
                      count(*) FILTER (WHERE lp1.is_starter IS NOT NULL AND lp2.is_starter IS NOT NULL)::int AS measured_slots,
                      count(*) FILTER (WHERE lp1.is_starter IS NOT NULL AND lp2.is_starter IS NOT NULL AND lp1.is_starter = lp2.is_starter)::int AS slot_eq
               FROM o_only o
               JOIN core.lineup_players lp1 ON lp1.player_id = o.pid AND lp1.shirt_number > 0 AND lp1.season_id >= 2021
               JOIN core.lineup_players lp2
                 ON lp2.season_id = lp1.season_id AND lp2.match_id = lp1.match_id
                AND lp2.team_id = lp1.team_id AND lp2.shirt_number = lp1.shirt_number
                AND lp2.player_id <> lp1.player_id
               JOIN po_both po ON po.pid = lp2.player_id
               GROUP BY 1, 2
               HAVING count(*) >= 3
               ORDER BY 3 DESC, 1, 2"""
        ).fetchall()

        if g_rows:
            g_pids = sorted({pid for a, b, _s, _m, _q in g_rows for pid in (a, b)})
            g_anchors = _load_player_anchors(conn, g_pids)
            # Ensure EVERY candidate Opta key is in watched_okeys so raw_colisted_okeys & okey_apps are 100% blind-spot-free (Fable P1 #10)!
            missing_g_okeys = {k for r in g_anchors.values() for k in r.get("all_opta_keys", ())} - watched_okeys
            if missing_g_okeys:
                watched_okeys |= missing_g_okeys
                attested_mids, okey_apps, raw_colisted_okeys, mt_has_sub, mt_complete_starters = _scan_opta_lineups_verified(
                    Path(opta_lineups_path), current_opta_matches, opta_teams, watched_okeys, return_starter_coverage=True,
                )

            g_diff: set[tuple[int, int]] = set()
            for a, b in conn.execute(
                """SELECT DISTINCT a.player_id, b.player_id
                   FROM core.lineup_players a
                   JOIN core.lineup_players b
                     ON a.season_id = b.season_id AND a.match_id = b.match_id AND a.player_id <> b.player_id
                   WHERE a.player_id = ANY(%s) AND b.player_id = ANY(%s)
                     AND (
                       a.team_id IS DISTINCT FROM b.team_id
                       OR (a.shirt_number > 0 AND b.shirt_number > 0 AND a.shirt_number <> b.shirt_number)
                     )""",
                (g_pids, g_pids),
            ).fetchall():
                g_diff.add((a, b))
                g_diff.add((b, a))

            def _pass4_pair_eligible(ro: dict, rpo: dict, same_sh: int, measured_slots: int, slot_eq: int, has_diff: bool) -> bool:
                if has_diff or same_sh < 3 or measured_slots < 3 or (slot_eq / measured_slots) < 0.85:
                    return False
                if not ro["opta_key"] or not rpo["opta_key"]:
                    return False
                ko, kpo = ro["opta_key"], rpo["opta_key"]
                if ko not in bio_by_okey or kpo not in bio_by_okey or ko not in watched_okeys or kpo not in watched_okeys:
                    return False
                if not okey_apps.get(ko) or not okey_apps.get(kpo):
                    return False
                if (min(ko, kpo), max(ko, kpo)) in raw_colisted_okeys:
                    return False
                bo, bpo = bio_by_okey[ko], bio_by_okey[kpo]
                if not _sources_full_names_compatible(ro, rpo, bo, bpo):
                    return False
                if _anchor_bio_compat(rpo, ko, bio_by_okey) is not True or _anchor_bio_compat(rpo, kpo, bio_by_okey) is not True:
                    return False
                # Also verify ro's own live core name/DOB don't contradict bo or rpo!
                if ro["name"] and not _names_match_strict(ro["name"], bo.get("full_name") or bo.get("player_name")):
                    return False
                full_o = _reliable_full_names([bo.get("full_name"), ro["name"]])
                full_po = _reliable_full_names([bpo.get("full_name"), rpo["tm_name"], *(rpo["pa_names"] or []), rpo["name"]])
                if full_o and full_po and not any(_names_match_strict(fa, fb) for fa in full_o for fb in full_po):
                    return False
                if not _names_match_strict(bo.get("full_name") or ro["name"], bpo.get("full_name") or rpo["name"]):
                    return False
                dobs_o = [d for d in (ro["dob"], bo.get("dob")) if d is not None]
                dobs_po = [d for d in (rpo["dob"], rpo["tm_dob"], bpo.get("dob")) if d is not None]
                if not dobs_o or not dobs_po:
                    return False
                if any(abs((da - db).days) > 1 for da in dobs_o for db in dobs_po):
                    return False
                return True

            cands_for_o: dict[int, list[tuple[int, int]]] = defaultdict(list)
            cands_for_gpo: dict[int, list[tuple[int, int]]] = defaultdict(list)
            valid_g: dict[tuple[int, int], int] = {}

            for o_pid, po_pid, same_sh, measured_slots, slot_eq in g_rows:
                if dry_run and (o_pid in used_hijack_d or po_pid in used_hijack_c):
                    continue
                ro, rpo = g_anchors.get(o_pid), g_anchors.get(po_pid)
                if not ro or not rpo:
                    continue
                if not _pass4_pair_eligible(ro, rpo, same_sh, measured_slots, slot_eq, (o_pid, po_pid) in g_diff):
                    continue
                valid_g[(o_pid, po_pid)] = same_sh
                cands_for_o[o_pid].append((same_sh, po_pid))
                cands_for_gpo[po_pid].append((same_sh, o_pid))

            def _uniq_g(cs: list[tuple[int, int]]) -> int | None:
                if not cs:
                    return None
                s = sorted(cs, key=lambda x: (-x[0], x[1]))
                if len(s) > 1 and s[0][0] == s[1][0]:
                    return None
                return s[0][1]

            best_o = {o: _uniq_g(cs) for o, cs in cands_for_o.items()}
            best_gpo = {po: _uniq_g(cs) for po, cs in cands_for_gpo.items()}

            g_plans = [
                (o_pid, po_pid, g_anchors[o_pid]["opta_key"], g_anchors[po_pid]["opta_key"])
                for (o_pid, po_pid), _sh in sorted(valid_g.items(), key=lambda kv: (-kv[1], kv[0]))
                if best_o.get(o_pid) == po_pid and best_gpo.get(po_pid) == o_pid
            ]
            summary["dual_opta_aliases_found"] = len(g_plans)

            if not dry_run and g_plans:
                for o_pid, po_pid, ko, kpo in g_plans:
                    l_mids, l_eds, l_teams, _l_recent, _l_seasons = _collect_local_scopes([o_pid, po_pid])
                    lock_mids = sorted(l_mids)
                    keep_key = ko if len(okey_apps.get(ko, {})) > len(okey_apps.get(kpo, {})) else kpo
                    o_att_sid_mids = [(mid_to_sid[vm], vm) for (vm, _vt) in okey_apps.get(ko, {}) if vm in attested_mids and vm in mid_to_sid]
                    for attempt in range(2):
                        try:
                            merged_tx = False
                            changed_mids_tx: set[int] = set()
                            changed_seasons_tx: set[int] = set()
                            changed_recent_tx: set[tuple[int, int]] = set()
                            pid_seasons_tx: set[tuple[int, int]] = set()
                            pid_mids_tx: set[tuple[int, int]] = set()
                            with conn.transaction():
                                with conn.cursor() as cur:
                                    if lock_mids:
                                        cur.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (lock_mids,))
                                    live = {
                                        r[0]: r[1]
                                        for r in cur.execute(
                                            "SELECT id, merged_into FROM core.players WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                                            (sorted((o_pid, po_pid)),),
                                        ).fetchall()
                                    }
                                    if live.get(o_pid) is None and live.get(po_pid) is None:
                                        # Astra P0-5: Revalidate live identities, bindings, & qualifying appearances under FOR UPDATE!
                                        live_anc4 = _load_player_anchors(cur, [o_pid, po_pid])
                                        l_ro = live_anc4.get(o_pid)
                                        l_rpo = live_anc4.get(po_pid)
                                        still_valid4 = (
                                            l_ro is not None and l_rpo is not None
                                            and l_ro["merged_into"] is None and l_rpo["merged_into"] is None
                                            and not l_ro["pitch_keys"] and l_ro["opta_key"] == ko
                                            and bool(l_rpo["pitch_keys"]) and l_rpo["opta_key"] == kpo
                                        )
                                        if still_valid4:
                                            live_same4, live_meas4, live_eq4 = cur.execute(
                                                """SELECT count(*)::int,
                                                          count(*) FILTER (WHERE a.is_starter IS NOT NULL AND b.is_starter IS NOT NULL)::int,
                                                          count(*) FILTER (WHERE a.is_starter IS NOT NULL AND b.is_starter IS NOT NULL AND a.is_starter = b.is_starter)::int
                                                   FROM core.lineup_players a
                                                   JOIN core.lineup_players b
                                                     ON b.season_id = a.season_id AND b.match_id = a.match_id
                                                    AND b.team_id = a.team_id AND b.shirt_number = a.shirt_number
                                                   WHERE a.player_id = %s AND b.player_id = %s
                                                     AND a.shirt_number > 0 AND a.season_id >= 2021""",
                                                (o_pid, po_pid),
                                            ).fetchone()
                                            live_diff4 = bool(
                                                cur.execute(
                                                    """SELECT EXISTS (
                                                         SELECT 1
                                                         FROM core.lineup_players a
                                                         JOIN core.lineup_players b
                                                           ON a.season_id = b.season_id AND a.match_id = b.match_id
                                                         WHERE a.player_id = %s AND b.player_id = %s
                                                           AND (
                                                             a.team_id IS DISTINCT FROM b.team_id
                                                             OR (a.shirt_number > 0 AND b.shirt_number > 0 AND a.shirt_number <> b.shirt_number)
                                                           )
                                                       )""",
                                                    (o_pid, po_pid),
                                                ).fetchone()[0]
                                            )
                                            still_valid4 = _pass4_pair_eligible(l_ro, l_rpo, live_same4, live_meas4, live_eq4, live_diff4)
                                        # PN-69: Confirmed same-player Pass 4 merge no longer defers on conflicting
                                        # first_z grades; survivor po_pid's published first_z wins in Pass 6!
                                        if still_valid4:
                                            if keep_key == ko:
                                                cur.execute(
                                                    "UPDATE core.provider_ids SET is_current = false, updated_at = now() WHERE entity_type='player' AND provider='opta' AND entity_id=%s AND is_current",
                                                    (po_pid,),
                                                )
                                            # Claude R6 P1-B: Pass 4 always has PitchAPI on survivor (canon) and Opta on loser (dup)
                                            # on shared matches (ko & kpo are never co-listed), so pass pitch_side="canon" in BOTH branches!
                                            dup_by_s = _merge_player_full(
                                                cur, o_pid, po_pid, other_core_ops_fks,
                                                prefer_dup_opta=(keep_key == ko),
                                                pitch_side="canon",
                                                dup_opta_key=ko, attested_dup_sid_mids=o_att_sid_mids,
                                            )
                                            for s_d, ms_d in (dup_by_s or {}).items():
                                                changed_seasons_tx.add(int(s_d))
                                                for m_d in ms_d:
                                                    changed_mids_tx.add(int(m_d))
                                                    if int(s_d) >= 2025:
                                                        changed_recent_tx.add((int(s_d), int(m_d)))
                                            for s_c in changed_seasons_tx:
                                                pid_seasons_tx.add((o_pid, s_c))
                                                pid_seasons_tx.add((po_pid, s_c))
                                            for m_c in changed_mids_tx:
                                                pid_mids_tx.add((o_pid, int(m_c)))
                                                pid_mids_tx.add((po_pid, int(m_c)))
                                            _bump_invalidation_tx(cur, pids={o_pid, po_pid}, mids=l_mids | changed_mids_tx, eds=l_eds, teams=l_teams, queue_dirty=True)
                                            _record_agg_pending_tx(
                                                cur, f"p4:{o_pid}:{po_pid}:{uuid.uuid4().hex[:8]}",
                                                pids={o_pid, po_pid},
                                                eds=l_eds,
                                                mids=changed_mids_tx,
                                                seasons=changed_seasons_tx,
                                                recent=changed_recent_tx,
                                                pid_seasons=pid_seasons_tx,
                                                pid_mids=pid_mids_tx,
                                            )
                                            merged_tx = True
                            if merged_tx:
                                all_merged_pairs.append((o_pid, po_pid))
                                summary["dual_opta_aliases_merged"] += 1
                                fact_changed_pids.update((o_pid, po_pid))
                                fact_changed_pids_full.update((o_pid, po_pid))
                                fact_touched_mids.update(changed_mids_tx)
                                fact_touched_seasons.update(changed_seasons_tx)
                                fact_touched_recent_sid_mids.update(changed_recent_tx)
                                fact_changed_pid_seasons.update(pid_seasons_tx)
                                fact_changed_pid_seasons_full.update(pid_seasons_tx)
                                if not l_eds:
                                    editionless_full_pid_seasons.update(pid_seasons_tx)
                                for _fp in (o_pid, po_pid):
                                    for _fe in l_eds:
                                        fact_changed_pid_eds_full.add((int(_fp), int(_fe)))
                                fact_changed_pid_mids.update(pid_mids_tx)
                                dirty_eds_all.update(l_eds)
                                dirty_eds_full.update(l_eds)
                            break
                        except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure) as exc:
                            if attempt == 0:
                                time.sleep(0.05)
                                continue
                            _olog("pass4_lock_retry_skipped", o_pid=o_pid, po_pid=po_pid, error=type(exc).__name__)
                            summary["pairs_skipped_on_error"] += 1
                            summary["status"] = "incomplete"
                            break
                        except psycopg.Error as exc:
                            _olog("pass4_pair_error", o_pid=o_pid, po_pid=po_pid, error=type(exc).__name__, detail=str(exc)[:300])
                            summary["pairs_skipped_on_error"] += 1
                            summary["status"] = "incomplete"
                            break
            g_anchors.clear()
            g_diff.clear()

        # Safely sweep residual references across ALL merged players (this run + previously merged), grouped by root!
        if not dry_run:
            sweep_out = _sweep_residual_unindexed_refs(conn, all_merged_pairs, summary=summary)
            fact_changed_pids.update(sweep_out["pids"])
            dirty_eds_all.update(sweep_out["eds"])
            dirty_player_scopes.update(sweep_out.get("player_scopes") or ())
            dirty_team_scopes.update(sweep_out.get("team_scopes") or ())
            fact_touched_mids.update(sweep_out["mids"])
            fact_touched_seasons.update(sweep_out["seasons"])
            fact_touched_recent_sid_mids.update(sweep_out["recent"])
            fact_changed_pid_seasons.update(sweep_out["pid_seasons"])
            fact_changed_pid_mids.update(sweep_out["pid_mids"])

        # Free large Pass 1-4 caches BEFORE Pass 5 profile scan (4 GB Fargate RSS safety!)
        attested_mids.clear()
        pitch_mids_all.clear()
        mt_has_sub.clear()
        mt_complete_starters.clear()
        okey_apps.clear()
        okey_mids.clear()
        raw_colisted_okeys.clear()
        current_opta_matches.clear()
        mid_to_planned_match.clear()
        opta_teams.clear()
        mid_to_sid.clear()

        # =====================================================================
        # PASS 5 (Sub-case D / PN-53): STUCK NAMES, SOFT HYPHENS, DOUBLE-ANCHORED DOBS
        # Streamed in bounded keyset chunks; NEVER deletes agg.* rows (bumps resource_versions ONLY!).
        # Astra R4 P1-8: Locks active core.players FOR NO KEY UPDATE, compares expected old value,
        # and revalidates live source anchors before applying any update!
        # =====================================================================
        # 5a. Clean soft hyphens / zero-width chars in active core.players.name
        pass5_failed = False
        sh_rows = conn.execute(
            r"SELECT id, name FROM core.players WHERE merged_into IS NULL AND name ~ '[\u00ad\u200b\u200c\u200d\ufeff]'"
        ).fetchall()
        sh_fixed: list[tuple[int, str, str]] = []
        for pid, pname in sh_rows:
            cleaned = _strip_invisible_chars(pname)
            if cleaned and cleaned != pname:
                sh_fixed.append((int(pid), pname, cleaned))
        if dry_run:
            summary["soft_hyphens_cleaned"] = len(sh_fixed)
        elif sh_fixed:
            sh_pids = sorted({p for p, _o, _c in sh_fixed})
            for attempt in range(2):
                try:
                    applied_sh: set[int] = set()
                    with conn.transaction():
                        with conn.cursor() as cur:
                            live_sh = {
                                int(r[0]): (r[1], r[2])
                                for r in cur.execute(
                                    "SELECT id, name, merged_into FROM core.players WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                                    (sh_pids,),
                                ).fetchall()
                            }
                            for pid, old_name, cleaned in sh_fixed:
                                live_row = live_sh.get(pid)
                                if not live_row or live_row[1] is not None or live_row[0] != old_name:
                                    continue
                                r_sh = cur.execute(
                                    "UPDATE core.players SET name = %s, updated_at = now() WHERE id = %s AND merged_into IS NULL AND name = %s",
                                    (cleaned, pid, old_name),
                                )
                                if (r_sh.rowcount or 0) > 0:
                                    applied_sh.add(pid)
                            if applied_sh:
                                _bump_invalidation_tx(cur, pids=applied_sh, queue_dirty=False)
                    summary["soft_hyphens_cleaned"] = len(applied_sh)
                    break
                except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure) as exc:
                    if attempt == 0:
                        time.sleep(0.05)
                        continue
                    _olog("pass5a_lock_retry_skipped", error=type(exc).__name__)
                    summary["status"] = "incomplete"
                    break

        # 5b. Keyset-streamed stuck hijacked names + double-anchored & witness-contaminated DOBs (10,000 rows per chunk!)
        # PN-83 (P1-11 #2): Reload durable purged_witness_dobs from pending _ownership_agg_pending rows so a crash
        # between Pass 2 commit and Pass 5 NEVER loses 1D_DOB_kv DOB restoration!
        if not dry_run:
            for (ckpt_5,) in conn.execute(
                "SELECT checkpoint FROM ops.panna_sync_state WHERE release_tag = %s AND status = 'pending'",
                (_AGG_PENDING_TAG,),
            ).fetchall():
                if not ckpt_5:
                    continue
                try:
                    data_5 = json.loads(ckpt_5)
                except ValueError:
                    continue
                for pid_s, iso_list in (data_5.get("purged_witness_dobs") or {}).items():
                    try:
                        pid_i = int(pid_s)
                    except (TypeError, ValueError):
                        continue
                    for iso_d in (iso_list or ()):
                        parsed_d = parse_date(iso_d)
                        if parsed_d is not None:
                            purged_witness_dobs_by_pid[pid_i].add(parsed_d)

        def _eval_profile_row(pid, pname, pdob, tm_name, tm_dob, okey, pa_names, opta_names):
            bio = bio_by_okey.get(okey) if okey else None
            bio_full = bio.get("full_name") if bio else None
            bio_disp = bio.get("player_name") if bio else None
            bio_dob = bio.get("dob") if bio else None

            dob_fix = None
            if tm_dob is not None and bio_dob is not None and tm_dob == bio_dob:
                if pdob is not None and abs((pdob - tm_dob).days) > 1:
                    dob_fix = (pdob, tm_dob)
            elif (
                bio_dob is None
                and tm_dob is not None
                and pdob is not None
                and abs((pdob - tm_dob).days) > 1
                and tm_name
                and int(pid) in purged_witness_dobs_by_pid
                and any(abs((pdob - wd).days) <= 1 for wd in purged_witness_dobs_by_pid[int(pid)])
            ):
                # PN-66 (1D_DOB_kv): k_h has NULL DOB, stored core birth_date matches a Pass 2 purged witness's DOB,
                # and Transfermarkt name positively corroborates k_h without contradicting full PitchAPI spellings!
                bio_names_d = (
                    [bio_full]
                    if (bio_full and not _is_abbreviated_player_name(bio_full))
                    else [n for n in (bio_full, bio_disp) if n]
                )
                pa_full_d = _reliable_full_names(pa_names or [])
                tm_matches_kh = bool(bio_names_d and any(_names_match_strict(tm_name, bn) for bn in bio_names_d))
                pa_contradicts_tm = bool(pa_full_d and not any(_names_match_strict(tm_name, pn) for pn in pa_full_d))
                if tm_matches_kh and not pa_contradicts_tm:
                    dob_fix = (pdob, tm_dob)

            name_fix = None
            pa_list = [n for n in (pa_names or []) if n]
            if pa_list and pname:
                anchors_present: list[tuple[str, str]] = [("pitchapi", n) for n in pa_list]
                if tm_name:
                    anchors_present.append(("transfermarkt", tm_name))
                if bio_full:
                    anchors_present.append(("opta_full", bio_full))
                if bio_disp and bio_disp != bio_full:
                    anchors_present.append(("opta_disp", bio_disp))
                distinct_sources = {src for src, _ in anchors_present}
                if len(distinct_sources) >= 2 and not any(_names_match_strict(pname, aname) for _src, aname in anchors_present):
                    corroborated_pa = [
                        pn for pn in pa_list
                        if any(_names_match_strict(pn, aname) for src, aname in anchors_present if src != "pitchapi")
                    ]
                    if corroborated_pa:
                        best_pa = max(corroborated_pa, key=len)
                        bad_opta_aliases = [
                            oname for oname in (opta_names or [])
                            if oname and _names_match_strict(oname, pname) and not _names_match_strict(oname, best_pa)
                        ]
                        name_fix = (pname, _strip_invisible_chars(best_pa), bad_opta_aliases)
            return name_fix, dob_fix

        name_fixes: list[tuple[int, str, str, list[str]]] = []
        dob_fixes: list[tuple[int, date, date]] = []
        last_id = 0
        while True:
            prof_rows = conn.execute(
                """SELECT p.id, p.name, p.birth_date,
                          pp.name AS tm_name, pp.birth_date AS tm_dob,
                          po.provider_key AS opta_key,
                          (SELECT array_agg(en.name) FROM core.entity_names en
                           WHERE en.entity_type = 'player' AND en.entity_id = p.id AND en.source = 'pitchapi') AS pa_names,
                          (SELECT array_agg(en.name) FROM core.entity_names en
                           WHERE en.entity_type = 'player' AND en.entity_id = p.id AND en.source = 'opta') AS opta_names
                   FROM core.players p
                   LEFT JOIN core.provider_ids pi_tm
                     ON pi_tm.entity_type = 'player' AND pi_tm.entity_id = p.id AND pi_tm.provider = 'transfermarkt' AND pi_tm.is_current
                   LEFT JOIN core.provider_players pp
                     ON pp.provider = 'transfermarkt' AND pp.provider_key = pi_tm.provider_key
                   LEFT JOIN core.provider_ids po
                     ON po.entity_type = 'player' AND po.entity_id = p.id AND po.provider = 'opta' AND po.is_current
                   WHERE p.id > %s AND p.merged_into IS NULL
                     AND (pp.provider_key IS NOT NULL OR po.provider_key IS NOT NULL)
                   ORDER BY p.id
                   LIMIT 10000""",
                (last_id,),
            ).fetchall()
            if not prof_rows:
                break
            last_id = prof_rows[-1][0]
            for pid, pname, pdob, tm_name, tm_dob, okey, pa_names, opta_names in prof_rows:
                nfix, dfix = _eval_profile_row(pid, pname, pdob, tm_name, tm_dob, okey, pa_names, opta_names)
                if dfix is not None:
                    dob_fixes.append((int(pid), dfix[0], dfix[1]))
                if nfix is not None:
                    name_fixes.append((int(pid), nfix[0], nfix[1], nfix[2]))

        for pid, old_n, new_n, _ba in name_fixes[:20]:
            summary["sample_profile_fixes"].append({"pid": pid, "kind": "name", "old": old_n, "new": new_n})
        for pid, old_d, new_d in dob_fixes[:20]:
            summary["sample_profile_fixes"].append({"pid": pid, "kind": "dob", "old": str(old_d), "new": str(new_d)})

        if dry_run:
            summary["names_restored"] = len(name_fixes)
            summary["dobs_repaired"] = len(dob_fixes)
        elif name_fixes or dob_fixes:
            cand_p5_pids = sorted({pid for pid, *_ in name_fixes} | {pid for pid, *_ in dob_fixes})
            name_fix_map = {pid: (old_n, new_n) for pid, old_n, new_n, _ba in name_fixes}
            dob_fix_map = {pid: (old_d, new_d) for pid, old_d, new_d in dob_fixes}
            for attempt in range(2):
                try:
                    applied_names = 0
                    applied_dobs = 0
                    profile_pids: set[int] = set()
                    with conn.transaction():
                        with conn.cursor() as cur:
                            cur.execute(
                                "SELECT id FROM core.players WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                                (cand_p5_pids,),
                            )
                            live_prof = {
                                int(r[0]): r[1:]
                                for r in cur.execute(
                                    """SELECT p.id, p.name, p.birth_date, p.merged_into,
                                              pp.name AS tm_name, pp.birth_date AS tm_dob,
                                              po.provider_key AS opta_key,
                                              (SELECT array_agg(en.name) FROM core.entity_names en
                                               WHERE en.entity_type = 'player' AND en.entity_id = p.id AND en.source = 'pitchapi') AS pa_names,
                                              (SELECT array_agg(en.name) FROM core.entity_names en
                                               WHERE en.entity_type = 'player' AND en.entity_id = p.id AND en.source = 'opta') AS opta_names
                                       FROM core.players p
                                       LEFT JOIN core.provider_ids pi_tm
                                         ON pi_tm.entity_type = 'player' AND pi_tm.entity_id = p.id AND pi_tm.provider = 'transfermarkt' AND pi_tm.is_current
                                       LEFT JOIN core.provider_players pp
                                         ON pp.provider = 'transfermarkt' AND pp.provider_key = pi_tm.provider_key
                                       LEFT JOIN core.provider_ids po
                                         ON po.entity_type = 'player' AND po.entity_id = p.id AND po.provider = 'opta' AND po.is_current
                                       WHERE p.id = ANY(%s)""",
                                    (cand_p5_pids,),
                                ).fetchall()
                            }
                            for pid in cand_p5_pids:
                                lrow = live_prof.get(pid)
                                if not lrow or lrow[2] is not None:
                                    continue
                                lpname, lpdob, _lm, ltm_name, ltm_dob, lokey, lpa_names, lopta_names = lrow
                                live_nfix, live_dfix = _eval_profile_row(pid, lpname, lpdob, ltm_name, ltm_dob, lokey, lpa_names, lopta_names)
                                if pid in name_fix_map and live_nfix is not None:
                                    old_n, _planned_new_n = name_fix_map[pid]
                                    if lpname == old_n:
                                        r_n = cur.execute(
                                            "UPDATE core.players SET name = %s, updated_at = now() WHERE id = %s AND merged_into IS NULL AND name = %s",
                                            (live_nfix[1], pid, old_n),
                                        )
                                        if (r_n.rowcount or 0) > 0:
                                            for ba in live_nfix[2]:
                                                cur.execute(
                                                    "DELETE FROM core.entity_names WHERE entity_type='player' AND entity_id=%s AND source='opta' AND name=%s",
                                                    (pid, ba),
                                                )
                                            applied_names += 1
                                            profile_pids.add(pid)
                                if pid in dob_fix_map and live_dfix is not None:
                                    old_d, _planned_new_d = dob_fix_map[pid]
                                    if lpdob == old_d:
                                        r_d = cur.execute(
                                            "UPDATE core.players SET birth_date = %s, updated_at = now() WHERE id = %s AND merged_into IS NULL AND birth_date IS NOT DISTINCT FROM %s",
                                            (live_dfix[1], pid, old_d),
                                        )
                                        if (r_d.rowcount or 0) > 0:
                                            applied_dobs += 1
                                            profile_pids.add(pid)
                            # Profile-only fixes bump resource_versions ONLY — NEVER purge agg.*!
                            if profile_pids:
                                _bump_invalidation_tx(cur, pids=profile_pids, queue_dirty=False)
                    summary["names_restored"] = applied_names
                    summary["dobs_repaired"] = applied_dobs
                    break
                except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure) as exc:
                    if attempt == 0:
                        time.sleep(0.05)
                        continue
                    _olog("pass5b_lock_retry_skipped", error=type(exc).__name__)
                    pass5_failed = True
                    summary["status"] = "incomplete"
                    break

        # =====================================================================
        # PASS 6: DURABLE SELF-HEALING AGGREGATE INVALIDATION + PRESERVATION + RE-QUEUE
        # Loads ALL pending `_ownership_agg_pending` journal rows (surviving crash/retry even when
        # 0 new Pass 1-4 pairs found):
        # - NEVER deletes frozen `agg.round_teams` / `agg.round_season_race` for live players (Fable P0-1);
        #   for merged losers, repoints them to the active root (deduplicating only if root already present).
        # - NEVER wipes `agg.player_match_grades.first_z` on unrelated survivor matches (Astra P0-10);
        #   migrates `first_z` on moved/merged appearances and deletes ONLY explicitly invalidated `(sid, mid, pid)`
        #   plus unmigratable merged-loser rows.
        # - Purges season/edition/cohort aggregates for merged losers & actually changed live `(pid, season_id)`.
        # - AFTER purge commits, re-queues `ops.dirty_scopes`, bumps `core.matches.updated_at = now()` on
        #   changed finished matches & affected seasons so `worker.due_seasons()` triggers `refresh_daily`
        #   even for past seasons (Fable P1-1), and deletes processed journal rows atomically!
        # - NEVER touches `agg.*` for Pass 5 name/DOB-only changes!
        # =====================================================================
        if not dry_run:
            pending_rows = conn.execute(
                """SELECT asset_name, checkpoint
                   FROM ops.panna_sync_state
                   WHERE release_tag = %s AND status = 'pending'""",
                (_AGG_PENDING_TAG,),
            ).fetchall()
            raw_merged = dict(
                conn.execute("SELECT id, merged_into FROM core.players WHERE merged_into IS NOT NULL").fetchall()
            )
            merged_root_map: dict[int, int] = {}
            for d_p, c_p in raw_merged.items():
                cur_r = int(c_p)
                seen_r = {int(d_p)}
                while cur_r in raw_merged and cur_r not in seen_r:
                    seen_r.add(cur_r)
                    cur_r = int(raw_merged[cur_r])
                if cur_r != int(d_p):
                    merged_root_map[int(d_p)] = cur_r

            pending_assets: list[str] = []
            witness_dob_assets: set[str] = set()
            fact_changed_pid_eds: set[tuple[int, int]] = set(fact_changed_pid_eds_full)
            # R11-P1-1 + R12-P2-2 + R13-P2-1: Pre-parse pending rows, pre-resolve edition -> season_id for all
            # non-scoped j_eds once (so deleted explicit editions NEVER widen into sibling editions!),
            # and track prev_discovered_{eds,seasons} + already_journaled_{eds,seasons} for durable crash recovery!
            parsed_pending: list[tuple[str, dict | None, bool]] = []
            all_ns_eds: set[int] = set()
            prev_discovered_eds: set[int] = set()
            already_journaled_eds: set[int] = set()
            prev_discovered_seasons: set[int] = set()
            already_journaled_seasons: set[int] = set()
            checkpoint_refresh_seasons: set[int] = set()
            for asset_name, ckpt in pending_rows:
                pending_assets.append(asset_name)
                if not ckpt:
                    parsed_pending.append((asset_name, None, False))
                    continue
                try:
                    data = json.loads(ckpt)
                except ValueError:
                    parsed_pending.append((asset_name, None, False))
                    continue
                is_sc = bool(data.get("scoped_only")) or str(asset_name).startswith(
                    ("sweep:", "reep_stub:", "phantom_pms:")
                )
                parsed_pending.append((asset_name, data, is_sc))
                row_eds = [int(e) for e in (data.get("eds") or ())]
                row_seasons = {int(s) for s in (data.get("seasons") or ())} | {
                    int(ps[1])
                    for ps in (data.get("pid_seasons") or ())
                    if isinstance(ps, (list, tuple)) and len(ps) == 2
                }
                already_journaled_eds.update(row_eds)
                already_journaled_seasons.update(row_seasons)
                if asset_name == "pass6:discovered_eds":
                    prev_discovered_eds.update(row_eds)
                    prev_discovered_seasons.update(row_seasons)
                if not is_sc:
                    all_ns_eds.update(row_eds)
            all_ns_ed_seasons: dict[int, int] = {}
            if all_ns_eds:
                all_ns_ed_seasons = {
                    int(e): int(s)
                    for e, s in conn.execute(
                        "SELECT id, season_id FROM core.competition_seasons WHERE id = ANY(%s)",
                        (sorted(all_ns_eds),),
                    ).fetchall()
                }

            for asset_name, data, is_scoped_asset in parsed_pending:
                if data is None:
                    continue
                if data.get("purged_witness_dobs"):
                    witness_dob_assets.add(asset_name)
                j_pids = [int(p) for p in (data.get("pids") or ())]
                j_eds = [int(e) for e in (data.get("eds") or ())]
                j_mids = [int(m) for m in (data.get("mids") or ())]
                j_seasons = [int(s) for s in (data.get("seasons") or ())]
                entry_p_scopes: set[tuple[int, int, int]] = set()
                entry_t_scopes: set[tuple[int, int]] = set()
                for trip in data.get("player_scopes") or ():
                    if isinstance(trip, (list, tuple)) and len(trip) == 3:
                        raw_p = int(trip[1])
                        entry_p_scopes.add((int(trip[0]), int(merged_root_map.get(raw_p, raw_p)), int(trip[2])))
                for pair in data.get("team_scopes") or ():
                    if isinstance(pair, (list, tuple)) and len(pair) == 2:
                        entry_t_scopes.add((int(pair[0]), int(pair[1])))

                if is_scoped_asset and not entry_p_scopes and not entry_t_scopes:
                    # R9-P0-1 + R10-P1-1: Legacy pre-R9 scoped row missing stored player_scopes/team_scopes:
                    # derive exact scoped targets with per-(match_id, root_pid) & per-(ed, root_pid) coverage
                    # so one player matching PMS/LP/PMA NEVER short-circuits another player in the same match/edition!
                    root_pids = sorted({int(merged_root_map.get(p, p)) for p in j_pids})
                    root_to_aliases: dict[int, set[int]] = defaultdict(set)
                    for p in j_pids:
                        rp = int(merged_root_map.get(p, p))
                        root_to_aliases[rp].add(rp)
                        root_to_aliases[rp].add(int(p))
                    resolved_pids = sorted(set(root_pids) | set(j_pids))
                    raw_pm_legacy = [
                        (int(pm_pair[1]), int(merged_root_map.get(int(pm_pair[0]), int(pm_pair[0]))))
                        for pm_pair in (data.get("pid_mids") or ())
                        if isinstance(pm_pair, (list, tuple)) and len(pm_pair) == 2
                    ]
                    target_mid_roots: list[tuple[int, int]] = (
                        sorted(set(raw_pm_legacy))
                        if raw_pm_legacy
                        else [(m, rp) for m in j_mids for rp in root_pids]
                    )
                    if raw_pm_legacy and j_mids and root_pids:
                        covered_target_mids = {m for m, _rp in target_mid_roots}
                        for extra_m in sorted(set(j_mids) - covered_target_mids):
                            for rp in root_pids:
                                target_mid_roots.append((extra_m, rp))
                    covered_mid_pids: set[tuple[int, int]] = set()
                    if j_mids and resolved_pids:
                        for mid_r, ed_r, pid_r, tid_r in conn.execute(
                            """SELECT DISTINCT m.id, m.competition_season_id, a.player_id, a.team_id
                               FROM core.matches m
                               JOIN (
                                 SELECT season_id, match_id, player_id, team_id FROM core.player_match_stats
                                 UNION ALL
                                 SELECT season_id, match_id, player_id, team_id FROM core.lineup_players
                                 UNION ALL
                                 SELECT season_id, match_id, player_id, team_id FROM core.player_match_advanced
                               ) a ON a.season_id = m.season_id AND a.match_id = m.id
                               WHERE m.id = ANY(%s)
                                 AND a.player_id = ANY(%s)
                                 AND m.competition_season_id IS NOT NULL
                                 AND a.team_id IS NOT NULL""",
                            (j_mids, resolved_pids),
                        ).fetchall():
                            rp_r = int(merged_root_map.get(int(pid_r), int(pid_r)))
                            entry_p_scopes.add((int(ed_r), rp_r, int(tid_r)))
                            covered_mid_pids.add((int(mid_r), rp_r))
                    uncovered_pairs = [
                        (m, rp) for m, rp in target_mid_roots if (m, rp) not in covered_mid_pids
                    ]
                    uncovered_mids = sorted(
                        {m for m, _rp in uncovered_pairs}
                        | (set(j_mids) if not target_mid_roots else set())
                    )
                    if uncovered_mids:
                        unc_meta = conn.execute(
                            """SELECT id, competition_season_id, home_team_id, away_team_id
                               FROM core.matches
                               WHERE id = ANY(%s) AND competition_season_id IS NOT NULL""",
                            (uncovered_mids,),
                        ).fetchall()
                        unc_meta_by_mid = {
                            int(mid_u): (int(ed_u), ht_u, at_u)
                            for mid_u, ed_u, ht_u, at_u in unc_meta
                        }
                        # For legacy phantom_pms: rows whose sole PMS row in j_mids was already purged,
                        # pinpoint exact (ed, root_pid, tid) per uncovered (mid, root_pid) pair!
                        if str(asset_name).startswith("phantom_pms:") and uncovered_pairs and unc_meta_by_mid:
                            cand_ed_pid_tids = sorted({
                                (ed_u, int(ap), int(tid_u))
                                for m_u, rp_u in uncovered_pairs
                                if m_u in unc_meta_by_mid
                                for ed_u, ht_u, at_u in (unc_meta_by_mid[m_u],)
                                for tid_u in (ht_u, at_u)
                                if tid_u is not None
                                for ap in root_to_aliases.get(rp_u, {rp_u})
                            })
                            if cand_ed_pid_tids:
                                matched_ed_pid_tids: set[tuple[int, int, int]] = set()
                                for ed_r, pid_r, tid_r in conn.execute(
                                    """SELECT DISTINCT m.competition_season_id, a.player_id, a.team_id
                                       FROM core.matches m
                                       JOIN (
                                         SELECT season_id, match_id, player_id, team_id FROM core.player_match_stats
                                         UNION ALL
                                         SELECT season_id, match_id, player_id, team_id FROM core.lineup_players
                                         UNION ALL
                                         SELECT season_id, match_id, player_id, team_id FROM core.player_match_advanced
                                       ) a ON a.season_id = m.season_id AND a.match_id = m.id
                                       JOIN unnest(%s::integer[], %s::integer[], %s::integer[]) AS ct(ed, pid, tid)
                                         ON ct.ed = m.competition_season_id AND ct.pid = a.player_id AND ct.tid = a.team_id""",
                                    (
                                        [x[0] for x in cand_ed_pid_tids],
                                        [x[1] for x in cand_ed_pid_tids],
                                        [x[2] for x in cand_ed_pid_tids],
                                    ),
                                ).fetchall():
                                    rp_r = int(merged_root_map.get(int(pid_r), int(pid_r)))
                                    entry_p_scopes.add((int(ed_r), rp_r, int(tid_r)))
                                    matched_ed_pid_tids.add((int(ed_r), rp_r, int(tid_r)))
                                if _can_del_agg_lazy():
                                    for ed_r, pid_r, tid_r in agg_target.execute(
                                        """SELECT DISTINCT pss.competition_season_id, pss.player_id, pss.team_id
                                           FROM agg.player_season_stats pss
                                           JOIN unnest(%s::integer[], %s::integer[], %s::integer[]) AS ct(ed, pid, tid)
                                             ON ct.ed = pss.competition_season_id AND ct.pid = pss.player_id AND ct.tid = pss.team_id""",
                                        (
                                            [x[0] for x in cand_ed_pid_tids],
                                            [x[1] for x in cand_ed_pid_tids],
                                            [x[2] for x in cand_ed_pid_tids],
                                        ),
                                    ).fetchall():
                                        rp_r = int(merged_root_map.get(int(pid_r), int(pid_r)))
                                        entry_p_scopes.add((int(ed_r), rp_r, int(tid_r)))
                                        matched_ed_pid_tids.add((int(ed_r), rp_r, int(tid_r)))
                                for m_u, rp_u in uncovered_pairs:
                                    meta_u = unc_meta_by_mid.get(m_u)
                                    if not meta_u:
                                        continue
                                    ed_u, ht_u, at_u = meta_u
                                    if any((ed_u, rp_u, int(t)) in matched_ed_pid_tids for t in (ht_u, at_u) if t is not None):
                                        covered_mid_pids.add((m_u, rp_u))
                        still_uncovered_mids = {
                            m_u for m_u, rp_u in uncovered_pairs if (m_u, rp_u) not in covered_mid_pids
                        }
                        if not target_mid_roots:
                            still_uncovered_mids.update(unc_meta_by_mid.keys())
                        for mid_u, ed_u, ht_u, at_u in unc_meta:
                            if int(mid_u) not in still_uncovered_mids:
                                continue
                            for tid_u in (ht_u, at_u):
                                if tid_u is not None:
                                    entry_t_scopes.add((int(ed_u), int(tid_u)))
                    elif not j_mids and j_eds and resolved_pids:
                        covered_ed_roots: set[tuple[int, int]] = set()
                        for ed_r, pid_r, tid_r in conn.execute(
                            """SELECT DISTINCT m.competition_season_id, a.player_id, a.team_id
                               FROM core.matches m
                               JOIN (
                                 SELECT season_id, match_id, player_id, team_id FROM core.player_match_stats
                                 UNION ALL
                                 SELECT season_id, match_id, player_id, team_id FROM core.lineup_players
                                 UNION ALL
                                 SELECT season_id, match_id, player_id, team_id FROM core.player_match_advanced
                               ) a ON a.season_id = m.season_id AND a.match_id = m.id
                               WHERE m.competition_season_id = ANY(%s)
                                 AND a.player_id = ANY(%s)
                                 AND a.team_id IS NOT NULL""",
                            (j_eds, resolved_pids),
                        ).fetchall():
                            rp_r = int(merged_root_map.get(int(pid_r), int(pid_r)))
                            entry_p_scopes.add((int(ed_r), rp_r, int(tid_r)))
                            covered_ed_roots.add((int(ed_r), rp_r))
                        unc_ed_ap_pairs = sorted({
                            (int(ed_c), int(ap))
                            for ed_c in j_eds
                            for rp_c in root_pids
                            if (int(ed_c), rp_c) not in covered_ed_roots
                            for ap in root_to_aliases.get(rp_c, {rp_c})
                        })
                        if unc_ed_ap_pairs and _can_del_agg_lazy():
                            for ed_r, pid_r, tid_r in agg_target.execute(
                                """SELECT DISTINCT pss.competition_season_id, pss.player_id, pss.team_id
                                   FROM agg.player_season_stats pss
                                   JOIN unnest(%s::integer[], %s::integer[]) AS ct(ed, pid)
                                     ON ct.ed = pss.competition_season_id AND ct.pid = pss.player_id""",
                                ([x[0] for x in unc_ed_ap_pairs], [x[1] for x in unc_ed_ap_pairs]),
                            ).fetchall():
                                rp_r = int(merged_root_map.get(int(pid_r), int(pid_r)))
                                entry_p_scopes.add((int(ed_r), rp_r, int(tid_r)))

                fact_changed_pids.update(j_pids)
                if entry_p_scopes:
                    fact_changed_pids.update(jp_s for _je_s, jp_s, _jt_s in entry_p_scopes)
                dirty_eds_all.update(j_eds)
                dirty_player_scopes.update(entry_p_scopes)
                dirty_team_scopes.update(entry_t_scopes)
                fact_touched_mids.update(j_mids)
                if asset_name == "pass6:discovered_eds":
                    checkpoint_refresh_seasons.update(j_seasons)
                else:
                    fact_touched_seasons.update(j_seasons)
                if not is_scoped_asset:
                    dirty_eds_full.update(j_eds)
                    fact_changed_pids_full.update(j_pids)
                    for jp in j_pids:
                        for je in j_eds:
                            fact_changed_pid_eds.add((jp, je))
                            fact_changed_pid_eds_full.add((jp, je))
                elif entry_p_scopes:
                    for je_s, jp_s, _jt_s in entry_p_scopes:
                        fact_changed_pid_eds.add((jp_s, je_s))
                for pair in data.get("recent") or ():
                    if isinstance(pair, (list, tuple)) and len(pair) == 2:
                        fact_touched_recent_sid_mids.add((int(pair[0]), int(pair[1])))
                for pair in data.get("shot_sid_mids") or ():
                    if isinstance(pair, (list, tuple)) and len(pair) == 2:
                        fact_touched_shot_sid_mids.add((int(pair[0]), int(pair[1])))
                for trip in data.get("changed_pm") or ():
                    if isinstance(trip, (list, tuple)) and len(trip) == 3:
                        fact_changed_pm.add((int(trip[0]), int(trip[1]), int(trip[2])))
                for quad in data.get("migrated_pm") or ():
                    if isinstance(quad, (list, tuple)) and len(quad) == 4:
                        fact_migrated_pm.add((int(quad[0]), int(quad[1]), int(quad[2]), int(quad[3])))
                raw_ps = data.get("pid_seasons")
                row_ps: list[tuple[int, int]] = []
                if raw_ps:
                    for ps in raw_ps:
                        if isinstance(ps, (list, tuple)) and len(ps) == 2:
                            row_ps.append((int(ps[0]), int(ps[1])))
                elif j_pids and j_seasons:
                    for jp in j_pids:
                        for js in j_seasons:
                            row_ps.append((jp, js))
                for ps_pair in row_ps:
                    fact_changed_pid_seasons.add(ps_pair)
                    if is_scoped_asset and entry_p_scopes:
                        rp_ps = int(merged_root_map.get(ps_pair[0], ps_pair[0]))
                        if rp_ps != ps_pair[0]:
                            fact_changed_pid_seasons.add((rp_ps, ps_pair[1]))
                    if not is_scoped_asset:
                        fact_changed_pid_seasons_full.add(ps_pair)
                if not is_scoped_asset and row_ps:
                    # R11-P1-1: Only mark (pid, season) as genuinely edition-less when either j_eds is
                    # empty OR every edition in j_eds still exists in core.competition_seasons and none
                    # belongs to season js. If an explicitly named edition in j_eds was deleted, keep
                    # its exact fact_changed_pid_eds_full boundary so surviving sibling editions stay intact!
                    if not j_eds:
                        editionless_full_pid_seasons.update(row_ps)
                    elif all(je in all_ns_ed_seasons for je in j_eds):
                        row_ed_seasons = {all_ns_ed_seasons[je] for je in j_eds}
                        for jp, js in row_ps:
                            if js not in row_ed_seasons:
                                editionless_full_pid_seasons.add((jp, js))
                # Astra R5 P1-8: Pair (pid, mid) strictly within each individual journal row (NEVER cross-journal Cartesian!)
                raw_pm = data.get("pid_mids")
                if raw_pm:
                    for pm_pair in raw_pm:
                        if isinstance(pm_pair, (list, tuple)) and len(pm_pair) == 2:
                            fact_changed_pid_mids.add((int(pm_pair[0]), int(pm_pair[1])))
                elif j_pids and j_mids:
                    for jp in j_pids:
                        for jm in j_mids:
                            fact_changed_pid_mids.add((jp, jm))

            summary["dirty_editions_queued"] = len(dirty_eds_all)
            has_pending_agg_work = bool(
                pending_assets or fact_changed_pids or fact_touched_mids or fact_changed_pm
                or fact_migrated_pm or fact_touched_recent_sid_mids or fact_touched_shot_sid_mids
            )
            if not has_pending_agg_work and not merged_root_map:
                pass
            elif not _can_del_agg_lazy():
                if has_pending_agg_work:
                    summary["status"] = "incomplete"
                    summary["agg_cleanup_skipped_no_privilege"] = True
            else:
                agg_fk_cols = set(_load_fk_refs(agg_target, "core.players", "agg"))
                agg_pid_cols = {
                    (r[0], r[1], r[2])
                    for r in agg_target.execute(
                        """SELECT c.table_schema, c.table_name, c.column_name
                           FROM information_schema.columns c
                           JOIN information_schema.tables t
                             ON t.table_schema = c.table_schema AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE'
                           WHERE c.table_schema = 'agg' AND c.column_name = 'player_id'"""
                    ).fetchall()
                }
                agg_player_targets = sorted(agg_fk_cols | agg_pid_cols)
                agg_table_cols: dict[str, set[str]] = defaultdict(set)
                for tname, cname in agg_target.execute(
                    """SELECT table_name, column_name
                       FROM information_schema.columns
                       WHERE table_schema = 'agg'"""
                ).fetchall():
                    agg_table_cols[tname].add(cname)

                merged_pids_all = sorted(merged_root_map.keys())
                affected_canon_pids = sorted(set(merged_root_map.values()))
                merged_and_canon_pids = sorted(set(merged_pids_all) | set(affected_canon_pids))
                live_changed_pids = sorted(fact_changed_pids - set(merged_pids_all))
                affected_seasons: set[int] = set(fact_touched_seasons)
                affected_seasons.update(int(s) for s, _m in fact_touched_recent_sid_mids)
                affected_seasons.update(int(s) for s, _m, _p in fact_changed_pm)
                affected_seasons.update(int(s) for s, _m, _fp, _tp in fact_migrated_pm)
                affected_seasons.update(int(s) for _p, s in fact_changed_pid_seasons)

                # Astra R5 P0-7 + P1-6 + P1-7 + Claude P2-3:
                # Preflight ALL frozen-round sibling/canon collisions, Pass 1 split frozen-round collisions/race reviews,
                # and differing first_z grade collisions, and durably persist EVERY review row on `conn` BEFORE
                # opening `agg_target.transaction()` so a crash after `agg_target` commits NEVER loses audit evidence!
                preflight_reviews: list[tuple[str, str, list[int], str, str]] = []
                if merged_pids_all or fact_migrated_pm:
                    # 1. Preflight frozen-round collisions across ALL merged losers AND canonical roots (Astra R5 P1-6!)
                    if merged_pids_all:
                        for frozen_tbl, ord_col in (("round_teams", "slot"), ("round_season_race", "rank")):
                            if frozen_tbl not in agg_table_cols:
                                continue
                            ft_id = sql.Identifier(frozen_tbl)
                            ord_id = sql.Identifier(ord_col)
                            f_rows = agg_target.execute(
                                sql.SQL(
                                    """SELECT competition_season_id, round_key, {o}, player_id, z
                                       FROM agg.{t}
                                       WHERE player_id = ANY(%s)"""
                                ).format(t=ft_id, o=ord_id),
                                (merged_and_canon_pids,),
                            ).fetchall()
                            by_grp: dict[tuple[int, str, int], list[tuple[int, int, float | None]]] = defaultdict(list)
                            for cs_id, rkey, ord_v, pid_v, z_v in f_rows:
                                pid_i = int(pid_v)
                                final_p = merged_root_map.get(pid_i, pid_i)
                                by_grp[(int(cs_id), str(rkey), final_p)].append(
                                    (pid_i, int(ord_v), float(z_v) if z_v is not None else None)
                                )
                            for (cs_id, rkey, final_p), items in sorted(by_grp.items()):
                                if len(items) <= 1:
                                    continue
                                ranked_items = sorted(
                                    items,
                                    key=lambda it: (
                                        0 if it[0] == final_p else 1,
                                        -(it[2] if it[2] is not None else -1e9),
                                        it[1],
                                        it[0],
                                    ),
                                )
                                for disp_pid, disp_ord, _disp_z in ranked_items[1:]:
                                    preflight_reviews.append((
                                        f"frozen_round_sibling:{frozen_tbl}:{cs_id}:{rkey}:{final_p}:{disp_pid}",
                                        f"player:{final_p}",
                                        [final_p, disp_pid],
                                        "FROZEN_ROUND_SIBLING_COLLISION",
                                        f"table=agg.{frozen_tbl};edition={cs_id};round={rkey};dropped_ord={disp_ord}",
                                    ))

                    # 2. Preflight Pass 1 split migrations on frozen agg.round_teams & agg.round_season_race (Astra R5 P1-7)
                    if fact_migrated_pm:
                        for m_sid, m_mid, m_from, m_to in sorted(fact_migrated_pm):
                            if "round_teams" in agg_table_cols:
                                rt_conflicts = agg_target.execute(
                                    """SELECT rt.competition_season_id, rt.round_key, rt.slot
                                       FROM agg.round_teams rt
                                       WHERE rt.season_id = %s AND rt.match_id = %s AND rt.player_id = %s
                                         AND EXISTS (
                                           SELECT 1 FROM core.player_match_stats pms
                                           WHERE pms.season_id = rt.season_id AND pms.match_id = rt.match_id AND pms.player_id = %s
                                         )
                                         AND EXISTS (
                                           SELECT 1 FROM agg.round_teams c
                                           WHERE c.competition_season_id = rt.competition_season_id
                                             AND c.round_key = rt.round_key
                                             AND c.player_id = %s
                                         )""",
                                    (m_sid, m_mid, m_from, m_to, m_to),
                                ).fetchall()
                                for cs_id, rkey, slot_v in rt_conflicts:
                                    preflight_reviews.append((
                                        f"frozen_round_split:{cs_id}:{rkey}:{m_mid}:{m_from}:{m_to}",
                                        f"player:{m_to}",
                                        [m_from, m_to],
                                        "FROZEN_ROUND_SPLIT_CONFLICT",
                                        f"table=agg.round_teams;edition={cs_id};round={rkey};match_id={m_mid};slot={slot_v}",
                                    ))
                            if "round_season_race" in agg_table_cols:
                                race_rows = agg_target.execute(
                                    """SELECT r.competition_season_id, r.round_key, r.rank
                                       FROM agg.round_season_race r
                                       JOIN core.matches m ON m.id = %s AND m.competition_season_id = r.competition_season_id
                                       WHERE r.player_id = %s""",
                                    (m_mid, m_from),
                                ).fetchall()
                                for cs_id, rkey, rank_v in race_rows:
                                    preflight_reviews.append((
                                        f"frozen_race_split:{cs_id}:{rkey}:{m_mid}:{m_from}:{m_to}",
                                        f"player:{m_from}",
                                        [m_from, m_to],
                                        "FROZEN_ROUND_SPLIT_RACE_REVIEW",
                                        f"table=agg.round_season_race;edition={cs_id};round={rkey};match_id={m_mid};rank={rank_v}",
                                    ))

                    # 3. Preflight agg.player_match_grades differing first_z collisions STRICTLY for Pass 1
                    #    migrated_pm cross-identity splits (c_pid -> h_pid)! Confirmed same-player merges
                    #    follow PN-69 (survivor's published first_z wins, redundant duplicate loser row deleted).
                    if "player_match_grades" in agg_table_cols and "first_z" in agg_table_cols["player_match_grades"]:
                        g_cols = agg_table_cols["player_match_grades"]
                        g_ts_sql = "graded_at" if "graded_at" in g_cols else "changed_at"
                        if fact_migrated_pm:
                            for m_sid, m_mid, m_from, m_to in sorted(fact_migrated_pm):
                                sp_grades = agg_target.execute(
                                    f"""SELECT player_id, first_z, {g_ts_sql}
                                        FROM agg.player_match_grades
                                        WHERE season_id = %s AND match_id = %s AND player_id = ANY(%s)""",
                                    (m_sid, m_mid, [m_from, m_to]),
                                ).fetchall()
                                if len(sp_grades) > 1 and len({r[1] for r in sp_grades}) > 1:
                                    detail = ",".join(f"{r[0]}:{r[1]}@{r[2]}" for r in sorted(sp_grades, key=lambda x: (str(x[2]), x[0])))
                                    preflight_reviews.append((
                                        f"grade_first_z_split_conflict:{m_sid}:{m_mid}:{m_from}:{m_to}",
                                        f"player:{m_to}",
                                        sorted({m_from, m_to}),
                                        "CONFLICTING_FIRST_Z_GRADE",
                                        f"season={m_sid};match_id={m_mid};grades={detail}",
                                    ))

                preflight_review_keys = {rk for rk, _rn, _rc, _rr, _rx in preflight_reviews}
                if preflight_reviews:
                    with conn.transaction():
                        with conn.cursor() as cur:
                            for rev_key, rev_name, rev_cands, rev_reason, rev_ctx in preflight_reviews:
                                record_review(cur, "player", "opta", rev_key, rev_name, rev_cands, rev_reason, context=rev_ctx)

                p6_chunk_sz = max(1, int(_PASS6_CHUNK_SIZE))
                special_agg_tbls = {"round_teams", "round_season_race", "player_match_grades", "player_grade_exclusions"}
                # PN-69 P1 + R14-P2-2: Collect ALL cross-identity split first_z guards from BOTH this run's
                # `fact_migrated_pm` AND durable pending `grade_first_z_split_conflict:*` reviews BEFORE
                # pre-purge discovery so BOTH pre-purge discovery AND Step 2b skip protected retained first_z rows!
                split_guard_by_from: dict[int, set[tuple[int, int, int]]] = defaultdict(set)
                for m_sid, m_mid, m_from, m_to in fact_migrated_pm:
                    split_guard_by_from[int(m_from)].add((int(m_sid), int(m_mid), int(m_to)))
                if merged_pids_all:
                    for (rk_sg,) in conn.execute(
                        """SELECT provider_key
                           FROM ops.identity_review
                           WHERE entity_type = 'player'
                             AND reason = 'CONFLICTING_FIRST_Z_GRADE'
                             AND status = 'pending'
                             AND provider_key LIKE 'grade_first_z_split_conflict:%'"""
                    ).fetchall():
                        parts_sg = str(rk_sg).split(":")
                        if len(parts_sg) == 5:
                            try:
                                sg_sid, sg_mid, sg_from, sg_to = int(parts_sg[1]), int(parts_sg[2]), int(parts_sg[3]), int(parts_sg[4])
                                split_guard_by_from[sg_from].add((sg_sid, sg_mid, sg_to))
                            except ValueError:
                                pass

                # R12-P1-1 + R12-P2-1 + R12-P2-2 + R13-P1-1 + R13-P2-1 + R14-P1-1 + R14-P1-2 + R14-P2-1 + R14-P2-2:
                # 1) Compute uncovered_full_ps strictly from editionless_full_pid_seasons (never subtracting
                #    covered_full_pid_seasons, so one explicit-edition journal never suppresses an independent
                #    edition-less journal for the same (player_id, season_id)!).
                # 2) Scan agg.* tables FIRST and live core appearances (PMS U LP U PMA) SECOND! Because
                #    calculator.py only publishes agg.* AFTER core commits, causal ordering guarantees any
                #    concurrently published edition observed in Step 1 (agg.*) already exists in core and is
                #    100% observed by Step 2 (core) -> queued in dirty_player_scopes!
                # 3) Discover ALL competition_season_id AND season_id values (incl. edition-only tables like
                #    agg.round_season_race resolved via core.competition_seasons, and cohort_id tables via
                #    agg.cohorts, while excluding protected retained first_z grades!) into checkpoint_refresh_seasons
                #    (NEVER widening cur_aff_seasons during the agg loop!) and durably persist into
                #    pass6:discovered_eds on `conn` BEFORE any agg_target mutation chunk!
                uncovered_full_ps = sorted(
                    (p, s) for p, s in editionless_full_pid_seasons if p not in merged_root_map
                )
                discovered_ed_ids: set[int] = set()
                discovered_seasons: set[int] = set()
                discovered_edless_pte: set[tuple[int, int, int]] = set()
                discovered_edless_pe: set[tuple[int, int]] = set()
                merged_ed_only_ids: set[int] = set()
                if uncovered_full_ps or merged_pids_all:
                    uf_pids_a = [p for p, _s in uncovered_full_ps]
                    uf_sids_a = [s for _p, s in uncovered_full_ps]
                    for sch_d, tbl_d, col_d in agg_player_targets:
                        tcols_d = agg_table_cols.get(tbl_d, set())
                        has_cs_d = "competition_season_id" in tcols_d
                        has_sid_d = "season_id" in tcols_d
                        has_coh_d = ("cohort_id" in tcols_d and "cohorts" in agg_table_cols)
                        if not has_cs_d and not has_sid_d and not has_coh_d:
                            continue
                        sch_id_d, tbl_id_d, col_id_d = sql.Identifier(sch_d), sql.Identifier(tbl_d), sql.Identifier(col_d)
                        if uncovered_full_ps and tbl_d not in special_agg_tbls and has_cs_d and has_sid_d:
                            if "team_id" in tcols_d:
                                for pid_u, tid_u, ed_u in agg_target.execute(
                                    sql.SQL(
                                        """SELECT DISTINCT {c}, team_id, competition_season_id
                                           FROM {s}.{t}
                                           WHERE ({c}, season_id) IN (SELECT * FROM unnest(%s::integer[], %s::smallint[]))
                                             AND competition_season_id IS NOT NULL
                                             AND team_id IS NOT NULL"""
                                    ).format(s=sch_id_d, t=tbl_id_d, c=col_id_d),
                                    (uf_pids_a, uf_sids_a),
                                ).fetchall():
                                    p_i, t_i, e_i = int(pid_u), int(tid_u), int(ed_u)
                                    discovered_edless_pte.add((p_i, t_i, e_i))
                                    discovered_edless_pe.add((p_i, e_i))
                                    discovered_ed_ids.add(e_i)
                                    dirty_eds_all.add(e_i)
                            else:
                                for pid_u, ed_u in agg_target.execute(
                                    sql.SQL(
                                        """SELECT DISTINCT {c}, competition_season_id
                                           FROM {s}.{t}
                                           WHERE ({c}, season_id) IN (SELECT * FROM unnest(%s::integer[], %s::smallint[]))
                                             AND competition_season_id IS NOT NULL"""
                                    ).format(s=sch_id_d, t=tbl_id_d, c=col_id_d),
                                    (uf_pids_a, uf_sids_a),
                                ).fetchall():
                                    p_i, e_i = int(pid_u), int(ed_u)
                                    discovered_edless_pe.add((p_i, e_i))
                                    discovered_ed_ids.add(e_i)
                                    dirty_eds_all.add(e_i)
                        if merged_pids_all:
                            for dup_chunk_d in _chunked(merged_pids_all, p6_chunk_sz):
                                if tbl_d == "player_match_grades" and "first_z" in tcols_d:
                                    chunk_sg_d = sorted({
                                        (sg_sid, sg_mid, int(d_p), sg_to)
                                        for d_p in dup_chunk_d
                                        for (sg_sid, sg_mid, sg_to) in split_guard_by_from.get(int(d_p), ())
                                    })
                                    if chunk_sg_d:
                                        pmg_disc_rows = agg_target.execute(
                                            sql.SQL(
                                                """SELECT DISTINCT g.season_id
                                                   FROM {s}.{t} g
                                                   WHERE g.{c} = ANY(%s)
                                                     AND g.season_id IS NOT NULL
                                                     AND NOT EXISTS (
                                                       SELECT 1
                                                       FROM unnest(%s::smallint[], %s::integer[], %s::integer[], %s::integer[])
                                                         AS sg(season_id, match_id, from_pid, to_pid)
                                                       JOIN agg.player_match_grades sp
                                                         ON sp.season_id = sg.season_id
                                                        AND sp.match_id = sg.match_id
                                                        AND sp.player_id = sg.to_pid
                                                       WHERE sg.season_id = g.season_id
                                                         AND sg.match_id = g.match_id
                                                         AND sg.from_pid = g.{c}
                                                         AND sp.first_z IS DISTINCT FROM g.first_z
                                                     )"""
                                            ).format(s=sch_id_d, t=tbl_id_d, c=col_id_d),
                                            (
                                                dup_chunk_d,
                                                [q[0] for q in chunk_sg_d],
                                                [q[1] for q in chunk_sg_d],
                                                [q[2] for q in chunk_sg_d],
                                                [q[3] for q in chunk_sg_d],
                                            ),
                                        ).fetchall()
                                    else:
                                        pmg_disc_rows = agg_target.execute(
                                            sql.SQL(
                                                """SELECT DISTINCT season_id
                                                   FROM {s}.{t}
                                                   WHERE {c} = ANY(%s)
                                                     AND season_id IS NOT NULL"""
                                            ).format(s=sch_id_d, t=tbl_id_d, c=col_id_d),
                                            (dup_chunk_d,),
                                        ).fetchall()
                                    for (sid_u,) in pmg_disc_rows:
                                        discovered_seasons.add(int(sid_u))
                                        checkpoint_refresh_seasons.add(int(sid_u))
                                elif has_cs_d and has_sid_d:
                                    for ed_u, sid_u in agg_target.execute(
                                        sql.SQL(
                                            """SELECT DISTINCT competition_season_id, season_id
                                               FROM {s}.{t}
                                               WHERE {c} = ANY(%s)
                                                 AND (competition_season_id IS NOT NULL OR season_id IS NOT NULL)"""
                                        ).format(s=sch_id_d, t=tbl_id_d, c=col_id_d),
                                        (dup_chunk_d,),
                                    ).fetchall():
                                        if ed_u is not None:
                                            discovered_ed_ids.add(int(ed_u))
                                            dirty_eds_all.add(int(ed_u))
                                        if sid_u is not None:
                                            discovered_seasons.add(int(sid_u))
                                            checkpoint_refresh_seasons.add(int(sid_u))
                                elif has_cs_d:
                                    for (ed_u,) in agg_target.execute(
                                        sql.SQL(
                                            """SELECT DISTINCT competition_season_id
                                               FROM {s}.{t}
                                               WHERE {c} = ANY(%s)
                                                 AND competition_season_id IS NOT NULL"""
                                        ).format(s=sch_id_d, t=tbl_id_d, c=col_id_d),
                                        (dup_chunk_d,),
                                    ).fetchall():
                                        ed_ui = int(ed_u)
                                        discovered_ed_ids.add(ed_ui)
                                        dirty_eds_all.add(ed_ui)
                                        merged_ed_only_ids.add(ed_ui)
                                elif has_sid_d:
                                    for (sid_u,) in agg_target.execute(
                                        sql.SQL(
                                            """SELECT DISTINCT season_id
                                               FROM {s}.{t}
                                               WHERE {c} = ANY(%s)
                                                 AND season_id IS NOT NULL"""
                                        ).format(s=sch_id_d, t=tbl_id_d, c=col_id_d),
                                        (dup_chunk_d,),
                                    ).fetchall():
                                        discovered_seasons.add(int(sid_u))
                                        checkpoint_refresh_seasons.add(int(sid_u))
                                elif has_coh_d:
                                    for (sid_u,) in agg_target.execute(
                                        sql.SQL(
                                            """SELECT DISTINCT co.season_id
                                               FROM {s}.{t} t
                                               JOIN agg.cohorts co ON co.id = t.cohort_id
                                               WHERE t.{c} = ANY(%s)
                                                 AND co.season_id IS NOT NULL"""
                                        ).format(s=sch_id_d, t=tbl_id_d, c=col_id_d),
                                        (dup_chunk_d,),
                                    ).fetchall():
                                        discovered_seasons.add(int(sid_u))
                                        checkpoint_refresh_seasons.add(int(sid_u))
                if merged_ed_only_ids:
                    for (sid_u,) in conn.execute(
                        """SELECT DISTINCT season_id
                           FROM core.competition_seasons
                           WHERE id = ANY(%s) AND season_id IS NOT NULL""",
                        (sorted(merged_ed_only_ids),),
                    ).fetchall():
                        discovered_seasons.add(int(sid_u))
                        checkpoint_refresh_seasons.add(int(sid_u))
                if uncovered_full_ps:
                    uf_pids = [p for p, _s in uncovered_full_ps]
                    uf_sids = [s for _p, s in uncovered_full_ps]
                    for ed_u, pid_u, tid_u in conn.execute(
                        """SELECT DISTINCT m.competition_season_id, a.player_id, a.team_id
                           FROM unnest(%s::integer[], %s::smallint[]) AS u(pid, sid)
                           JOIN (
                             SELECT season_id, match_id, player_id, team_id FROM core.player_match_stats
                             UNION ALL
                             SELECT season_id, match_id, player_id, team_id FROM core.lineup_players
                             UNION ALL
                             SELECT season_id, match_id, player_id, team_id FROM core.player_match_advanced
                           ) a ON a.player_id = u.pid AND a.season_id = u.sid
                           JOIN core.matches m ON m.id = a.match_id AND m.season_id = a.season_id
                           WHERE m.competition_season_id IS NOT NULL
                             AND a.team_id IS NOT NULL""",
                        (uf_pids, uf_sids),
                    ).fetchall():
                        ed_i = int(ed_u)
                        tid_i = int(tid_u)
                        rp_u = int(merged_root_map.get(int(pid_u), int(pid_u)))
                        if ed_i not in dirty_eds_full:
                            dirty_player_scopes.add((ed_i, rp_u, tid_i))
                        discovered_edless_pte.add((rp_u, tid_i, ed_i))
                        discovered_edless_pe.add((rp_u, ed_i))
                        discovered_ed_ids.add(ed_i)
                        dirty_eds_all.add(ed_i)
                        fact_changed_pids.add(rp_u)
                new_undurable_eds = discovered_ed_ids - already_journaled_eds
                new_undurable_seasons = discovered_seasons - already_journaled_seasons
                if new_undurable_eds or new_undurable_seasons:
                    all_disc_eds = sorted(prev_discovered_eds | new_undurable_eds)
                    all_disc_seasons = sorted(prev_discovered_seasons | new_undurable_seasons)
                    with conn.transaction():
                        with conn.cursor() as cur:
                            _record_agg_pending_tx(
                                cur,
                                "pass6:discovered_eds",
                                pids=(),
                                eds=all_disc_eds,
                                seasons=all_disc_seasons,
                                scoped_only=True,
                            )
                    if "pass6:discovered_eds" not in pending_assets:
                        pending_assets.append("pass6:discovered_eds")
                if discovered_ed_ids:
                    summary["dirty_editions_queued"] = len(dirty_eds_all)
                live_changed_pids = sorted(fact_changed_pids - set(merged_pids_all))

                late_frozen_reviews: list[tuple[str, str, list[int], str, str]] = []
                agg_chunks_failed = False
                if merged_pids_all or live_changed_pids or fact_changed_pm or fact_migrated_pm or fact_touched_recent_sid_mids or fact_touched_shot_sid_mids:
                    agg_table_pks = _load_agg_table_pks(agg_target)
                    merged_canon_chunks = _chunk_merged_by_canon(merged_root_map, p6_chunk_sz) if merged_pids_all else []

                    # 1. Frozen published round snapshots (agg.round_teams, agg.round_season_race) — Fable P0-1 + Astra R5 P1-6 & P1-7 + PN-71:
                    #    1a. Repoint verified Pass 1 split appearances on agg.round_teams (same match_id!) to their true owner.
                    if fact_migrated_pm and "round_teams" in agg_table_cols:
                        rt_ord_sql = _pk_order_sql(agg_table_pks.get("round_teams"), "rt")
                        for c_idx, mig_chunk in enumerate(_chunked(sorted(fact_migrated_pm), p6_chunk_sz)):
                            def _tx_rt_mig(_chunk=mig_chunk):
                                m_sids = [x[0] for x in _chunk]
                                m_mids = [x[1] for x in _chunk]
                                m_froms = [x[2] for x in _chunk]
                                agg_target.execute(
                                    sql.SQL(
                                        """SELECT 1 FROM agg.round_teams rt
                                           WHERE (rt.season_id, rt.match_id, rt.player_id) IN (
                                             SELECT * FROM unnest(%s::smallint[], %s::integer[], %s::integer[])
                                           )
                                           ORDER BY {ord} FOR UPDATE"""
                                    ).format(ord=rt_ord_sql),
                                    (m_sids, m_mids, m_froms),
                                )
                                for m_sid, m_mid, m_from, m_to in _chunk:
                                    agg_target.execute(
                                        """UPDATE agg.round_teams rt
                                           SET player_id = %s
                                           WHERE rt.season_id = %s AND rt.match_id = %s AND rt.player_id = %s
                                             AND EXISTS (
                                               SELECT 1 FROM core.player_match_stats pms
                                               WHERE pms.season_id = rt.season_id AND pms.match_id = rt.match_id AND pms.player_id = %s
                                             )
                                             AND NOT EXISTS (
                                               SELECT 1 FROM agg.round_teams c
                                               WHERE c.competition_season_id = rt.competition_season_id
                                                 AND c.round_key = rt.round_key
                                                 AND c.player_id = %s
                                             )""",
                                        (m_to, m_sid, m_mid, m_from, m_to, m_to),
                                    )
                            ok_tx, _ = _run_agg_tx_with_retry(agg_target, _tx_rt_mig, label=f"round_teams:mig:{c_idx}")
                            if not ok_tx:
                                agg_chunks_failed = True

                    #    1b. Unified canonical + merged-loser projection per (competition_season_id, round_key, final_pid),
                    #        chunked by canonical root group and PK-locked + PK-joined per table!
                    if merged_canon_chunks:
                        for frozen_tbl, ord_col in (("round_teams", "slot"), ("round_season_race", "rank")):
                            if frozen_tbl not in agg_table_cols:
                                continue
                            ft_id = sql.Identifier(frozen_tbl)
                            ord_id = sql.Identifier(ord_col)
                            ft_pk_sql = _pk_order_sql(agg_table_pks.get(frozen_tbl), "t")
                            for c_idx, dup_chunk in enumerate(merged_canon_chunks):
                                chunk_canons = sorted({merged_root_map[d] for d in dup_chunk})
                                chunk_all_pids = sorted(set(dup_chunk) | set(chunk_canons))

                                def _tx_frozen(_dups=dup_chunk, _all=chunk_all_pids, _ft=ft_id, _o=ord_id, _pko=ft_pk_sql):
                                    agg_target.execute(
                                        "CREATE TEMP TABLE _agg_merge_map(dup_pid integer PRIMARY KEY, canon_pid integer NOT NULL) ON COMMIT DROP"
                                    )
                                    agg_target.execute(
                                        "INSERT INTO _agg_merge_map(dup_pid, canon_pid) SELECT * FROM unnest(%s::integer[], %s::integer[]) ON CONFLICT DO NOTHING",
                                        (_dups, [merged_root_map[d] for d in _dups]),
                                    )
                                    agg_target.execute(
                                        sql.SQL("SELECT 1 FROM agg.{t} t WHERE t.player_id = ANY(%s) ORDER BY {ord} FOR UPDATE").format(
                                            t=_ft, ord=_pko,
                                        ),
                                        (_all,),
                                    )
                                    del_rows = agg_target.execute(
                                        sql.SQL(
                                            """WITH all_proj AS (
                                                 SELECT t.competition_season_id, t.round_key, t.{o} AS ord_val,
                                                        t.player_id,
                                                        COALESCE(m.canon_pid, t.player_id) AS final_pid,
                                                        (m.dup_pid IS NULL) AS is_canon,
                                                        t.z
                                                 FROM agg.{t} t
                                                 LEFT JOIN _agg_merge_map m ON m.dup_pid = t.player_id
                                                 WHERE m.dup_pid IS NOT NULL
                                                    OR t.player_id IN (SELECT DISTINCT canon_pid FROM _agg_merge_map)
                                               ),
                                               ranked AS (
                                                 SELECT competition_season_id, round_key, final_pid, player_id, ord_val,
                                                        row_number() OVER (
                                                          PARTITION BY competition_season_id, round_key, final_pid
                                                          ORDER BY is_canon DESC, z DESC NULLS LAST, ord_val ASC, player_id ASC
                                                        ) AS rn
                                                 FROM all_proj
                                               )
                                               DELETE FROM agg.{t} t
                                               USING ranked r
                                               WHERE t.competition_season_id = r.competition_season_id
                                                 AND t.round_key = r.round_key
                                                 AND t.{o} = r.ord_val
                                                 AND r.rn > 1
                                               RETURNING r.competition_season_id, r.round_key, r.final_pid, r.player_id, r.ord_val"""
                                        ).format(t=_ft, o=_o)
                                    ).fetchall()
                                    agg_target.execute(
                                        sql.SQL(
                                            "UPDATE agg.{t} d SET player_id = m.canon_pid FROM _agg_merge_map m WHERE d.player_id = m.dup_pid"
                                        ).format(t=_ft)
                                    )
                                    return del_rows

                                ok_tx, del_frozen_rows = _run_agg_tx_with_retry(
                                    agg_target, _tx_frozen, label=f"{frozen_tbl}:merged:{c_idx}",
                                )
                                if not ok_tx:
                                    agg_chunks_failed = True
                                elif del_frozen_rows:
                                    summary["agg_rows_deleted"] += len(del_frozen_rows)
                                    for cs_id_d, rkey_d, final_p_d, disp_p_d, disp_ord_d in del_frozen_rows:
                                        rk_late = f"frozen_round_sibling:{frozen_tbl}:{int(cs_id_d)}:{str(rkey_d)}:{int(final_p_d)}:{int(disp_p_d)}"
                                        if rk_late not in preflight_review_keys:
                                            preflight_review_keys.add(rk_late)
                                            late_frozen_reviews.append((
                                                rk_late,
                                                f"player:{int(final_p_d)}",
                                                [int(final_p_d), int(disp_p_d)],
                                                "FROZEN_ROUND_SIBLING_COLLISION",
                                                f"table=agg.{frozen_tbl};edition={int(cs_id_d)};round={str(rkey_d)};dropped_ord={int(disp_ord_d)}",
                                            ))

                    # 2. Match-level grades with immutable first_z (agg.player_match_grades & exclusions) — Astra P0-10 & R5 P0-7 + PN-69 + PN-71:
                    if "player_match_grades" in agg_table_cols:
                        g_cols = agg_table_cols["player_match_grades"]
                        has_graded_at = "graded_at" in g_cols
                        has_first_z = "first_z" in g_cols
                        pmg_pk_cols = agg_table_pks.get("player_match_grades")
                        pmg_pk_sql = _pk_order_sql(pmg_pk_cols, "g")
                        # 2a. Explicit Pass 1 split migrations (from_pid -> to_pid) preserving first_z!
                        if fact_migrated_pm:
                            fz_guard_sp = (
                                """AND NOT EXISTS (
                                     SELECT 1 FROM agg.player_match_grades c
                                     WHERE c.season_id = g.season_id AND c.match_id = g.match_id
                                       AND c.player_id = %s AND c.first_z IS DISTINCT FROM g.first_z
                                   )"""
                                if has_first_z
                                else ""
                            )
                            for c_idx, mig_chunk in enumerate(_chunked(sorted(fact_migrated_pm), p6_chunk_sz)):
                                def _tx_pmg_mig(_chunk=mig_chunk):
                                    lock_triples = sorted({
                                        (s, m, p) for s, m, mf, mt in _chunk for p in (mf, mt)
                                    })
                                    agg_target.execute(
                                        sql.SQL(
                                            """SELECT 1 FROM agg.player_match_grades g
                                               WHERE (g.season_id, g.match_id, g.player_id) IN (
                                                 SELECT * FROM unnest(%s::smallint[], %s::integer[], %s::integer[])
                                               )
                                               ORDER BY {ord} FOR UPDATE"""
                                        ).format(ord=pmg_pk_sql),
                                        ([x[0] for x in lock_triples], [x[1] for x in lock_triples], [x[2] for x in lock_triples]),
                                    )
                                    del_cnt = 0
                                    for m_sid, m_mid, m_from, m_to in _chunk:
                                        agg_target.execute(
                                            """UPDATE agg.player_match_grades g
                                               SET player_id = %s
                                               WHERE g.season_id = %s AND g.match_id = %s AND g.player_id = %s
                                                 AND EXISTS (
                                                   SELECT 1 FROM core.player_match_stats pms
                                                   WHERE pms.season_id = g.season_id AND pms.match_id = g.match_id AND pms.player_id = %s
                                                 )
                                                 AND NOT EXISTS (
                                                   SELECT 1 FROM agg.player_match_grades c
                                                   WHERE c.season_id = g.season_id AND c.match_id = g.match_id AND c.player_id = %s
                                                 )""",
                                            (m_to, m_sid, m_mid, m_from, m_to, m_to),
                                        )
                                        params_md = (m_sid, m_mid, m_from, m_from, m_to) if has_first_z else (m_sid, m_mid, m_from, m_from)
                                        r_md = agg_target.execute(
                                            f"""DELETE FROM agg.player_match_grades g
                                                WHERE g.season_id = %s AND g.match_id = %s AND g.player_id = %s
                                                  AND NOT EXISTS (
                                                    SELECT 1 FROM core.player_match_stats pms
                                                    WHERE pms.season_id = g.season_id AND pms.match_id = g.match_id AND pms.player_id = %s
                                                  )
                                                  {fz_guard_sp}""",
                                            params_md,
                                        )
                                        del_cnt += r_md.rowcount or 0
                                    return del_cnt

                                ok_tx, del_cnt = _run_agg_tx_with_retry(
                                    agg_target, _tx_pmg_mig, label=f"player_match_grades:mig:{c_idx}",
                                )
                                if not ok_tx:
                                    agg_chunks_failed = True
                                else:
                                    summary["agg_rows_deleted"] += int(del_cnt or 0)

                        # 2b. Merged losers (PN-69 + PN-71): survivor's published first_z wins! Chunked by canonical root,
                        #     PK-locked before coalescing NULLs, migrating where survivor lacks a grade, and deleting duplicates.
                        #     Strictly preserves any row protected by a cross-identity Pass 1 split CONFLICTING_FIRST_Z_GRADE!
                        if merged_canon_chunks:
                            order_sql = (
                                "g.season_id, g.match_id, m.canon_pid, g.graded_at ASC, g.changed_at ASC, g.player_id ASC"
                                if has_graded_at
                                else "g.season_id, g.match_id, m.canon_pid, g.changed_at ASC, g.player_id ASC"
                            )
                            set_ga_sql = ", graded_at = least(c.graded_at, coal.graded_at)" if has_graded_at else ""
                            sel_ga_sql = ", g.graded_at" if has_graded_at else ""
                            for c_idx, dup_chunk in enumerate(merged_canon_chunks):
                                chunk_canons = sorted({merged_root_map[d] for d in dup_chunk})
                                chunk_split_quads = sorted({
                                    (sg_sid, sg_mid, int(d), sg_to)
                                    for d in dup_chunk
                                    for (sg_sid, sg_mid, sg_to) in split_guard_by_from.get(int(d), ())
                                })
                                chunk_all_pids = sorted(
                                    set(dup_chunk) | set(chunk_canons) | {q[3] for q in chunk_split_quads}
                                )

                                def _tx_pmg_merged(_dups=dup_chunk, _all=chunk_all_pids, _sg_quads=chunk_split_quads):
                                    agg_target.execute(
                                        "CREATE TEMP TABLE _agg_merge_map(dup_pid integer PRIMARY KEY, canon_pid integer NOT NULL) ON COMMIT DROP"
                                    )
                                    agg_target.execute(
                                        "INSERT INTO _agg_merge_map(dup_pid, canon_pid) SELECT * FROM unnest(%s::integer[], %s::integer[]) ON CONFLICT DO NOTHING",
                                        (_dups, [merged_root_map[d] for d in _dups]),
                                    )
                                    agg_target.execute(
                                        sql.SQL("SELECT 1 FROM agg.player_match_grades g WHERE g.player_id = ANY(%s) ORDER BY {ord} FOR UPDATE").format(
                                            ord=pmg_pk_sql,
                                        ),
                                        (_all,),
                                    )
                                    has_sg = bool(has_first_z and _sg_quads)
                                    if has_sg:
                                        agg_target.execute(
                                            """CREATE TEMP TABLE _agg_split_fz_guard(
                                                 season_id smallint NOT NULL,
                                                 match_id integer NOT NULL,
                                                 from_pid integer NOT NULL,
                                                 to_pid integer NOT NULL
                                               ) ON COMMIT DROP"""
                                        )
                                        agg_target.execute(
                                            """INSERT INTO _agg_split_fz_guard(season_id, match_id, from_pid, to_pid)
                                               SELECT * FROM unnest(%s::smallint[], %s::integer[], %s::integer[], %s::integer[])""",
                                            (
                                                [q[0] for q in _sg_quads],
                                                [q[1] for q in _sg_quads],
                                                [q[2] for q in _sg_quads],
                                                [q[3] for q in _sg_quads],
                                            ),
                                        )
                                    sg_excl_sql = (
                                        """AND NOT EXISTS (
                                             SELECT 1 FROM _agg_split_fz_guard sg
                                             JOIN agg.player_match_grades sp
                                               ON sp.season_id = sg.season_id AND sp.match_id = sg.match_id
                                              AND sp.player_id = sg.to_pid
                                             WHERE sg.season_id = g.season_id AND sg.match_id = g.match_id
                                               AND sg.from_pid = g.player_id
                                               AND sp.first_z IS DISTINCT FROM g.first_z
                                           )"""
                                        if has_sg
                                        else ""
                                    )
                                    if has_first_z:
                                        agg_target.execute(
                                            f"""WITH coal AS (
                                                  SELECT DISTINCT ON (g.season_id, g.match_id, m.canon_pid)
                                                         g.season_id, g.match_id, m.canon_pid, g.first_z{sel_ga_sql}
                                                  FROM agg.player_match_grades g
                                                  JOIN _agg_merge_map m ON m.dup_pid = g.player_id
                                                  WHERE g.first_z IS NOT NULL
                                                    {sg_excl_sql}
                                                  ORDER BY {order_sql}
                                                )
                                                UPDATE agg.player_match_grades c
                                                SET first_z = coal.first_z{set_ga_sql}
                                                FROM coal
                                                WHERE c.season_id = coal.season_id AND c.match_id = coal.match_id
                                                  AND c.player_id = coal.canon_pid AND c.first_z IS NULL"""
                                        )
                                    mig_rows = agg_target.execute(
                                        f"""WITH cand AS (
                                              SELECT DISTINCT ON (g.season_id, g.match_id, m.canon_pid)
                                                     g.season_id, g.match_id, g.player_id AS dup_pid, m.canon_pid
                                              FROM agg.player_match_grades g
                                              JOIN _agg_merge_map m ON m.dup_pid = g.player_id
                                              WHERE EXISTS (
                                                SELECT 1 FROM core.player_match_stats pms
                                                WHERE pms.season_id = g.season_id AND pms.match_id = g.match_id AND pms.player_id = m.canon_pid
                                              )
                                              AND NOT EXISTS (
                                                SELECT 1 FROM agg.player_match_grades c
                                                WHERE c.season_id = g.season_id AND c.match_id = g.match_id AND c.player_id = m.canon_pid
                                              )
                                              {sg_excl_sql}
                                              ORDER BY {order_sql}
                                            )
                                            UPDATE agg.player_match_grades g
                                            SET player_id = cand.canon_pid
                                            FROM cand
                                            WHERE g.season_id = cand.season_id AND g.match_id = cand.match_id AND g.player_id = cand.dup_pid
                                            RETURNING g.season_id, g.match_id"""
                                    ).fetchall()
                                    del_rows = agg_target.execute(
                                        f"""DELETE FROM agg.player_match_grades g
                                            WHERE g.player_id = ANY(%s)
                                              {sg_excl_sql}
                                            RETURNING g.season_id, g.match_id""",
                                        (_dups,),
                                    ).fetchall()
                                    return mig_rows, del_rows

                                ok_tx, pmg_res = _run_agg_tx_with_retry(
                                    agg_target, _tx_pmg_merged, label=f"player_match_grades:merged:{c_idx}",
                                )
                                if not ok_tx:
                                    agg_chunks_failed = True
                                else:
                                    mig_rows, del_m_rows = pmg_res
                                    for r_s, r_m in mig_rows:
                                        checkpoint_refresh_seasons.add(int(r_s))
                                        fact_touched_mids.add(int(r_m))
                                    summary["agg_rows_deleted"] += len(del_m_rows)
                                    for r_s, r_m in del_m_rows:
                                        checkpoint_refresh_seasons.add(int(r_s))
                                        fact_touched_mids.add(int(r_m))

                        # 2c. Explicitly invalidated live player-match rows (ONLY when source player_match_stats was actually removed — Astra R4 P0-5!)
                        if fact_changed_pm:
                            pmg_sch_id, pmg_tbl_id = sql.Identifier("agg"), sql.Identifier("player_match_grades")
                            pmg_live_w = sql.SQL(
                                """(g.season_id, g.match_id, g.player_id) IN (
                                     SELECT * FROM unnest(%s::smallint[], %s::integer[], %s::integer[])
                                   )
                                   AND NOT EXISTS (
                                     SELECT 1 FROM core.player_match_stats pms
                                     WHERE pms.season_id = g.season_id AND pms.match_id = g.match_id AND pms.player_id = g.player_id
                                   )"""
                            )
                            for c_idx, pm_chunk in enumerate(_chunked(sorted(fact_changed_pm), p6_chunk_sz)):
                                def _tx_pmg_live(_chunk=pm_chunk):
                                    return _delete_agg_pk_ordered(
                                        agg_target, pmg_sch_id, pmg_tbl_id, "g", pmg_pk_cols, pmg_live_w,
                                        ([x[0] for x in _chunk], [x[1] for x in _chunk], [x[2] for x in _chunk]),
                                    )

                                ok_tx, del_cnt = _run_agg_tx_with_retry(
                                    agg_target, _tx_pmg_live, label=f"player_match_grades:live:{c_idx}",
                                )
                                if not ok_tx:
                                    agg_chunks_failed = True
                                else:
                                    summary["agg_rows_deleted"] += int(del_cnt or 0)

                    if "player_grade_exclusions" in agg_table_cols:
                        pge_pk_cols = agg_table_pks.get("player_grade_exclusions")
                        pge_sch_id, pge_tbl_id = sql.Identifier("agg"), sql.Identifier("player_grade_exclusions")
                        if merged_pids_all:
                            for c_idx, dup_chunk in enumerate(_chunked(merged_pids_all, p6_chunk_sz)):
                                def _tx_pge_m(_dups=dup_chunk):
                                    return _delete_agg_pk_ordered(
                                        agg_target, pge_sch_id, pge_tbl_id, "t", pge_pk_cols,
                                        sql.SQL("t.player_id = ANY(%s)"), (_dups,),
                                    )

                                ok_tx, del_cnt = _run_agg_tx_with_retry(
                                    agg_target, _tx_pge_m, label=f"player_grade_exclusions:merged:{c_idx}",
                                )
                                if not ok_tx:
                                    agg_chunks_failed = True
                                else:
                                    summary["agg_rows_deleted"] += int(del_cnt or 0)
                        if fact_changed_pm:
                            pge_live_w = sql.SQL(
                                """(t.season_id, t.match_id, t.player_id) IN (
                                     SELECT * FROM unnest(%s::smallint[], %s::integer[], %s::integer[])
                                   )
                                   AND NOT EXISTS (
                                     SELECT 1 FROM core.player_match_stats pms
                                     WHERE pms.season_id = t.season_id AND pms.match_id = t.match_id AND pms.player_id = t.player_id
                                   )"""
                            )
                            for c_idx, pm_chunk in enumerate(_chunked(sorted(fact_changed_pm), p6_chunk_sz)):
                                def _tx_pge_l(_chunk=pm_chunk):
                                    return _delete_agg_pk_ordered(
                                        agg_target, pge_sch_id, pge_tbl_id, "t", pge_pk_cols, pge_live_w,
                                        ([x[0] for x in _chunk], [x[1] for x in _chunk], [x[2] for x in _chunk]),
                                    )

                                ok_tx, del_cnt = _run_agg_tx_with_retry(
                                    agg_target, _tx_pge_l, label=f"player_grade_exclusions:live:{c_idx}",
                                )
                                if not ok_tx:
                                    agg_chunks_failed = True
                                else:
                                    summary["agg_rows_deleted"] += int(del_cnt or 0)

                    # 3. Rebuilt season/edition/cohort/match agg tables (strict per-(pid, scope) pairing — Astra R4 P1-7 & R5 P1-8,
                    #    per-table PK-sorted & PK-joined chunked transactions with 6-attempt deadlock retry — PN-71,
                    #    and strict pre-discovered club+edition scoping — R9-P1-1 + R13-P1-1!):
                    live_changed_pids_full = sorted(
                        p for p in fact_changed_pids_full if p not in merged_root_map
                    )
                    live_pid_seasons_list = sorted(
                        (p, s) for p, s in fact_changed_pid_seasons if p not in merged_root_map
                    )
                    live_pid_mids_list = sorted(
                        (p, m) for p, m in fact_changed_pid_mids if p not in merged_root_map
                    )
                    live_pid_eds_full_list = sorted(
                        (p, e) for p, e in fact_changed_pid_eds_full if p not in merged_root_map
                    )
                    live_pid_eds_list = sorted(
                        {(p, e) for p, e in fact_changed_pid_eds if p not in merged_root_map}
                        | {(p, e) for e, p, _t in dirty_player_scopes if p not in merged_root_map}
                        | {(p, e) for p, e in discovered_edless_pe if p not in merged_root_map}
                    )
                    live_player_scopes_list = sorted(
                        {(p, t, e) for e, p, t in dirty_player_scopes if p not in merged_root_map}
                        | {(p, t, e) for p, t, e in discovered_edless_pte if p not in merged_root_map}
                    )
                    dirty_eds_full_list = sorted(dirty_eds_full)
                    handled_probable = False
                    for sch, tbl, col in agg_player_targets:
                        if tbl in special_agg_tbls:
                            continue
                        tcols = agg_table_cols.get(tbl, set())
                        sch_id, tbl_id, col_id = sql.Identifier(sch), sql.Identifier(tbl), sql.Identifier(col)
                        tbl_pk_cols = agg_table_pks.get(tbl)

                        if tbl == "match_probable_lineup_players":
                            if handled_probable:
                                continue
                            handled_probable = True
                            mpl_sch_id, mpl_tbl_id = sql.Identifier("agg"), sql.Identifier("match_probable_lineups")
                            mpl_pk_cols = agg_table_pks.get("match_probable_lineups")
                            # Delete parent agg.match_probable_lineups (ON DELETE CASCADE) so no partial 10-man header remains!
                            if merged_pids_all:
                                mpl_m_w = sql.SQL(
                                    """EXISTS (
                                         SELECT 1 FROM agg.match_probable_lineup_players p
                                         WHERE p.match_id = l.match_id AND p.team_id = l.team_id
                                           AND (p.player_id = ANY(%s) OR p.replaces_player_id = ANY(%s))
                                       )"""
                                )
                                for c_idx, dup_chunk in enumerate(_chunked(merged_pids_all, p6_chunk_sz)):
                                    def _tx_mpl_m(_dups=dup_chunk):
                                        return _delete_agg_pk_ordered(
                                            agg_target, mpl_sch_id, mpl_tbl_id, "l", mpl_pk_cols, mpl_m_w,
                                            (_dups, _dups), for_update_of=True,
                                        )

                                    ok_tx, del_cnt = _run_agg_tx_with_retry(
                                        agg_target, _tx_mpl_m, label=f"match_probable_lineups:merged:{c_idx}",
                                    )
                                    if not ok_tx:
                                        agg_chunks_failed = True
                                    else:
                                        summary["agg_rows_deleted"] += int(del_cnt or 0)
                            if live_pid_mids_list:
                                mpl_l_w = sql.SQL(
                                    """EXISTS (
                                         SELECT 1
                                         FROM unnest(%s::integer[], %s::integer[]) AS u(pid, mid)
                                         JOIN agg.match_probable_lineup_players p
                                           ON p.match_id = u.mid AND p.match_id = l.match_id AND p.team_id = l.team_id
                                         WHERE p.player_id = u.pid OR p.replaces_player_id = u.pid
                                       )"""
                                )
                                for c_idx, pm_chunk in enumerate(_chunked(live_pid_mids_list, p6_chunk_sz)):
                                    def _tx_mpl_l(_chunk=pm_chunk):
                                        return _delete_agg_pk_ordered(
                                            agg_target, mpl_sch_id, mpl_tbl_id, "l", mpl_pk_cols, mpl_l_w,
                                            ([x[0] for x in _chunk], [x[1] for x in _chunk]), for_update_of=True,
                                        )

                                    ok_tx, del_cnt = _run_agg_tx_with_retry(
                                        agg_target, _tx_mpl_l, label=f"match_probable_lineups:live:{c_idx}",
                                    )
                                    if not ok_tx:
                                        agg_chunks_failed = True
                                    else:
                                        summary["agg_rows_deleted"] += int(del_cnt or 0)
                            continue

                        if tbl == "player_returns":
                            pr_sch_id, pr_tbl_id = sql.Identifier("agg"), sql.Identifier("player_returns")
                            pr_pk_cols = agg_table_pks.get("player_returns")
                            if merged_pids_all:
                                for c_idx, dup_chunk in enumerate(_chunked(merged_pids_all, p6_chunk_sz)):
                                    def _tx_pr_m(_dups=dup_chunk):
                                        return _delete_agg_pk_ordered(
                                            agg_target, pr_sch_id, pr_tbl_id, "r", pr_pk_cols,
                                            sql.SQL("r.player_id = ANY(%s)"), (_dups,),
                                        )

                                    ok_tx, del_cnt = _run_agg_tx_with_retry(
                                        agg_target, _tx_pr_m, label=f"player_returns:merged:{c_idx}",
                                    )
                                    if not ok_tx:
                                        agg_chunks_failed = True
                                    else:
                                        summary["agg_rows_deleted"] += int(del_cnt or 0)
                            if live_pid_mids_list:
                                pr_l_w = sql.SQL(
                                    """EXISTS (
                                         SELECT 1
                                         FROM unnest(%s::integer[], %s::integer[]) AS u(pid, mid)
                                         JOIN core.matches m ON m.id = u.mid
                                         WHERE u.pid = r.player_id
                                           AND m.match_date IS NOT NULL
                                           AND m.match_date >= r.absent_from - 30
                                           AND m.match_date <= r.returned_on + 30
                                       )"""
                                )
                                for c_idx, pm_chunk in enumerate(_chunked(live_pid_mids_list, p6_chunk_sz)):
                                    def _tx_pr_l(_chunk=pm_chunk):
                                        return _delete_agg_pk_ordered(
                                            agg_target, pr_sch_id, pr_tbl_id, "r", pr_pk_cols, pr_l_w,
                                            ([x[0] for x in _chunk], [x[1] for x in _chunk]), for_update_of=True,
                                        )

                                    ok_tx, del_cnt = _run_agg_tx_with_retry(
                                        agg_target, _tx_pr_l, label=f"player_returns:live:{c_idx}",
                                    )
                                    if not ok_tx:
                                        agg_chunks_failed = True
                                    else:
                                        summary["agg_rows_deleted"] += int(del_cnt or 0)
                            continue

                        if merged_pids_all:
                            has_season_col = "season_id" in tcols
                            gen_m_w = sql.SQL("t.{c} = ANY(%s)").format(c=col_id)
                            for c_idx, dup_chunk in enumerate(_chunked(merged_pids_all, p6_chunk_sz)):
                                def _tx_gen_m(_dups=dup_chunk, _s=sch_id, _t=tbl_id, _pks=tbl_pk_cols, _w=gen_m_w, _hs=has_season_col):
                                    if _hs:
                                        return _delete_agg_pk_ordered(
                                            agg_target, _s, _t, "t", _pks, _w, (_dups,), returning_season=True,
                                        )
                                    return _delete_agg_pk_ordered(agg_target, _s, _t, "t", _pks, _w, (_dups,)), []

                                ok_tx, m_res = _run_agg_tx_with_retry(
                                    agg_target, _tx_gen_m, label=f"{tbl}:merged:{c_idx}",
                                )
                                if not ok_tx:
                                    agg_chunks_failed = True
                                else:
                                    del_cnt, del_seasons = m_res
                                    summary["agg_rows_deleted"] += int(del_cnt or 0)
                                    for ds in del_seasons:
                                        checkpoint_refresh_seasons.add(ds)

                        if live_changed_pids:
                            # Astra R6 players.py #2 & R9-P1-1: Order specificity strictly as:
                            # 1) match_id -> exact (player_id, match_id)
                            # 2) competition_season_id + team_id (e.g. agg.player_season_stats, agg.player_list_teams)
                            #    -> scoped entries delete ONLY (player_id, team_id, competition_season_id), preserving
                            #       unaffected clubs in the same edition & other editions in the same season_id!
                            # 3) competition_season_id without team_id (e.g. agg.player_list_editions/positions,
                            #    agg.player_season_positions/heatmaps, agg.player_grade_editions)
                            #    -> delete ONLY (player_id, competition_season_id), preserving other editions!
                            # 4) season_id (season-wide tables) -> delete (player_id, season_id)
                            # 5) cohort_id -> delete by cohort season
                            if "match_id" in tcols:
                                l_mid_w = sql.SQL(
                                    "(t.{c}, t.match_id) IN (SELECT * FROM unnest(%s::integer[], %s::integer[]))"
                                ).format(c=col_id)
                                for c_idx, pm_chunk in enumerate(_chunked(live_pid_mids_list, p6_chunk_sz)):
                                    def _tx_l_mid(_chunk=pm_chunk, _s=sch_id, _t=tbl_id, _pks=tbl_pk_cols, _w=l_mid_w):
                                        return _delete_agg_pk_ordered(
                                            agg_target, _s, _t, "t", _pks, _w,
                                            ([x[0] for x in _chunk], [x[1] for x in _chunk]),
                                        )

                                    ok_tx, del_cnt = _run_agg_tx_with_retry(agg_target, _tx_l_mid, label=f"{tbl}:live_mid:{c_idx}")
                                    if not ok_tx:
                                        agg_chunks_failed = True
                                    else:
                                        summary["agg_rows_deleted"] += int(del_cnt or 0)
                            elif "competition_season_id" in tcols and "team_id" in tcols:
                                # R9-P1-1 + R10-P1-2 + R13-P1-1:
                                # 1) Scoped & pre-discovered edition-less targets purge strictly by (player_id, team_id, competition_season_id).
                                # 2) Explicit full-edition targets purge by (player_id, competition_season_id).
                                # NEVER runs blind WHERE (player_id, season_id) deletes on edition-bearing tables!
                                if live_player_scopes_list:
                                    l_pte_w = sql.SQL(
                                        "(t.{c}, t.team_id, t.competition_season_id) IN (SELECT * FROM unnest(%s::integer[], %s::integer[], %s::integer[]))"
                                    ).format(c=col_id)
                                    for c_idx, pte_chunk in enumerate(_chunked(live_player_scopes_list, p6_chunk_sz)):
                                        def _tx_l_pte(_chunk=pte_chunk, _s=sch_id, _t=tbl_id, _pks=tbl_pk_cols, _w=l_pte_w):
                                            return _delete_agg_pk_ordered(
                                                agg_target, _s, _t, "t", _pks, _w,
                                                ([x[0] for x in _chunk], [x[1] for x in _chunk], [x[2] for x in _chunk]),
                                            )

                                        ok_tx, del_cnt = _run_agg_tx_with_retry(agg_target, _tx_l_pte, label=f"{tbl}:live_pte:{c_idx}")
                                        if not ok_tx:
                                            agg_chunks_failed = True
                                        else:
                                            summary["agg_rows_deleted"] += int(del_cnt or 0)
                                if live_pid_eds_full_list:
                                    l_ed_f_w = sql.SQL(
                                        "(t.{c}, t.competition_season_id) IN (SELECT * FROM unnest(%s::integer[], %s::integer[]))"
                                    ).format(c=col_id)
                                    for c_idx, pe_chunk in enumerate(_chunked(live_pid_eds_full_list, p6_chunk_sz)):
                                        def _tx_l_ed_f(_chunk=pe_chunk, _s=sch_id, _t=tbl_id, _pks=tbl_pk_cols, _w=l_ed_f_w):
                                            return _delete_agg_pk_ordered(
                                                agg_target, _s, _t, "t", _pks, _w,
                                                ([x[0] for x in _chunk], [x[1] for x in _chunk]),
                                            )

                                        ok_tx, del_cnt = _run_agg_tx_with_retry(agg_target, _tx_l_ed_f, label=f"{tbl}:live_ed_full:{c_idx}")
                                        if not ok_tx:
                                            agg_chunks_failed = True
                                        else:
                                            summary["agg_rows_deleted"] += int(del_cnt or 0)
                                if not live_pid_eds_full_list and not discovered_edless_pte and live_changed_pids_full and dirty_eds_full_list:
                                    l_ed_fb_w = sql.SQL(
                                        "t.{c} = ANY(%s) AND t.competition_season_id = ANY(%s)"
                                    ).format(c=col_id)
                                    for c_idx, lp_chunk in enumerate(_chunked(live_changed_pids_full, p6_chunk_sz)):
                                        def _tx_l_ed_fb(_chunk=lp_chunk, _s=sch_id, _t=tbl_id, _pks=tbl_pk_cols, _w=l_ed_fb_w):
                                            return _delete_agg_pk_ordered(
                                                agg_target, _s, _t, "t", _pks, _w, (_chunk, dirty_eds_full_list),
                                            )

                                        ok_tx, del_cnt = _run_agg_tx_with_retry(agg_target, _tx_l_ed_fb, label=f"{tbl}:live_ed_full_fb:{c_idx}")
                                        if not ok_tx:
                                            agg_chunks_failed = True
                                        else:
                                            summary["agg_rows_deleted"] += int(del_cnt or 0)
                            elif "competition_season_id" in tcols:
                                # R9-P1-1 + R10-P1-2 + R13-P1-1: Edition-scoped tables (e.g. agg.player_list_editions/positions,
                                # agg.player_grade_editions) delete strictly by exact pre-discovered (player_id, competition_season_id) —
                                # NEVER blind WHERE (player_id, season_id) deletes!
                                if live_pid_eds_list:
                                    l_ed_w = sql.SQL(
                                        "(t.{c}, t.competition_season_id) IN (SELECT * FROM unnest(%s::integer[], %s::integer[]))"
                                    ).format(c=col_id)
                                    for c_idx, pe_chunk in enumerate(_chunked(live_pid_eds_list, p6_chunk_sz)):
                                        def _tx_l_ed(_chunk=pe_chunk, _s=sch_id, _t=tbl_id, _pks=tbl_pk_cols, _w=l_ed_w):
                                            return _delete_agg_pk_ordered(
                                                agg_target, _s, _t, "t", _pks, _w,
                                                ([x[0] for x in _chunk], [x[1] for x in _chunk]),
                                            )

                                        ok_tx, del_cnt = _run_agg_tx_with_retry(agg_target, _tx_l_ed, label=f"{tbl}:live_ed:{c_idx}")
                                        if not ok_tx:
                                            agg_chunks_failed = True
                                        else:
                                            summary["agg_rows_deleted"] += int(del_cnt or 0)
                                if not live_pid_eds_list and live_changed_pids_full and dirty_eds_full_list:
                                    l_ed_fb_w = sql.SQL(
                                        "t.{c} = ANY(%s) AND t.competition_season_id = ANY(%s)"
                                    ).format(c=col_id)
                                    for c_idx, lp_chunk in enumerate(_chunked(live_changed_pids_full, p6_chunk_sz)):
                                        def _tx_l_ed_fb(_chunk=lp_chunk, _s=sch_id, _t=tbl_id, _pks=tbl_pk_cols, _w=l_ed_fb_w):
                                            return _delete_agg_pk_ordered(
                                                agg_target, _s, _t, "t", _pks, _w, (_chunk, dirty_eds_full_list),
                                            )

                                        ok_tx, del_cnt = _run_agg_tx_with_retry(agg_target, _tx_l_ed_fb, label=f"{tbl}:live_ed_fb:{c_idx}")
                                        if not ok_tx:
                                            agg_chunks_failed = True
                                        else:
                                            summary["agg_rows_deleted"] += int(del_cnt or 0)
                            elif "season_id" in tcols and live_pid_seasons_list:
                                l_sid_w = sql.SQL(
                                    "(t.{c}, t.season_id) IN (SELECT * FROM unnest(%s::integer[], %s::smallint[]))"
                                ).format(c=col_id)
                                for c_idx, ps_chunk in enumerate(_chunked(live_pid_seasons_list, p6_chunk_sz)):
                                    def _tx_l_sid(_chunk=ps_chunk, _s=sch_id, _t=tbl_id, _pks=tbl_pk_cols, _w=l_sid_w):
                                        return _delete_agg_pk_ordered(
                                            agg_target, _s, _t, "t", _pks, _w,
                                            ([x[0] for x in _chunk], [x[1] for x in _chunk]),
                                        )

                                    ok_tx, del_cnt = _run_agg_tx_with_retry(agg_target, _tx_l_sid, label=f"{tbl}:live_sid:{c_idx}")
                                    if not ok_tx:
                                        agg_chunks_failed = True
                                    else:
                                        summary["agg_rows_deleted"] += int(del_cnt or 0)
                            elif "cohort_id" in tcols and "cohorts" in agg_table_cols:
                                cur_aff_seasons = sorted(affected_seasons)
                                if live_pid_seasons_list:
                                    l_coh_w = sql.SQL(
                                        """EXISTS (
                                             SELECT 1
                                             FROM agg.cohorts co
                                             JOIN unnest(%s::integer[], %s::smallint[]) AS u(pid, sid)
                                               ON u.sid = co.season_id
                                             WHERE co.id = t.cohort_id AND t.{c} = u.pid
                                           )"""
                                    ).format(c=col_id)
                                    for c_idx, ps_chunk in enumerate(_chunked(live_pid_seasons_list, p6_chunk_sz)):
                                        def _tx_l_coh(_chunk=ps_chunk, _s=sch_id, _t=tbl_id, _pks=tbl_pk_cols, _w=l_coh_w):
                                            return _delete_agg_pk_ordered(
                                                agg_target, _s, _t, "t", _pks, _w,
                                                ([x[0] for x in _chunk], [x[1] for x in _chunk]), for_update_of=True,
                                            )

                                        ok_tx, del_cnt = _run_agg_tx_with_retry(agg_target, _tx_l_coh, label=f"{tbl}:live_coh:{c_idx}")
                                        if not ok_tx:
                                            agg_chunks_failed = True
                                        else:
                                            summary["agg_rows_deleted"] += int(del_cnt or 0)
                                elif cur_aff_seasons:
                                    l_coh_fb_w = sql.SQL(
                                        """t.{c} = ANY(%s)
                                           AND t.cohort_id IN (SELECT id FROM agg.cohorts WHERE season_id = ANY(%s))"""
                                    ).format(c=col_id)
                                    for c_idx, lp_chunk in enumerate(_chunked(live_changed_pids, p6_chunk_sz)):
                                        def _tx_l_coh_fb(_chunk=lp_chunk, _s=sch_id, _t=tbl_id, _pks=tbl_pk_cols, _w=l_coh_fb_w, _as=cur_aff_seasons):
                                            return _delete_agg_pk_ordered(
                                                agg_target, _s, _t, "t", _pks, _w, (_chunk, _as), for_update_of=True,
                                            )

                                        ok_tx, del_cnt = _run_agg_tx_with_retry(agg_target, _tx_l_coh_fb, label=f"{tbl}:live_coh_fb:{c_idx}")
                                        if not ok_tx:
                                            agg_chunks_failed = True
                                        else:
                                            summary["agg_rows_deleted"] += int(del_cnt or 0)
                            else:
                                _olog("pass6_skip_unscoped_agg_table", table=tbl, col=col)

                    # 4. Recent arrival-grade markers: delete ONLY for actually changed recent matches (chunked + PK-ordered)!
                    if fact_touched_recent_sid_mids and "match_grade_arrivals" in agg_table_cols:
                        mga_sch_id, mga_tbl_id = sql.Identifier("agg"), sql.Identifier("match_grade_arrivals")
                        mga_pk_cols = agg_table_pks.get("match_grade_arrivals")
                        mga_w = sql.SQL("(t.season_id, t.match_id) IN (SELECT * FROM unnest(%s::smallint[], %s::integer[]))")
                        for c_idx, rec_chunk in enumerate(_chunked(sorted(fact_touched_recent_sid_mids), p6_chunk_sz)):
                            def _tx_mga(_chunk=rec_chunk):
                                return _delete_agg_pk_ordered(
                                    agg_target, mga_sch_id, mga_tbl_id, "t", mga_pk_cols, mga_w,
                                    ([x[0] for x in _chunk], [x[1] for x in _chunk]),
                                )

                            ok_tx, del_cnt = _run_agg_tx_with_retry(agg_target, _tx_mga, label=f"match_grade_arrivals:{c_idx}")
                            if not ok_tx:
                                agg_chunks_failed = True
                            else:
                                summary["agg_rows_deleted"] += int(del_cnt or 0)

                    # 5. Stale shot_xg invalidation for Pass 1 Case 3 joint-match shot replacements (PN-80 / OP-03)!
                    if fact_touched_shot_sid_mids and "shot_xg" in agg_table_cols:
                        sxg_sch_id, sxg_tbl_id = sql.Identifier("agg"), sql.Identifier("shot_xg")
                        sxg_pk_cols = agg_table_pks.get("shot_xg")
                        sxg_w = sql.SQL("(t.season_id, t.match_id) IN (SELECT * FROM unnest(%s::smallint[], %s::integer[]))")
                        for c_idx, sh_chunk in enumerate(_chunked(sorted(fact_touched_shot_sid_mids), p6_chunk_sz)):
                            def _tx_sxg(_chunk=sh_chunk):
                                return _delete_agg_pk_ordered(
                                    agg_target, sxg_sch_id, sxg_tbl_id, "t", sxg_pk_cols, sxg_w,
                                    ([x[0] for x in _chunk], [x[1] for x in _chunk]),
                                )

                            ok_tx, del_cnt = _run_agg_tx_with_retry(agg_target, _tx_sxg, label=f"shot_xg:{c_idx}")
                            if not ok_tx:
                                agg_chunks_failed = True
                            else:
                                summary["agg_rows_deleted"] += int(del_cnt or 0)

                if agg_chunks_failed:
                    summary["status"] = "incomplete"

                # R14-P1-2: Merge checkpoint_refresh_seasons (pass6:discovered_eds + merged-loser
                # pre-purge/deleted seasons) into affected_seasons STRICTLY AFTER the agg loop so
                # they trigger final historical match bumps without ever widening cohort_id deletes!
                if checkpoint_refresh_seasons:
                    affected_seasons.update(checkpoint_refresh_seasons)

                # AFTER ALL agg.* purge chunks succeed:
                # (1) Resolve & lock sorted core.matches FIRST (FOR NO KEY UPDATE) — BEFORE advancing
                #     ops.dirty_scopes or ops.resource_versions (Astra R4 P1-3 & R5 P1-2: universal lock order!);
                # (2) Filter dirty_eds_all against existing core.competition_seasons so deleted editions never poison recovery (Fable P2);
                # (3) Clear processed journal rows STRICTLY AFTER all agg_target chunks succeed (PN-71 crash/retry safety!).
                if dirty_eds_all or dirty_eds_full or dirty_player_scopes or dirty_team_scopes or pending_assets or fact_touched_mids or affected_seasons or late_frozen_reviews:
                    for p6_attempt in range(_PASS6_MAX_RETRIES):
                        try:
                            with conn.transaction():
                                with conn.cursor() as cur:
                                    mids_to_bump: set[int] = set()
                                    covered_league_seasons: set[int] = set()
                                    if fact_touched_mids:
                                        for mid_f, sid_f, is_lg in cur.execute(
                                            """SELECT m.id, m.season_id, (cs.archive_key IS NULL AND cs.cup_key IS NULL)
                                               FROM core.matches m
                                               JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                                               WHERE m.id = ANY(%s) AND m.status = 'finished'""",
                                            (sorted(fact_touched_mids),),
                                        ).fetchall():
                                            mids_to_bump.add(int(mid_f))
                                            if is_lg:
                                                covered_league_seasons.add(int(sid_f))
                                    for missing_sid in sorted(affected_seasons - covered_league_seasons):
                                        row_m = cur.execute(
                                            """SELECT m.id
                                               FROM core.matches m
                                               JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                                               WHERE m.season_id = %s AND m.status = 'finished'
                                                 AND cs.archive_key IS NULL AND cs.cup_key IS NULL
                                               ORDER BY m.kickoff_at DESC NULLS LAST, m.id DESC
                                               LIMIT 1""",
                                            (missing_sid,),
                                        ).fetchone()
                                        if row_m:
                                            mids_to_bump.add(int(row_m[0]))
                                    # Acquire sorted core.matches locks FIRST (same order as ingest.py & Passes 1-4)!
                                    if mids_to_bump:
                                        sorted_bump = sorted(mids_to_bump)
                                        cur.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (sorted_bump,))
                                        cur.execute("UPDATE core.matches SET updated_at = now() WHERE id = ANY(%s) AND status = 'finished'", (sorted_bump,))
                                    all_ed_cands = (
                                        dirty_eds_all
                                        | dirty_eds_full
                                        | {e for e, _p, _t in dirty_player_scopes}
                                        | {e for e, _t in dirty_team_scopes}
                                    )
                                    if all_ed_cands:
                                        live_eds = {
                                            int(r[0])
                                            for r in cur.execute(
                                                "SELECT id FROM core.competition_seasons WHERE id = ANY(%s)",
                                                (sorted(all_ed_cands),),
                                            ).fetchall()
                                        }
                                        if live_eds:
                                            live_full_eds = dirty_eds_full & live_eds
                                            live_p_scopes = {(e, p, t) for e, p, t in dirty_player_scopes if e in live_eds}
                                            live_t_scopes = {(e, t) for e, t in dirty_team_scopes if e in live_eds}
                                            # R8-P0-1: Enqueue 'competition_season' ONLY for full Phase 2 editions (live_full_eds),
                                            # replaying scoped Phase 3 entries strictly as 'player_season'/'team_season' while bumping
                                            # ops.resource_versions for all live_eds in one universal lock-ordered tx!
                                            _bump_invalidation_tx(
                                                cur,
                                                eds=live_eds,
                                                queue_dirty=bool(live_full_eds),
                                                dirty_eds=live_full_eds,
                                                player_scopes=live_p_scopes,
                                                team_scopes=live_t_scopes,
                                            )
                                    for rev_key, rev_name, rev_cands, rev_reason, rev_ctx in late_frozen_reviews:
                                        record_review(cur, "player", "opta", rev_key, rev_name, rev_cands, rev_reason, context=rev_ctx)
                                    if pending_assets and not agg_chunks_failed:
                                        # P1-12a: Preserve journal rows carrying purged_witness_dobs if Pass 5 failed!
                                        deletable_assets = [
                                            a for a in pending_assets
                                            if not (pass5_failed and a in witness_dob_assets)
                                        ]
                                        if deletable_assets:
                                            cur.execute(
                                                "DELETE FROM ops.panna_sync_state WHERE release_tag = %s AND asset_name = ANY(%s)",
                                                (_AGG_PENDING_TAG, deletable_assets),
                                            )
                            break
                        except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure) as exc:
                            if p6_attempt + 1 < _PASS6_MAX_RETRIES:
                                base = min(0.05 * (2 ** p6_attempt), 1.0)
                                time.sleep(base + random.uniform(0.0, base * 0.5))
                                continue
                            _olog("pass6_final_tx_lock_retry_failed", error=type(exc).__name__)
                            summary["status"] = "incomplete"
                            break
        else:
            summary["dirty_editions_queued"] = len(dirty_eds_all)

        _olog("complete", **{k: v for k, v in summary.items() if not k.startswith("sample_")}, seconds=round(time.monotonic() - t0, 1))
        return summary
    finally:
        for p in temp_cleanup:
            p.unlink(missing_ok=True)
        if ephemeral_scratch is not None:
            import shutil

            shutil.rmtree(ephemeral_scratch, ignore_errors=True)


def repair_stranded_merged_pfo(conn, *, dry_run: bool = False) -> dict:
    """Resolve `core.player_fact_observations` rows stranded on merged players (e.g. `99545 -> 13713` Gonzalo García — PN-74).

    Under sorted `core.players FOR UPDATE` locks on `[surv_pid, dup_pid, other_tm_holder_pid]`:
    - If survivor has no observation for `source`, moves `dup_pid`'s observation directly onto `surv_pid`.
    - If survivor holds a stale wrong-homonym observation (`surv_spid not in cur_surv_tms`) while `dup_pid`'s
      observation matches survivor's active Transfermarkt key (`dup_spid in cur_surv_tms`), moves the stale
      observation onto the active player holding `surv_spid` (or deletes if unowned/already populated), moves
      `dup_pid`'s true observation onto `surv_pid`, sweeps any wrong-era TM history (`< surv_dob + 14 years`),
      marks matching pending `CONFLICTING_HISTORY_VALUE` reviews `'resolved'`, and bumps `ops.resource_versions`!
    """
    summary = {"status": "ok", "dry_run": dry_run, "candidates": 0, "repaired": 0, "skipped": 0}
    if not conn.execute("SELECT to_regclass('core.player_fact_observations') IS NOT NULL").fetchone()[0]:
        return summary

    merged_rows = conn.execute(
        """SELECT pfo.source, pfo.source_player_id, pfo.player_id, p.merged_into, pfo.birth_date
           FROM core.player_fact_observations pfo
           JOIN core.players p ON p.id = pfo.player_id
           WHERE p.merged_into IS NOT NULL
           ORDER BY pfo.player_id, pfo.source"""
    ).fetchall()
    summary["candidates"] = len(merged_rows)
    if not merged_rows:
        return summary

    db_merged = dict(conn.execute("SELECT id, merged_into FROM core.players WHERE merged_into IS NOT NULL").fetchall())

    def _root(pid: int) -> int:
        cur_p = int(pid)
        seen = set()
        while cur_p in db_merged and cur_p not in seen:
            seen.add(cur_p)
            cur_p = int(db_merged[cur_p])
        return cur_p

    for src, dup_spid, dup_pid, raw_surv, dup_pfo_dob in merged_rows:
        dup_pid = int(dup_pid)
        is_tm_src = "transfermarkt" in (src or "").lower()
        chain_hops: set[int] = {dup_pid}
        cur_p = int(raw_surv)
        while cur_p in db_merged and cur_p not in chain_hops:
            chain_hops.add(cur_p)
            cur_p = int(db_merged[cur_p])
        surv_pid = cur_p
        if surv_pid == dup_pid:
            summary["skipped"] += 1
            continue

        # Discover if survivor currently holds a different TM observation whose TM key belongs to another active player
        surv_pfo_pre = conn.execute(
            "SELECT source_player_id, birth_date FROM core.player_fact_observations WHERE source = %s AND player_id = %s",
            (src, surv_pid),
        ).fetchone()
        other_pid = None
        if is_tm_src and surv_pfo_pre and surv_pfo_pre[0] != dup_spid:
            o_row = conn.execute(
                """SELECT pi.entity_id
                   FROM core.provider_ids pi
                   JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
                   WHERE pi.entity_type = 'player' AND pi.provider = 'transfermarkt'
                     AND pi.provider_key = %s AND pi.is_current AND pi.entity_id <> %s
                   ORDER BY pi.entity_id
                   LIMIT 1""",
                (surv_pfo_pre[0], surv_pid),
            ).fetchone()
            if o_row:
                other_pid = int(o_row[0])

        if dry_run:
            if surv_pfo_pre is None:
                summary["repaired"] += 1
            elif is_tm_src:
                cur_surv_tms = {
                    str(r[0])
                    for r in conn.execute(
                        "SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='transfermarkt' AND entity_id=%s AND is_current",
                        (surv_pid,),
                    ).fetchall()
                }
                if str(dup_spid) in cur_surv_tms and str(surv_pfo_pre[0]) not in cur_surv_tms:
                    summary["repaired"] += 1
                else:
                    summary["skipped"] += 1
            else:
                summary["skipped"] += 1
            continue

        # R5-P2-1: Bounded deadlock/serialization retry so concurrent player_fact_snapshot / transfermarkt.py
        # opposite-order locks never abort repair_stranded_merged_pfo or repair_phase3_cleanup!
        for _dl_attempt in range(2):
            try:
                for _lock_round in range(2):
                    lock_ids = sorted({p for p in (surv_pid, dup_pid, *chain_hops, other_pid) if p is not None})
                    need_relock = False
                    tx_skipped = False
                    tx_repaired = False
                    with conn.transaction():
                        with conn.cursor() as cur:
                            live = {
                                int(r[0]): (r[1], r[2])
                                for r in cur.execute(
                                    "SELECT id, merged_into, birth_date FROM core.players WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
                                    (lock_ids,),
                                ).fetchall()
                            }
                            # R2-P0-3: Verify dup_pid's live merged_into chain ACTUALLY resolves to surv_pid (and surv_pid is active)!
                            if surv_pid not in live or live[surv_pid][0] is not None or dup_pid not in live or live[dup_pid][0] is None:
                                tx_skipped = True
                            else:
                                nxt_c = live[dup_pid][0]
                                seen_c = {dup_pid}
                                while nxt_c is not None and nxt_c != surv_pid and nxt_c in live and nxt_c not in seen_c:
                                    seen_c.add(int(nxt_c))
                                    nxt_c = live[int(nxt_c)][0]
                                if nxt_c != surv_pid:
                                    tx_skipped = True
                            live_dup_pfo_row = None
                            surv_pfo = None
                            if not tx_skipped:
                                # R4-P1-1: Lock player_fact_observations in global PK order (source, source_player_id)
                                # FOR UPDATE before reading DOBs so concurrent DOB edits cannot race cutoff checks!
                                locked_pfos = cur.execute(
                                    """SELECT player_id, source_player_id, birth_date
                                       FROM core.player_fact_observations
                                       WHERE source = %s AND player_id = ANY(%s)
                                       ORDER BY source, source_player_id
                                       FOR UPDATE""",
                                    (src, lock_ids),
                                ).fetchall()
                                live_dup_pfo_row = next(
                                    ((r[2],) for r in locked_pfos if int(r[0]) == dup_pid and str(r[1]) == str(dup_spid)),
                                    None,
                                )
                                if not live_dup_pfo_row:
                                    tx_skipped = True
                                else:
                                    surv_pfo = next(
                                        ((r[1], r[2]) for r in locked_pfos if int(r[0]) == surv_pid),
                                        None,
                                    )
                            live_dup_pfo_dob = live_dup_pfo_row[0] if live_dup_pfo_row else None

                            if not tx_skipped:
                                cur_surv_tms = (
                                    {
                                        str(r[0])
                                        for r in cur.execute(
                                            "SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='transfermarkt' AND entity_id=%s AND is_current",
                                            (surv_pid,),
                                        ).fetchall()
                                    }
                                    if is_tm_src
                                    else set()
                                )
                                touched_pids = {surv_pid, dup_pid}
                                if surv_pfo is None:
                                    cur.execute(
                                        "UPDATE core.player_fact_observations SET player_id = %s WHERE source = %s AND source_player_id = %s AND player_id = %s",
                                        (surv_pid, src, dup_spid, dup_pid),
                                    )
                                elif is_tm_src and str(dup_spid) in cur_surv_tms and str(surv_pfo[0]) not in cur_surv_tms:
                                    stale_spid, stale_dob = str(surv_pfo[0]), surv_pfo[1]
                                    # P0-3 + R2-P0-3: Re-verify active TM holder of stale_spid UNDER LOCK (re-lock sorted on next round!)
                                    live_o_row = cur.execute(
                                        """SELECT pi.entity_id
                                           FROM core.provider_ids pi
                                           JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
                                           WHERE pi.entity_type = 'player' AND pi.provider = 'transfermarkt'
                                             AND pi.provider_key = %s AND pi.is_current AND pi.entity_id <> %s
                                           ORDER BY pi.entity_id
                                           LIMIT 1""",
                                        (stale_spid, surv_pid),
                                    ).fetchone()
                                    live_other_pid = int(live_o_row[0]) if live_o_row else None
                                    if live_other_pid is not None and live_other_pid not in live:
                                        other_pid = live_other_pid
                                        need_relock = True
                                    else:
                                        moved_stale = False
                                        if live_other_pid is not None and live.get(live_other_pid, (True, None))[0] is None:
                                            other_has_src = cur.execute(
                                                "SELECT EXISTS (SELECT 1 FROM core.player_fact_observations WHERE source = %s AND player_id = %s)",
                                                (src, live_other_pid),
                                            ).fetchone()[0]
                                            if not other_has_src:
                                                cur.execute(
                                                    "UPDATE core.player_fact_observations SET player_id = %s WHERE source = %s AND source_player_id = %s AND player_id = %s",
                                                    (live_other_pid, src, stale_spid, surv_pid),
                                                )
                                                touched_pids.add(live_other_pid)
                                                moved_stale = True
                                        if not moved_stale:
                                            cur.execute(
                                                "DELETE FROM core.player_fact_observations WHERE source = %s AND source_player_id = %s AND player_id = %s",
                                                (src, stale_spid, surv_pid),
                                            )
                                        cur.execute(
                                            "UPDATE core.player_fact_observations SET player_id = %s WHERE source = %s AND source_player_id = %s AND player_id = %s",
                                            (surv_pid, src, dup_spid, dup_pid),
                                        )
                                        # P0-2 + P0-3 + R2-P0-4 + R3-P0-3: Strictly bound wrong-era TM history deletion (incl. player_suspensions!)
                                        # using LIVE under-lock live_dup_pfo_dob (< surv_dob + 10y when stale homonym is >2y older)!
                                        surv_dob = live[surv_pid][1] or live_dup_pfo_dob
                                        if surv_dob is not None and stale_dob is not None and (surv_dob - stale_dob).days > 730:
                                            cur.execute("SET LOCAL vega.allow_history_delete = 'on'")
                                            cutoff = date(surv_dob.year + 10, 1, 1)
                                            cur.execute(
                                                "DELETE FROM core.player_market_values WHERE player_id = %s AND source = 'transfermarkt' AND valued_at < %s",
                                                (surv_pid, cutoff),
                                            )
                                            cur.execute(
                                                "DELETE FROM core.player_transfers WHERE player_id = %s AND source = 'transfermarkt' AND transfer_date < %s",
                                                (surv_pid, cutoff),
                                            )
                                            cur.execute(
                                                "DELETE FROM core.player_contracts WHERE player_id = %s AND source = 'transfermarkt' AND start_date < %s",
                                                (surv_pid, cutoff),
                                            )
                                            cur.execute(
                                                "DELETE FROM core.player_injuries WHERE player_id = %s AND source = 'transfermarkt' AND start_date < %s",
                                                (surv_pid, cutoff),
                                            )
                                            if cur.execute("SELECT to_regclass('core.player_suspensions') IS NOT NULL").fetchone()[0]:
                                                cur.execute(
                                                    "DELETE FROM core.player_suspensions WHERE player_id = %s AND source = 'transfermarkt' AND start_date < %s",
                                                    (surv_pid, cutoff),
                                                )
                                else:
                                    tx_skipped = True

                                if not tx_skipped and not need_relock:
                                    # R2-P0-3: Close pfo_conflict:{dup_pid} ONLY when NO observation rows remain stranded on dup_pid!
                                    rem_pfo = cur.execute(
                                        "SELECT EXISTS (SELECT 1 FROM core.player_fact_observations WHERE player_id = %s)",
                                        (dup_pid,),
                                    ).fetchone()[0]
                                    if not rem_pfo:
                                        cur.execute(
                                            """UPDATE ops.identity_review
                                               SET status = 'linked',
                                                   resolved_entity_id = %s,
                                                   resolved_by = 'repair_stranded_merged_pfo',
                                                   resolved_at = now(),
                                                   updated_at = now()
                                               WHERE entity_type = 'player'
                                                 AND reason = 'CONFLICTING_HISTORY_VALUE'
                                                 AND status = 'pending'
                                                 AND (
                                                   provider_key = %s
                                                   OR (
                                                     candidate_entity_ids @> %s::integer[]
                                                     AND (
                                                       provider_key LIKE 'pfo_conflict:%%'
                                                       OR coalesce(context, '') ILIKE '%%player_fact_observations%%'
                                                     )
                                                   )
                                                 )""",
                                            (surv_pid, f"pfo_conflict:{dup_pid}", sorted([surv_pid, dup_pid])),
                                        )
                                    _bump_invalidation_tx(cur, pids=touched_pids, queue_dirty=False)
                                    tx_repaired = True
                    if tx_repaired:
                        summary["repaired"] += 1
                    if need_relock:
                        if _lock_round == 1:
                            summary["skipped"] += 1
                        continue
                    if tx_skipped:
                        summary["skipped"] += 1
                    break
                break
            except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure) as exc:
                if _dl_attempt == 0:
                    time.sleep(0.05)
                    continue
                _olog("repair_stranded_merged_pfo_deadlock", dup_pid=dup_pid, surv_pid=surv_pid, error=type(exc).__name__)
                summary["status"] = "incomplete"
                summary["skipped"] += 1
                break
    return summary


def merge_reep_zero_fact_stubs(
    conn,
    *,
    reep_index,
    opta_players_path: Path | None = None,
    calc_conn=None,
    dry_run: bool = False,
) -> dict:
    """Merge active Opta-only players into active 0-fact PitchAPI+TM stubs via exact 1:1 Reep bijection (PN-75 Residual #3A).

    Enforces ALL 6 zero-false-positive gates (both in planning AND re-verified under sorted FOR NO KEY UPDATE locks):
      1. Exact 1:1 non-quarantined Reep `opta <-> transfermarkt` bijection; `o_pid` has current Opta key and NO
         PitchAPI/TM key; `stub_pid` has current PitchAPI + current TM key and NO Opta key.
      2. Zero facts on `stub_pid` across `lineup_players`, `player_match_stats`, `opta_lineup_details`,
         `match_events`, `shots`, and `match_actions`.
      3. Strict name compatibility (`_names_match_strict`) between `o_pid` and `stub_pid` anchors.
      4. Zero DOB contradiction (<= 1d or same-year Jan-1 placeholder).
      5. Zero country contradiction after canonical country code normalization.
      6. Strict 1:1 uniqueness (`o_pid` -> at most 1 `stub_pid`, `stub_pid` <- at most 1 `o_pid`).
    """
    summary = {"status": "ok", "dry_run": dry_run, "candidates": 0, "merged": 0, "skipped": 0, "agg_rows_deleted": 0}
    if reep_index is None:
        return summary

    bio_by_okey = _read_opta_players_verified(Path(opta_players_path)) if opta_players_path else {}

    # Load active Opta-only players (current opta key, NO current pitchapi or transfermarkt key)
    opta_only_rows = conn.execute(
        """SELECT p.id, po.provider_key
           FROM core.players p
           JOIN core.provider_ids po
             ON po.entity_type = 'player' AND po.entity_id = p.id AND po.provider = 'opta' AND po.is_current
           WHERE p.merged_into IS NULL
             AND NOT EXISTS (
               SELECT 1 FROM core.provider_ids px
               WHERE px.entity_type = 'player' AND px.entity_id = p.id
                 AND px.provider IN ('pitchapi', 'transfermarkt') AND px.is_current
             )"""
    ).fetchall()
    if not opta_only_rows:
        return summary

    # Resolve 1:1 Reep opta -> transfermarkt keys (exact 3-tuple contract from reep.py:305 — P0-1!)
    opta_to_tm: dict[int, tuple[str, str]] = {}
    tm_keys_wanted: set[str] = set()
    for o_pid, okey in opta_only_rows:
        _reep_id, tm_key, err = reep_index.resolve_1to1_detailed("player", "opta", str(okey), "transfermarkt")
        if err is None and tm_key:
            opta_to_tm[int(o_pid)] = (str(okey), str(tm_key))
            tm_keys_wanted.add(str(tm_key))
    if not tm_keys_wanted:
        return summary

    # Load active Opta-key-less PitchAPI+TM candidates holding those tm_keys
    stub_by_tm: dict[str, list[int]] = defaultdict(list)
    for stub_pid, tm_key in conn.execute(
        """SELECT DISTINCT p.id, pi_tm.provider_key
           FROM core.players p
           JOIN core.provider_ids pi_tm
             ON pi_tm.entity_type = 'player' AND pi_tm.entity_id = p.id
            AND pi_tm.provider = 'transfermarkt' AND pi_tm.is_current
            AND pi_tm.provider_key = ANY(%s)
           JOIN core.provider_ids pi_pa
             ON pi_pa.entity_type = 'player' AND pi_pa.entity_id = p.id
            AND pi_pa.provider = 'pitchapi' AND pi_pa.is_current
           WHERE p.merged_into IS NULL
             AND NOT EXISTS (
               SELECT 1 FROM core.provider_ids po
               WHERE po.entity_type = 'player' AND po.entity_id = p.id AND po.provider = 'opta' AND po.is_current
             )""",
        (sorted(tm_keys_wanted),),
    ).fetchall():
        stub_by_tm[str(tm_key)].append(int(stub_pid))

    raw_pairs: list[tuple[int, int, str, str]] = []
    for o_pid, (okey, tm_key) in sorted(opta_to_tm.items()):
        stubs = stub_by_tm.get(tm_key, ())
        if len(stubs) == 1 and stubs[0] != o_pid:
            raw_pairs.append((o_pid, stubs[0], okey, tm_key))
    if not raw_pairs:
        return summary

    # Gate 6: strict 1:1 uniqueness across planned pairs
    o_counts = Counter(p[0] for p in raw_pairs)
    s_counts = Counter(p[1] for p in raw_pairs)
    unique_pairs = [p for p in raw_pairs if o_counts[p[0]] == 1 and s_counts[p[1]] == 1]
    summary["candidates"] = len(unique_pairs)
    if not unique_pairs:
        return summary

    def _stub_has_zero_facts(db, spid: int) -> bool:
        return not bool(
            db.execute(
                """SELECT EXISTS (SELECT 1 FROM core.lineup_players WHERE player_id = %s)
                   OR EXISTS (SELECT 1 FROM core.player_match_stats WHERE player_id = %s)
                   OR EXISTS (SELECT 1 FROM core.opta_lineup_details WHERE player_id = %s)
                   OR EXISTS (SELECT 1 FROM core.match_events WHERE player_id = %s OR related_player_id = %s)
                   OR EXISTS (SELECT 1 FROM core.shots WHERE player_id = %s OR keeper_id = %s)
                   OR EXISTS (SELECT 1 FROM core.match_actions WHERE player_id = %s)""",
                (spid, spid, spid, spid, spid, spid, spid, spid),
            ).fetchone()[0]
        )

    def _stub_pair_passes_gates(db, o_pid: int, stub_pid: int, okey: str, tm_key: str) -> tuple[bool, date | None, str | None]:
        from .reep import is_placeholder_dob, verify_reep_player_pair_guards

        anc = _load_player_anchors(db, [o_pid, stub_pid])
        ro = anc.get(o_pid)
        rs = anc.get(stub_pid)
        if not ro or not rs or ro["merged_into"] is not None or rs["merged_into"] is not None:
            return False, None, None
        # Gate 1: exact provider topology
        if ro["opta_key"] != okey or ro["pitch_keys"] or ro["tm_keys"]:
            return False, None, None
        if rs["opta_key"] is not None or not rs["pitch_keys"] or tm_key not in rs["tm_keys"]:
            return False, None, None
        # Gate 2: zero facts on stub_pid across all 6 tables
        if not _stub_has_zero_facts(db, stub_pid):
            return False, None, None
        # Gate 3: strict name compatibility
        bio_o = bio_by_okey.get(okey)
        o_names = [n for n in (ro["name"], *(ro["opta_enames"] or ()), *_bio_match_names(bio_o, allow_mononym_disp=True)) if n]
        s_names = [n for n in (rs["name"], rs["tm_name"], *(rs["pa_names"] or ())) if n]
        if not o_names or not s_names or not any(_names_match_strict(on, sn) for on in o_names for sn in s_names):
            return False, None, None
        # Gate 4: zero DOB contradiction (enable Jan-1 tolerance ONLY on strong full-name match)
        strong_os = _has_strong_name_pair(o_names, s_names)
        o_dobs = [d for d in (ro["dob"], (bio_o or {}).get("dob")) if d is not None]
        s_dobs = [d for d in (rs["dob"], rs["tm_dob"]) if d is not None]
        if any(not _dobs_compatible(do, ds, strong_name=strong_os) for do in o_dobs for ds in s_dobs):
            return False, None, None
        # Gate 5: zero country contradiction after canonicalization (PN-102: ISO/FIFA + UK home nations)
        if not _countries_compatible_safe(ro["cc"] or (bio_o or {}).get("country_code"), rs["cc"]):
            return False, None, None
        # Gate 6 (PN-99): Full Reep v1 guards (ledger, entity quarantine, PN-57 circularity, multi-anchor dissent, gender)
        dob_corroborated = bool(
            o_dobs and s_dobs and any(do == ds and not is_placeholder_dob(do) for do in o_dobs for ds in s_dobs)
        )
        ok_g, rid_g, _reason_g = verify_reep_player_pair_guards(
            db, reep_index, opta_key=okey, entity_id=stub_pid, tm_key=tm_key,
            opta_entity_id=o_pid, corroborated=dob_corroborated, require_ledger=True,
        )
        if not ok_g or not rid_g:
            return False, None, None
        fill_dob = None
        if rs["dob"] is None:
            fill_dob = rs["tm_dob"] or ro["dob"] or (bio_o or {}).get("dob")
        return True, fill_dob, rid_g

    all_fks = _load_player_fks(conn)
    handled_core = {
        ("core", "players", "merged_into"),
        ("core", "lineup_players", "player_id"),
        ("core", "opta_lineup_details", "player_id"),
        ("core", "opta_player_match_extra", "player_id"),
        ("core", "opta_player_xmetrics", "player_id"),
        ("core", "opta_shot_aggregates", "player_id"),
        ("core", "player_match_stats", "player_id"),
        ("core", "player_match_advanced", "player_id"),
        ("core", "player_match_half_stats", "player_id"),
        ("core", "player_physical_match", "player_id"),
        ("core", "player_heatmaps", "player_id"),
        ("core", "pass_network_nodes", "player_id"),
        ("core", "pass_network_edges", "from_player_id"),
        ("core", "pass_network_edges", "to_player_id"),
        ("core", "match_events", "player_id"),
        ("core", "match_events", "related_player_id"),
        ("core", "shots", "player_id"),
        ("core", "shots", "keeper_id"),
        ("core", "match_actions", "player_id"),
        ("core", "fbref_player_match_stats", "player_id"),
        ("core", "fbref_shots", "player_id"),
        ("core", "understat_player_match_stats", "player_id"),
        ("core", "understat_shots", "player_id"),
        ("core", "international_goals", "player_id"),
        ("core", "league_player_seasons", "player_id"),
    }
    other_core_ops_fks = [(s, t, c) for s, t, c in all_fks if s in ("core", "ops") and (s, t, c) not in handled_core]

    class _AbortStubMerge(Exception):
        pass

    merged_map: dict[int, int] = {}
    pending_assets: list[str] = []
    for o_pid, stub_pid, okey, tm_key in unique_pairs:
        ok_pre, _, _ = _stub_pair_passes_gates(conn, o_pid, stub_pid, okey, tm_key)
        if not ok_pre:
            summary["skipped"] += 1
            continue
        if dry_run:
            summary["merged"] += 1
            continue

        lock_pids = sorted((o_pid, stub_pid))
        # P1-1 + R2-P1-5: Discover & lock o_pid's core.matches ascending BEFORE core.players (re-locking if a match arrived)!
        pre_by_s = _collect_player_sid_mids(conn, o_pid)
        lock_mids = sorted({int(m) for ms in (pre_by_s or {}).values() for m in ms})
        asset_key = f"reep_stub:{o_pid}:{stub_pid}:{uuid.uuid4().hex[:8]}"
        merged_tx = False
        for _relock in range(2):
            need_m_relock = False
            tx_skipped_st = False
            try:
                with conn.transaction():
                    with conn.cursor() as cur:
                        if lock_mids:
                            cur.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (lock_mids,))
                        # PN-95: Use FOR UPDATE on core.players during merge (matching Pass 1-5 lock strength)
                        cur.execute("SELECT id FROM core.players WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (lock_pids,))
                        live_by_s = _collect_player_sid_mids(cur, o_pid)
                        live_mids = {int(m) for ms in (live_by_s or {}).values() for m in ms}
                        if not live_mids.issubset(lock_mids):
                            lock_mids = sorted(set(lock_mids) | live_mids)
                            need_m_relock = True
                        else:
                            ok_live, fill_dob, live_rid = _stub_pair_passes_gates(cur, o_pid, stub_pid, okey, tm_key)
                            if not ok_live or not live_rid:
                                tx_skipped_st = True
                            else:
                                dup_by_s = _merge_player_full(
                                    cur, o_pid, stub_pid, other_core_ops_fks,
                                    prefer_dup_opta=True, pitch_side="canon",
                                )
                                # PN-99 (F08): Record Reep-derived Opta binding in ops.reep_links & ops.provider_links
                                # so run_reep_audit excludes stub-merged pairs from precision ground truth!
                                from .reep import record_reep_derived_link

                                if not record_reep_derived_link(
                                    cur,
                                    entity_type="player",
                                    target_provider="opta",
                                    target_key=okey,
                                    entity_id=stub_pid,
                                    reep_id=live_rid,
                                    release_stamp=str(getattr(reep_index, "stamp", "unknown")),
                                    release_sha256=str(getattr(reep_index, "release_sha256", "0" * 64)),
                                    direction="forward",
                                    anchor_tier="tier0a",
                                    anchor_provider="transfermarkt",
                                    anchor_key=tm_key,
                                ):
                                    raise _AbortStubMerge()
                                if fill_dob is not None:
                                    cur.execute(
                                        "UPDATE core.players SET birth_date = %s, updated_at = now() WHERE id = %s AND birth_date IS NULL",
                                        (fill_dob, stub_pid),
                                    )
                                touched_mids = {int(m) for ms in (dup_by_s or {}).values() for m in ms}
                                touched_seasons = {int(s) for s in (dup_by_s or {})}
                                touched_eds: set[int] = set()
                                stub_p_scopes: set[tuple[int, int, int]] = set()
                                stub_t_scopes: set[tuple[int, int]] = set()
                                if touched_mids:
                                    sorted_tmids = sorted(touched_mids)
                                    m_info = cur.execute(
                                        "SELECT id, competition_season_id, home_team_id, away_team_id FROM core.matches WHERE id = ANY(%s) AND competition_season_id IS NOT NULL",
                                        (sorted_tmids,),
                                    ).fetchall()
                                    touched_eds = {int(r[1]) for r in m_info}
                                    if touched_eds and touched_seasons:
                                        covered_st_mids: set[int] = set()
                                        for p_mid, p_ed, p_tid in cur.execute(
                                            """SELECT DISTINCT u.match_id, m.competition_season_id, u.team_id
                                               FROM (
                                                 SELECT match_id, team_id FROM core.player_match_stats
                                                 WHERE season_id = ANY(%s) AND match_id = ANY(%s) AND player_id = %s AND team_id IS NOT NULL
                                                 UNION
                                                 SELECT match_id, team_id FROM core.lineup_players
                                                 WHERE season_id = ANY(%s) AND match_id = ANY(%s) AND player_id = %s AND team_id IS NOT NULL
                                                 UNION
                                                 SELECT match_id, team_id FROM core.player_match_advanced
                                                 WHERE season_id = ANY(%s) AND match_id = ANY(%s) AND player_id = %s AND team_id IS NOT NULL
                                               ) u
                                               JOIN core.matches m ON m.id = u.match_id AND m.competition_season_id IS NOT NULL""",
                                            (
                                                sorted(touched_seasons), sorted_tmids, stub_pid,
                                                sorted(touched_seasons), sorted_tmids, stub_pid,
                                                sorted(touched_seasons), sorted_tmids, stub_pid,
                                            ),
                                        ).fetchall():
                                            stub_p_scopes.add((int(p_ed), stub_pid, int(p_tid)))
                                            covered_st_mids.add(int(p_mid))
                                        for m_id, m_ed, h_tid, a_tid in m_info:
                                            if int(m_id) not in covered_st_mids:
                                                for tid_ in (h_tid, a_tid):
                                                    if tid_ is not None:
                                                        stub_t_scopes.add((int(m_ed), int(tid_)))
                                # R7-P0-1 + R8-P0-1: Enqueue & journal scoped 'player_season'/'team_season' (never 'competition_season'!)
                                _bump_invalidation_tx(
                                    cur, pids={o_pid, stub_pid}, mids=touched_mids, eds=touched_eds,
                                    queue_dirty=False, player_scopes=stub_p_scopes, team_scopes=stub_t_scopes,
                                )
                                _record_agg_pending_tx(
                                    cur, asset_key,
                                    pids={o_pid, stub_pid},
                                    eds=touched_eds,
                                    mids=touched_mids,
                                    seasons=touched_seasons,
                                    pid_seasons={(p, s) for p in (o_pid, stub_pid) for s in touched_seasons},
                                    pid_mids={(p, m) for p in (o_pid, stub_pid) for m in touched_mids},
                                    scoped_only=True,
                                    player_scopes=stub_p_scopes,
                                    team_scopes=stub_t_scopes,
                                )
                                merged_tx = True
            except _AbortStubMerge:
                tx_skipped_st = True
            if need_m_relock:
                if _relock == 1:
                    summary["skipped"] += 1
                continue
            if tx_skipped_st:
                summary["skipped"] += 1
            break
        if merged_tx:
            merged_map[o_pid] = stub_pid
            pending_assets.append(asset_key)
            summary["merged"] += 1

    # R3-P1-2 + R4-P1-2: Bulk-sweep all 12 unindexed match-fact tables in 1 pass, propagating sweep errors!
    if not dry_run and merged_map:
        sw_out = _sweep_residual_unindexed_refs(conn, list(merged_map.items()), summary=summary)
        if (sw_out or {}).get("errors", 0) > 0:
            summary["status"] = "incomplete"

    # Clean/migrate agg.* rows for merged o_pids in PK-ordered chunks (incl. round_teams, round_season_race & first_z — P1-1!)
    if not dry_run and merged_map:
        agg_target = calc_conn or conn
        if _can_delete_agg(agg_target):
            agg_pks = _load_agg_table_pks(agg_target)
            agg_table_cols: dict[str, set[str]] = defaultdict(set)
            for tname, cname in agg_target.execute(
                """SELECT c.table_name, c.column_name
                   FROM information_schema.columns c
                   JOIN information_schema.tables t
                     ON t.table_schema = c.table_schema AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE'
                   WHERE c.table_schema = 'agg'"""
            ).fetchall():
                agg_table_cols[str(tname)].add(str(cname))
            agg_tables = set(agg_table_cols.keys())
            all_ok = True
            dups_sorted = sorted(merged_map.keys())
            merged_chunks = _chunk_merged_by_canon(merged_map, _PASS6_CHUNK_SIZE)

            # 1. Frozen round snapshots (agg.round_teams, agg.round_season_race): canonical-preserving projection!
            for frozen_tbl, ord_col in (("round_teams", "slot"), ("round_season_race", "rank")):
                if frozen_tbl not in agg_tables:
                    continue
                ft_id = sql.Identifier(frozen_tbl)
                ord_id = sql.Identifier(ord_col)
                ft_pk_sql = _pk_order_sql(agg_pks.get(frozen_tbl), "t")
                for c_idx, dup_chunk in enumerate(merged_chunks):
                    chunk_canons = sorted({merged_map[d] for d in dup_chunk})
                    chunk_all_pids = sorted(set(dup_chunk) | set(chunk_canons))

                    def _tx_stub_frozen(_dups=dup_chunk, _all=chunk_all_pids, _ft=ft_id, _o=ord_id, _pko=ft_pk_sql):
                        agg_target.execute(
                            "CREATE TEMP TABLE _agg_stub_merge_map(dup_pid integer PRIMARY KEY, canon_pid integer NOT NULL) ON COMMIT DROP"
                        )
                        agg_target.execute(
                            "INSERT INTO _agg_stub_merge_map(dup_pid, canon_pid) SELECT * FROM unnest(%s::integer[], %s::integer[]) ON CONFLICT DO NOTHING",
                            (_dups, [merged_map[d] for d in _dups]),
                        )
                        agg_target.execute(
                            sql.SQL("SELECT 1 FROM agg.{t} t WHERE t.player_id = ANY(%s) ORDER BY {ord} FOR UPDATE").format(
                                t=_ft, ord=_pko,
                            ),
                            (_all,),
                        )
                        del_r = agg_target.execute(
                            sql.SQL(
                                """WITH all_proj AS (
                                     SELECT t.competition_season_id, t.round_key, t.{o} AS ord_val,
                                            t.player_id,
                                            COALESCE(m.canon_pid, t.player_id) AS final_pid,
                                            (m.dup_pid IS NULL) AS is_canon,
                                            t.z
                                     FROM agg.{t} t
                                     LEFT JOIN _agg_stub_merge_map m ON m.dup_pid = t.player_id
                                     WHERE m.dup_pid IS NOT NULL
                                        OR t.player_id IN (SELECT DISTINCT canon_pid FROM _agg_stub_merge_map)
                                   ),
                                   ranked AS (
                                     SELECT competition_season_id, round_key, final_pid, player_id, ord_val,
                                            row_number() OVER (
                                              PARTITION BY competition_season_id, round_key, final_pid
                                              ORDER BY is_canon DESC, z DESC NULLS LAST, ord_val ASC, player_id ASC
                                            ) AS rn
                                     FROM all_proj
                                   )
                                   DELETE FROM agg.{t} t
                                   USING ranked r
                                   WHERE t.competition_season_id = r.competition_season_id
                                     AND t.round_key = r.round_key
                                     AND t.{o} = r.ord_val
                                     AND r.rn > 1"""
                            ).format(t=_ft, o=_o)
                        )
                        agg_target.execute(
                            sql.SQL("UPDATE agg.{t} d SET player_id = m.canon_pid FROM _agg_stub_merge_map m WHERE d.player_id = m.dup_pid").format(t=_ft)
                        )
                        return del_r.rowcount or 0

                    ok_tx, dc = _run_agg_tx_with_retry(agg_target, _tx_stub_frozen, label=f"reep_stub:{frozen_tbl}:{c_idx}")
                    if not ok_tx:
                        all_ok = False
                    else:
                        summary["agg_rows_deleted"] += int(dc or 0)

            # 2. agg.player_match_grades: coalesce NULL first_z & least(graded_at) onto survivor BEFORE deleting duplicates!
            if "player_match_grades" in agg_tables:
                g_cols = agg_table_cols["player_match_grades"]
                has_first_z = "first_z" in g_cols
                has_graded_at = "graded_at" in g_cols
                pmg_pko = _pk_order_sql(agg_pks.get("player_match_grades"), "g")
                for c_idx, dup_chunk in enumerate(merged_chunks):
                    chunk_canons = sorted({merged_map[d] for d in dup_chunk})
                    chunk_all_pids = sorted(set(dup_chunk) | set(chunk_canons))

                    def _tx_pmg(_dups=dup_chunk, _all=chunk_all_pids):
                        agg_target.execute(
                            sql.SQL("SELECT 1 FROM agg.player_match_grades g WHERE g.player_id = ANY(%s) ORDER BY {ord} FOR UPDATE").format(ord=pmg_pko),
                            (_all,),
                        )
                        for dp in _dups:
                            cp = merged_map[dp]
                            if has_first_z:
                                set_ga = ", graded_at = least(c.graded_at, d.graded_at)" if has_graded_at else ""
                                agg_target.execute(
                                    f"""UPDATE agg.player_match_grades c
                                        SET first_z = coalesce(c.first_z, d.first_z){set_ga}
                                        FROM agg.player_match_grades d
                                        WHERE c.season_id = d.season_id AND c.match_id = d.match_id
                                          AND c.player_id = %s AND d.player_id = %s""",
                                    (cp, dp),
                                )
                            agg_target.execute(
                                """UPDATE agg.player_match_grades g
                                   SET player_id = %s
                                   WHERE g.player_id = %s
                                     AND NOT EXISTS (
                                       SELECT 1 FROM agg.player_match_grades c
                                       WHERE c.season_id = g.season_id AND c.match_id = g.match_id AND c.player_id = %s
                                     )""",
                                (cp, dp, cp),
                            )
                        r_d = agg_target.execute("DELETE FROM agg.player_match_grades WHERE player_id = ANY(%s)", (_dups,))
                        return r_d.rowcount or 0

                    ok_tx, dc = _run_agg_tx_with_retry(agg_target, _tx_pmg, label=f"reep_stub:pmg:{c_idx}")
                    if not ok_tx:
                        all_ok = False
                    else:
                        summary["agg_rows_deleted"] += int(dc or 0)
            # PN-95: Dynamically discover ALL agg.* base tables referencing core.players (FKs + naming fallback)
            # and cascade-delete parent agg.match_probable_lineups (no 10-man probable side, incl. replaces_player_id)
            # BEFORE clearing _ownership_agg_pending!
            frozen_or_handled_agg = {"player_match_grades", "round_teams", "round_season_race"}
            fk_agg_cols = {(str(t), str(c)) for s, t, c in _load_player_fks(agg_target) if str(s) == "agg"}
            name_agg_cols = {
                (str(r[0]), str(r[1]))
                for r in agg_target.execute(
                    """SELECT c.table_name, c.column_name
                       FROM information_schema.columns c
                       JOIN information_schema.tables t
                         ON t.table_schema = c.table_schema AND t.table_name = c.table_name
                       WHERE c.table_schema = 'agg'
                         AND t.table_type = 'BASE TABLE'
                         AND c.column_name IN ('player_id', 'similar_player_id', 'partner_id', 'opponent_id', 'replaces_player_id')"""
                ).fetchall()
            }
            dyn_agg_player_cols = sorted(
                (t, c) for (t, c) in (fk_agg_cols | name_agg_cols) if t not in frozen_or_handled_agg
            )
            handled_probable_stub = False
            for tbl, col in dyn_agg_player_cols:
                if tbl not in agg_tables:
                    continue
                if tbl == "match_probable_lineup_players":
                    if handled_probable_stub:
                        continue
                    handled_probable_stub = True
                    if "match_probable_lineups" in agg_tables:
                        mpl_sch_id, mpl_tbl_id = sql.Identifier("agg"), sql.Identifier("match_probable_lineups")
                        mpl_pks = agg_pks.get("match_probable_lineups")
                        mpl_w = sql.SQL(
                            """EXISTS (
                                 SELECT 1 FROM agg.match_probable_lineup_players p
                                 WHERE p.match_id = l.match_id AND p.team_id = l.team_id
                                   AND (p.player_id = ANY(%s) OR p.replaces_player_id = ANY(%s))
                               )"""
                        )
                        for c_idx, chunk in enumerate(_chunked(dups_sorted, _PASS6_CHUNK_SIZE)):
                            def _tx_mpl_stub(_ch=chunk):
                                return _delete_agg_pk_ordered(
                                    agg_target, mpl_sch_id, mpl_tbl_id, "l", mpl_pks, mpl_w,
                                    (_ch, _ch), for_update_of=True,
                                )
                            ok_tx, dc = _run_agg_tx_with_retry(agg_target, _tx_mpl_stub, label=f"reep_stub:match_probable_lineups:{c_idx}")
                            if not ok_tx:
                                all_ok = False
                            else:
                                summary["agg_rows_deleted"] += int(dc or 0)
                    continue
                t_id, c_id = sql.Identifier(tbl), sql.Identifier(col)
                t_pks = agg_pks.get(tbl)
                for c_idx, chunk in enumerate(_chunked(dups_sorted, _PASS6_CHUNK_SIZE)):
                    def _tx_del(_ch=chunk, _t=t_id, _c=c_id, _pks=t_pks):
                        return _delete_agg_pk_ordered(
                            agg_target, sql.Identifier("agg"), _t, "t", _pks,
                            sql.SQL("t.{c} = ANY(%s)").format(c=_c), (_ch,),
                        )
                    ok_tx, dc = _run_agg_tx_with_retry(agg_target, _tx_del, label=f"reep_stub:{tbl}:{col}:{c_idx}")
                    if not ok_tx:
                        all_ok = False
                    else:
                        summary["agg_rows_deleted"] += int(dc or 0)
            if all_ok and pending_assets:
                with conn.transaction():
                    conn.execute(
                        "DELETE FROM ops.panna_sync_state WHERE release_tag = %s AND asset_name = ANY(%s)",
                        (_AGG_PENDING_TAG, pending_assets),
                    )
            elif not all_ok:
                summary["status"] = "incomplete"
        else:
            summary["status"] = "incomplete"
    return summary


def _replay_opta_match_facts_from_parquets(
    conn,
    target_sm_omids: list[tuple[int, int, str]],
    *,
    replay_actions: bool = True,
    replay_events: bool = False,
    replay_shots: bool = False,
    actions_mids_filter: set[int] | None = None,
    events_mids_filter: set[int] | None = None,
    shots_mids_filter: set[int] | None = None,
    scratch_dir: Path | None = None,
    allow_remote: bool = True,
    opta_fixtures_path: Path | None = None,
    opta_events_path: Path | None = None,
    opta_shot_events_path: Path | None = None,
    opta_actions_dir: Path | None = None,
    dry_run: bool = False,
) -> dict:
    """Bounded-RAM raw-Parquet replay of Opta `match_actions`, `match_events`, and `shots` for targeted
    matches (PN-91 / PN-92B), re-attributing pre-Phase-2 hijacked rows via ALL `core.provider_ids`
    (current + historical Opta aliases, ordered `is_current DESC, updated_at DESC`) and stamping
    `source_player_key` on every replayed `match_actions` row.

    Validates required Parquet columns before scanning, re-verifies current Opta match key & family
    ownership under `core.matches FOR NO KEY UPDATE`, flushes/releases RAM per competition parquet,
    and keeps `dry_run=True` 100% parity with live (including unresolved `player_id IS NULL` actions).
    """
    from .ingest import (
        _bump_shots_invalidation_tx,
        _map_body_part,
        _map_event_type,
        _map_shot_outcome,
        _map_situation,
        _norm_shot_event_id,
    )
    from .reep import load_quarantined_reep_keys

    result = {
        "replayed_actions_mids": set(),
        "replayed_events_mids": set(),
        "replayed_shots_mids": set(),
        "simulated_actions_by_sm": {},        # (sid, mid) -> {vpid: [(type_code, op_pid), ...]}
        "simulated_unres_actions_by_sm": {},  # (sid, mid) -> [(type_code, op_pid), ...] where vpid is None
        "simulated_events_by_sm": {},         # (sid, mid) -> [(ev_type, minute, vpid, vrel), ...]
        "simulated_shots_by_sm": {},          # (sid, mid) -> set[vpid]
    }
    if not target_sm_omids:
        return result

    ephemeral_scratch: Path | None = None
    try:
        def _get_r_scratch() -> Path:
            nonlocal ephemeral_scratch
            if scratch_dir is not None:
                return Path(scratch_dir)
            if ephemeral_scratch is None:
                ephemeral_scratch = Path(tempfile.mkdtemp(prefix="vega-panna-replay-"))
            return ephemeral_scratch

        sc_dir = _get_r_scratch()
        alt_dir = Path(opta_actions_dir) if opta_actions_dir is not None else (Path(scratch_dir) if scratch_dir is not None else None)
        token = os.environ.get("GITHUB_TOKEN")
        remote_cache: dict = {}

        mids_list = sorted({int(m) for _s, m, _o in target_sm_omids})
        sm_by_omid: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for sid_i, mid_i, omid_s in target_sm_omids:
            sm_by_omid[str(omid_s)].append((int(sid_i), int(mid_i)))
        target_omids = set(sm_by_omid.keys())

        # Build active Opta team & player maps (following merged_into transitively, including historical
        # is_current=false Opta aliases ordered `is_current DESC, updated_at DESC`, matching ingest._opta_player_map!)
        merged_teams = dict(conn.execute("SELECT id, merged_into FROM core.teams WHERE merged_into IS NOT NULL").fetchall())
        opta_teams: dict[str, int] = {}
        for pkey, tid in conn.execute(
            "SELECT provider_key, entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' ORDER BY is_current DESC, updated_at DESC"
        ).fetchall():
            if pkey not in opta_teams:
                ct = int(tid)
                seen_t: set[int] = set()
                while ct in merged_teams and ct not in seen_t:
                    seen_t.add(ct)
                    ct = int(merged_teams[ct])
                opta_teams[str(pkey)] = ct
        merged_teams.clear()

        q_player_keys = load_quarantined_reep_keys(conn, "player", "opta")
        merged_players = dict(conn.execute("SELECT id, merged_into FROM core.players WHERE merged_into IS NOT NULL").fetchall())
        opta_players: dict[str, int] = {}
        for pkey, pid in conn.execute(
            """SELECT provider_key, entity_id
               FROM core.provider_ids
               WHERE entity_type='player' AND provider='opta'
               ORDER BY is_current DESC, updated_at DESC"""
        ).fetchall():
            if pkey in q_player_keys or pkey in opta_players:
                continue
            cp = int(pid)
            seen_p: set[int] = set()
            while cp in merged_players and cp not in seen_p:
                seen_p.add(cp)
                cp = int(merged_players[cp])
            opta_players[str(pkey)] = cp
        merged_players.clear()

        fam_prov, pitch_mids = _load_match_family_provenance(conn, mids_list)

        def _has_req_cols(path_p: Path, req: set[str]) -> bool:
            try:
                avail = set(ds.dataset(path_p, format="parquet").schema.names)
                return req.issubset(avail)
            except Exception:
                return False

        # 1. Replay core.match_actions from competition events_<comp>.parquet (stream & flush ONE comp file at a time!)
        if replay_actions:
            act_sm_omids = [
                (s, m, o) for s, m, o in target_sm_omids
                if actions_mids_filter is None or int(m) in actions_mids_filter
            ]
            act_mids = sorted({int(m) for _s, m, _o in act_sm_omids})
            act_omids = {str(o) for _s, _m, o in act_sm_omids}
            comp_codes_by_mid: dict[int, list[str]] = defaultdict(list)
            if act_mids:
                for mid_c, comp_k in conn.execute(
                    """SELECT m.id, pi.provider_key
                       FROM core.matches m
                       JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                       JOIN core.provider_ids pi
                         ON pi.entity_type = 'competition' AND pi.provider = 'opta'
                        AND pi.entity_id = cs.competition_id
                       WHERE m.id = ANY(%s)
                       ORDER BY pi.is_current DESC, pi.updated_at DESC""",
                    (act_mids,),
                ).fetchall():
                    if comp_k and str(comp_k) not in comp_codes_by_mid[int(mid_c)]:
                        comp_codes_by_mid[int(mid_c)].append(str(comp_k))

                fx_comp_by_omid: dict[str, list[str]] = {}
                _resolve_and_scan_opta_parquet(
                    "opta_fixtures.parquet",
                    lambda p: fx_comp_by_omid.update(_scan_opta_fixtures_comp_codes(p, act_omids)),
                    scratch=sc_dir,
                    allow_remote=allow_remote,
                    token=token,
                    remote_cache=remote_cache,
                    explicit_path=opta_fixtures_path,
                    alt_dir=alt_dir,
                )
                omids_by_comp: dict[str, set[str]] = defaultdict(set)
                for _sid_i, mid_i, omid_s in act_sm_omids:
                    codes = list(comp_codes_by_mid.get(int(mid_i), ()))
                    seen_l = {c.lower() for c in codes}
                    for fc in fx_comp_by_omid.get(omid_s, ()):
                        if fc.lower() not in seen_l:
                            codes.append(fc)
                            seen_l.add(fc.lower())
                    for c in codes:
                        omids_by_comp[c].add(omid_s)

                def _opt_num_r(v) -> tuple[int, float]:
                    return (1, 0.0) if v is None else (0, float(v))

                ma_done_omids: set[str] = set()
                wanted_ma = (
                    "match_id", "team_id", "player_id", "event_id", "type_id", "period_id",
                    "minute", "second", "outcome", "x", "y", "end_x", "end_y", "qualifier_json",
                )
                for comp_code in sorted(omids_by_comp.keys()):
                    rem_oms = omids_by_comp[comp_code] - ma_done_omids
                    if not rem_oms:
                        continue
                    fname = f"events_{comp_code}.parquet"
                    explicit_ma = (alt_dir / fname) if (alt_dir is not None and (alt_dir / fname).is_file()) else None
                    comp_present: set[str] = set()
                    comp_rows: dict[str, list[tuple]] = defaultdict(list)

                    def _scan_ma(p: Path, _rem=rem_oms, _cp=comp_present, _cr=comp_rows):
                        if not _has_req_cols(p, {"match_id", "team_id", "player_id", "event_id", "type_id", "minute"}):
                            return
                        for n, cols in _iter_parquet_filtered_batches(p, _rem, wanted_ma):
                            for i in range(n):
                                omid = safe_str(cols["match_id"][i])
                                if not omid or omid not in _rem:
                                    continue
                                _cp.add(omid)
                                _cr[omid].append((
                                    safe_bigint(cols["event_id"][i], strict_exact=True) if "event_id" in cols else None,
                                    safe_str(cols["team_id"][i]) if "team_id" in cols else None,
                                    safe_str(cols["player_id"][i]) if "player_id" in cols else None,
                                    safe_real(cols["x"][i]) if "x" in cols else None,
                                    safe_real(cols["y"][i]) if "y" in cols else None,
                                    safe_real(cols["end_x"][i]) if "end_x" in cols else None,
                                    safe_real(cols["end_y"][i]) if "end_y" in cols else None,
                                    safe_smallint(cols["type_id"][i], strict_exact=True) if "type_id" in cols else None,
                                    safe_smallint(cols["period_id"][i], strict_exact=True) if "period_id" in cols else None,
                                    safe_smallint(cols["minute"][i], strict_exact=True) if "minute" in cols else None,
                                    safe_smallint(cols["second"][i], strict_exact=True) if "second" in cols else None,
                                    safe_smallint(cols["outcome"][i], strict_exact=True) if "outcome" in cols else None,
                                    safe_str(cols["qualifier_json"][i]) if "qualifier_json" in cols else None,
                                ))

                    _resolve_and_scan_opta_parquet(
                        fname, _scan_ma, scratch=sc_dir, allow_remote=allow_remote,
                        token=token, remote_cache=remote_cache, explicit_path=explicit_ma, alt_dir=alt_dir,
                    )
                    for omid_s in sorted(comp_present):
                        ma_done_omids.add(omid_s)
                        raw_rows = comp_rows.pop(omid_s, None) or []
                        if not raw_rows:
                            continue
                        raw_rows.sort(key=lambda r: (_opt_num_r(r[8]), _opt_num_r(r[9]), _opt_num_r(r[10]), _opt_num_r(r[0])))
                        for sid_i, mid_i in sm_by_omid.get(omid_s, ()):
                            if actions_mids_filter is not None and mid_i not in actions_mids_filter:
                                continue
                            sim_map: dict[int, list[tuple[int | None, str | None]]] = defaultdict(list)
                            sim_unres: list[tuple[int | None, str]] = []
                            copy_rows: list[tuple] = []
                            new_pids: set[int] = set()
                            seen_evids: set[int] = set()
                            ord_n = 0
                            for ev_id, otid, op_pid, x, y, ex, ey, tc, pc_v, mn, sc_v, oc, qj in raw_rows:
                                if ev_id is not None:
                                    if ev_id in seen_evids:
                                        continue
                                    seen_evids.add(ev_id)
                                vtid = opta_teams.get(otid) if otid else None
                                vpid = opta_players.get(op_pid) if op_pid else None
                                if vpid is not None:
                                    sim_map[vpid].append((tc, op_pid))
                                    new_pids.add(vpid)
                                elif op_pid:
                                    sim_unres.append((tc, op_pid))
                                ord_n += 1
                                copy_rows.append((
                                    ev_id, mid_i, ord_n, vtid, vpid, x, y, ex, ey,
                                    sid_i, tc, pc_v, mn, sc_v, oc, qj,
                                    None if vtid else otid, op_pid,
                                ))
                            if dry_run:
                                result["simulated_actions_by_sm"][(sid_i, mid_i)] = dict(sim_map)
                                result["simulated_unres_actions_by_sm"][(sid_i, mid_i)] = sim_unres
                                result["replayed_actions_mids"].add(mid_i)
                            else:
                                committed_ma = False
                                with conn.transaction():
                                    with conn.cursor() as cur:
                                        m_r = cur.execute(
                                            "SELECT competition_season_id FROM core.matches WHERE id = %s FOR NO KEY UPDATE",
                                            (mid_i,),
                                        ).fetchone()
                                        if m_r is None:
                                            continue
                                        still_om = bool(
                                            cur.execute(
                                                """SELECT EXISTS (
                                                     SELECT 1 FROM core.provider_ids
                                                     WHERE entity_type='match' AND provider='opta'
                                                       AND entity_id=%s AND is_current AND provider_key=%s
                                                   )""",
                                                (mid_i, omid_s),
                                            ).fetchone()[0]
                                        )
                                        if not still_om:
                                            continue
                                        old_pids = {
                                            int(r[0])
                                            for r in cur.execute(
                                                "SELECT DISTINCT player_id FROM core.match_actions WHERE season_id=%s AND match_id=%s AND player_id IS NOT NULL",
                                                (sid_i, mid_i),
                                            ).fetchall()
                                        }
                                        cur.execute(
                                            "DELETE FROM core.match_actions WHERE season_id = %s AND match_id = %s",
                                            (sid_i, mid_i),
                                        )
                                        if copy_rows:
                                            with cur.copy(
                                                """COPY core.match_actions (
                                                     event_id, match_id, ordinal, team_id, player_id, x, y, end_x, end_y,
                                                     season_id, type_code, period_code, minute, second, outcome_code,
                                                     qualifiers, source_team_key, source_player_key
                                                   ) FROM STDIN"""
                                            ) as cp_in:
                                                for crow in copy_rows:
                                                    cp_in.write_row(crow)
                                        eds_ma = {int(m_r[0])} if m_r[0] is not None else set()
                                        cur.execute("UPDATE core.matches SET revision = revision + 1, updated_at = now() WHERE id = %s", (mid_i,))
                                        _bump_invalidation_tx(
                                            cur, pids=(old_pids | new_pids), mids={mid_i}, eds=eds_ma, queue_dirty=False,
                                        )
                                        committed_ma = True
                                if committed_ma:
                                    result["replayed_actions_mids"].add(mid_i)
                    comp_rows.clear()
                    gc.collect()
                    pa.default_memory_pool().release_unused()

        # 2. Replay core.match_events from opta_events.parquet (strictly Opta-owned matches!)
        if replay_events:
            ev_omids = {
                om for om in target_omids
                if any(
                    (events_mids_filter is None or m in events_mids_filter)
                    and _is_opta_owned(m, "events", fam_prov, pitch_mids)
                    for _s, m in sm_by_omid.get(om, ())
                )
            }
            if ev_omids:
                ev_present: set[str] = set()
                ev_rows_by_omid: dict[str, list[tuple]] = defaultdict(list)
                wanted_ev = (
                    "match_id", "team_id", "event_type", "minute", "second",
                    "player_id", "assist_player_id", "player_on_id", "player_off_id",
                    "related_player_id", "event_id",
                )

                def _scan_ev(p: Path):
                    try:
                        ev_cols = set(ds.dataset(p, format="parquet").schema.names)
                    except Exception:
                        return
                    has_core = {"match_id", "event_type", "minute", "team_id", "player_id"}.issubset(ev_cols)
                    has_rel = ("related_player_id" in ev_cols) or {
                        "assist_player_id", "player_on_id", "player_off_id",
                    }.issubset(ev_cols)
                    if not (has_core and has_rel):
                        return
                    for n, cols in _iter_parquet_filtered_batches(p, ev_omids, wanted_ev):
                        for i in range(n):
                            omid = safe_str(cols["match_id"][i])
                            if not omid or omid not in ev_omids:
                                continue
                            raw_et = safe_str(cols["event_type"][i]) if "event_type" in cols else None
                            et, is_og, is_pen = _map_event_type(raw_et)
                            if not et:
                                continue
                            ev_present.add(omid)
                            if et == "substitution":
                                # PN-94: Canonical Vega match_events contract (player_id=off, related_player_id=on)
                                op_p = (safe_str(cols["player_off_id"][i]) if "player_off_id" in cols else None) or (
                                    safe_str(cols["player_id"][i]) if "player_id" in cols else None
                                )
                                op_r = (safe_str(cols["player_on_id"][i]) if "player_on_id" in cols else None) or (
                                    safe_str(cols["related_player_id"][i]) if "related_player_id" in cols else None
                                )
                            else:
                                op_p = safe_str(cols["player_id"][i]) if "player_id" in cols else None
                                op_r = None
                            minute = safe_smallint(cols["minute"][i]) if "minute" in cols else None
                            sec = (safe_smallint(cols["second"][i]) if "second" in cols else None) or 0
                            period = infer_opta_shot_period(minute, has_et=False)
                            ev_rows_by_omid[omid].append((
                                minute if minute is not None else -1,
                                sec,
                                safe_str(cols["team_id"][i]) if "team_id" in cols else None,
                                et, minute, period,
                                op_p, op_r, is_og, is_pen,
                                safe_str(cols["event_id"][i]) if "event_id" in cols else None,
                            ))

                _resolve_and_scan_opta_parquet(
                    "opta_events.parquet", _scan_ev, scratch=sc_dir, allow_remote=allow_remote,
                    token=token, remote_cache=remote_cache, explicit_path=opta_events_path, alt_dir=alt_dir,
                )
                for omid_s in sorted(ev_present):
                    raw_ev = sorted(ev_rows_by_omid.get(omid_s) or [], key=lambda x: (x[0], x[1], x[3] or "", x[10] or ""))
                    for sid_i, mid_i in sm_by_omid.get(omid_s, ()):
                        if events_mids_filter is not None and mid_i not in events_mids_filter:
                            continue
                        if not _is_opta_owned(mid_i, "events", fam_prov, pitch_mids):
                            continue
                        sim_ev: list[tuple[str, int | None, int | None, int | None]] = []
                        ins_ev: list[tuple] = []
                        new_ev_pids: set[int] = set()
                        for seq_i, (_mo, _sc, otid, et, mn, per, op_p, op_r, is_og, is_pen, _eid) in enumerate(raw_ev, 1):
                            vtid = opta_teams.get(otid) if otid else None
                            vpid = opta_players.get(op_p) if op_p else None
                            vrel = opta_players.get(op_r) if op_r else None
                            if vpid is not None:
                                new_ev_pids.add(vpid)
                            if vrel is not None:
                                new_ev_pids.add(vrel)
                            sim_ev.append((et, mn, vpid, vrel))
                            ins_ev.append((sid_i, mid_i, vtid, seq_i, et, mn, per, vpid, vrel, is_og, is_pen))
                        if dry_run:
                            result["simulated_events_by_sm"][(sid_i, mid_i)] = sim_ev
                            result["replayed_events_mids"].add(mid_i)
                        else:
                            committed_ev = False
                            with conn.transaction():
                                with conn.cursor() as cur:
                                    m_r = cur.execute(
                                        """SELECT competition_season_id,
                                                  (home_score_et IS NOT NULL OR away_score_et IS NOT NULL
                                                   OR home_penalty_score IS NOT NULL OR away_penalty_score IS NOT NULL)
                                           FROM core.matches WHERE id = %s FOR NO KEY UPDATE""",
                                        (mid_i,),
                                    ).fetchone()
                                    if m_r is None:
                                        continue
                                    has_et_ev = bool(m_r[1])
                                    still_om = bool(
                                        cur.execute(
                                            """SELECT EXISTS (
                                                 SELECT 1 FROM core.provider_ids
                                                 WHERE entity_type='match' AND provider='opta'
                                                   AND entity_id=%s AND is_current AND provider_key=%s
                                               )""",
                                            (mid_i, omid_s),
                                        ).fetchone()[0]
                                    )
                                    if not still_om:
                                        continue
                                    fp_l, pm_l = _load_match_family_provenance(cur, [mid_i])
                                    if not _is_opta_owned(mid_i, "events", fp_l, pm_l):
                                        continue
                                    old_ev_pids = {
                                        int(p)
                                        for r in cur.execute(
                                            "SELECT player_id, related_player_id FROM core.match_events WHERE season_id=%s AND match_id=%s",
                                            (sid_i, mid_i),
                                        ).fetchall()
                                        for p in r if p is not None
                                    }
                                    cur.execute("DELETE FROM core.match_events WHERE season_id = %s AND match_id = %s", (sid_i, mid_i))
                                    for er in ins_ev:
                                        per_ev = infer_opta_shot_period(er[5], has_et=has_et_ev)
                                        cur.execute(
                                            """INSERT INTO core.match_events(
                                                 season_id, match_id, team_id, seq, event_type, minute, period,
                                                 player_id, related_player_id, is_own_goal, is_penalty
                                               ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                                            (er[0], er[1], er[2], er[3], er[4], er[5], per_ev, er[7], er[8], er[9], er[10]),
                                        )
                                    eds_ev = {int(m_r[0])} if m_r[0] is not None else set()
                                    cur.execute("UPDATE core.matches SET revision = revision + 1, updated_at = now() WHERE id = %s", (mid_i,))
                                    _bump_invalidation_tx(
                                        cur, pids=(old_ev_pids | new_ev_pids), mids={mid_i}, eds=eds_ev, queue_dirty=False,
                                    )
                                    committed_ev = True
                            if committed_ev:
                                result["replayed_events_mids"].add(mid_i)
                ev_rows_by_omid.clear()

        # 3. Replay core.shots from opta_shot_events.parquet (strictly Opta-owned matches with 0 PitchAPI 's_%' shots!)
        if replay_shots:
            sh_omids = {
                om for om in target_omids
                if any(
                    (shots_mids_filter is None or m in shots_mids_filter)
                    and _is_opta_owned(m, "shots", fam_prov, pitch_mids)
                    for _s, m in sm_by_omid.get(om, ())
                )
            }
            if sh_omids:
                sh_present: set[str] = set()
                sh_rows_by_omid: dict[str, list[tuple]] = defaultdict(list)
                wanted_sh = (
                    "match_id", "team_id", "player_id", "event_id", "minute", "second",
                    "x", "y", "xg", "xgot", "goalmouth_y", "goalmouth_z",
                    "is_goal", "type_id", "body_part", "situation", "is_own_goal", "is_blocked",
                )

                def _scan_sh(p: Path):
                    if not _has_req_cols(p, {"match_id", "team_id", "player_id", "event_id", "minute"}):
                        return
                    for n, cols in _iter_parquet_filtered_batches(p, sh_omids, wanted_sh):
                        for i in range(n):
                            omid = safe_str(cols["match_id"][i])
                            if not omid or omid not in sh_omids:
                                continue
                            sh_present.add(omid)
                            rx = safe_real(cols["x"][i]) if "x" in cols else None
                            ry = safe_real(cols["y"][i]) if "y" in cols else None
                            xg = safe_real(cols["xg"][i]) if "xg" in cols else None
                            xgot = safe_real(cols["xgot"][i]) if "xgot" in cols else None
                            raw_gy = safe_real(cols["goalmouth_y"][i]) if "goalmouth_y" in cols else None
                            raw_gz = safe_real(cols["goalmouth_z"][i]) if "goalmouth_z" in cols else None
                            sx, sy, gy, gz = normalize_opta_shot_coords(rx, ry, raw_gy, raw_gz, thin_feed=(xg is None))
                            is_g = bool(cols["is_goal"][i]) if "is_goal" in cols and cols["is_goal"][i] is not None else False
                            type_id = safe_smallint(cols["type_id"][i]) if "type_id" in cols else None
                            out_v = _map_shot_outcome(is_g, type_id)
                            is_ot = None if out_v is None else (out_v in ("goal", "saved"))
                            sit_v = _map_situation(safe_str(cols["situation"][i])) if "situation" in cols else None
                            bp_v = _map_body_part(safe_str(cols["body_part"][i])) if "body_part" in cols else None
                            mn = safe_smallint(cols["minute"][i]) if "minute" in cols else None
                            sc_v = (safe_smallint(cols["second"][i]) if "second" in cols else None) or 0
                            sh_rows_by_omid[omid].append((
                                mn if mn is not None else -1,
                                sc_v,
                                _norm_shot_event_id(cols["event_id"][i]) if "event_id" in cols else None,
                                safe_str(cols["team_id"][i]) if "team_id" in cols else None,
                                mn,
                                safe_str(cols["player_id"][i]) if "player_id" in cols else None,
                                sx, sy, xg, xgot, is_ot, gy, gz, out_v, sit_v, bp_v,
                                bool(cols["is_blocked"][i]) if "is_blocked" in cols and cols["is_blocked"][i] is not None else False,
                                bool(cols["is_own_goal"][i]) if "is_own_goal" in cols and cols["is_own_goal"][i] is not None else False,
                            ))

                _resolve_and_scan_opta_parquet(
                    "opta_shot_events.parquet", _scan_sh, scratch=sc_dir, allow_remote=allow_remote,
                    token=token, remote_cache=remote_cache, explicit_path=opta_shot_events_path, alt_dir=alt_dir,
                )
                for omid_s in sorted(sh_present):
                    raw_sh = sorted(sh_rows_by_omid.get(omid_s) or [], key=lambda x: (x[0], x[1], x[2] or ""))
                    for sid_i, mid_i in sm_by_omid.get(omid_s, ()):
                        if shots_mids_filter is not None and mid_i not in shots_mids_filter:
                            continue
                        if not _is_opta_owned(mid_i, "shots", fam_prov, pitch_mids):
                            continue
                        has_non_num = bool(
                            conn.execute(
                                "SELECT EXISTS (SELECT 1 FROM core.shots WHERE season_id=%s AND match_id=%s AND (provider_shot_key IS NULL OR provider_shot_key !~ '^[0-9]+$'))",
                                (sid_i, mid_i),
                            ).fetchone()[0]
                        )
                        if has_non_num:
                            continue
                        et_r = conn.execute(
                            "SELECT home_score_et IS NOT NULL OR away_score_et IS NOT NULL OR home_penalty_score IS NOT NULL OR away_penalty_score IS NOT NULL FROM core.matches WHERE id = %s",
                            (mid_i,),
                        ).fetchone()
                        has_et_m = bool(et_r[0]) if et_r else False
                        sim_pids: set[int] = set()
                        ins_sh: list[tuple] = []
                        seen_sk: set[str] = set()
                        sn = 0
                        for _mo, _sc, eid, otid, mn, op_p, sx, sy, xg, xgot, isot, gy, gz, out_v, sit_v, bp, iblk, iog in raw_sh:
                            if eid is not None:
                                if eid in seen_sk:
                                    continue
                                seen_sk.add(eid)
                            vtid = opta_teams.get(otid) if otid else None
                            vpid = opta_players.get(op_p) if op_p else None
                            if vpid is not None:
                                sim_pids.add(vpid)
                            sn += 1
                            ins_sh.append((
                                sid_i, mid_i, vtid, sn, eid, infer_opta_shot_period(mn, has_et=has_et_m), mn,
                                vpid, sx, sy, xg, xgot, isot, gy, gz, out_v, sit_v, bp, iblk, iog,
                            ))
                        if dry_run:
                            result["simulated_shots_by_sm"][(sid_i, mid_i)] = sim_pids
                            result["replayed_shots_mids"].add(mid_i)
                        else:
                            committed_sh = False
                            with conn.transaction():
                                with conn.cursor() as cur:
                                    m_r = cur.execute(
                                        "SELECT competition_season_id FROM core.matches WHERE id = %s FOR NO KEY UPDATE",
                                        (mid_i,),
                                    ).fetchone()
                                    if m_r is None:
                                        continue
                                    still_om = bool(
                                        cur.execute(
                                            """SELECT EXISTS (
                                                 SELECT 1 FROM core.provider_ids
                                                 WHERE entity_type='match' AND provider='opta'
                                                   AND entity_id=%s AND is_current AND provider_key=%s
                                               )""",
                                            (mid_i, omid_s),
                                        ).fetchone()[0]
                                    )
                                    if not still_om:
                                        continue
                                    fp_l, pm_l = _load_match_family_provenance(cur, [mid_i])
                                    if not _is_opta_owned(mid_i, "shots", fp_l, pm_l):
                                        continue
                                    # Re-verify ZERO non-numeric PitchAPI/NULL shots under lock (prevents shots_pkey TOCTOU!)
                                    if cur.execute(
                                        "SELECT EXISTS (SELECT 1 FROM core.shots WHERE season_id=%s AND match_id=%s AND (provider_shot_key IS NULL OR provider_shot_key !~ '^[0-9]+$'))",
                                        (sid_i, mid_i),
                                    ).fetchone()[0]:
                                        continue
                                    old_sh_pids = {
                                        int(p)
                                        for r in cur.execute(
                                            "SELECT player_id, keeper_id FROM core.shots WHERE season_id=%s AND match_id=%s",
                                            (sid_i, mid_i),
                                        ).fetchall()
                                        for p in r if p is not None
                                    }
                                    cur.execute("DELETE FROM core.shots WHERE season_id = %s AND match_id = %s AND provider_shot_key ~ '^[0-9]+$'", (sid_i, mid_i))
                                    for sr in ins_sh:
                                        cur.execute(
                                            """INSERT INTO core.shots(
                                                 season_id, match_id, team_id, shot_no, provider_shot_key, period, minute,
                                                 player_id, x, y, xg, xgot, is_on_target, goal_crossed_y, goal_crossed_z,
                                                 outcome, situation, body_part, is_blocked, is_own_goal
                                               ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                                            sr,
                                        )
                                    # Record shots agg.shot_xg invalidation & bump revision atomically INSIDE the locked tx!
                                    _bump_shots_invalidation_tx(conn, [(sid_i, mid_i)], asset_prefix="replay_shots")
                                    all_sh_pids = old_sh_pids | sim_pids
                                    if all_sh_pids:
                                        _bump_invalidation_tx(cur, pids=all_sh_pids, mids=set(), eds=set(), queue_dirty=False)
                                    committed_sh = True
                            if committed_sh:
                                result["replayed_shots_mids"].add(mid_i)
                sh_rows_by_omid.clear()

        gc.collect()
        pa.default_memory_pool().release_unused()
        return result
    finally:
        if ephemeral_scratch is not None:
            import shutil

            shutil.rmtree(ephemeral_scratch, ignore_errors=True)


def _classify_pms_player_activity(
    cur,
    sid: int,
    mid: int,
    pid: int,
    p_keys: set[str],
    *,
    sim_actions: dict[int, list[tuple[int | None, str | None]]] | None = None,
    sim_unres_actions: list[tuple[int | None, str]] | None = None,
) -> str:
    """Classify a `old.minutes_played = 0 AND pms.minutes_played > 0` candidate's DB activity (PN-91).

    Returns:
      - `'none'`: zero actions, zero events, zero shots
      - `'bench_card_or_deleted_only'`: zero on-pitch gameplay actions (only `type_code IN (17, 43)`),
        zero shots, only card-type `match_events` (or none), and zero unresolved on-pitch actions
      - `'verified_on_pitch'`: genuine on-pitch activity proven strictly by `match_actions` with
        `source_player_key IN p_keys` and `type_code NOT IN (17, 43)` (zero NULL/contradicting
        `source_player_key` and zero unresolved on-pitch actions) — safe to heal `opta_lineup_details.minutes_played`!
      - `'unverified_or_conflict'`: unverified `source_player_key IS NULL`, contradicting `source_player_key`,
        unresolved on-pitch action, OR un-replayed `shots`/non-card `match_events` without verified on-pitch
        `match_actions` (prevents cementing hijacked teammate shots/events onto unused bench subs!) -> FAIL CLOSED!
    """
    alias_list = sorted({str(a) for a in p_keys if a})
    has_shots = bool(
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM core.shots WHERE season_id = %s AND match_id = %s AND (player_id = %s OR keeper_id = %s))",
            (sid, mid, pid, pid),
        ).fetchone()[0]
    )
    ev_types = [
        str(r[0])
        for r in cur.execute(
            "SELECT DISTINCT event_type::text FROM core.match_events WHERE season_id = %s AND match_id = %s AND (player_id = %s OR related_player_id = %s)",
            (sid, mid, pid, pid),
        ).fetchall()
        if r[0] is not None
    ]
    has_non_card_ev = any(et not in _BENCH_CARD_EVENT_TYPES for et in ev_types)
    has_card_ev = any(et in _BENCH_CARD_EVENT_TYPES for et in ev_types)

    if sim_actions is not None:
        ma_rows = list(sim_actions.get(pid, ()))
        unres_on_pitch = any(
            (op_k in p_keys) and (tc is None or int(tc) not in _NON_PLAYING_OPTA_ACTION_CODES)
            for tc, op_k in (sim_unres_actions or ())
        )
    else:
        ma_rows = [
            (r[0], str(r[1]) if r[1] is not None else None)
            for r in cur.execute(
                "SELECT type_code, source_player_key FROM core.match_actions WHERE season_id = %s AND match_id = %s AND player_id = %s",
                (sid, mid, pid),
            ).fetchall()
        ]
        unres_on_pitch = bool(
            alias_list
            and cur.execute(
                """SELECT EXISTS (
                     SELECT 1 FROM core.match_actions
                     WHERE season_id = %s AND match_id = %s AND player_id IS NULL
                       AND source_player_key = ANY(%s)
                       AND (type_code IS NULL OR type_code NOT IN (17, 43))
                   )""",
                (sid, mid, alias_list),
            ).fetchone()[0]
        )

    if unres_on_pitch:
        return "unverified_or_conflict"

    on_pitch_rows = [(tc, spk) for tc, spk in ma_rows if tc is None or int(tc) not in _NON_PLAYING_OPTA_ACTION_CODES]
    has_conflict_spk = any(spk is not None and spk not in p_keys for _tc, spk in ma_rows)
    if has_conflict_spk:
        return "unverified_or_conflict"

    if on_pitch_rows:
        # NEVER heal from unverified NULL source_player_key actions (could be pre-Phase-2 hijacked teammate!)
        if any(spk is None for _tc, spk in on_pitch_rows):
            return "unverified_or_conflict"
        return "verified_on_pitch"

    # P0-6: NEVER heal an unused bench sub from un-replayed shots or non-card events without verified on-pitch actions!
    if has_shots or has_non_card_ev:
        return "unverified_or_conflict"

    if ma_rows or has_card_ev:
        return "bench_card_or_deleted_only"
    return "none"


def purge_phantom_pms(
    conn,
    opta_player_stats_path: Path | None = None,
    *,
    opta_lineups_path: Path | None = None,
    require_lineups: bool = False,
    calc_conn=None,
    scratch_dir: Path | None = None,
    dry_run: bool = False,
) -> dict:
    """Raw-source-attested phantom `player_match_stats` purge (`old.minutes_played = 0 AND pms.minutes_played > 0` — PN-75 / PN-86 / PN-91).

    Streams `opta_player_stats.parquet` ONCE via PyArrow C++ predicate pushdown (`match_id IN target_omids`,
    evaluating `minsPlayed` + `touches` + ALL numeric/Decimal/non-metadata-string gameplay stat columns) AND
    cross-checks `opta_lineups.parquet` (`minutes_played, is_starter, sub_on_minute, sub_off_minute`), plus
    replays pre-Phase-2 `source_player_key IS NULL` `core.match_actions` from `events_<comp>.parquet` (PN-91):
    - Real played matches (`minsPlayed > 0` OR raw-Parquet-attested on-pitch `match_actions` with
      `source_player_key IN p_keys`, shots, or non-card events): 100% PRESERVED (heals `opta_lineup_details.minutes_played`
      after re-verifying current Opta match key under lock, bumping `core.matches.revision` & `ops.resource_versions`).
    - Unused bench subs with zero gameplay stats (or bench-card `17` / `DeletedEvent` `43` only, affirmatively
      attested by `opta_player_stats` card-only zero-gameplay-stat check + `opta_lineups` unused sub):
      purges phantom `player_match_stats`/`advanced`/`halves` + PK-ordered `agg.*` while preserving bench card events/actions!
    - Unverified `source_player_key IS NULL` or contradicting `source_player_key` actions, partial gameplay stats,
      or contradictory lineups: 100% FAIL CLOSED (0% FP).
    """
    summary = {
        "status": "ok",
        "dry_run": dry_run,
        "candidates": 0,
        "purged": 0,
        "preserved_real_played": 0,
        "healed_on_pitch_actions": 0,
        "actions_replayed_matches": 0,
        "deferred_has_actions": 0,
        "skipped_unattested": 0,
        "skipped_pitch_owned": 0,
        "agg_rows_deleted": 0,
    }
    got_lock = False
    if not dry_run:
        got_lock = bool(
            conn.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0]
        )
        if not got_lock:
            summary["status"] = "skipped_locked"
            return summary

    temp_cleanup: list[Path] = []
    ephemeral_scratch: Path | None = None
    remote_allowed = (opta_player_stats_path is None)

    def _get_ph_scratch() -> Path:
        nonlocal ephemeral_scratch
        if scratch_dir is not None:
            return Path(scratch_dir)
        if ephemeral_scratch is None:
            ephemeral_scratch = Path(tempfile.mkdtemp(prefix="vega-panna-phantom-"))
        return ephemeral_scratch

    try:
        has_old_okey_col = bool(
            conn.execute(
                """SELECT EXISTS (
                     SELECT 1 FROM information_schema.columns
                     WHERE table_schema = 'core' AND table_name = 'opta_lineup_details' AND column_name = 'opta_player_key'
                   )"""
            ).fetchone()[0]
        )
        okey_sel = "o.opta_player_key" if has_old_okey_col else "NULL::text"
        cands = conn.execute(
            f"""SELECT o.season_id, o.match_id, o.player_id, pms.minutes_played, {okey_sel}
                FROM core.opta_lineup_details o
                JOIN core.player_match_stats pms
                  ON pms.season_id = o.season_id AND pms.match_id = o.match_id AND pms.player_id = o.player_id
                WHERE o.minutes_played = 0 AND pms.minutes_played > 0
                ORDER BY o.season_id, o.match_id, o.player_id"""
        ).fetchall()
        summary["candidates"] = len(cands)
        if not cands:
            return summary

        cand_mids = sorted({int(r[1]) for r in cands})
        cand_pids = sorted({int(r[2]) for r in cands})

        omids_by_mid: dict[int, set[str]] = defaultdict(set)
        for eid, pkey in conn.execute(
            """SELECT entity_id, provider_key
               FROM core.provider_ids
               WHERE entity_type = 'match' AND provider = 'opta' AND is_current AND entity_id = ANY(%s)""",
            (cand_mids,),
        ).fetchall():
            omids_by_mid[int(eid)].add(str(pkey))

        okeys_by_pid = _load_player_opta_aliases(conn, cand_pids)

        target_omids = {om for oms in omids_by_mid.values() for om in oms}
        if not target_omids:
            summary["skipped_unattested"] = len(cands)
            return summary

        if opta_player_stats_path is None:
            ps_path, should_del = _materialize_asset_if_needed("opta_player_stats", _get_ph_scratch(), None)
            opta_player_stats_path = ps_path
            if should_del:
                temp_cleanup.append(ps_path)

        if opta_lineups_path is None:
            if scratch_dir is not None and (Path(scratch_dir) / "opta_lineups.parquet").is_file():
                opta_lineups_path = Path(scratch_dir) / "opta_lineups.parquet"
            elif remote_allowed or require_lineups:
                lu_path, should_del_lu = _materialize_asset_if_needed("opta_lineups", _get_ph_scratch(), None)
                opta_lineups_path = lu_path
                if should_del_lu:
                    temp_cleanup.append(lu_path)

        ps_scan = _scan_opta_player_stats_presence(Path(opta_player_stats_path), target_omids)
        has_touches_col = bool(ps_scan["has_touches_col"])
        present_omids = ps_scan["present_omids"]
        played_mins_by_omid = ps_scan["played_mins_by_omid"]
        pos_stat_no_mins_by_omid = ps_scan["pos_stat_no_mins_by_omid"]
        zero_stat_null_mins_by_omid = ps_scan["zero_stat_null_mins_by_omid"]
        card_only_null_mins_by_omid = ps_scan["card_only_null_mins_by_omid"]
        card_only_explicit_zero_by_omid = ps_scan["card_only_explicit_zero_by_omid"]

        lu_scanned = opta_lineups_path is not None
        lu_present_omids: set[str] = set()
        lu_unused_by_omid: dict[str, set[str]] = {}
        lu_non_unused_by_omid: dict[str, set[str]] = {}
        if lu_scanned:
            lu_scan = _scan_opta_lineups_unused_sub_info(Path(opta_lineups_path), target_omids)
            lu_present_omids = lu_scan["lu_present_omids"]
            lu_unused_by_omid = lu_scan["lu_unused_by_omid"]
            lu_non_unused_by_omid = lu_scan["lu_non_unused_by_omid"]

        real_heals: list[tuple[int, int, int, int, set[str]]] = []
        # entry tuple: (pid, stamped_okey, p_keys, pms_mins, is_card_only_ps)
        phantoms_by_match: dict[tuple[int, int], tuple[set[str], list[tuple[int, str | None, set[str], int, bool]]]] = {}

        for sid, mid, pid, pms_mins, stamped_okey in cands:
            sid_i, mid_i, pid_i = int(sid), int(mid), int(pid)
            stamped_s = str(stamped_okey) if stamped_okey else None
            attested_oms = omids_by_mid.get(mid_i, set()) & present_omids
            p_keys = set(okeys_by_pid.get(pid_i, ()))
            if stamped_s:
                p_keys.add(stamped_s)
            if not attested_oms or not p_keys:
                summary["skipped_unattested"] += 1
                continue
            raw_played_mins = 0
            has_non_card_pos_stat = False
            has_card_only_stat = False
            has_unattested_null_mins = False
            has_lu_contradiction = False
            has_lu_affirmed_unused = False
            for om in attested_oms:
                pmap = played_mins_by_omid.get(om)
                pos_s = pos_stat_no_mins_by_omid.get(om)
                znull_s = zero_stat_null_mins_by_omid.get(om)
                cnull_s = card_only_null_mins_by_omid.get(om)
                czero_s = card_only_explicit_zero_by_omid.get(om)
                lu_un = lu_unused_by_omid.get(om) if lu_scanned else None
                lu_non = lu_non_unused_by_omid.get(om) if lu_scanned else None
                om_in_lu = lu_scanned and (om in lu_present_omids)
                for pk in p_keys:
                    if pmap:
                        mv = pmap.get(pk, 0)
                        if mv > raw_played_mins:
                            raw_played_mins = mv
                    pk_affirmed_unused = bool(
                        om_in_lu and lu_un and (pk in lu_un) and not (lu_non and pk in lu_non)
                    )
                    if lu_scanned:
                        if lu_non and pk in lu_non:
                            has_lu_contradiction = True
                        if pk_affirmed_unused:
                            has_lu_affirmed_unused = True
                    if pos_s and pk in pos_s:
                        is_card_only_pk = bool((cnull_s and pk in cnull_s) or (czero_s and pk in czero_s))
                        if is_card_only_pk and has_touches_col and pk_affirmed_unused:
                            has_card_only_stat = True
                        else:
                            has_non_card_pos_stat = True
                    if znull_s and pk in znull_s:
                        if not (has_touches_col and pk_affirmed_unused):
                            has_unattested_null_mins = True
            if has_unattested_null_mins:
                summary["skipped_unattested"] += 1
            elif raw_played_mins > 0:
                summary["preserved_real_played"] += 1
                real_heals.append((sid_i, mid_i, pid_i, raw_played_mins or int(pms_mins), set(attested_oms)))
            elif has_non_card_pos_stat:
                summary["skipped_unattested"] += 1
            elif lu_scanned and (has_lu_contradiction or not has_lu_affirmed_unused):
                summary["skipped_unattested"] += 1
            else:
                ent = phantoms_by_match.setdefault((sid_i, mid_i), (set(attested_oms), []))
                ent[0].update(attested_oms)
                ent[1].append((pid_i, stamped_s, set(p_keys), int(pms_mins), has_card_only_stat))

        # PN-91: For Opta-owned candidate matches holding pre-Phase-2 `source_player_key IS NULL` match_actions on our
        # candidates, replay `core.match_actions` from `events_<comp>.parquet` FIRST (dry-run simulates identically!)
        # so hijacked teammate actions (e.g. Reshat Ramadani -> Florent Ramadani) move to their true player!
        ph_mids_all = sorted({mid_i for _s, mid_i in phantoms_by_match.keys()})
        fam_prov_pre, pitch_mids_pre = _load_match_family_provenance(conn, ph_mids_all) if ph_mids_all else ({}, set())
        replay_sm_omids: list[tuple[int, int, str]] = []
        for (sid_i, mid_i), (att_oms, p_entries) in sorted(phantoms_by_match.items()):
            if len(att_oms) != 1 or not _is_opta_owned(mid_i, "player_stats", fam_prov_pre, pitch_mids_pre):
                continue
            pids_m = [p for p, _st, _pk, _pm, _co in p_entries]
            has_null_spk = bool(
                conn.execute(
                    """SELECT EXISTS (
                         SELECT 1 FROM core.match_actions
                         WHERE season_id = %s AND match_id = %s AND player_id = ANY(%s)
                           AND source_player_key IS NULL
                       )""",
                    (sid_i, mid_i, pids_m),
                ).fetchone()[0]
            )
            if has_null_spk:
                replay_sm_omids.append((sid_i, mid_i, next(iter(att_oms))))

        replay_out = {
            "replayed_actions_mids": set(),
            "simulated_actions_by_sm": {},
            "simulated_unres_actions_by_sm": {},
        }
        if replay_sm_omids:
            replay_out = _replay_opta_match_facts_from_parquets(
                conn,
                replay_sm_omids,
                replay_actions=True,
                replay_events=False,
                replay_shots=False,
                scratch_dir=_get_ph_scratch(),
                allow_remote=remote_allowed,
                opta_actions_dir=(Path(scratch_dir) if scratch_dir is not None else None),
                dry_run=dry_run,
            )
            summary["actions_replayed_matches"] = len(replay_out["replayed_actions_mids"])

        # Dry-run exact parity!
        if dry_run:
            for (sid_i, mid_i), (att_oms, p_entries) in sorted(phantoms_by_match.items()):
                if not _is_opta_owned(mid_i, "player_stats", fam_prov_pre, pitch_mids_pre):
                    summary["skipped_pitch_owned"] += len(p_entries)
                    continue
                sim_a = replay_out["simulated_actions_by_sm"].get((sid_i, mid_i))
                sim_u = replay_out["simulated_unres_actions_by_sm"].get((sid_i, mid_i))
                for pid_i, _stamped_s, p_keys_i, pms_mins_i, is_card_only_ps in p_entries:
                    act_cls = _classify_pms_player_activity(
                        conn, sid_i, mid_i, pid_i, p_keys_i, sim_actions=sim_a, sim_unres_actions=sim_u,
                    )
                    if act_cls == "verified_on_pitch":
                        summary["healed_on_pitch_actions"] += 1
                    elif act_cls == "none":
                        if is_card_only_ps:
                            # Card-only stat in parquet with ZERO DB card events/actions -> stay fail-closed (PN-86)!
                            summary["skipped_unattested"] += 1
                        else:
                            summary["purged"] += 1
                    elif act_cls == "bench_card_or_deleted_only":
                        summary["purged"] += 1
                    else:
                        summary["deferred_has_actions"] += 1
            return summary

        # 1. Heal opta_lineup_details.minutes_played on raw-Parquet played matches
        def _apply_old_minute_heals(heals_list: list[tuple[int, int, int, int, set[str]]]) -> int:
            if not heals_list:
                return 0
            healed_cnt = 0
            heal_mids = sorted({m for _s, m, _p, _mv, _oms in heals_list})
            with conn.transaction():
                with conn.cursor() as cur:
                    m_ed_rows = cur.execute(
                        "SELECT id, competition_season_id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                        (heal_mids,),
                    ).fetchall()
                    ed_by_mid = {int(r[0]): (int(r[1]) if r[1] is not None else None) for r in m_ed_rows}
                    live_omids_by_mid: dict[int, set[str]] = defaultdict(set)
                    for eid, pkey in cur.execute(
                        """SELECT entity_id, provider_key
                           FROM core.provider_ids
                           WHERE entity_type = 'match' AND provider = 'opta' AND is_current AND entity_id = ANY(%s)""",
                        (heal_mids,),
                    ).fetchall():
                        live_omids_by_mid[int(eid)].add(str(pkey))
                    healed_mids: set[int] = set()
                    healed_pids: set[int] = set()
                    healed_eds: set[int] = set()
                    for sid_i, mid_i, pid_i, mins_v, att_oms_h in heals_list:
                        if not (live_omids_by_mid.get(mid_i, set()) & att_oms_h):
                            continue
                        r_h = cur.execute(
                            """UPDATE core.opta_lineup_details
                               SET minutes_played = %s, updated_at = now()
                               WHERE season_id = %s AND match_id = %s AND player_id = %s AND minutes_played = 0""",
                            (mins_v, sid_i, mid_i, pid_i),
                        )
                        if (r_h.rowcount or 0) > 0:
                            healed_cnt += 1
                            healed_mids.add(mid_i)
                            healed_pids.add(pid_i)
                            if ed_by_mid.get(mid_i) is not None:
                                healed_eds.add(ed_by_mid[mid_i])
                    if healed_mids:
                        cur.execute(
                            "UPDATE core.matches SET revision = revision + 1, updated_at = now() WHERE id = ANY(%s)",
                            (sorted(healed_mids),),
                        )
                        _bump_invalidation_tx(
                            cur, pids=healed_pids, mids=healed_mids, eds=healed_eds, queue_dirty=False,
                        )
            return healed_cnt

        _apply_old_minute_heals(real_heals)

        # 2. Purge proven phantoms (or heal verified on-pitch action rows!) per match under core.matches FOR NO KEY UPDATE
        purged_pm: set[tuple[int, int, int]] = set()
        pending_assets: list[str] = []
        deferred_p_scopes: set[tuple[int, int, int]] = set()
        deferred_t_scopes: set[tuple[int, int]] = set()
        for (sid_i, mid_i), (att_oms, p_entries) in sorted(phantoms_by_match.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            asset_key = f"phantom_pms:{sid_i}:{mid_i}:{uuid.uuid4().hex[:8]}"
            purged_m_pids: list[tuple[int, list[int | None]]] = []
            healed_m_pids: set[int] = set()
            with conn.transaction():
                with conn.cursor() as cur:
                    m_lock_row = cur.execute(
                        "SELECT competition_season_id, home_team_id, away_team_id FROM core.matches WHERE id = %s FOR NO KEY UPDATE",
                        (mid_i,),
                    ).fetchone()
                    if not m_lock_row:
                        continue
                    still_attested = bool(
                        cur.execute(
                            """SELECT EXISTS (
                                 SELECT 1 FROM core.provider_ids
                                 WHERE entity_type = 'match' AND provider = 'opta'
                                   AND entity_id = %s AND is_current AND provider_key = ANY(%s)
                               )""",
                            (mid_i, sorted(att_oms)),
                        ).fetchone()[0]
                    )
                    if not still_attested:
                        summary["skipped_unattested"] += len(p_entries)
                        continue
                    fam_p, pitch_m = _load_match_family_provenance(cur, [mid_i])
                    if not _is_opta_owned(mid_i, "player_stats", fam_p, pitch_m):
                        summary["skipped_pitch_owned"] += len(p_entries)
                        continue
                    owns_adv = _is_opta_owned(mid_i, "advanced_players", fam_p, pitch_m)
                    owns_halves = _is_opta_owned(mid_i, "player_halves", fam_p, pitch_m)
                    live_aliases_m = _load_player_opta_aliases(cur, [p for p, _st, _pk, _pm, _co in p_entries])
                    for pid_i, stamped_s, p_keys_i, pms_mins_i, is_card_only_ps in sorted(p_entries, key=lambda x: x[0]):
                        live_old_r = cur.execute(
                            f"""SELECT {okey_sel}, pms.minutes_played
                                FROM core.opta_lineup_details o
                                JOIN core.player_match_stats pms
                                  ON pms.season_id = o.season_id AND pms.match_id = o.match_id AND pms.player_id = o.player_id
                                WHERE o.season_id = %s AND o.match_id = %s AND o.player_id = %s
                                  AND o.minutes_played = 0 AND pms.minutes_played > 0""",
                            (sid_i, mid_i, pid_i),
                        ).fetchone()
                        if live_old_r is None:
                            continue
                        live_st_s = str(live_old_r[0]) if live_old_r[0] else None
                        live_pms_mins = int(live_old_r[1])
                        live_pk_set = set(live_aliases_m.get(pid_i, ()))
                        if live_st_s:
                            live_pk_set.add(live_st_s)
                        if live_st_s != stamped_s or not live_pk_set or not live_pk_set.issubset(p_keys_i):
                            summary["skipped_unattested"] += 1
                            continue
                        act_cls = _classify_pms_player_activity(cur, sid_i, mid_i, pid_i, p_keys_i)
                        if act_cls == "verified_on_pitch":
                            # Heal directly under the already-held match lock (single tx — P2 #4)!
                            r_ho = cur.execute(
                                """UPDATE core.opta_lineup_details
                                   SET minutes_played = %s, updated_at = now()
                                   WHERE season_id = %s AND match_id = %s AND player_id = %s AND minutes_played = 0""",
                                (live_pms_mins, sid_i, mid_i, pid_i),
                            )
                            if (r_ho.rowcount or 0) > 0:
                                healed_m_pids.add(pid_i)
                            continue
                        if act_cls == "unverified_or_conflict":
                            record_review(
                                cur, "player", "opta", f"phantom_pms_actions:{sid_i}:{mid_i}:{pid_i}",
                                f"player:{pid_i}", [pid_i], "PHANTOM_PMS_HAS_ACTIONS",
                                context=f"season={sid_i};match_id={mid_i}",
                            )
                            summary["deferred_has_actions"] += 1
                            continue
                        if act_cls == "none" and is_card_only_ps:
                            summary["skipped_unattested"] += 1
                            continue
                        # Proven unused sub (`none` or `bench_card_or_deleted_only`) -> purge phantom stats only!
                        del_tables = ["player_match_stats", "opta_player_match_extra", "opta_player_xmetrics"]
                        if owns_adv:
                            del_tables.append("player_match_advanced")
                        if owns_halves:
                            del_tables.append("player_match_half_stats")
                        pms_tids_for_p: list[int | None] = []
                        for tbl in del_tables:
                            if tbl == "player_match_stats":
                                for (pt_id,) in cur.execute(
                                    "DELETE FROM core.player_match_stats WHERE season_id = %s AND match_id = %s AND player_id = %s RETURNING team_id",
                                    (sid_i, mid_i, pid_i),
                                ).fetchall():
                                    pms_tids_for_p.append(int(pt_id) if pt_id is not None else None)
                            else:
                                cur.execute(
                                    sql.SQL("DELETE FROM core.{t} WHERE season_id = %s AND match_id = %s AND player_id = %s").format(
                                        t=sql.Identifier(tbl)
                                    ),
                                    (sid_i, mid_i, pid_i),
                                )
                        purged_m_pids.append((pid_i, pms_tids_for_p))
                    eds_m = {int(m_lock_row[0])} if m_lock_row[0] is not None else set()
                    if purged_m_pids or healed_m_pids:
                        p_only_ids = [p for p, _tids in purged_m_pids]
                        p_scopes_m: set[tuple[int, int, int]] = set()
                        t_scopes_m: set[tuple[int, int]] = set()
                        if eds_m and purged_m_pids:
                            ed_i = next(iter(eds_m))
                            for p_i, pt_list in purged_m_pids:
                                valid_tids = [t for t in pt_list if t is not None]
                                if valid_tids:
                                    for t_i in valid_tids:
                                        p_scopes_m.add((ed_i, p_i, t_i))
                                else:
                                    for fb_tid in (m_lock_row[1], m_lock_row[2]):
                                        if fb_tid is not None:
                                            t_scopes_m.add((ed_i, int(fb_tid)))
                        cur.execute("UPDATE core.matches SET revision = revision + 1, updated_at = now() WHERE id = %s", (mid_i,))
                        # PN-98: Defer ops.dirty_scopes for purged rows until AFTER agg.player_match_grades purge completes!
                        _bump_invalidation_tx(
                            cur, pids=(set(p_only_ids) | healed_m_pids), mids={mid_i}, eds=eds_m,
                            queue_dirty=False, player_scopes=set(), team_scopes=set(),
                        )
                        if purged_m_pids:
                            deferred_p_scopes.update(p_scopes_m)
                            deferred_t_scopes.update(t_scopes_m)
                            changed_pm_m = {(sid_i, mid_i, p) for p in p_only_ids}
                            _record_agg_pending_tx(
                                cur, asset_key,
                                pids=set(p_only_ids),
                                eds=eds_m,
                                mids={mid_i},
                                seasons={sid_i},
                                changed_pm=changed_pm_m,
                                pid_seasons={(p, sid_i) for p in p_only_ids},
                                pid_mids={(p, mid_i) for p in p_only_ids},
                                scoped_only=True,
                                player_scopes=p_scopes_m,
                                team_scopes=t_scopes_m,
                            )
                            purged_pm.update(changed_pm_m)
                            pending_assets.append(asset_key)
                            summary["purged"] += len(p_only_ids)
                        if healed_m_pids:
                            summary["healed_on_pitch_actions"] += len(healed_m_pids)

        # 3. PK-ordered chunked agg.player_match_grades / exclusions purge on agg_target
        if purged_pm:
            agg_target = calc_conn or conn
            if _can_delete_agg(agg_target):
                agg_pks = _load_agg_table_pks(agg_target)
                agg_tables = {
                    r[0]
                    for r in agg_target.execute(
                        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'agg' AND table_type = 'BASE TABLE'"
                    ).fetchall()
                }
                all_ok = True
                for tbl in ("player_match_grades", "player_grade_exclusions"):
                    if tbl not in agg_tables:
                        continue
                    t_id = sql.Identifier(tbl)
                    t_pks = agg_pks.get(tbl)
                    w_sql = sql.SQL(
                        """(t.season_id, t.match_id, t.player_id) IN (
                             SELECT * FROM unnest(%s::smallint[], %s::integer[], %s::integer[])
                           )
                           AND NOT EXISTS (
                             SELECT 1 FROM core.player_match_stats pms
                             WHERE pms.season_id = t.season_id AND pms.match_id = t.match_id AND pms.player_id = t.player_id
                           )"""
                    )
                    for c_idx, pm_chunk in enumerate(_chunked(sorted(purged_pm), _PASS6_CHUNK_SIZE)):
                        def _tx_ph(_ch=pm_chunk, _t=t_id, _pks=t_pks, _w=w_sql):
                            return _delete_agg_pk_ordered(
                                agg_target, sql.Identifier("agg"), _t, "t", _pks, _w,
                                ([x[0] for x in _ch], [x[1] for x in _ch], [x[2] for x in _ch]),
                            )
                        ok_tx, dc = _run_agg_tx_with_retry(agg_target, _tx_ph, label=f"phantom_pms:{tbl}:{c_idx}")
                        if not ok_tx:
                            all_ok = False
                        else:
                            summary["agg_rows_deleted"] += int(dc or 0)
                if all_ok and pending_assets:
                    with conn.transaction():
                        if deferred_p_scopes or deferred_t_scopes:
                            _bump_invalidation_tx(
                                conn, pids=set(), mids=set(), eds=set(),
                                queue_dirty=False, player_scopes=deferred_p_scopes, team_scopes=deferred_t_scopes,
                            )
                        conn.execute(
                            "DELETE FROM ops.panna_sync_state WHERE release_tag = %s AND asset_name = ANY(%s)",
                            (_AGG_PENDING_TAG, pending_assets),
                        )
                elif not all_ok:
                    summary["status"] = "incomplete"
            else:
                summary["status"] = "incomplete"
        return summary
    finally:
        for p in temp_cleanup:
            p.unlink(missing_ok=True)
        if ephemeral_scratch is not None:
            import shutil

            shutil.rmtree(ephemeral_scratch, ignore_errors=True)
        if got_lock and not getattr(conn, "closed", False):
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")
            except Exception:
                pass


def repair_false_dob_merges(
    conn,
    *,
    opta_lineups_path: Path | None = None,
    opta_players_path: Path | None = None,
    calc_conn=None,
    scratch_dir: Path | None = None,
    dry_run: bool = False,
) -> dict:
    """Raw-Parquet-attested separation of pre-Phase-2 `dob_diff > 365` false player merges (PN-89).

    Scans all `l.merged_into = s.id` with `abs(l.birth_date - s.birth_date) > 365`, checks `s`'s
    un-stamped/divergent `core.opta_lineup_details` matches against raw `opta_lineups.parquet` +
    `opta_players.parquet`, and unmerges `l` ONLY when `>= 1` match is uniquely attested to a single
    `loser_okey` whose Opta bio DOB matches `l.birth_date` (`abs <= 1d`), contradicts `s.birth_date`
    (`abs > 365d`), matches `l.name`, is not currently active on a third unrelated player, and has
    zero co-appearance with `s`'s current Opta key(s) on that match!
    """
    summary = {
        "status": "ok",
        "dry_run": dry_run,
        "dob_conflict_pairs_checked": 0,
        "pairs_unmerged": 0,
        "matches_moved": 0,
        "agg_rows_deleted": 0,
        "round_teams_reparented": 0,
        "unmerged_pairs": [],
    }
    got_lock = False
    if not dry_run:
        got_lock = bool(
            conn.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0]
        )
        if not got_lock:
            summary["status"] = "skipped_locked"
            return summary

    temp_cleanup: list[Path] = []
    ephemeral_scratch: Path | None = None
    remote_allowed = (opta_lineups_path is None and opta_players_path is None)

    def _get_dm_scratch() -> Path:
        nonlocal ephemeral_scratch
        if scratch_dir is not None:
            return Path(scratch_dir)
        if ephemeral_scratch is None:
            ephemeral_scratch = Path(tempfile.mkdtemp(prefix="vega-panna-dobmerge-"))
        return ephemeral_scratch

    try:
        pairs = conn.execute(
            """SELECT l.id, l.name, l.birth_date, l.country_code,
                      s.id, s.name, s.birth_date, s.country_code
               FROM core.players l
               JOIN core.players s ON s.id = l.merged_into
               WHERE l.merged_into IS NOT NULL
                 AND s.merged_into IS NULL
                 AND l.birth_date IS NOT NULL
                 AND s.birth_date IS NOT NULL
                 AND abs(l.birth_date - s.birth_date) > 365
               ORDER BY l.id"""
        ).fetchall()
        summary["dob_conflict_pairs_checked"] = len(pairs)
        if not pairs:
            return summary

        surv_ids = sorted({int(r[4]) for r in pairs})
        s_cur_okeys_by_sid: dict[int, set[str]] = defaultdict(set)
        for eid, pk in conn.execute(
            """SELECT entity_id, provider_key
               FROM core.provider_ids
               WHERE entity_type = 'player' AND provider = 'opta' AND is_current AND entity_id = ANY(%s)""",
            (surv_ids,),
        ).fetchall():
            if pk:
                s_cur_okeys_by_sid[int(eid)].add(str(pk))
        s_all_okeys_by_sid = _load_player_opta_aliases(conn, surv_ids)

        has_old_okey = bool(
            conn.execute(
                """SELECT EXISTS (
                     SELECT 1 FROM information_schema.columns
                     WHERE table_schema = 'core' AND table_name = 'opta_lineup_details' AND column_name = 'opta_player_key'
                   )"""
            ).fetchone()[0]
        )
        okey_sel = "o.opta_player_key" if has_old_okey else "NULL::text"

        # Collect candidate Opta matches on survivors where opta_player_key IS NULL or <> s_cur_okeys
        cand_rows_by_surv: dict[int, list[tuple[int, int, int, str, str | None]]] = defaultdict(list)
        target_omids: set[str] = set()
        for sid_r, mid_r, tid_r, pid_r, okey_r, omid_r in conn.execute(
            f"""SELECT o.season_id, o.match_id, o.team_id, o.player_id, {okey_sel}, pi.provider_key
                FROM core.opta_lineup_details o
                JOIN core.provider_ids pi
                  ON pi.entity_type = 'match' AND pi.provider = 'opta'
                 AND pi.entity_id = o.match_id AND pi.is_current
                WHERE o.player_id = ANY(%s)
                  AND o.team_id IS NOT NULL""",
            (surv_ids,),
        ).fetchall():
            pid_i = int(pid_r)
            okey_s = str(okey_r) if okey_r is not None else None
            if okey_s is not None and okey_s in s_cur_okeys_by_sid.get(pid_i, set()):
                continue
            cand_rows_by_surv[pid_i].append((int(sid_r), int(mid_r), int(tid_r), str(omid_r), okey_s))
            target_omids.add(str(omid_r))

        if not target_omids:
            return summary

        if opta_lineups_path is None:
            if scratch_dir is not None and (Path(scratch_dir) / "opta_lineups.parquet").is_file():
                opta_lineups_path = Path(scratch_dir) / "opta_lineups.parquet"
            else:
                p_lu, sd_lu = _materialize_asset_if_needed("opta_lineups", _get_dm_scratch(), None)
                opta_lineups_path = p_lu
                if sd_lu:
                    temp_cleanup.append(p_lu)
        if opta_players_path is None:
            if scratch_dir is not None and (Path(scratch_dir) / "opta_players.parquet").is_file():
                opta_players_path = Path(scratch_dir) / "opta_players.parquet"
            else:
                p_pl, sd_pl = _materialize_asset_if_needed("opta_players", _get_dm_scratch(), None)
                opta_players_path = p_pl
                if sd_pl:
                    temp_cleanup.append(p_pl)

        # Validate required columns on opta_lineups & opta_players (P1 #2)
        lu_p_dm = Path(opta_lineups_path)
        if not lu_p_dm.is_file():
            raise FileNotFoundError(f"MISSING_OPTA_LINEUPS_FILE: {lu_p_dm}")
        lu_cols_avail = set(ds.dataset(lu_p_dm, format="parquet").schema.names)
        miss_lu = sorted({"match_id", "team_id", "player_id"} - lu_cols_avail)
        if miss_lu:
            raise ValueError(f"MISSING_REQUIRED_COLUMNS: opta_lineups missing {miss_lu}")
        pl_p_dm = Path(opta_players_path)
        if not pl_p_dm.is_file():
            raise FileNotFoundError(f"MISSING_OPTA_PLAYERS_FILE: {pl_p_dm}")
        pl_pf = pq.ParquetFile(pl_p_dm)
        pl_cols_avail = set(pl_pf.schema_arrow.names)
        miss_pl = sorted({"player_id", "dob"} - pl_cols_avail)
        if miss_pl or pl_pf.metadata.num_rows <= 0:
            raise ValueError(f"INVALID_OPTA_PLAYERS_PARQUET: missing={miss_pl} rows={pl_pf.metadata.num_rows}")

        # Build Opta team -> active Vega team map
        merged_teams = dict(conn.execute("SELECT id, merged_into FROM core.teams WHERE merged_into IS NOT NULL").fetchall())
        opta_teams: dict[str, int] = {}
        for pkey, tid in conn.execute(
            "SELECT provider_key, entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' ORDER BY is_current DESC, updated_at DESC"
        ).fetchall():
            if pkey not in opta_teams:
                ct = int(tid)
                seen_t: set[int] = set()
                while ct in merged_teams and ct not in seen_t:
                    seen_t.add(ct)
                    ct = int(merged_teams[ct])
                opta_teams[str(pkey)] = ct
        merged_teams.clear()

        raw_okeys_by_omid: dict[str, set[str]] = defaultdict(set)
        raw_okeys_by_omid_vtid: dict[tuple[str, int], dict[str, str]] = defaultdict(dict)
        for n, cols in _iter_parquet_filtered_batches(
            lu_p_dm, target_omids, ("match_id", "team_id", "player_id", "player_name"),
        ):
            for i in range(n):
                omid = safe_str(cols["match_id"][i])
                if not omid or omid not in target_omids:
                    continue
                opid = safe_str(cols["player_id"][i])
                otid = safe_str(cols["team_id"][i])
                if not opid or not otid:
                    continue
                raw_okeys_by_omid[omid].add(opid)
                vtid = opta_teams.get(otid)
                if vtid is not None:
                    raw_okeys_by_omid_vtid[(omid, vtid)][opid] = safe_str(cols["player_name"][i]) if "player_name" in cols else ""

        seen_okeys = {pk for pks in raw_okeys_by_omid.values() for pk in pks}
        bio_by_okey: dict[str, dict] = {}
        if seen_okeys:
            bcols = [c for c in ("player_id", "player_name", "first_name", "last_name", "dob", "nationality") if c in pl_cols_avail]
            for batch in pl_pf.iter_batches(batch_size=100_000, columns=bcols):
                d = batch.to_pydict()
                for i in range(len(d["player_id"])):
                    pk = safe_str(d["player_id"][i])
                    if not pk or pk not in seen_okeys:
                        continue
                    fn = safe_str(d["first_name"][i]) if "first_name" in d else None
                    ln = safe_str(d["last_name"][i]) if "last_name" in d else None
                    pn = safe_str(d["player_name"][i]) if "player_name" in d else None
                    full = f"{fn} {ln}".strip() if (fn and ln) else None
                    bio_by_okey[pk] = {
                        "player_name": pn,
                        "full_name": full,
                        "dob": parse_date(d["dob"][i]) if "dob" in d else None,
                        "country_code": normalize_country_code(d["nationality"][i]) if "nationality" in d else None,
                    }

        # Check ALL owners (current AND historical, active OR merged) for any candidate Opta key (P0 #5)!
        all_owners_by_okey: dict[str, set[int]] = defaultdict(set)
        if seen_okeys:
            for pk, eid in conn.execute(
                """SELECT provider_key, entity_id
                   FROM core.provider_ids
                   WHERE entity_type = 'player' AND provider = 'opta'
                     AND provider_key = ANY(%s)""",
                (sorted(seen_okeys),),
            ).fetchall():
                all_owners_by_okey[str(pk)].add(int(eid))

        # Preload any existing lineup_players & current Opta keys on losers for exact dry-run/live parity (P0 #5 + P1 #2)
        loser_ids = sorted({int(r[0]) for r in pairs})
        loser_existing_lp: set[tuple[int, int, int]] = set()
        loser_cur_opta: dict[int, set[str]] = defaultdict(set)
        if loser_ids:
            for s_l, m_l, p_l in conn.execute(
                "SELECT season_id, match_id, player_id FROM core.lineup_players WHERE player_id = ANY(%s)",
                (loser_ids,),
            ).fetchall():
                loser_existing_lp.add((int(s_l), int(m_l), int(p_l)))
            for eid, pk in conn.execute(
                """SELECT entity_id, provider_key FROM core.provider_ids
                   WHERE entity_type='player' AND provider='opta' AND is_current AND entity_id = ANY(%s)""",
                (loser_ids,),
            ).fetchall():
                if pk:
                    loser_cur_opta[int(eid)].add(str(pk))

        # Build strict zero-FP separation plan per pair
        raw_plans: list[dict] = []
        for lid, lname, ldob, _lcc, sid_p, sname, sdob, _scc in pairs:
            lid_i, sid_pi = int(lid), int(sid_p)
            s_cur_oks = s_cur_okeys_by_sid.get(sid_pi, set())
            # Require survivor to have a known current Opta key so we can veto co-appearances cleanly!
            if not s_cur_oks:
                continue
            s_all_oks = s_all_okeys_by_sid.get(sid_pi, set())
            matched_by_okey: dict[str, list[tuple[int, int, int, str]]] = defaultdict(list)
            for s_yr, mid_i, tid_i, omid_s, okey_s in cand_rows_by_surv.get(sid_pi, ()):
                if (s_yr, mid_i, lid_i) in loser_existing_lp:
                    continue
                om_all = raw_okeys_by_omid.get(omid_s, set())
                # If survivor's own current Opta key appears ANYWHERE in this match -> NEVER move!
                if om_all & s_cur_oks:
                    continue
                tm_map = raw_okeys_by_omid_vtid.get((omid_s, tid_i), {})
                hits: list[str] = []
                for cand_ok, _disp_nm in tm_map.items():
                    if cand_ok in s_cur_oks:
                        continue
                    # P1-3: If row is already affirmatively stamped with a non-NULL Opta key, require exact match!
                    if okey_s is not None and cand_ok != okey_s:
                        continue
                    # Reject if any other alias of survivor (besides cand_ok) also appears in om_all!
                    if (s_all_oks - {cand_ok}) & om_all:
                        continue
                    # Reject if cand_ok is owned (current or historical) by ANY player outside {lid_i, sid_pi}!
                    key_owners = all_owners_by_okey.get(cand_ok, set())
                    if key_owners - {lid_i, sid_pi}:
                        continue
                    # Reject if lid_i already holds a different current Opta key (P0 #5)!
                    l_cur = loser_cur_opta.get(lid_i, set())
                    if l_cur - {cand_ok}:
                        continue
                    bio = bio_by_okey.get(cand_ok)
                    if not bio or bio.get("dob") is None:
                        continue
                    bdob = bio["dob"]
                    if abs((bdob - ldob).days) > 1 or abs((bdob - sdob).days) <= 365:
                        continue
                    # Use _bio_match_names (excludes abbreviated 'A. Ba' when full_name exists — P1 #2)!
                    cand_names = _bio_match_names(bio)
                    if not cand_names or not any(_player_names_compatible(lname or "", cn, same_shirt=False) for cn in cand_names):
                        continue
                    hits.append(cand_ok)
                if len(hits) == 1:
                    matched_by_okey[hits[0]].append((s_yr, mid_i, tid_i, omid_s))

            if len(matched_by_okey) != 1:
                continue
            loser_okey, match_triples = next(iter(matched_by_okey.items()))
            if not match_triples:
                continue
            raw_plans.append({
                "lid": lid_i,
                "lname": lname,
                "sid_p": sid_pi,
                "sname": sname,
                "loser_okey": loser_okey,
                "s_cur_oks": set(s_cur_oks),
                "matches": sorted(set(match_triples), key=lambda x: (x[1], x[0])),
            })

        # Deduplicate loser_okey across plans (if 2 losers claim the same key, fail closed on both — P1 #2!)
        okey_claim_cnt = Counter(p["loser_okey"] for p in raw_plans)
        plans = [p for p in raw_plans if okey_claim_cnt[p["loser_okey"]] == 1]

        if dry_run:
            summary["pairs_unmerged"] = len(plans)
            summary["matches_moved"] = sum(len(p["matches"]) for p in plans)
            summary["unmerged_pairs"] = [
                {"loser_id": p["lid"], "loser_name": p["lname"], "survivor_id": p["sid_p"], "survivor_name": p["sname"], "loser_okey": p["loser_okey"], "matches": len(p["matches"])}
                for p in plans
            ]
            return summary

        moved_pm_for_agg: set[tuple[int, int, int]] = set()
        moved_migrated_pm: set[tuple[int, int, int, int]] = set()
        moved_surv_eds: set[tuple[int, int]] = set()
        pending_assets: list[str] = []
        single_pk_tables = (
            "lineup_players",
            "opta_lineup_details",
            "player_match_stats",
            "player_match_advanced",
            "player_physical_match",
            "opta_player_match_extra",
            "opta_player_xmetrics",
            "opta_shot_aggregates",
            "player_heatmaps",
            "pass_network_nodes",
            "fbref_player_match_stats",
            "understat_player_match_stats",
        )
        existing_core_tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'core' AND table_type IN ('BASE TABLE', 'PARTITIONED TABLE')"
            ).fetchall()
        }
        present_single_tables = [t for t in single_pk_tables if t in existing_core_tables]

        for plan in plans:
            lid_i = plan["lid"]
            sid_pi = plan["sid_p"]
            loser_okey = plan["loser_okey"]
            m_triples = plan["matches"]
            mids_p = sorted({m for _s, m, _t, _om in m_triples})
            lock_pids = sorted({lid_i, sid_pi})
            asset_key = f"dob_unmerge:{lid_i}:{sid_pi}:{uuid.uuid4().hex[:8]}"
            with conn.transaction():
                with conn.cursor() as cur:
                    # Universal lock order: matches -> players (FOR NO KEY UPDATE — P1 #1!)
                    m_ed_map = {
                        int(r[0]): (int(r[1]) if r[1] is not None else None)
                        for r in cur.execute(
                            "SELECT id, competition_season_id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                            (mids_p,),
                        ).fetchall()
                    }
                    p_state = dict(
                        cur.execute(
                            "SELECT id, merged_into FROM core.players WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                            (lock_pids,),
                        ).fetchall()
                    )
                    if p_state.get(lid_i) != sid_pi or p_state.get(sid_pi) is not None:
                        continue
                    # Re-check loser_okey ownership across ALL rows (current + historical!) & lid_i's own current key (P0 #5)
                    key_owners_live = cur.execute(
                        """SELECT entity_id, is_current
                           FROM core.provider_ids
                           WHERE entity_type = 'player' AND provider = 'opta' AND provider_key = %s""",
                        (loser_okey,),
                    ).fetchall()
                    if any(int(eid) not in (lid_i, sid_pi) for eid, _ic in key_owners_live):
                        continue
                    if any(int(eid) == sid_pi and bool(ic) for eid, ic in key_owners_live):
                        continue
                    if cur.execute(
                        """SELECT EXISTS (
                             SELECT 1 FROM core.provider_ids
                             WHERE entity_type = 'player' AND provider = 'opta'
                               AND entity_id = %s AND is_current AND provider_key <> %s
                           )""",
                        (lid_i, loser_okey),
                    ).fetchone()[0]:
                        continue

                    # Filter movable matches BEFORE mutating core.players or core.provider_ids (P0 #5 + P1 #2 + P1-3)!
                    movable_triples: list[tuple[int, int, int]] = []
                    for s_yr, mid_i, tid_i, omid_s in m_triples:
                        if mid_i not in m_ed_map:
                            continue
                        # P1-3: Re-verify mid_i still holds is_current Opta match key omid_s under lock!
                        if not cur.execute(
                            """SELECT EXISTS (
                                 SELECT 1 FROM core.provider_ids
                                 WHERE entity_type='match' AND provider='opta'
                                   AND entity_id=%s AND is_current AND provider_key=%s
                               )""",
                            (mid_i, omid_s),
                        ).fetchone()[0]:
                            continue
                        if cur.execute(
                            "SELECT EXISTS (SELECT 1 FROM core.lineup_players WHERE season_id=%s AND match_id=%s AND player_id=%s)",
                            (s_yr, mid_i, lid_i),
                        ).fetchone()[0]:
                            continue
                        old_r = cur.execute(
                            f"SELECT {okey_sel} FROM core.opta_lineup_details o WHERE o.season_id=%s AND o.match_id=%s AND o.player_id=%s",
                            (s_yr, mid_i, sid_pi),
                        ).fetchone()
                        if old_r is None:
                            continue
                        # P1-3: Reject ANY non-NULL opta_player_key other than loser_okey!
                        if old_r[0] is not None and str(old_r[0]) != loser_okey:
                            continue
                        movable_triples.append((s_yr, mid_i, tid_i))
                    if not movable_triples:
                        continue

                    # 1. Unmerge loser
                    cur.execute("UPDATE core.players SET merged_into = NULL, updated_at = now() WHERE id = %s", (lid_i,))
                    # 2. Bind loser_okey cleanly as is_current=true on lid_i (removing only non-current copy on sid_pi)
                    cur.execute(
                        "DELETE FROM core.provider_ids WHERE entity_type = 'player' AND provider = 'opta' AND provider_key = %s AND entity_id IN (%s, %s)",
                        (loser_okey, lid_i, sid_pi),
                    )
                    cur.execute(
                        """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                           VALUES ('player', 'opta', %s, %s, true)""",
                        (loser_okey, lid_i),
                    )
                    from .reep import rebind_reep_link_key

                    rebind_reep_link_key(
                        cur, "player", "opta", loser_okey, lid_i, is_current=True, reason="false_dob_unmerged",
                    )

                    # 3. Move ALL match-scoped rows safely via PK-collision-safe _move_table_slices / _move_pass_edges_slices (P1 #2)!
                    by_s_move = _group_by_season([(s_yr, mid_i) for s_yr, mid_i, _t in movable_triples])
                    for tbl in present_single_tables:
                        _move_table_slices(cur, tbl, sid_pi, lid_i, by_s_move)
                    if "player_match_half_stats" in existing_core_tables:
                        _move_table_slices(cur, "player_match_half_stats", sid_pi, lid_i, by_s_move, extra_pk=("period",))
                    if "pass_network_edges" in existing_core_tables:
                        _move_pass_edges_slices(cur, sid_pi, lid_i, by_s_move)
                    if has_old_okey:
                        for s_yr, m_list in by_s_move.items():
                            cur.execute(
                                """UPDATE core.opta_lineup_details
                                   SET opta_player_key = %s, updated_at = now()
                                   WHERE season_id = %s AND match_id = ANY(%s) AND player_id = %s""",
                                (loser_okey, s_yr, m_list, lid_i),
                            )

                    moved_mids_this: set[int] = set()
                    p_scopes: set[tuple[int, int, int]] = set()
                    eds_this: set[int] = set()
                    seasons_this: set[int] = set()
                    for s_yr, mid_i, tid_i in movable_triples:
                        cur.execute(
                            "UPDATE core.match_events SET player_id = %s WHERE season_id = %s AND match_id = %s AND player_id = %s",
                            (lid_i, s_yr, mid_i, sid_pi),
                        )
                        cur.execute(
                            "UPDATE core.match_events SET related_player_id = %s WHERE season_id = %s AND match_id = %s AND related_player_id = %s",
                            (lid_i, s_yr, mid_i, sid_pi),
                        )
                        cur.execute(
                            "UPDATE core.shots SET player_id = %s WHERE season_id = %s AND match_id = %s AND player_id = %s",
                            (lid_i, s_yr, mid_i, sid_pi),
                        )
                        cur.execute(
                            "UPDATE core.shots SET keeper_id = %s WHERE season_id = %s AND match_id = %s AND keeper_id = %s",
                            (lid_i, s_yr, mid_i, sid_pi),
                        )
                        cur.execute(
                            "UPDATE core.match_actions SET player_id = %s WHERE season_id = %s AND match_id = %s AND player_id = %s",
                            (lid_i, s_yr, mid_i, sid_pi),
                        )
                        for ext_sh_tbl in ("fbref_shots", "understat_shots"):
                            if ext_sh_tbl in existing_core_tables:
                                cur.execute(
                                    sql.SQL("UPDATE core.{t} SET player_id = %s WHERE season_id = %s AND match_id = %s AND player_id = %s").format(
                                        t=sql.Identifier(ext_sh_tbl)
                                    ),
                                    (lid_i, s_yr, mid_i, sid_pi),
                                )
                        moved_mids_this.add(mid_i)
                        seasons_this.add(s_yr)
                        moved_pm_for_agg.add((s_yr, mid_i, sid_pi))
                        moved_migrated_pm.add((s_yr, mid_i, sid_pi, lid_i))
                        ed_v = m_ed_map.get(mid_i)
                        if ed_v is not None:
                            eds_this.add(ed_v)
                            moved_surv_eds.add((sid_pi, ed_v))
                            p_scopes.add((ed_v, sid_pi, tid_i))
                            p_scopes.add((ed_v, lid_i, tid_i))

                    cur.execute("UPDATE core.matches SET revision = revision + 1, updated_at = now() WHERE id = ANY(%s)", (sorted(moved_mids_this),))
                    _bump_invalidation_tx(
                        cur, pids={lid_i, sid_pi}, mids=moved_mids_this, eds=eds_this,
                        queue_dirty=False, player_scopes=p_scopes,
                    )
                    _record_agg_pending_tx(
                        cur, asset_key,
                        pids={sid_pi}, eds=eds_this, mids=moved_mids_this, seasons=seasons_this,
                        changed_pm={(s, m, sid_pi) for s, m, _t in movable_triples},
                        migrated_pm={(s, m, sid_pi, lid_i) for s, m, _t in movable_triples},
                        pid_seasons={(sid_pi, s) for s in seasons_this},
                        pid_mids={(sid_pi, m) for m in moved_mids_this},
                        scoped_only=True, player_scopes=p_scopes,
                    )
                    pending_assets.append(asset_key)
                    summary["pairs_unmerged"] += 1
                    summary["matches_moved"] += len(moved_mids_this)
                    summary["unmerged_pairs"].append({
                        "loser_id": lid_i, "loser_name": plan["lname"],
                        "survivor_id": sid_pi, "survivor_name": plan["sname"],
                        "loser_okey": loser_okey, "matches": len(moved_mids_this),
                    })

        if moved_pm_for_agg:
            agg_target = calc_conn or conn
            if _can_delete_agg(agg_target):
                agg_pks = _load_agg_table_pks(agg_target)
                agg_tables = {
                    r[0]
                    for r in agg_target.execute(
                        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'agg' AND table_type = 'BASE TABLE'"
                    ).fetchall()
                }
                all_ok = True
                if moved_migrated_pm and "round_teams" in agg_tables:
                    rt_ord_sql = _pk_order_sql(agg_pks.get("round_teams"), "rt")
                    for c_idx, mig_chunk in enumerate(_chunked(sorted(moved_migrated_pm), _PASS6_CHUNK_SIZE)):
                        def _tx_rt_mig(_chunk=mig_chunk):
                            m_sids = [x[0] for x in _chunk]
                            m_mids = [x[1] for x in _chunk]
                            m_froms = [x[2] for x in _chunk]
                            agg_target.execute(
                                sql.SQL(
                                    """SELECT 1 FROM agg.round_teams rt
                                       WHERE (rt.season_id, rt.match_id, rt.player_id) IN (
                                         SELECT * FROM unnest(%s::smallint[], %s::integer[], %s::integer[])
                                       )
                                       ORDER BY {ord} FOR UPDATE"""
                                ).format(ord=rt_ord_sql),
                                (m_sids, m_mids, m_froms),
                            )
                            updated = 0
                            for m_sid, m_mid, m_from, m_to in _chunk:
                                cur_u = agg_target.execute(
                                    """UPDATE agg.round_teams rt
                                       SET player_id = %s
                                       WHERE rt.season_id = %s AND rt.match_id = %s AND rt.player_id = %s
                                         AND EXISTS (
                                           SELECT 1 FROM core.player_match_stats pms
                                           WHERE pms.season_id = rt.season_id AND pms.match_id = rt.match_id AND pms.player_id = %s
                                         )
                                         AND NOT EXISTS (
                                           SELECT 1 FROM agg.round_teams c
                                           WHERE c.competition_season_id = rt.competition_season_id
                                             AND c.round_key = rt.round_key
                                             AND c.player_id = %s
                                         )""",
                                    (m_to, m_sid, m_mid, m_from, m_to, m_to),
                                )
                                updated += max(0, int(cur_u.rowcount or 0))
                            return updated
                        ok_tx, uc = _run_agg_tx_with_retry(agg_target, _tx_rt_mig, label=f"dob_unmerge:round_teams:{c_idx}")
                        if not ok_tx:
                            all_ok = False
                        else:
                            summary["round_teams_reparented"] += int(uc or 0)
                for tbl in ("player_match_grades", "player_grade_exclusions"):
                    if tbl not in agg_tables:
                        continue
                    t_id = sql.Identifier(tbl)
                    t_pks = agg_pks.get(tbl)
                    w_sql = sql.SQL(
                        """(t.season_id, t.match_id, t.player_id) IN (
                             SELECT * FROM unnest(%s::smallint[], %s::integer[], %s::integer[])
                           )
                           AND NOT EXISTS (
                             SELECT 1 FROM core.player_match_stats pms
                             WHERE pms.season_id = t.season_id AND pms.match_id = t.match_id AND pms.player_id = t.player_id
                           )"""
                    )
                    for c_idx, pm_chunk in enumerate(_chunked(sorted(moved_pm_for_agg), _PASS6_CHUNK_SIZE)):
                        def _tx_dm(_ch=pm_chunk, _t=t_id, _pks=t_pks, _w=w_sql):
                            return _delete_agg_pk_ordered(
                                agg_target, sql.Identifier("agg"), _t, "t", _pks, _w,
                                ([x[0] for x in _ch], [x[1] for x in _ch], [x[2] for x in _ch]),
                            )
                        ok_tx, dc = _run_agg_tx_with_retry(agg_target, _tx_dm, label=f"dob_unmerge:{tbl}:{c_idx}")
                        if not ok_tx:
                            all_ok = False
                        else:
                            summary["agg_rows_deleted"] += int(dc or 0)
                if moved_surv_eds and "player_grade_editions" in agg_tables:
                    pge_pks = agg_pks.get("player_grade_editions")
                    pge_w = sql.SQL(
                        """(t.player_id, t.competition_season_id) IN (
                             SELECT * FROM unnest(%s::integer[], %s::integer[])
                           )
                           AND NOT EXISTS (
                             SELECT 1 FROM core.player_match_stats pms
                             JOIN core.matches m ON m.id = pms.match_id AND m.season_id = pms.season_id
                             WHERE pms.player_id = t.player_id AND m.competition_season_id = t.competition_season_id
                           )"""
                    )
                    for c_idx, ed_ch in enumerate(_chunked(sorted(moved_surv_eds), _PASS6_CHUNK_SIZE)):
                        def _tx_pge(_ch=ed_ch):
                            return _delete_agg_pk_ordered(
                                agg_target, sql.Identifier("agg"), sql.Identifier("player_grade_editions"),
                                "t", pge_pks, pge_w, ([x[0] for x in _ch], [x[1] for x in _ch]),
                            )
                        ok_tx, dc = _run_agg_tx_with_retry(agg_target, _tx_pge, label=f"dob_unmerge:pge:{c_idx}")
                        if not ok_tx:
                            all_ok = False
                        else:
                            summary["agg_rows_deleted"] += int(dc or 0)
                if all_ok and pending_assets:
                    with conn.transaction():
                        conn.execute(
                            "DELETE FROM ops.panna_sync_state WHERE release_tag = %s AND asset_name = ANY(%s)",
                            (_AGG_PENDING_TAG, pending_assets),
                        )
                elif not all_ok:
                    summary["status"] = "incomplete"
            else:
                summary["status"] = "incomplete"
        return summary
    finally:
        for p in temp_cleanup:
            p.unlink(missing_ok=True)
        if ephemeral_scratch is not None:
            import shutil

            shutil.rmtree(ephemeral_scratch, ignore_errors=True)
        if got_lock and not getattr(conn, "closed", False):
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")
            except Exception:
                pass


def _phonetic_norm(s: str) -> str:
    """Fold Arabic/Hebrew/Latin transliteration variants for high-confidence same-shirt duplicate checks (PN-92A)."""
    toks = _name_tokens(s or "")
    joined = " ".join(toks)
    joined = re.sub(r"[^a-z0-9 ]", "", joined)
    for pat, rep in (
        ("ee", "i"), ("oo", "u"), ("ou", "u"), ("aa", "a"), ("ll", "l"),
        ("ss", "s"), ("mm", "m"), ("dd", "d"), ("nn", "n"), ("tt", "t"),
        ("y", "i"), ("z", "s"), ("ph", "f"), ("kh", "k"), ("sh", "s"),
        ("ch", "c"), ("th", "t"), ("dh", "d"), ("gh", "g"),
    ):
        joined = joined.replace(pat, rep)
    return re.sub(r"\s+", " ", joined).strip()


def _pitchapi_dup_names_compatible(
    n1: str,
    n2: str,
    *,
    same_sh: int,
    same_country_or_null: bool,
    dobs_match_exact: bool,
) -> bool:
    """Strict name compatibility for same-shirt `exact11_fp` PitchAPI duplicate player merges (PN-92A)."""
    if not n1 or not n2:
        return False
    if _player_names_compatible(n1, n2, same_shirt=True):
        return True
    # Strict non-abbreviated len>=3 token subset (P1 #3: reuses _tokens_subset_match!)
    if _tokens_subset_match(n1, n2):
        return True
    # Never allow fuzzy/transliteration fallback on 1-match distinct full first names (e.g. 'Tolu Ladapo' vs 'Freddie Ladapo')!
    if same_sh < 2 and not dobs_match_exact:
        return False
    t1 = _name_tokens(n1)
    t2 = _name_tokens(n2)
    p1 = _phonetic_norm(n1)
    p2 = _phonetic_norm(n2)
    if not p1 or not p2:
        return False

    def _is_distinct_first_name_brothers() -> bool:
        """Unconditional brothers/twins veto (P0-1): applies EVEN when DOBs match identically (twins!)
        and catches multi-part given-name twins/brothers (e.g. 'Bung Hua Freimann' vs 'Bung Meng Freimann',
        'Jacob Murphy' vs 'Josh Murphy', 'José Luis García' vs 'José Antonio García')."""
        if len(t1) < 2 or len(t2) < 2:
            return False
        # Require at least one shared surname/family token (>= 2 chars, excl. particles; catches 'Lee', 'Son', 'Kim', 'Ba')
        _particles = frozenset({"da", "de", "di", "do", "du", "el", "al", "la", "le", "lo", "van", "von", "bin", "ben"})
        sur1 = {t for t in t1[1:] if len(t) >= 2 and t not in _particles}
        sur2 = {t for t in t2[1:] if len(t) >= 2 and t not in _particles}
        shared_sur = sur1 & sur2
        if not shared_sur:
            ps1 = {_phonetic_norm(t) for t in sur1}
            ps2 = {_phonetic_norm(t) for t in sur2}
            if not (ps1 & ps2):
                return False
        # Compare all non-shared non-initial tokens (len >= 2) across BOTH names!
        p_set1 = {_phonetic_norm(t) for t in t1 if len(t) >= 2}
        p_set2 = {_phonetic_norm(t) for t in t2 if len(t) >= 2}
        diff1 = [t for t in t1 if len(t) >= 2 and t not in set(t2) and _phonetic_norm(t) not in p_set2]
        diff2 = [t for t in t2 if len(t) >= 2 and t not in set(t1) and _phonetic_norm(t) not in p_set1]
        if not diff1 or not diff2:
            return False
        # Allow unambiguous nickname prefixes (e.g. 'Alex Silva' vs 'Alexander Silva')
        if any(len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a)) for a in diff1 for b in diff2):
            return False
        max_sim = max(
            SequenceMatcher(None, _phonetic_norm(a), _phonetic_norm(b)).ratio()
            for a in diff1
            for b in diff2
        )
        return max_sim < 0.65

    if _is_distinct_first_name_brothers():
        return False

    ratio = SequenceMatcher(None, p1, p2).ratio()
    if ratio >= 0.78 and (same_country_or_null or dobs_match_exact):
        return True
    # Shared distinctive raw token (>=5 chars) at same_sh >= 3 with same country (e.g. 'Warren Shavy' / 'Shavy Babicka', P2-4)
    if same_sh >= 3 and same_country_or_null:
        rt1 = {_phonetic_norm(t) for t in t1 if len(t) >= 5}
        rt2 = {_phonetic_norm(t) for t in t2 if len(t) >= 5}
        if rt1 & rt2:
            return True
    return False


def repair_pitchapi_lineup_duplicates(
    conn,
    *,
    calc_conn=None,
    dry_run: bool = False,
) -> dict:
    """Merge strictly bio/name/shirt-attested duplicate PitchAPI players sharing `exact11_fp` Opta-owned
    lineups where `p1` holds a `pitchapi` key and lacks any current `opta` key while `p2` holds the
    Opta-attested starter slot (PN-92A).

    Preserves BOTH PitchAPI `p_*` keys on the canonical survivor (`is_current=true` on canonical +
    `is_current=false` on duplicate, both resolved permanently by `Store._resolve_entry` and
    `api.internal_id`), strictly isolates `core`/`ops` vs `agg` permissions (safe under `vega_collect`
    + `vega_calc` split roles!), runs `_sweep_residual_unindexed_refs`, and cleans/migrates ALL
    `agg.*` tables dynamically (including `round_teams`, `round_season_race`, `match_probable_lineups`,
    and PK-ordered `player_match_grades` `first_z` coalescing).
    """
    summary = {
        "status": "ok",
        "dry_run": dry_run,
        "candidate_pairs": 0,
        "pairs_merged": 0,
        "pairs_skipped_guard": 0,
        "agg_rows_deleted": 0,
        "merged_pairs": [],
    }
    got_lock = False
    if not dry_run:
        got_lock = bool(
            conn.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0]
        )
        if not got_lock:
            summary["status"] = "skipped_locked"
            return summary

    try:
        # Discover candidate (p1_no_old_pitchapi, p2_with_old_opta) sharing positive shirt_number on Opta-owned exact11_fp >11 matches
        cand_rows = conn.execute(
            """WITH ov_fp AS MATERIALIZED (
                 SELECT lp.season_id, lp.match_id, lp.team_id
                 FROM core.lineup_players lp
                 LEFT JOIN core.opta_lineup_details d
                   ON d.season_id = lp.season_id AND d.match_id = lp.match_id AND d.player_id = lp.player_id
                 WHERE lp.season_id >= 2021
                   AND lp.team_id IS NOT NULL
                   AND EXISTS (
                     SELECT 1 FROM ops.family_provenance fp
                     WHERE fp.match_id = lp.match_id AND fp.family = 'lineups' AND fp.provider = 'opta'
                   )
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
               )
               SELECT lp1.player_id AS p1, lp2.player_id AS p2, count(*)::int AS same_sh
               FROM ov_fp k
               JOIN core.lineup_players lp1
                 ON lp1.season_id = k.season_id AND lp1.match_id = k.match_id AND lp1.team_id = k.team_id
                AND lp1.is_starter IS TRUE AND lp1.shirt_number > 0
               LEFT JOIN core.opta_lineup_details o1
                 ON o1.season_id = lp1.season_id AND o1.match_id = lp1.match_id AND o1.player_id = lp1.player_id
               JOIN core.lineup_players lp2
                 ON lp2.season_id = k.season_id AND lp2.match_id = k.match_id AND lp2.team_id = k.team_id
                AND lp2.is_starter IS TRUE AND lp2.shirt_number = lp1.shirt_number
                AND lp2.player_id <> lp1.player_id
               JOIN core.opta_lineup_details o2
                 ON o2.season_id = lp2.season_id AND o2.match_id = lp2.match_id AND o2.player_id = lp2.player_id
               JOIN core.players pl1 ON pl1.id = lp1.player_id AND pl1.merged_into IS NULL
               JOIN core.players pl2 ON pl2.id = lp2.player_id AND pl2.merged_into IS NULL
               WHERE o1.player_id IS NULL
                 AND EXISTS (
                   SELECT 1 FROM core.provider_ids pp1
                   WHERE pp1.entity_type = 'player' AND pp1.entity_id = lp1.player_id
                     AND pp1.provider = 'pitchapi' AND pp1.is_current
                 )
                 AND NOT EXISTS (
                   SELECT 1 FROM core.provider_ids po1
                   WHERE po1.entity_type = 'player' AND po1.entity_id = lp1.player_id
                     AND po1.provider = 'opta' AND po1.is_current
                 )
                 AND EXISTS (
                   SELECT 1 FROM core.provider_ids po2
                   WHERE po2.entity_type = 'player' AND po2.entity_id = lp2.player_id
                     AND po2.provider = 'opta' AND po2.is_current
                 )
               GROUP BY 1, 2
               ORDER BY 3 DESC, 1, 2"""
        ).fetchall()
        summary["candidate_pairs"] = len(cand_rows)
        if not cand_rows:
            return summary

        all_pids = sorted({int(p) for p1, p2, _c in cand_rows for p in (p1, p2)})
        p_info: dict[int, dict] = {}
        for pid, pname, pdob, pcc in conn.execute(
            "SELECT id, name, birth_date, country_code FROM core.players WHERE id = ANY(%s)",
            (all_pids,),
        ).fetchall():
            p_info[int(pid)] = {
                "name": pname or "",
                "dob": pdob,
                "cc": pcc,
                "keys": {},
                "tm_dob": None,
                "tm_name": None,
                "pa_names": [],
            }
        for eid, prov, pkey in conn.execute(
            """SELECT entity_id, provider, provider_key
               FROM core.provider_ids
               WHERE entity_type = 'player' AND is_current AND entity_id = ANY(%s)""",
            (all_pids,),
        ).fetchall():
            if int(eid) in p_info:
                p_info[int(eid)]["keys"][str(prov)] = str(pkey)
        tm_keys = [d["keys"]["transfermarkt"] for d in p_info.values() if "transfermarkt" in d["keys"]]
        if tm_keys:
            tm_bio = {
                str(r[0]): (r[1], r[2])
                for r in conn.execute(
                    "SELECT provider_key, name, birth_date FROM core.provider_players WHERE provider='transfermarkt' AND provider_key = ANY(%s)",
                    (tm_keys,),
                ).fetchall()
            }
            for d in p_info.values():
                tk = d["keys"].get("transfermarkt")
                if tk and tk in tm_bio:
                    d["tm_name"], d["tm_dob"] = tm_bio[tk]
        for eid, ename in conn.execute(
            "SELECT entity_id, name FROM core.entity_names WHERE entity_type='player' AND source='pitchapi' AND entity_id = ANY(%s)",
            (all_pids,),
        ).fetchall():
            if int(eid) in p_info and ename:
                p_info[int(eid)]["pa_names"].append(str(ename))

        diff_coapp: set[tuple[int, int]] = set()
        for a, b in conn.execute(
            """SELECT DISTINCT lp1.player_id, lp2.player_id
               FROM core.lineup_players lp1
               JOIN core.lineup_players lp2
                 ON lp2.season_id = lp1.season_id AND lp2.match_id = lp1.match_id
                AND lp2.player_id <> lp1.player_id
               WHERE lp1.player_id = ANY(%s) AND lp2.player_id = ANY(%s)
                 AND (
                   lp1.team_id <> lp2.team_id
                   OR (lp1.shirt_number > 0 AND lp2.shirt_number > 0 AND lp1.shirt_number <> lp2.shirt_number)
                 )""",
            (all_pids, all_pids),
        ).fetchall():
            diff_coapp.add((int(a), int(b)))

        p1_counts = Counter(int(r[0]) for r in cand_rows)
        p2_counts = Counter(int(r[1]) for r in cand_rows)

        approved: list[tuple[int, int, int, int, int]] = []  # (dup_pid, canon_pid, same_sh, p1, p2)
        used_pids: set[int] = set()
        for p1_r, p2_r, same_sh in cand_rows:
            p1, p2 = int(p1_r), int(p2_r)
            if p1 in used_pids or p2 in used_pids or p1_counts[p1] > 1 or p2_counts[p2] > 1:
                summary["pairs_skipped_guard"] += 1
                continue
            if (p1, p2) in diff_coapp or (p2, p1) in diff_coapp:
                summary["pairs_skipped_guard"] += 1
                continue
            i1, i2 = p_info.get(p1), p_info.get(p2)
            if not i1 or not i2:
                summary["pairs_skipped_guard"] += 1
                continue
            if "pitchapi" not in i1["keys"] or "opta" in i1["keys"] or "opta" not in i2["keys"]:
                summary["pairs_skipped_guard"] += 1
                continue
            tm1, tm2 = i1["keys"].get("transfermarkt"), i2["keys"].get("transfermarkt")
            if tm1 and tm2 and tm1 != tm2:
                summary["pairs_skipped_guard"] += 1
                continue
            wd1, wd2 = i1["keys"].get("wikidata"), i2["keys"].get("wikidata")
            if wd1 and wd2 and wd1 != wd2:
                summary["pairs_skipped_guard"] += 1
                continue

            names1 = [n for n in (i1["name"], i1["tm_name"], *i1["pa_names"]) if n]
            names2 = [n for n in (i2["name"], i2["tm_name"], *i2["pa_names"]) if n]
            strong_pair = _has_strong_name_pair(names1, names2)

            dobs1 = [d for d in (i1["dob"], i1["tm_dob"]) if d is not None]
            dobs2 = [d for d in (i2["dob"], i2["tm_dob"]) if d is not None]
            dob_conflict = False
            dobs_match_exact = False
            for d1 in dobs1:
                for d2 in dobs2:
                    diff_d = abs((d1 - d2).days)
                    if diff_d <= 1:
                        dobs_match_exact = True
                    else:
                        # Allow Jan-1 placeholder (YYYY-01-01) same year ONLY at same_sh >= 3 AND strong name match (P1 #3)!
                        jan1_same_yr = (
                            same_sh >= 3
                            and strong_pair
                            and d1.year == d2.year
                            and ((d1.month == 1 and d1.day == 1) or (d2.month == 1 and d2.day == 1))
                        )
                        if not jan1_same_yr:
                            dob_conflict = True
                            break
                if dob_conflict:
                    break
            if dob_conflict:
                summary["pairs_skipped_guard"] += 1
                continue

            same_cc_or_null = _countries_compatible_safe(i1["cc"], i2["cc"])
            if not same_cc_or_null and same_sh < 3 and not dobs_match_exact:
                summary["pairs_skipped_guard"] += 1
                continue

            # Reject if ANY reliable full name across sources contradicts (P1 #3)!
            full1 = _reliable_full_names(names1)
            full2 = _reliable_full_names(names2)
            if full1 and full2:
                if not any(
                    _pitchapi_dup_names_compatible(
                        fa, fb, same_sh=same_sh, same_country_or_null=same_cc_or_null, dobs_match_exact=dobs_match_exact,
                    )
                    for fa in full1 for fb in full2
                ):
                    summary["pairs_skipped_guard"] += 1
                    continue
            name_ok = any(
                _pitchapi_dup_names_compatible(
                    na, nb, same_sh=same_sh, same_country_or_null=same_cc_or_null, dobs_match_exact=dobs_match_exact,
                )
                for na in names1 for nb in names2
            )
            if not name_ok:
                summary["pairs_skipped_guard"] += 1
                continue

            if ("wikidata" in i1["keys"] and "wikidata" not in i2["keys"]):
                canon_pid, dup_pid = p1, p2
            else:
                canon_pid, dup_pid = p2, p1
            approved.append((dup_pid, canon_pid, same_sh, p1, p2))
            used_pids.add(p1)
            used_pids.add(p2)

        if dry_run:
            summary["pairs_merged"] = len(approved)
            summary["merged_pairs"] = [
                {"dup_pid": d, "dup_name": p_info[d]["name"], "canon_pid": c, "canon_name": p_info[c]["name"], "same_sh": s}
                for d, c, s, _p1, _p2 in approved
            ]
            return summary

        # P0 #1: Filter _load_player_fks strictly to unhandled core/ops tables (NEVER agg.* inside core tx!)
        all_fks = _load_player_fks(conn)
        handled_core = {
            ("core", "players", "merged_into"),
            ("core", "lineup_players", "player_id"),
            ("core", "opta_lineup_details", "player_id"),
            ("core", "opta_player_match_extra", "player_id"),
            ("core", "opta_player_xmetrics", "player_id"),
            ("core", "opta_shot_aggregates", "player_id"),
            ("core", "player_match_stats", "player_id"),
            ("core", "player_match_advanced", "player_id"),
            ("core", "player_match_half_stats", "player_id"),
            ("core", "player_physical_match", "player_id"),
            ("core", "player_heatmaps", "player_id"),
            ("core", "pass_network_nodes", "player_id"),
            ("core", "pass_network_edges", "from_player_id"),
            ("core", "pass_network_edges", "to_player_id"),
            ("core", "match_events", "player_id"),
            ("core", "match_events", "related_player_id"),
            ("core", "shots", "player_id"),
            ("core", "shots", "keeper_id"),
            ("core", "match_actions", "player_id"),
            ("core", "fbref_player_match_stats", "player_id"),
            ("core", "fbref_shots", "player_id"),
            ("core", "understat_player_match_stats", "player_id"),
            ("core", "understat_shots", "player_id"),
            ("core", "international_goals", "player_id"),
            ("core", "league_player_seasons", "player_id"),
        }
        other_core_ops_fks = [(s, t, c) for s, t, c in all_fks if s in ("core", "ops") and (s, t, c) not in handled_core]

        merged_map: dict[int, int] = {}
        pending_assets: list[str] = []
        for dup_pid, canon_pid, same_sh, orig_p1, orig_p2 in approved:
            asset_key = f"pa_dup_merge:{dup_pid}:{canon_pid}:{uuid.uuid4().hex[:8]}"
            # P1 #1: Pre-collect matches & merged children, then 2-attempt relock loop (matches -> players FOR NO KEY UPDATE)!
            pre_d = _collect_player_sid_mids(conn, dup_pid)
            pre_c = _collect_player_sid_mids(conn, canon_pid)
            lock_mids = sorted(
                {int(m) for ms in (pre_d or {}).values() for m in ms}
                | {int(m) for ms in (pre_c or {}).values() for m in ms}
            )
            pre_children = [
                int(r[0])
                for r in conn.execute("SELECT id FROM core.players WHERE merged_into = %s", (dup_pid,)).fetchall()
            ]
            lock_p = sorted({dup_pid, canon_pid, *pre_children})
            merged_tx = False
            for _relock in range(2):
                need_relock = False
                with conn.transaction():
                    with conn.cursor() as cur:
                        if lock_mids:
                            cur.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (lock_mids,))
                        pst = dict(
                            cur.execute(
                                "SELECT id, merged_into FROM core.players WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                                (lock_p,),
                            ).fetchall()
                        )
                        if pst.get(dup_pid) is not None or pst.get(canon_pid) is not None:
                            break
                        live_d = _collect_player_sid_mids(cur, dup_pid)
                        live_c = _collect_player_sid_mids(cur, canon_pid)
                        live_mids = (
                            {int(m) for ms in (live_d or {}).values() for m in ms}
                            | {int(m) for ms in (live_c or {}).values() for m in ms}
                        )
                        live_children = {
                            int(r[0])
                            for r in cur.execute("SELECT id FROM core.players WHERE merged_into = %s", (dup_pid,)).fetchall()
                        }
                        if not live_mids.issubset(lock_mids) or not live_children.issubset(lock_p):
                            lock_mids = sorted(set(lock_mids) | live_mids)
                            lock_p = sorted(set(lock_p) | live_children)
                            need_relock = True
                        else:
                            # Re-verify ALL provider & co-appearance invariants under lock (P1 #3)!
                            live_keys_by_p: dict[int, dict[str, str]] = {dup_pid: {}, canon_pid: {}}
                            for eid, prov, pkey in cur.execute(
                                """SELECT entity_id, provider, provider_key
                                   FROM core.provider_ids
                                   WHERE entity_type = 'player' AND is_current AND entity_id IN (%s, %s)""",
                                (dup_pid, canon_pid),
                            ).fetchall():
                                live_keys_by_p[int(eid)][str(prov)] = str(pkey)
                            k1 = live_keys_by_p.get(orig_p1, {})
                            k2 = live_keys_by_p.get(orig_p2, {})
                            if "pitchapi" not in k1 or "opta" in k1 or "opta" not in k2:
                                break
                            if k1.get("transfermarkt") and k2.get("transfermarkt") and k1["transfermarkt"] != k2["transfermarkt"]:
                                break
                            if k1.get("wikidata") and k2.get("wikidata") and k1["wikidata"] != k2["wikidata"]:
                                break
                            if cur.execute(
                                """SELECT EXISTS (
                                     SELECT 1 FROM core.lineup_players lp1
                                     JOIN core.lineup_players lp2
                                       ON lp2.season_id = lp1.season_id AND lp2.match_id = lp1.match_id
                                     WHERE lp1.player_id = %s AND lp2.player_id = %s
                                       AND (
                                         lp1.team_id <> lp2.team_id
                                         OR (lp1.shirt_number > 0 AND lp2.shirt_number > 0 AND lp1.shirt_number <> lp2.shirt_number)
                                       )
                                   )""",
                                (dup_pid, canon_pid),
                            ).fetchone()[0]:
                                break

                            pref_dup_opta = ("opta" in live_keys_by_p[dup_pid] and "opta" not in live_keys_by_p[canon_pid])
                            by_s = _merge_player_full(
                                cur, dup_pid, canon_pid, other_core_ops_fks,
                                prefer_dup_opta=pref_dup_opta,
                                pitch_side="dup" if not pref_dup_opta else "canon",
                            ) or {}
                            # Coalesce ALL nullable profile metadata from dup onto canon (P1 #3)!
                            cur.execute(
                                """UPDATE core.players c
                                   SET name = CASE
                                         WHEN c.name ~ '^[[:alpha:]]\\.\\s+' AND d.name IS NOT NULL AND d.name !~ '^[[:alpha:]]\\.\\s+'
                                           THEN d.name
                                         ELSE coalesce(c.name, d.name)
                                       END,
                                       short_name = coalesce(c.short_name, d.short_name),
                                       birth_date = coalesce(c.birth_date, d.birth_date),
                                       country_code = coalesce(c.country_code, d.country_code),
                                       photo_asset_id = coalesce(c.photo_asset_id, d.photo_asset_id),
                                       height_cm = coalesce(c.height_cm, d.height_cm),
                                       preferred_foot = coalesce(c.preferred_foot, d.preferred_foot),
                                       position_id = coalesce(c.position_id, d.position_id),
                                       shirt_number = coalesce(c.shirt_number, d.shirt_number),
                                       updated_at = now()
                                   FROM core.players d
                                   WHERE c.id = %s AND d.id = %s""",
                                (canon_pid, dup_pid),
                            )
                            all_mids_m = sorted({m for ms in by_s.values() for m in ms} | set(lock_mids))
                            all_seasons_m = sorted(set(by_s.keys()) | set((live_d or {}).keys()) | set((live_c or {}).keys()))
                            eds_m: set[int] = set()
                            p_scopes_m: set[tuple[int, int, int]] = set()
                            t_scopes_m: set[tuple[int, int]] = set()
                            if all_mids_m:
                                m_ed_rows = cur.execute(
                                    "SELECT id, competition_season_id, home_team_id, away_team_id FROM core.matches WHERE id = ANY(%s) AND competition_season_id IS NOT NULL",
                                    (all_mids_m,),
                                ).fetchall()
                                m_ed_dict = {int(r[0]): int(r[1]) for r in m_ed_rows}
                                eds_m = set(m_ed_dict.values())
                                covered_mids_pa: set[int] = set()
                                if all_seasons_m:
                                    for m_i, tid_i in cur.execute(
                                        """SELECT DISTINCT match_id, team_id FROM (
                                             SELECT match_id, team_id FROM core.lineup_players
                                             WHERE season_id = ANY(%s) AND match_id = ANY(%s) AND player_id = %s AND team_id IS NOT NULL
                                             UNION
                                             SELECT match_id, team_id FROM core.player_match_stats
                                             WHERE season_id = ANY(%s) AND match_id = ANY(%s) AND player_id = %s AND team_id IS NOT NULL
                                             UNION
                                             SELECT match_id, team_id FROM core.player_match_advanced
                                             WHERE season_id = ANY(%s) AND match_id = ANY(%s) AND player_id = %s AND team_id IS NOT NULL
                                           ) u""",
                                        (
                                            all_seasons_m, all_mids_m, canon_pid,
                                            all_seasons_m, all_mids_m, canon_pid,
                                            all_seasons_m, all_mids_m, canon_pid,
                                        ),
                                    ).fetchall():
                                        ed_v = m_ed_dict.get(int(m_i))
                                        if ed_v is not None:
                                            p_scopes_m.add((ed_v, canon_pid, int(tid_i)))
                                            covered_mids_pa.add(int(m_i))
                                for m_id, m_ed, h_tid, a_tid in m_ed_rows:
                                    if int(m_id) not in covered_mids_pa:
                                        for tid_ in (h_tid, a_tid):
                                            if tid_ is not None:
                                                t_scopes_m.add((int(m_ed), int(tid_)))
                                cur.execute("UPDATE core.matches SET revision = revision + 1, updated_at = now() WHERE id = ANY(%s)", (all_mids_m,))
                            _bump_invalidation_tx(
                                cur, pids={dup_pid, canon_pid}, mids=set(all_mids_m), eds=eds_m,
                                queue_dirty=False, player_scopes=p_scopes_m, team_scopes=t_scopes_m,
                            )
                            _record_agg_pending_tx(
                                cur, asset_key,
                                pids={dup_pid, canon_pid}, eds=eds_m, mids=set(all_mids_m), seasons=set(all_seasons_m),
                                changed_pm=set(),
                                pid_seasons={(p, s) for p in (dup_pid, canon_pid) for s in all_seasons_m},
                                pid_mids={(p, m) for p in (dup_pid, canon_pid) for m in all_mids_m},
                                scoped_only=True, player_scopes=p_scopes_m, team_scopes=t_scopes_m,
                            )
                            merged_tx = True
                if need_relock:
                    continue
                break
            if merged_tx:
                merged_map[dup_pid] = canon_pid
                pending_assets.append(asset_key)
                summary["pairs_merged"] += 1
                summary["merged_pairs"].append({
                    "dup_pid": dup_pid, "dup_name": p_info[dup_pid]["name"],
                    "canon_pid": canon_pid, "canon_name": p_info[canon_pid]["name"],
                    "same_sh": same_sh,
                })

        # Sweep residual unindexed match-fact tables in 1 pass (P1 #1)
        if merged_map:
            sw_out = _sweep_residual_unindexed_refs(conn, list(merged_map.items()), summary=summary)
            if (sw_out or {}).get("errors", 0) > 0:
                summary["status"] = "incomplete"

        # P0 #2: Dynamic, complete, PK-ordered agg.* cleanup across ALL agg.* player FK tables (incl. round_teams,
        # round_season_race, match_probable_lineups, and first_z-preserving player_match_grades without run_id!)
        if merged_map:
            agg_target = calc_conn or conn
            if _can_delete_agg(agg_target):
                agg_pks = _load_agg_table_pks(agg_target)
                agg_table_cols: dict[str, set[str]] = defaultdict(set)
                for tname, cname in agg_target.execute(
                    """SELECT c.table_name, c.column_name
                       FROM information_schema.columns c
                       JOIN information_schema.tables t
                         ON t.table_schema = c.table_schema AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE'
                       WHERE c.table_schema = 'agg'"""
                ).fetchall():
                    agg_table_cols[str(tname)].add(str(cname))
                agg_tables = set(agg_table_cols.keys())
                agg_player_fks = [
                    (t, c) for s, t, c in _load_player_fks(agg_target)
                    if s == "agg" and t in agg_tables
                ]
                # Also include any agg.* table with a player_id column lacking an explicit FK constraint!
                seen_agg_tc = set(agg_player_fks)
                for tname, cols_t in sorted(agg_table_cols.items()):
                    if "player_id" in cols_t and (tname, "player_id") not in seen_agg_tc:
                        agg_player_fks.append((tname, "player_id"))
                        seen_agg_tc.add((tname, "player_id"))

                all_ok = True
                dups_sorted = sorted(merged_map.keys())
                merged_chunks = _chunk_merged_by_canon(merged_map, _PASS6_CHUNK_SIZE)

                # 1. Frozen round snapshots (agg.round_teams, agg.round_season_race): canonical-preserving projection!
                for frozen_tbl, ord_col in (("round_teams", "slot"), ("round_season_race", "rank")):
                    if frozen_tbl not in agg_tables:
                        continue
                    ft_id = sql.Identifier(frozen_tbl)
                    ord_id = sql.Identifier(ord_col)
                    ft_pk_sql = _pk_order_sql(agg_pks.get(frozen_tbl), "t")
                    for c_idx, dup_chunk in enumerate(merged_chunks):
                        chunk_canons = sorted({merged_map[d] for d in dup_chunk})
                        chunk_all_pids = sorted(set(dup_chunk) | set(chunk_canons))

                        def _tx_pa_frozen(_dups=dup_chunk, _all=chunk_all_pids, _ft=ft_id, _o=ord_id, _pko=ft_pk_sql):
                            agg_target.execute(
                                "CREATE TEMP TABLE _agg_padup_merge_map(dup_pid integer PRIMARY KEY, canon_pid integer NOT NULL) ON COMMIT DROP"
                            )
                            agg_target.execute(
                                "INSERT INTO _agg_padup_merge_map(dup_pid, canon_pid) SELECT * FROM unnest(%s::integer[], %s::integer[]) ON CONFLICT DO NOTHING",
                                (_dups, [merged_map[d] for d in _dups]),
                            )
                            agg_target.execute(
                                sql.SQL("SELECT 1 FROM agg.{t} t WHERE t.player_id = ANY(%s) ORDER BY {ord} FOR UPDATE").format(
                                    t=_ft, ord=_pko,
                                ),
                                (_all,),
                            )
                            del_r = agg_target.execute(
                                sql.SQL(
                                    """WITH all_proj AS (
                                         SELECT t.competition_season_id, t.round_key, t.{o} AS ord_val,
                                                t.player_id,
                                                COALESCE(m.canon_pid, t.player_id) AS final_pid,
                                                (m.dup_pid IS NULL) AS is_canon,
                                                t.z
                                         FROM agg.{t} t
                                         LEFT JOIN _agg_padup_merge_map m ON m.dup_pid = t.player_id
                                         WHERE m.dup_pid IS NOT NULL
                                            OR t.player_id IN (SELECT DISTINCT canon_pid FROM _agg_padup_merge_map)
                                       ),
                                       ranked AS (
                                         SELECT competition_season_id, round_key, final_pid, player_id, ord_val,
                                                row_number() OVER (
                                                  PARTITION BY competition_season_id, round_key, final_pid
                                                  ORDER BY is_canon DESC, z DESC NULLS LAST, ord_val ASC, player_id ASC
                                                ) AS rn
                                         FROM all_proj
                                       )
                                       DELETE FROM agg.{t} t
                                       USING ranked r
                                       WHERE t.competition_season_id = r.competition_season_id
                                         AND t.round_key = r.round_key
                                         AND t.{o} = r.ord_val
                                         AND r.rn > 1"""
                                ).format(t=_ft, o=_o)
                            )
                            agg_target.execute(
                                sql.SQL("UPDATE agg.{t} d SET player_id = m.canon_pid FROM _agg_padup_merge_map m WHERE d.player_id = m.dup_pid").format(t=_ft)
                            )
                            return del_r.rowcount or 0

                        ok_tx, dc = _run_agg_tx_with_retry(agg_target, _tx_pa_frozen, label=f"pa_dup:{frozen_tbl}:{c_idx}")
                        if not ok_tx:
                            all_ok = False
                        else:
                            summary["agg_rows_deleted"] += int(dc or 0)

                # 2. agg.player_match_grades: PK-ordered FOR UPDATE + coalesce first_z/least(graded_at) + migrate non-colliding
                #    strictly on PK (season_id, match_id, player_id) WITHOUT run_id & requiring live core.player_match_stats!
                if "player_match_grades" in agg_tables:
                    g_cols = agg_table_cols["player_match_grades"]
                    has_first_z = "first_z" in g_cols
                    has_graded_at = "graded_at" in g_cols
                    pmg_pko = _pk_order_sql(agg_pks.get("player_match_grades"), "g")
                    for c_idx, dup_chunk in enumerate(merged_chunks):
                        chunk_canons = sorted({merged_map[d] for d in dup_chunk})
                        chunk_all_pids = sorted(set(dup_chunk) | set(chunk_canons))

                        def _tx_pa_pmg(_dups=dup_chunk, _all=chunk_all_pids):
                            agg_target.execute(
                                sql.SQL("SELECT 1 FROM agg.player_match_grades g WHERE g.player_id = ANY(%s) ORDER BY {ord} FOR UPDATE").format(ord=pmg_pko),
                                (_all,),
                            )
                            for dp in _dups:
                                cp = merged_map[dp]
                                if has_first_z:
                                    if has_graded_at:
                                        agg_target.execute(
                                            """UPDATE agg.player_match_grades c
                                               SET first_z = CASE
                                                     WHEN c.first_z IS NULL THEN d.first_z
                                                     WHEN d.first_z IS NOT NULL AND d.graded_at < c.graded_at THEN d.first_z
                                                     ELSE c.first_z
                                                   END,
                                                   graded_at = least(c.graded_at, d.graded_at)
                                               FROM agg.player_match_grades d
                                               WHERE c.season_id = d.season_id AND c.match_id = d.match_id
                                                 AND c.player_id = %s AND d.player_id = %s""",
                                            (cp, dp),
                                        )
                                    else:
                                        agg_target.execute(
                                            """UPDATE agg.player_match_grades c
                                               SET first_z = coalesce(c.first_z, d.first_z)
                                               FROM agg.player_match_grades d
                                               WHERE c.season_id = d.season_id AND c.match_id = d.match_id
                                                 AND c.player_id = %s AND d.player_id = %s""",
                                            (cp, dp),
                                        )
                                agg_target.execute(
                                    """UPDATE agg.player_match_grades g
                                       SET player_id = %s
                                       WHERE g.player_id = %s
                                         AND EXISTS (
                                           SELECT 1 FROM core.player_match_stats pms
                                           WHERE pms.season_id = g.season_id AND pms.match_id = g.match_id AND pms.player_id = %s
                                         )
                                         AND NOT EXISTS (
                                           SELECT 1 FROM agg.player_match_grades c
                                           WHERE c.season_id = g.season_id AND c.match_id = g.match_id AND c.player_id = %s
                                         )""",
                                    (cp, dp, cp, cp),
                                )
                            r_d = agg_target.execute("DELETE FROM agg.player_match_grades WHERE player_id = ANY(%s)", (_dups,))
                            return r_d.rowcount or 0

                        ok_tx, dc = _run_agg_tx_with_retry(agg_target, _tx_pa_pmg, label=f"pa_dup:pmg:{c_idx}")
                        if not ok_tx:
                            all_ok = False
                        else:
                            summary["agg_rows_deleted"] += int(dc or 0)

                # 3. agg.match_probable_lineup_players -> delete parent agg.match_probable_lineups (ON DELETE CASCADE)
                if "match_probable_lineups" in agg_tables and "match_probable_lineup_players" in agg_tables:
                    mpl_pk_cols = agg_pks.get("match_probable_lineups")
                    mpl_w = sql.SQL(
                        """EXISTS (
                             SELECT 1 FROM agg.match_probable_lineup_players p
                             WHERE p.match_id = l.match_id AND p.team_id = l.team_id
                               AND (p.player_id = ANY(%s) OR p.replaces_player_id = ANY(%s))
                           )"""
                    )
                    for c_idx, dup_chunk in enumerate(_chunked(dups_sorted, _PASS6_CHUNK_SIZE)):
                        def _tx_pa_mpl(_dups=dup_chunk):
                            return _delete_agg_pk_ordered(
                                agg_target, sql.Identifier("agg"), sql.Identifier("match_probable_lineups"),
                                "l", mpl_pk_cols, mpl_w, (_dups, _dups), for_update_of=True,
                            )
                        ok_tx, dc = _run_agg_tx_with_retry(agg_target, _tx_pa_mpl, label=f"pa_dup:mpl:{c_idx}")
                        if not ok_tx:
                            all_ok = False
                        else:
                            summary["agg_rows_deleted"] += int(dc or 0)

                # 4. ALL remaining dynamically discovered agg.* player FK tables (PK-ordered chunks!)
                special_done = {"round_teams", "round_season_race", "player_match_grades", "match_probable_lineup_players"}
                for tbl, col in sorted(set(agg_player_fks)):
                    if tbl in special_done:
                        continue
                    t_id, c_id = sql.Identifier(tbl), sql.Identifier(col)
                    t_pks = agg_pks.get(tbl)
                    for c_idx, chunk in enumerate(_chunked(dups_sorted, _PASS6_CHUNK_SIZE)):
                        def _tx_del(_ch=chunk, _t=t_id, _c=c_id, _pks=t_pks):
                            return _delete_agg_pk_ordered(
                                agg_target, sql.Identifier("agg"), _t, "t", _pks,
                                sql.SQL("t.{c} = ANY(%s)").format(c=_c), (_ch,),
                            )
                        ok_tx, dc = _run_agg_tx_with_retry(agg_target, _tx_del, label=f"pa_dup:{tbl}:{col}:{c_idx}")
                        if not ok_tx:
                            all_ok = False
                        else:
                            summary["agg_rows_deleted"] += int(dc or 0)

                if all_ok and pending_assets:
                    with conn.transaction():
                        conn.execute(
                            "DELETE FROM ops.panna_sync_state WHERE release_tag = %s AND asset_name = ANY(%s)",
                            (_AGG_PENDING_TAG, pending_assets),
                        )
                elif not all_ok:
                    summary["status"] = "incomplete"
            else:
                summary["status"] = "incomplete"
        return summary
    finally:
        if got_lock and not getattr(conn, "closed", False):
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")
            except Exception:
                pass
