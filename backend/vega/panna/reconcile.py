"""Deterministic, zero-duplicate multi-provider reconciliation for competitions, teams, matches, and players."""

from collections import Counter, defaultdict
from datetime import date, timedelta
import json
import re
import sys
import time
import unicodedata

from psycopg import sql

from ..sources import normalize
from ..sources.curated import CLUB_ALIASES
from ..sources.identity import NATION_SPELLINGS, club_parts
from .catalog import competition_meta, normalize_country_code, safe_int, safe_real, safe_smallint, safe_str

# Bidirectional normalized alias lookup built from curated.CLUB_ALIASES + identity.NATION_SPELLINGS
_ALIAS_GROUPS: dict[str, set[str]] = defaultdict(set)
for _src, _dst in (*CLUB_ALIASES.items(), *NATION_SPELLINGS.items()):
    _a, _b = normalize(_src), normalize(_dst)
    if _a and _b:
        _ALIAS_GROUPS[_a].add(_b)
        _ALIAS_GROUPS[_b].add(_a)

# Extra high-frequency Opta <-> PitchAPI aliases
for _src, _dst in (
    ("Paris Saint-Germain", "PSG"),
    ("Paris Saint Germain", "PSG"),
    ("AS Roma", "Roma"),
    ("Inter Milan", "Internazionale"),
    ("Inter", "Internazionale"),
    ("AC Milan", "Milan"),
    ("Bayern Munich", "FC Bayern München"),
    ("Bayern München", "Bayern Munich"),
    ("RB Leipzig", "RasenBallsport Leipzig"),
    ("Atlético Madrid", "Atletico de Madrid"),
    ("Atletico Madrid", "Atlético de Madrid"),
    ("Tottenham Hotspur", "Tottenham"),
    ("Wolverhampton Wanderers", "Wolves"),
    ("Brighton & Hove Albion", "Brighton"),
    ("Newcastle United", "Newcastle"),
    ("West Ham United", "West Ham"),
    ("Nottingham Forest", "Nottm Forest"),
    ("Manchester United", "Man Utd"),
    ("Manchester City", "Man City"),
    ("Olympique de Marseille", "Marseille"),
    ("Olympique Lyonnais", "Lyon"),
    ("AS Monaco", "Monaco"),
    ("LOSC Lille", "Lille"),
    ("Stade Rennais", "Rennes"),
    ("RC Lens", "Lens"),
    ("OGC Nice", "Nice"),
):
    _a, _b = normalize(_src), normalize(_dst)
    _ALIAS_GROUPS[_a].add(_b)
    _ALIAS_GROUPS[_b].add(_a)


def _name_tokens(name: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    return [t for t in re.split(r"[^a-z0-9]+", folded) if t]


def _name_keys(name: str) -> tuple[set[str], str, frozenset[str]]:
    """Return (expanded normalized name keys including aliases, club_core, club_forms)."""
    norm = normalize(name)
    keys = {norm} if norm else set()
    if norm in _ALIAS_GROUPS:
        keys.update(_ALIAS_GROUPS[norm])
    core, forms = club_parts(name)
    if core in _ALIAS_GROUPS:
        keys.update(_ALIAS_GROUPS[core])
    return keys, core, forms


def _names_compatible(name_a: str, name_b: str) -> bool:
    keys_a, core_a, forms_a = _name_keys(name_a)
    keys_b, core_b, forms_b = _name_keys(name_b)
    if keys_a & keys_b:
        return True
    if core_a and core_a == core_b:
        return not forms_a or not forms_b or forms_a <= forms_b or forms_b <= forms_a
    return False


_ABBREV_NAME_RE = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ÿ]\.\s+")


def _is_abbreviated_player_name(name: str | None) -> bool:
    return bool(_ABBREV_NAME_RE.match((name or "").strip()))


def _valid_same_shirt(shirt_a: int | None, shirt_b: int | None) -> bool:
    """Return True only for matching positive shirt numbers (0 means missing/unknown in qualifiers)."""
    return bool(shirt_a is not None and shirt_b is not None and shirt_a > 0 and shirt_b > 0 and shirt_a == shirt_b)


def _first_names_compatible(fa: str, fb: str) -> bool:
    """True if first-name tokens match, one is an initial/abbreviation, or one is a prefix of the other."""
    if fa == fb:
        return True
    if not fa or not fb or fa[0] != fb[0]:
        return False
    # Single-letter initial ("k" vs "kylian") or short abbreviation ("ed" vs "eduardo")
    if len(fa) <= 2 or len(fb) <= 2:
        return True
    # Prefix match for shortened names (e.g. "alex" vs "alexandre", "mat" vs "matheus"), NOT distinct full names ("abdulelah" vs "abdulmalik")
    return fa.startswith(fb) or fb.startswith(fa)


def _player_names_compatible(name_a: str, name_b: str, *, same_shirt: bool = False) -> bool:
    """Compare two player names within the same (match_id, team_id) or DOB context (PN-36)."""
    na, nb = normalize(name_a), normalize(name_b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ta, tb = _name_tokens(name_a), _name_tokens(name_b)
    if not ta or not tb:
        return False
    # Surname (last token) match — require compatible first names whenever both sides have given names
    if ta[-1] == tb[-1]:
        if len(ta) == 1 or len(tb) == 1 or _first_names_compatible(ta[0], tb[0]):
            return True
    # Multi-surname (e.g. "L. Díaz" vs "Luis Díaz Marulanda", "B. Fernandes" vs "Bruno Miguel Borges Fernandes")
    if _first_names_compatible(ta[0], tb[0]) and (
        (len(ta[-1]) >= 3 and ta[-1] in tb) or (len(tb[-1]) >= 3 and tb[-1] in ta)
    ):
        return True
    # Brazilian/single-name subset or nickname prefix when sharing a real positive shirt number on the same match+team
    if same_shirt and (
        (len(ta[0]) >= 4 and ta[0] == tb[0])
        or (len(ta[-1]) >= 3 and ta[-1] in tb and (len(ta) == 1 or len(tb) == 1 or _first_names_compatible(ta[0], tb[0])))
        or (len(tb[-1]) >= 3 and tb[-1] in ta and (len(ta) == 1 or len(tb) == 1 or _first_names_compatible(ta[0], tb[0])))
        or (len(ta[0]) >= 4 and len(tb[0]) >= 4 and (tb[0].startswith(ta[0]) or ta[0].startswith(tb[0])))
    ):
        return True
    return False


def ensure_country(conn, code: str | None, cache: set[str]):
    if not code or code in cache:
        return
    conn.execute("INSERT INTO core.countries(code) VALUES (%s) ON CONFLICT DO NOTHING", (code,))
    cache.add(code)


def ensure_season(conn, season_id: int, cache: set[int]) -> int:
    if season_id in cache:
        return season_id
    label = f"{season_id}/{season_id + 1}"
    conn.execute("INSERT INTO core.seasons(id, label) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING", (season_id, label))
    conn.execute("SELECT core.ensure_season_partitions(%s)", (season_id,))
    cache.add(season_id)
    return season_id


def record_review(
    conn,
    entity_type: str,
    provider: str,
    provider_key: str,
    provider_name: str,
    candidates: list[int],
    reason: str,
    context: str | None = None,
):
    conn.execute(
        """INSERT INTO ops.identity_review
             (entity_type, provider, provider_key, provider_name, context, candidate_entity_ids, reason, status, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending', now())
           ON CONFLICT (entity_type, provider, provider_key) DO UPDATE
           SET provider_name = EXCLUDED.provider_name,
               context = EXCLUDED.context,
               candidate_entity_ids = EXCLUDED.candidate_entity_ids,
               reason = EXCLUDED.reason,
               updated_at = now()
           WHERE ops.identity_review.status = 'pending'""",
        (entity_type, provider, provider_key, provider_name or provider_key, context, sorted(set(candidates)), reason),
    )


_TOP10_EURO_COUNTRIES = frozenset({"ENG", "ESP", "GER", "ITA", "FRA", "NED", "POR", "BEL", "TUR", "SCO"})
_EUROPEAN_COUNTRIES = frozenset({
    "ALB", "AND", "ARM", "AUT", "AZE", "BEL", "BGR", "BIH", "BLR", "CHE", "CYP", "CZE", "DEU", "DEN",
    "DNK", "ENG", "ESP", "EST", "FIN", "FRA", "FRO", "GBR", "GEO", "GER", "GIB", "GRC", "GRE", "HRV",
    "HUN", "IRL", "ISL", "ISR", "ITA", "KAZ", "KOS", "LIE", "LTU", "LUX", "LVA", "MDA", "MKD", "MLT",
    "MNE", "NED", "NIR", "NLD", "NOR", "POL", "POR", "PRT", "ROU", "RUS", "SCO", "SMR", "SRB", "SUI",
    "SVK", "SVN", "SWE", "TUR", "UKR", "WAL",
})
_YOUTH_RESERVE_RE = re.compile(
    r"(?:\b(?:u-?19|u-?20|u-?21|u-?23|espoirs?|reserves?|castilla|jong|b|ii)\b)",
    re.IGNORECASE,
)
_WOMENS_NAME_RE = re.compile(r"(?:\b(?:women|ladies|wfc|fcw|femminile|f[eé]minines?|frauen)\b|\(w\))", re.IGNORECASE)
_CONTINENTAL_INTL_PREFIXES = (
    "UEFA_", "CAF_", "AFC_", "CONMEBOL_", "CONCACAF_", "Concacaf_", "Gulf_", "FIFA_", "Intl_",
)
_CONTINENTAL_INTL_EXACT = frozenset({
    "UCL", "UEL", "Conference_League", "World_Cup", "Club_World_Cup", "Copa_America",
    "Gold_Cup", "Asian_Cup", "Africa_Cup", "Arab_Cup",
})
_DOMESTIC_CUP_RE = re.compile(
    r"(?:cup|coupe|copa|pokal|pokalen|beker|taca|kupa|coppa|supercopa|trophee|shield|trophy|cupa|cupen)",
    re.IGNORECASE,
)
_WOMENS_COMP_RE = re.compile(
    r"(?:^(?:WSL|NWSL|Liga_F|Arkema|Frauen_Bundesliga|Serie_A_Femminile)$|women|femmin|frauen|femin)",
    re.IGNORECASE,
)


def _is_domestic_cup_comp(comp: str) -> bool:
    if not comp or comp in _CONTINENTAL_INTL_EXACT or comp.startswith(_CONTINENTAL_INTL_PREFIXES):
        return False
    return bool(_DOMESTIC_CUP_RE.search(comp))


def _is_domestic_cup_only(comps: set[str]) -> bool:
    return bool(comps) and all(_is_domestic_cup_comp(c) for c in comps)


def _is_womens_only(comps: set[str]) -> bool:
    return bool(comps) and all(bool(_WOMENS_COMP_RE.search(c)) for c in comps)


def _is_non_euro_comp(comps: set[str]) -> bool:
    return bool(comps) and all(
        c.startswith(("CAF_", "AFC_", "CONMEBOL_", "Concacaf_", "CONCACAF_", "Gulf_", "NZ_")) for c in comps
    )


def _is_youth_name(name: str | None) -> bool:
    return bool(_YOUTH_RESERVE_RE.search(name or ""))


def _record_ignored(
    conn,
    entity_type: str,
    provider: str,
    provider_key: str,
    provider_name: str,
    candidates: list[int],
    reason: str,
    context: str | None = None,
):
    conn.execute(
        """INSERT INTO ops.identity_review
             (entity_type, provider, provider_key, provider_name, context, candidate_entity_ids,
              reason, status, resolved_by, resolved_at, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, 'ignored', 'auto-rule-pn35', now(), now())
           ON CONFLICT (entity_type, provider, provider_key) DO UPDATE
           SET provider_name = EXCLUDED.provider_name,
               context = EXCLUDED.context,
               candidate_entity_ids = EXCLUDED.candidate_entity_ids,
               reason = EXCLUDED.reason,
               status = 'ignored',
               resolved_by = 'auto-rule-pn35',
               resolved_at = now(),
               updated_at = now()
           WHERE ops.identity_review.status = 'pending'""",
        (entity_type, provider, provider_key, provider_name or provider_key, context, sorted(set(candidates)), reason),
    )

# Curated Opta team keys (PN-34): D1/D2/D3 + UEFA/CONMEBOL/AFC/CAF clubs quarantined due to pre-existing
# duplicate archive/cup rows in core.teams. Linked to their best unused country-consistent PitchAPI candidate
# (or created cleanly if no candidate matches the confederation/country).
CURATED_LINK_TEAM_KEYS = frozenset({
    "18a3r3xjq2heoy0u127k92ab5",  # Hallescher FC (GER 3. Liga 2021-24 / DFB_Pokal)
    "19auwjswq9camwpb4u14a6tp5",  # Daegu FC (KOR K League 1 / AFC CL)
    "1eqgbl6a2ulf74tjbscpo7h6f",  # CD Feirense (POR Liga 2)
    "1gkmmt6vryzguvjg7tz5bkcto",  # Al Sha'ab Hadhramaut Mukalla (Gulf CL)
    "1gurvegli2702alzniefj6e0t",  # First Vienna FC 1894 (AUT 2. Liga)
    "1t7vfr81hfyk415nsq4z2jkiw",  # GVVV (NED Tweede Divisie D3)
    "21z0usjfz2afquuoxqqdr2gz0",  # Panthrakikos FC (GRE D3 / Greek Cup)
    "24dycce6ae93jm1a6amot6cv2",  # Xanthi FC (GRE D2/D3 / Greek Cup)
    "26v2qpjhchmz068uykg9al4f6",  # CA Boston River (URU D1 / Libertadores)
    "2ac6xqfb366lxbahotwd3e3u6",  # Hércules CF (ESP Primera RFEF D3)
    "37k9jifjhdcnb31yzzkmo7uhg",  # Libertad Fútbol Club (ECU D1 / Sudamericana)
    "3fop1w4uj3bxr7foyir3tn3j6",  # SV Spakenburg (NED Tweede Divisie D3)
    "3huujbewxi3af19b6vv5ijtas",  # FC Lusitânia de Lourosa (POR Liga 2/3)
    "4dkougngrd8mpvfb1cr9mdb1p",  # Incheon United FC (KOR K League 1 / AFC CL)
    "4dw8dzn84th60bowseas15qfo",  # Al Hilal FC (CAF Confed)
    "4k36vwyt7jeumyfrpoalembdt",  # Raith Rovers FC (SCO Championship D2)
    "4px9dur1rd4l660rv3ro7m6l6",  # NK Maribor (SVN D1 / UEL / UECL)
    "4qpz7bpkplhwhet7z704mcbxg",  # Panionios FC (GRE Super League 2)
    "5h4rnp2esggfyybvay8y0g8rg",  # Cove Rangers FC (SCO League One D3)
    "5xn6qbeq9jbmkgfk2zphzwhzp",  # ASK Voitsberg (AUT 2. Liga)
    "5z4worzp3ahwy7w7o6q0z3fk",   # spusu SKN St. Pölten (AUT 2. Liga)
    "60gjrw8umdjqn8tp31d1nfwye",  # AC Perugia Calcio (ITA Serie C D3)
    "69zo23fch5gs3engsrhq24yme",  # Queen's Park FC (SCO Championship D2)
    "6co245hvi01aei4mz0f6f5qw5",  # FC Koper (SVN D1 / UECL)
    "6d8c52xo8y4gbjuc381fda085",  # Al Hilal SC (CAF CL / Confed)
    "6f0nv19nuoin8pxfbuxif5hci",  # Caernarfon Town FC (WAL D1 / UECL)
    "7h7fqxh99usu5e961lp7e9ys0",  # CD Magallanes (CHI / Libertadores)
    "7owtsl6rlpitz290bh725b8th",  # Airdrieonians FC (SCO Championship D2)
    "7wmoofgmdh15v3hakw2oocw7o",  # NEC FC (UGA D1 / CAF Confed)
    "8wcbo8lv6tm0yvv7sa0do4ojb",  # CA Peñarol (URU D1 / Libertadores)
    "9736jslztwc016ke50bzld3n5",  # Van Spor FK (TUR 1./2. Lig)
    "9b2huwrza7h693itw8cf17hr7",  # Schwarz-Weiß Bregenz (AUT 2. Liga)
    "9dw8ynebxu38mp1ad0m1pwg52",  # Stenhousemuir FC (SCO League One D3)
    "9kji8qe24e7yevgp2kpcfp4km",  # Arbroath FC (SCO D2/D3)
    "a9io8h96ezoam16femvkqsdci",  # SV Austria Salzburg (AUT 2. Liga / D3)
    "aebm5g2ss8l4r09xu95hpwtwo",  # Fehérvár FC (HUN NB I / UECL)
    "am4vmfn149i9hk2jku3cesy0j",  # FC Vorskla Poltava (UKR Premier League)
    "b9je2kl3qavsa5k8fmb4qgb8x",  # Greenock Morton FC (SCO Championship D2)
    "bj3s1qcluvw7exjx5ha4epj6s",  # AEL Limassol (CYP First Division)
    "bp2ulamts479kyvoc1ksuxkcw",  # Montrose FC (SCO League One D3)
    "c9hjusvlmejkki3vgutrja2rh",  # Al Arabi SC (AFC CL / Gulf CL)
    "caghidiok1z6ksd3iym8feghw",  # Barakaldo CF (ESP Primera RFEF D3)
    "cetdd6dn1sork72x4l2enu5kv",  # Peterhead FC (SCO League One D3)
    "cfzisyjd68ij8s4zjgj79z7sx",  # FK Aktobe (KAZ Premier / UEL / UECL)
    "cud4wllxnak5zcd7oei6xrj25",  # CD Trofense (POR Liga 3)
    "cxurxrgv6ybpkp39a53e692kb",  # SV Licht-Loidl Lafnitz (AUT 2. Liga)
    "d2im10yhwv15k8322rvfpqwun",  # Queen of the South FC (SCO League One D3)
    "d8yo08wsbyak6n04xf75jlxoh",  # Calcio Catania (ITA Serie C D3)
    "dh7jihvlut8pzjo3x32u0qfut",  # Diables Noirs (CGO D1 / CAF Confed)
    "dozumun3c1iyou6uruj9e8ei6",  # Penybont FC (WAL D1 / UECL)
    "dse1tfjrdzsckmtz1qpzlbaxi",  # Varzim SC (POR Liga 3)
    "dt1p3v926refyx025719o2pc2",  # FK BATE Borisov (BLR D1 / UCL / UEL / UECL)
    "duykkqn0ga5fcpx7d1bdpdw7a",  # Cliftonville FC (NIR D1 / UECL)
    "f1h34qp5zbfl489q8vnkhiq9s",  # Esbjerg fB (DEN 1. Division D2)
})

# Distinct teams that must NEVER merge into a men's namesake candidate.
CURATED_CREATE_TEAM_KEYS = frozenset({
    "7kt37xy93vjy6wac8vq6fqz3g",  # Everton FC (Women's Super League)
})


def _parse_review_context(context: str | None) -> tuple[set[str], str | None]:
    comps: set[str] = set()
    country: str | None = None
    for part in (context or "").split(";"):
        part = part.strip()
        if part.startswith("comps="):
            comps.update(c.strip() for c in part[6:].split(",") if c.strip())
        elif part.startswith("country="):
            val = part[8:].strip()
            if val and val != "?":
                country = val
    return comps, country


def resolve_pending_team_reviews(conn, *, provider: str = "opta", resolved_by: str = "hugo-rule-20261129") -> dict:
    """Apply deterministic arbitration rules (PN-34) to pending team reviews and materialize linked/created rows."""
    rows = conn.execute(
        """SELECT id, provider_key, provider_name, candidate_entity_ids, context
           FROM ops.identity_review
           WHERE entity_type = 'team' AND provider = %s AND status = 'pending'
           ORDER BY id""",
        (provider,),
    ).fetchall()
    if not rows:
        return {"linked": 0, "created": 0, "ignored": 0, "applied": 0, "decisions": []}

    used_opta = {
        r[0]
        for r in conn.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider=%s AND is_current",
            (provider,),
        )
    }
    pitch_bound = {
        r[0]
        for r in conn.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND is_current"
        )
    }
    all_cand_ids = sorted({cid for _rid, _pk, _pn, cands, _ctx in rows for cid in (cands or ())})
    team_meta: dict[int, tuple[str | None, str | None, bool]] = {}
    match_counts: Counter = Counter()
    if all_cand_ids:
        for tid, tname, tcountry, tnat in conn.execute(
            "SELECT id, name, country_code, coalesce(is_national, false) FROM core.teams WHERE id = ANY(%s) AND merged_into IS NULL",
            (all_cand_ids,),
        ):
            team_meta[tid] = (tname, tcountry, tnat)
        for tid, cnt in conn.execute(
            """SELECT team_id, count(*) FROM (
                 SELECT home_team_id AS team_id FROM core.matches WHERE season_id >= 2021 AND home_team_id = ANY(%s)
                 UNION ALL
                 SELECT away_team_id AS team_id FROM core.matches WHERE season_id >= 2021 AND away_team_id = ANY(%s)
               ) t GROUP BY 1""",
            (all_cand_ids, all_cand_ids),
        ):
            match_counts[tid] = cnt

    stats = {"linked": 0, "created": 0, "ignored": 0, "applied": 0, "decisions": []}
    with conn.transaction():
        for rid, pkey, pname, cands, ctx in rows:
            comps, country = _parse_review_context(ctx)
            is_non_euro_comp = bool(comps) and all(
                c.startswith(("CAF_", "AFC_", "CONMEBOL_", "Concacaf_", "CONCACAF_", "Gulf_", "NZ_")) for c in comps
            )
            is_top10_youth = bool(_YOUTH_RESERVE_RE.search(pname or "")) and (country in _TOP10_EURO_COUNTRIES)

            if pkey in CURATED_CREATE_TEAM_KEYS or is_top10_youth:
                conn.execute(
                    """UPDATE ops.identity_review
                       SET status='created', resolved_by=%s, resolved_at=now(), updated_at=now()
                       WHERE id=%s""",
                    (resolved_by, rid),
                )
                stats["created"] += 1
                stats["decisions"].append({"id": rid, "name": pname, "action": "created", "entity_id": None})
            elif pkey in CURATED_LINK_TEAM_KEYS:
                valid = []
                for cid in cands or ():
                    if cid in used_opta or cid not in team_meta:
                        continue
                    _cname, ccountry, cnat = team_meta[cid]
                    if cnat:
                        continue
                    if country and ccountry and ccountry != country:
                        continue
                    if is_non_euro_comp and ccountry in _EUROPEAN_COUNTRIES:
                        continue
                    valid.append(cid)
                if valid:
                    valid.sort(key=lambda cid: (1 if cid in pitch_bound else 0, match_counts[cid], -cid), reverse=True)
                    chosen = valid[0]
                    used_opta.add(chosen)
                    conn.execute(
                        """UPDATE ops.identity_review
                           SET status='linked', resolved_entity_id=%s, resolved_by=%s, resolved_at=now(), updated_at=now()
                           WHERE id=%s""",
                        (chosen, resolved_by, rid),
                    )
                    stats["linked"] += 1
                    stats["decisions"].append({"id": rid, "name": pname, "action": "linked", "entity_id": chosen})
                else:
                    conn.execute(
                        """UPDATE ops.identity_review
                           SET status='created', resolved_by=%s, resolved_at=now(), updated_at=now()
                           WHERE id=%s""",
                        (resolved_by, rid),
                    )
                    stats["created"] += 1
                    stats["decisions"].append({"id": rid, "name": pname, "action": "created", "entity_id": None})
            else:
                conn.execute(
                    """UPDATE ops.identity_review
                       SET status='ignored', resolved_by=%s, resolved_at=now(), updated_at=now()
                       WHERE id=%s""",
                    (resolved_by, rid),
                )
                stats["ignored"] += 1
        stats["applied"] = apply_resolved_reviews(conn, provider)
    return stats


def apply_resolved_reviews(conn, provider: str = "opta") -> int:
    """Apply manually resolved ops.identity_review rows into core.provider_ids / core.*."""
    rows = conn.execute(
        """SELECT id, entity_type::text, provider_key, provider_name, status, resolved_entity_id
           FROM ops.identity_review
           WHERE provider = %s AND status IN ('linked', 'created')
           ORDER BY id""",
        (provider,),
    ).fetchall()
    applied = 0
    for rid, etype, pkey, pname, status, target_id in rows:
        existing = conn.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type=%s AND provider=%s AND provider_key=%s",
            (etype, provider, pkey),
        ).fetchone()
        if existing:
            continue
        if status == "linked" and target_id is not None:
            conn.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES (%s, %s, %s, %s, true) ON CONFLICT DO NOTHING""",
                (etype, provider, pkey, target_id),
            )
            applied += 1
        elif status == "created":
            if target_id is None and etype == "team":
                target_id = conn.execute(
                    "INSERT INTO core.teams(name) VALUES (%s) RETURNING id", (pname,)
                ).fetchone()[0]
                conn.execute("UPDATE ops.identity_review SET resolved_entity_id=%s, updated_at=now() WHERE id=%s", (target_id, rid))
            elif target_id is None and etype == "player":
                target_id = conn.execute(
                    "INSERT INTO core.players(name) VALUES (%s) RETURNING id", (pname,)
                ).fetchone()[0]
                conn.execute("UPDATE ops.identity_review SET resolved_entity_id=%s, updated_at=now() WHERE id=%s", (target_id, rid))
            if target_id is not None:
                conn.execute(
                    """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                       VALUES (%s, %s, %s, %s, true) ON CONFLICT DO NOTHING""",
                    (etype, provider, pkey, target_id),
                )
                applied += 1
    return applied


def reconcile_competitions(conn, comp_codes: set[str], country_cache: set[str]) -> dict[str, int]:
    """Map every Opta competition code to a single core.competitions.id."""
    linked = dict(
        conn.execute(
            "SELECT provider_key, entity_id FROM core.provider_ids WHERE entity_type='competition' AND provider='opta' AND is_current"
        ).fetchall()
    )
    missing = sorted(c for c in comp_codes if c and c not in linked)
    if not missing:
        return linked

    existing = conn.execute(
        "SELECT id, name, country_code, kind::text FROM core.competitions ORDER BY id"
    ).fetchall()
    extra_names = defaultdict(set)
    for eid, name in conn.execute(
        "SELECT entity_id, name FROM core.entity_names WHERE entity_type='competition'"
    ):
        extra_names[eid].add(normalize(name))

    comp_index = []
    for cid, cname, ccountry, ckind in existing:
        names = {normalize(cname)} | extra_names.get(cid, set())
        comp_index.append((cid, names, ccountry, ckind))

    for code in missing:
        name, country, kind, tier, cal_year, _is_nat, aliases = competition_meta(code)
        target_names = {normalize(name), normalize(code.replace("_", " "))} | {normalize(a) for a in aliases}
        hits = []
        for cid, names, ccountry, ckind in comp_index:
            if not (target_names & names):
                continue
            if country and ccountry and country != ccountry:
                continue
            hits.append(cid)
        if len(hits) == 1:
            cid = hits[0]
        else:
            ensure_country(conn, country, country_cache)
            cid = conn.execute(
                """INSERT INTO core.competitions(name, country_code, kind, tier, calendar_year)
                   VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                (name, country, kind, tier, cal_year),
            ).fetchone()[0]
            comp_index.append((cid, target_names, country, kind))
        conn.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
               VALUES ('competition', 'opta', %s, %s, true) ON CONFLICT DO NOTHING""",
            (code, cid),
        )
        linked[code] = cid
    return linked


def reconcile_teams(conn, fixtures: list[dict], country_cache: set[str], *, dry_run: bool = False) -> tuple[dict[str, int], dict]:
    """Reconcile all Opta team IDs in `fixtures` against core.teams (zero blind duplicates)."""
    apply_resolved_reviews(conn, "opta")

    linked = dict(
        conn.execute(
            "SELECT provider_key, entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND is_current"
        ).fetchall()
    )
    ignored_keys = {
        r[0]
        for r in conn.execute(
            "SELECT provider_key FROM ops.identity_review WHERE entity_type='team' AND provider='opta' AND status='ignored'"
        )
    }
    used_vega_ids = set(linked.values())

    # Collect metadata & schedule observations per Opta team ID
    team_names: dict[str, Counter] = defaultdict(Counter)
    team_comps: dict[str, set[str]] = defaultdict(set)
    team_schedule: dict[str, list[tuple]] = defaultdict(list)

    for fx in fixtures:
        comp = fx["competition"]
        day = fx["match_date"]
        hs, as_ = fx["home_score"], fx["away_score"]
        hid, aid = fx["home_team_id"], fx["away_team_id"]
        hname, aname = fx["home_team"], fx["away_team"]
        if hid:
            if hname:
                team_names[hid][hname] += 1
            if comp:
                team_comps[hid].add(comp)
            if day:
                team_schedule[hid].append((day, True, aid, aname, hs, as_))
        if aid:
            if aname:
                team_names[aid][aname] += 1
            if comp:
                team_comps[aid].add(comp)
            if day:
                team_schedule[aid].append((day, False, hid, hname, hs, as_))

    stats = {"already_linked": 0, "newly_linked": 0, "auto_created": 0, "ambiguous": 0, "ignored": 0}
    unlinked = []
    for opta_tid in sorted(team_names):
        if opta_tid in linked:
            stats["already_linked"] += 1
        elif opta_tid in ignored_keys:
            stats["ignored"] += 1
        else:
            unlinked.append(opta_tid)

    if not unlinked:
        return linked, stats

    # Load all active non-merged Vega teams + entity_names
    vega_teams = {}
    name_to_teams: dict[str, set[int]] = defaultdict(set)
    core_to_teams: dict[str, list[tuple[int, frozenset[str]]]] = defaultdict(list)

    for tid, tname, tcountry, tnat in conn.execute(
        "SELECT id, name, country_code, coalesce(is_national, false) FROM core.teams WHERE merged_into IS NULL"
    ):
        vega_teams[tid] = {"name": tname, "country": tcountry, "is_national": tnat, "all_names": {tname}}
        keys, core, forms = _name_keys(tname)
        for k in keys:
            name_to_teams[k].add(tid)
        if core:
            core_to_teams[core].append((tid, forms))

    for tid, ename in conn.execute("SELECT entity_id, name FROM core.entity_names WHERE entity_type='team'"):
        if tid in vega_teams:
            vega_teams[tid]["all_names"].add(ename)
            keys, core, forms = _name_keys(ename)
            for k in keys:
                name_to_teams[k].add(tid)
            if core:
                core_to_teams[core].append((tid, forms))

    # Load existing Vega matches (season >= 2021) indexed by date for schedule corroboration,
    # plus active PitchAPI bindings and D1-D3 / continental team history for PN-35 future rules.
    vega_matches_by_day: dict[date, list[tuple[int, int, int | None, int | None]]] = defaultdict(list)
    for mday, htid, atid, hs, as_ in conn.execute(
        "SELECT match_date, home_team_id, away_team_id, home_score, away_score FROM core.matches WHERE season_id >= 2021 AND match_date IS NOT NULL"
    ):
        if htid and atid:
            vega_matches_by_day[mday].append((htid, atid, hs, as_))

    pitch_bound = {
        r[0]
        for r in conn.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND is_current"
        )
    }
    tier3_team_ids = {
        r[0]
        for r in conn.execute(
            """SELECT DISTINCT tid FROM (
                 SELECT m.home_team_id AS tid FROM core.matches m
                 JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                 JOIN core.competitions c ON c.id = cs.competition_id
                 WHERE m.season_id >= 2021 AND m.home_team_id IS NOT NULL
                   AND (c.kind::text <> 'cup' AND coalesce(c.tier, 99) <= 3 OR c.country_code IS NULL)
                 UNION
                 SELECT m.away_team_id AS tid FROM core.matches m
                 JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                 JOIN core.competitions c ON c.id = cs.competition_id
                 WHERE m.season_id >= 2021 AND m.away_team_id IS NOT NULL
                   AND (c.kind::text <> 'cup' AND coalesce(c.tier, 99) <= 3 OR c.country_code IS NULL)
               ) t"""
        )
    }
    for opta_tid, vega_tid in linked.items():
        if any(
            not _is_domestic_cup_comp(c) and (competition_meta(c)[3] or 99) <= 3
            for c in team_comps.get(opta_tid, ())
        ):
            tier3_team_ids.add(vega_tid)

    def _infer_team_traits(opta_tid: str, canonical_name: str) -> tuple[str | None, bool | None]:
        comps = team_comps[opta_tid]
        domestic_countries = set()
        strict_nat_comps = 0
        club_comps = 0
        for c in comps:
            _, ccountry, ckind, _, _, cis_nat, _ = competition_meta(c)
            if c == "Intl_Friendlies":
                continue
            if cis_nat or ckind == "international":
                strict_nat_comps += 1
            else:
                club_comps += 1
                if ccountry:
                    domestic_countries.add(ccountry)
        if club_comps > 0:
            is_nat = False
        elif strict_nat_comps > 0:
            is_nat = True
        else:
            is_nat = None
        country = next(iter(domestic_countries)) if len(domestic_countries) == 1 else None
        return country, is_nat

    def _name_candidates(
        canonical_name: str,
        country: str | None,
        is_nat: bool | None,
        *,
        is_youth: bool = False,
        womens_only: bool = False,
        non_euro_comp: bool = False,
    ) -> set[int]:
        keys, core, forms = _name_keys(canonical_name)
        raw_hits = set()
        for k in keys:
            raw_hits.update(name_to_teams.get(k, ()))
        if core:
            for tid, tforms in core_to_teams.get(core, ()):
                if not forms or not tforms or forms <= tforms or tforms <= forms:
                    raw_hits.add(tid)
        filtered = set()
        for tid in raw_hits:
            if tid in used_vega_ids:
                continue
            info = vega_teams[tid]
            if is_nat is not None and info["is_national"] != is_nat:
                continue
            if not info["is_national"] and country and info["country"] and info["country"] != country:
                continue
            if non_euro_comp and info["country"] in _EUROPEAN_COUNTRIES:
                continue
            cand_is_youth = _is_youth_name(info["name"])
            if is_youth != cand_is_youth:
                continue
            if womens_only and not _WOMENS_NAME_RE.search(info["name"] or ""):
                # Never merge a women's league club into an unmarked men's team
                continue
            filtered.add(tid)
        return filtered

    def _schedule_votes(
        opta_tid: str,
        is_nat: bool | None,
        *,
        is_youth: bool = False,
        womens_only: bool = False,
        non_euro_comp: bool = False,
    ) -> Counter:
        votes: Counter = Counter()
        for mday, is_home, opp_id, opp_name, hs, as_ in team_schedule[opta_tid]:
            opp_linked = linked.get(opp_id) if opp_id else None
            for delta in (0, -1, 1):
                for vm_h, vm_a, vm_hs, vm_as in vega_matches_by_day.get(mday + timedelta(days=delta), ()):
                    if hs is not None and as_ is not None and vm_hs is not None and vm_as is not None:
                        if (hs, as_) != (vm_hs, vm_as):
                            continue
                    cand_self, cand_opp = (vm_h, vm_a) if is_home else (vm_a, vm_h)
                    if cand_self in used_vega_ids or cand_self not in vega_teams:
                        continue
                    info = vega_teams[cand_self]
                    if is_nat is not None and info["is_national"] != is_nat:
                        continue
                    if non_euro_comp and info["country"] in _EUROPEAN_COUNTRIES:
                        continue
                    if is_youth != _is_youth_name(info["name"]):
                        continue
                    if womens_only and not _WOMENS_NAME_RE.search(info["name"] or ""):
                        continue
                    opp_ok = False
                    if opp_linked is not None:
                        opp_ok = cand_opp == opp_linked
                    elif opp_name and cand_opp in vega_teams:
                        opp_ok = any(_names_compatible(opp_name, vn) for vn in vega_teams[cand_opp]["all_names"])
                    if opp_ok:
                        votes[cand_self] += 1
        return votes

    def _is_top10_tier3_youth(canonical_name: str, country: str | None) -> bool:
        if country not in _TOP10_EURO_COUNTRIES or not _is_youth_name(canonical_name):
            return False
        parent_raw = _YOUTH_RESERVE_RE.sub("", canonical_name).strip(" -/()")
        if not parent_raw:
            return False
        p_keys, p_core, _ = _name_keys(parent_raw)
        parent_cands: set[int] = set()
        for k in p_keys:
            parent_cands.update(name_to_teams.get(k, ()))
        if p_core:
            parent_cands.update(tid for tid, _ in core_to_teams.get(p_core, ()))
        return any(
            tid in tier3_team_ids
            and vega_teams.get(tid, {}).get("country") in (country, None)
            and not _is_youth_name(vega_teams.get(tid, {}).get("name"))
            for tid in parent_cands
        )

    for opta_tid in unlinked:
        canonical_name = team_names[opta_tid].most_common(1)[0][0]
        comps = team_comps[opta_tid]
        country, is_nat = _infer_team_traits(opta_tid, canonical_name)
        is_youth = _is_youth_name(canonical_name)
        is_top10_youth = _is_top10_tier3_youth(canonical_name, country)
        womens_only = _is_womens_only(comps)
        non_euro_comp = _is_non_euro_comp(comps)
        cup_only = _is_domestic_cup_only(comps)

        cands = _name_candidates(
            canonical_name, country, is_nat,
            is_youth=is_youth, womens_only=womens_only, non_euro_comp=non_euro_comp,
        )
        votes = _schedule_votes(
            opta_tid, is_nat,
            is_youth=is_youth, womens_only=womens_only, non_euro_comp=non_euro_comp,
        )

        chosen = None
        if votes:
            top_votes = votes.most_common(2)
            best_tid, best_cnt = top_votes[0]
            second_cnt = top_votes[1][1] if len(top_votes) > 1 else 0
            if best_cnt > second_cnt and (best_cnt >= 2 or best_tid in cands):
                chosen = best_tid
        if chosen is None and len(cands) == 1:
            chosen = next(iter(cands))
        if chosen is None and (len(cands) > 1 or len(votes) > 1):
            all_cands_set = cands | set(votes.keys())
            active_tier3 = [cid for cid in all_cands_set if cid in pitch_bound and cid in tier3_team_ids]
            if len(active_tier3) == 1:
                chosen = active_tier3[0]

        if chosen is not None:
            stats["newly_linked"] += 1
            linked[opta_tid] = chosen
            used_vega_ids.add(chosen)
            if not dry_run:
                conn.execute(
                    """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                       VALUES ('team', 'opta', %s, %s, true) ON CONFLICT DO NOTHING""",
                    (opta_tid, chosen),
                )
                old_name = vega_teams[chosen]["name"]
                if old_name and old_name != canonical_name:
                    conn.execute(
                        """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                           VALUES ('team', %s, %s, lower(%s), 'source_spelling', 'pitchapi') ON CONFLICT DO NOTHING""",
                        (chosen, old_name, old_name),
                    )
                    conn.execute(
                        "UPDATE core.teams SET name=%s, updated_at=now() WHERE id=%s",
                        (canonical_name, chosen),
                    )
                    vega_teams[chosen]["name"] = canonical_name
                conn.execute(
                    """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                       VALUES ('team', %s, %s, lower(%s), 'official', 'opta') ON CONFLICT DO NOTHING""",
                    (chosen, canonical_name, canonical_name),
                )
        elif len(cands) > 1 or len(votes) > 1:
            all_cands = sorted(cands | set(votes.keys()))
            ctx = f"comps={','.join(sorted(comps))}; country={country or '?'}"
            if cup_only and not is_top10_youth and not (set(all_cands) & tier3_team_ids):
                stats["ignored"] += 1
                if not dry_run:
                    _record_ignored(
                        conn, "team", "opta", opta_tid, canonical_name, all_cands,
                        "DOMESTIC_CUP_LOWER_DIV_IGNORED", context=ctx,
                    )
            else:
                stats["ambiguous"] += 1
                if not dry_run:
                    record_review(
                        conn, "team", "opta", opta_tid, canonical_name, all_cands,
                        "AMBIGUOUS_TEAM_CANDIDATES", context=ctx,
                    )
        else:
            if cup_only and not is_top10_youth and not womens_only:
                stats["ignored"] += 1
                if not dry_run:
                    ctx = f"comps={','.join(sorted(comps))}; country={country or '?'}"
                    _record_ignored(
                        conn, "team", "opta", opta_tid, canonical_name, [],
                        "DOMESTIC_CUP_LOWER_DIV_IGNORED", context=ctx,
                    )
            else:
                stats["auto_created"] += 1
                if not dry_run:
                    ensure_country(conn, country, country_cache)
                    new_tid = conn.execute(
                        "INSERT INTO core.teams(name, country_code, is_national) VALUES (%s, %s, %s) RETURNING id",
                        (canonical_name, country, bool(is_nat) if is_nat is not None else False),
                    ).fetchone()[0]
                    conn.execute(
                        """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                           VALUES ('team', 'opta', %s, %s, true) ON CONFLICT DO NOTHING""",
                        (opta_tid, new_tid),
                    )
                    linked[opta_tid] = new_tid
                    used_vega_ids.add(new_tid)
                    vega_teams[new_tid] = {
                        "name": canonical_name, "country": country,
                        "is_national": bool(is_nat) if is_nat is not None else False,
                        "all_names": {canonical_name},
                    }

    return linked, stats


def _resolve_venue(conn, venue_id: str | None, venue_name: str | None, lat: float | None, lon: float | None, cache: dict[str, int]) -> int | None:
    if not venue_name:
        return None
    key = venue_id or f"name:{normalize(venue_name)}"
    if key in cache:
        return cache[key]
    found = conn.execute(
        "SELECT entity_id FROM core.provider_ids WHERE entity_type='venue' AND provider='opta' AND provider_key=%s",
        (key,),
    ).fetchone()
    if found:
        cache[key] = found[0]
        return found[0]
    by_name = conn.execute("SELECT id FROM core.venues WHERE lower(name)=lower(%s) LIMIT 1", (venue_name,)).fetchone()
    if by_name:
        vid = by_name[0]
        if lat is not None and lon is not None:
            conn.execute(
                "UPDATE core.venues SET latitude=coalesce(latitude,%s), longitude=coalesce(longitude,%s), updated_at=now() WHERE id=%s",
                (lat, lon, vid),
            )
    else:
        vid = conn.execute(
            "INSERT INTO core.venues(name, latitude, longitude) VALUES (%s, %s, %s) RETURNING id",
            (venue_name, lat, lon),
        ).fetchone()[0]
    conn.execute(
        "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('venue','opta',%s,%s,true) ON CONFLICT DO NOTHING",
        (key, vid),
    )
    cache[key] = vid
    return vid


def _resolve_referee(conn, ref_id: str | None, ref_name: str | None, cache: dict[str, int]) -> int | None:
    if not ref_name:
        return None
    key = ref_id or f"name:{normalize(ref_name)}"
    if key in cache:
        return cache[key]
    found = conn.execute(
        "SELECT entity_id FROM core.provider_ids WHERE entity_type='referee' AND provider='opta' AND provider_key=%s",
        (key,),
    ).fetchone()
    if found:
        cache[key] = found[0]
        return found[0]
    by_name = conn.execute("SELECT id FROM core.referees WHERE lower(name)=lower(%s) LIMIT 1", (ref_name,)).fetchone()
    if by_name:
        rid = by_name[0]
    else:
        rid = conn.execute("INSERT INTO core.referees(name) VALUES (%s) RETURNING id", (ref_name,)).fetchone()[0]
    conn.execute(
        "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('referee','opta',%s,%s,true) ON CONFLICT DO NOTHING",
        (key, rid),
    )
    cache[key] = rid
    return rid


def _map_status(raw: str | None) -> str:
    s = (raw or "").strip().lower()
    if s in ("played", "finished", "ft", "full time", "aet", "pen"):
        return "finished"
    if s in ("playing", "live", "in play", "in_play", "ht"):
        return "in_play"
    if s in ("postponed",):
        return "postponed"
    if s in ("cancelled", "canceled", "abandoned"):
        return "canceled"
    if s in ("suspended",):
        return "suspended"
    if s in ("awarded",):
        return "awarded"
    return "not_started"


def reconcile_matches(
    conn,
    fixtures: list[dict],
    comp_map: dict[str, int],
    team_map: dict[str, int],
    season_cache: set[int],
) -> tuple[dict[str, tuple[int, int]], dict]:
    """Reconcile eligible Opta fixtures into core.matches using bulk reads & batched writes."""
    # Preload existing Opta-linked matches in ONE query (avoids N per-row SELECTs!)
    linked: dict[str, tuple[int, int]] = {}
    existing_rows: dict[int, tuple] = {}
    for (
        pkey, mid, sid, status, mday, hs, as_, hs_ht, as_ht, vid, rid, att, src, ed_id
    ) in conn.execute(
        """SELECT p.provider_key, m.id, m.season_id, m.status::text, m.match_date,
                  m.home_score, m.away_score, m.home_score_ht, m.away_score_ht,
                  m.venue_id, m.referee_id, m.attendance, m.source::text, m.competition_season_id
           FROM core.provider_ids p
           JOIN core.matches m ON m.id = p.entity_id
           WHERE p.entity_type='match' AND p.provider='opta' AND p.is_current"""
    ):
        linked[pkey] = (mid, sid)
        existing_rows[mid] = (status, mday, hs, as_, hs_ht, as_ht, vid, rid, att, src, ed_id, sid)

    # Preload competition_seasons
    editions = {
        (cid, sid): eid
        for eid, cid, sid in conn.execute("SELECT id, competition_id, season_id FROM core.competition_seasons")
    }

    # Preload all Vega matches (season >= 2021) for O(1) schedule lookup & comparison
    by_teams: dict[tuple[int, int], list[tuple[int, int, date | None, int | None, int | None]]] = defaultdict(list)
    for (
        mid, sid, htid, atid, mday, hs, as_, status, hs_ht, as_ht, vid, rid, att, src, ed_id
    ) in conn.execute(
        """SELECT id, season_id, home_team_id, away_team_id, match_date, home_score, away_score,
                  status::text, home_score_ht, away_score_ht, venue_id, referee_id, attendance,
                  source::text, competition_season_id
           FROM core.matches WHERE season_id >= 2021"""
    ):
        if htid and atid:
            by_teams[(htid, atid)].append((mid, sid, mday, hs, as_))
        if mid not in existing_rows:
            existing_rows[mid] = (status, mday, hs, as_, hs_ht, as_ht, vid, rid, att, src, ed_id, sid)

    # Preload existing Opta venues & referees in ONE query each
    venue_cache: dict[str, int] = dict(
        conn.execute(
            "SELECT provider_key, entity_id FROM core.provider_ids WHERE entity_type='venue' AND provider='opta' AND is_current"
        ).fetchall()
    )
    ref_cache: dict[str, int] = dict(
        conn.execute(
            "SELECT provider_key, entity_id FROM core.provider_ids WHERE entity_type='referee' AND provider='opta' AND is_current"
        ).fetchall()
    )

    stats = {"matched_existing": 0, "created": 0, "skipped_quarantined_team": 0, "quarantined_match": 0, "updated": 0}
    seen_opta_mids: set[str] = set()

    new_links: list[tuple[str, int]] = []
    updates: list[tuple] = []
    inserts: list[tuple] = []
    insert_opta_keys: list[tuple[str, int, int, int, int, date | None, int | None, int | None]] = []
    coverage_pairs: set[tuple[int, int]] = set()
    prov_mids: set[int] = set()
    team_seasons_pairs: set[tuple[int, int]] = set()
    dirty_matches: set[int] = set()
    dirty_editions: set[int] = set()
    dirty_team_editions: set[tuple[int, int]] = set()

    for fx in fixtures:
        opta_mid = fx["match_id"]
        if opta_mid in seen_opta_mids:
            continue
        seen_opta_mids.add(opta_mid)
        sid = fx["season_id"]
        comp_id = comp_map.get(fx["competition"])
        htid = team_map.get(fx["home_team_id"])
        atid = team_map.get(fx["away_team_id"])
        if not comp_id or not htid or not atid:
            stats["skipped_quarantined_team"] += 1
            continue
        if htid == atid:
            record_review(
                conn, "match", "opta", opta_mid, f"{fx['home_team']} vs {fx['away_team']}",
                [htid], "SELF_MATCH", context=f"date={fx['match_date']} comp={fx['competition']}"
            )
            stats["quarantined_match"] += 1
            continue

        ensure_season(conn, sid, season_cache)
        ed_key = (comp_id, sid)
        if ed_key not in editions:
            ed_id = conn.execute(
                """INSERT INTO core.competition_seasons(competition_id, season_id, native_label)
                   VALUES (%s, %s, %s)
                   ON CONFLICT (competition_id, season_id) DO UPDATE SET native_label = coalesce(core.competition_seasons.native_label, EXCLUDED.native_label)
                   RETURNING id""",
                (comp_id, sid, fx["season_raw"] or f"{sid}/{sid + 1}"),
            ).fetchone()[0]
            editions[ed_key] = ed_id
        ed_id = editions[ed_key]

        status = _map_status(fx["match_status"])
        mday = fx["match_date"]
        hs, as_ = fx["home_score"], fx["away_score"]
        hs_ht, as_ht = fx["home_score_ht"], fx["away_score_ht"]
        att = fx["attendance"]
        vid = _resolve_venue(conn, fx.get("venue_id"), fx.get("venue_name"), fx.get("venue_latitude"), fx.get("venue_longitude"), venue_cache)
        rid = _resolve_referee(conn, fx.get("referee_id"), fx.get("referee_name"), ref_cache)

        vega_mid = None
        if opta_mid in linked:
            vega_mid, _ = linked[opta_mid]
        else:
            candidates = []
            for mid, m_sid, em_day, em_hs, em_as in by_teams.get((htid, atid), ()):
                if mday and em_day and abs((mday - em_day).days) <= 1:
                    candidates.append((mid, m_sid))
            if not candidates and fx.get("venue_neutral") and mday and hs is not None and as_ is not None:
                for mid, m_sid, em_day, em_hs, em_as in by_teams.get((atid, htid), ()):
                    if em_day and abs((mday - em_day).days) <= 1 and (em_hs, em_as) == (as_, hs):
                        candidates.append((mid, m_sid))
            if len(candidates) == 1:
                vega_mid, existing_sid = candidates[0]
                new_links.append((opta_mid, vega_mid))
                linked[opta_mid] = (vega_mid, existing_sid)
                stats["matched_existing"] += 1
            elif len(candidates) > 1:
                record_review(
                    conn, "match", "opta", opta_mid, f"{fx['home_team']} vs {fx['away_team']}",
                    [c[0] for c in candidates], "AMBIGUOUS_MATCH_CANDIDATES", context=f"date={mday}"
                )
                stats["quarantined_match"] += 1
                continue

        if vega_mid is not None:
            cur = existing_rows[vega_mid]
            new_vals = (
                status,
                mday or cur[1],
                hs if hs is not None else cur[2],
                as_ if as_ is not None else cur[3],
                hs_ht if hs_ht is not None else cur[4],
                as_ht if as_ht is not None else cur[5],
                vid if vid is not None else cur[6],
                rid if rid is not None else cur[7],
                att if att is not None else cur[8],
                "opta",
            )
            if new_vals != cur[:10]:
                updates.append((*new_vals[:9], status, vega_mid))
                existing_rows[vega_mid] = (*new_vals, cur[10], cur[11])
                stats["updated"] += 1
                dirty_matches.add(vega_mid)
                dirty_editions.add(cur[10])
                dirty_team_editions.add((cur[10], htid))
                dirty_team_editions.add((cur[10], atid))
            coverage_pairs.add((cur[11], vega_mid))
            prov_mids.add(vega_mid)
            team_seasons_pairs.add((htid, cur[10]))
            team_seasons_pairs.add((atid, cur[10]))
        else:
            inserts.append((ed_id, sid, mday, status, htid, atid, hs, as_, hs_ht, as_ht, vid, rid, att, status))
            insert_opta_keys.append((opta_mid, sid, ed_id, htid, atid, mday, hs, as_))

    # Flush bulk updates, bulk inserts (via TEMP COPY -> INSERT RETURNING), and deduplicated metadata
    with conn.cursor() as cur:
        if new_links:
            cur.executemany(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('match', 'opta', %s, %s, true) ON CONFLICT DO NOTHING""",
                new_links,
            )
        if updates:
            cur.executemany(
                """UPDATE core.matches
                   SET status=%s, match_date=%s, home_score=%s, away_score=%s,
                       home_score_ht=%s, away_score_ht=%s, venue_id=%s, referee_id=%s,
                       attendance=%s, source='opta',
                       first_finished_at = CASE WHEN %s = 'finished' THEN coalesce(first_finished_at, now()) ELSE first_finished_at END,
                       revision = revision + 1, updated_at = now()
                   WHERE id=%s""",
                updates,
            )
        if inserts:
            cur.execute("DROP TABLE IF EXISTS pg_temp._panna_new_matches")
            cur.execute(
                """CREATE TEMP TABLE _panna_new_matches (
                     idx integer PRIMARY KEY,
                     competition_season_id integer NOT NULL,
                     season_id smallint NOT NULL,
                     match_date date,
                     status core.match_status,
                     home_team_id integer,
                     away_team_id integer,
                     home_score smallint,
                     away_score smallint,
                     home_score_ht smallint,
                     away_score_ht smallint,
                     venue_id integer,
                     referee_id integer,
                     attendance integer,
                     is_fin boolean
                   ) ON COMMIT DROP"""
            )
            with cur.copy(
                """COPY pg_temp._panna_new_matches (
                     idx, competition_season_id, season_id, match_date, status, home_team_id, away_team_id,
                     home_score, away_score, home_score_ht, away_score_ht, venue_id, referee_id, attendance, is_fin
                   ) FROM STDIN"""
            ) as copy:
                for idx, r in enumerate(inserts):
                    copy.write_row((idx, *r[:13], r[13] == "finished"))
            # Ordered INSERT with RETURNING gives 1:1 correspondence with insert_opta_keys!
            cur.execute(
                """INSERT INTO core.matches
                     (competition_season_id, season_id, match_date, status, home_team_id, away_team_id,
                      home_score, away_score, home_score_ht, away_score_ht, venue_id, referee_id, attendance,
                      source, first_finished_at)
                   SELECT competition_season_id, season_id, match_date, status, home_team_id, away_team_id,
                          home_score, away_score, home_score_ht, away_score_ht, venue_id, referee_id, attendance,
                          'opta', CASE WHEN is_fin THEN now() END
                   FROM pg_temp._panna_new_matches ORDER BY idx
                   RETURNING id"""
            )
            new_ids = [row[0] for row in cur.fetchall()]
            created_links = []
            for vega_mid, (opta_mid, sid, ed_id, htid, atid, mday, hs, as_) in zip(new_ids, insert_opta_keys):
                created_links.append((opta_mid, vega_mid))
                linked[opta_mid] = (vega_mid, sid)
                by_teams[(htid, atid)].append((vega_mid, sid, mday, hs, as_))
                coverage_pairs.add((sid, vega_mid))
                prov_mids.add(vega_mid)
                team_seasons_pairs.add((htid, ed_id))
                team_seasons_pairs.add((atid, ed_id))
                dirty_matches.add(vega_mid)
                dirty_editions.add(ed_id)
                dirty_team_editions.add((ed_id, htid))
                dirty_team_editions.add((ed_id, atid))
            cur.executemany(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('match', 'opta', %s, %s, true) ON CONFLICT DO NOTHING""",
                created_links,
            )
            stats["created"] += len(new_ids)

        if coverage_pairs:
            cur.execute(
                "INSERT INTO core.match_coverage(season_id, match_id) SELECT * FROM unnest(%s::smallint[], %s::integer[]) ON CONFLICT DO NOTHING",
                ([p[0] for p in coverage_pairs], [p[1] for p in coverage_pairs]),
            )
        if prov_mids:
            mids_list = sorted(prov_mids)
            cur.execute(
                """INSERT INTO ops.family_provenance(match_id, family, provider, updated_at)
                   SELECT m, 'summary'::ops.fetch_family, 'opta'::core.provider, now() FROM unnest(%s::integer[]) AS m
                   ON CONFLICT (match_id, family) DO UPDATE SET provider='opta', updated_at=now()""",
                (mids_list,),
            )
        if team_seasons_pairs:
            cur.execute(
                "INSERT INTO core.team_seasons(team_id, competition_season_id) SELECT * FROM unnest(%s::integer[], %s::integer[]) ON CONFLICT DO NOTHING",
                ([p[0] for p in team_seasons_pairs], [p[1] for p in team_seasons_pairs]),
            )
        if dirty_matches or dirty_editions:
            ver_kinds = (["match"] * len(dirty_matches)) + (["competition_season"] * len(dirty_editions)) + ["home"]
            ver_ids = sorted(dirty_matches) + sorted(dirty_editions) + [1]
            cur.execute(
                """INSERT INTO ops.resource_versions(resource_kind, resource_id)
                   SELECT k::ops.resource_kind, i FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                   ON CONFLICT (resource_kind, resource_id) DO UPDATE
                   SET version = ops.resource_versions.version + 1, updated_at = now()""",
                (ver_kinds, ver_ids),
            )
            if dirty_editions:
                cur.execute(
                    """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
                       SELECT 'competition_season'::ops.scope_kind, NULL::integer, NULL::integer, e FROM unnest(%s::integer[]) AS e
                       ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
                       SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
                    (sorted(dirty_editions),),
                )
            if dirty_team_editions:
                te_list = sorted(dirty_team_editions)
                cur.execute(
                    """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
                       SELECT 'team_season'::ops.scope_kind, NULL::integer, t, e FROM unnest(%s::integer[], %s::integer[]) AS x(e, t)
                       ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
                       SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
                    ([x[0] for x in te_list], [x[1] for x in te_list]),
                )

    return linked, stats


def _mark_match_dirty(conn, match_id: int, edition_id: int, home_team_id: int | None, away_team_id: int | None):
    for kind, rid in (("match", match_id), ("competition_season", edition_id), ("home", 1)):
        conn.execute(
            """INSERT INTO ops.resource_versions(resource_kind, resource_id)
               VALUES (%s, %s)
               ON CONFLICT (resource_kind, resource_id) DO UPDATE
               SET version = ops.resource_versions.version + 1, updated_at = now()""",
            (kind, rid),
        )
    scopes = [("competition_season", None, None)]
    for tid in sorted(t for t in (home_team_id, away_team_id) if t):
        scopes.append(("team_season", None, tid))
    for skind, pid, tid in scopes:
        conn.execute(
            """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
               SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
            (skind, pid, tid, edition_id),
        )


def reconcile_players_from_bios(conn, bio_rows: list[dict], country_cache: set[str]) -> tuple[dict[str, int], dict]:
    """Reconcile Opta players via already-linked IDs and (birth_date, compatible name) matches (PN-36); enrich bios."""
    apply_resolved_reviews(conn, "opta")
    linked = dict(
        conn.execute(
            "SELECT provider_key, entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND is_current"
        ).fetchall()
    )
    used_vega_ids = set(linked.values())

    # Index existing unlinked Vega players by birth_date alone so abbreviated Opta names match full PitchAPI names
    dob_index: dict[date, list[tuple[int, str]]] = defaultdict(list)
    vega_players: dict[int, tuple[str | None, date | None, str | None, int | None]] = {}
    for pid, pname, dob, country, height in conn.execute(
        "SELECT id, name, birth_date, country_code, height_cm FROM core.players WHERE merged_into IS NULL"
    ):
        vega_players[pid] = (pname, dob, country, height)
        if pid not in used_vega_ids and pname and dob:
            dob_index[dob].append((pid, pname))

    stats = {"enriched": 0, "linked_by_dob": 0, "ambiguous_dob": 0}
    for row in bio_rows:
        opta_pid = row["player_id"]
        name = row["player_name"]
        dob = row["dob"]
        country = row["country_code"]
        height = row["height_cm"]

        vega_pid = linked.get(opta_pid)
        if vega_pid is None and name and dob:
            cands = [
                p for p, vn in dob_index.get(dob, ())
                if p not in used_vega_ids and _player_names_compatible(name, vn, same_shirt=False)
            ]
            if len(cands) == 1:
                vega_pid = cands[0]
                conn.execute(
                    """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                       VALUES ('player', 'opta', %s, %s, true) ON CONFLICT DO NOTHING""",
                    (opta_pid, vega_pid),
                )
                linked[opta_pid] = vega_pid
                used_vega_ids.add(vega_pid)
                stats["linked_by_dob"] += 1
            elif len(cands) > 1:
                record_review(
                    conn, "player", "opta", opta_pid, name, cands, "AMBIGUOUS_PLAYER_DOB", context=f"dob={dob}"
                )
                stats["ambiguous_dob"] += 1
                continue

        if vega_pid is not None:
            _enrich_player_bio(conn, vega_pid, name, dob, country, height, vega_players, country_cache)
            stats["enriched"] += 1

    return linked, stats


def _enrich_player_bio(conn, vega_pid, name, dob, country, height, vega_players, country_cache):
    cur_name, cur_dob, cur_country, cur_height = vega_players.get(vega_pid, (None, None, None, None))
    # PN-36: Never replace a fuller non-abbreviated name (e.g. "Arda Güler") with an abbreviated initial name ("A. Güler").
    if cur_name and name and _is_abbreviated_player_name(name) and not _is_abbreviated_player_name(cur_name):
        new_name = cur_name
    else:
        new_name = name or cur_name
    new_dob = dob or cur_dob
    new_country = country or cur_country
    new_height = height or cur_height
    if (new_name, new_dob, new_country, new_height) == (cur_name, cur_dob, cur_country, cur_height):
        return
    if new_country:
        ensure_country(conn, new_country, country_cache)
    if cur_name and new_name and cur_name != new_name:
        conn.execute(
            """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
               VALUES ('player', %s, %s, lower(%s), 'source_spelling', 'pitchapi') ON CONFLICT DO NOTHING""",
            (vega_pid, cur_name, cur_name),
        )
    conn.execute(
        """UPDATE core.players
           SET name=%s, birth_date=%s, country_code=%s, height_cm=%s, updated_at=now()
           WHERE id=%s""",
        (new_name, new_dob, new_country, new_height, vega_pid),
    )
    vega_players[vega_pid] = (new_name, new_dob, new_country, new_height)


def reconcile_players_for_appearances(
    conn,
    appearances: list[dict],
    bio_map: dict[str, dict],
    country_cache: set[str],
    *,
    state: dict | None = None,
) -> dict[str, int]:
    """Resolve Opta player IDs using global match+team+shirt/name corroboration, DOB+compatible name, or batched creation (PN-36)."""
    if state is None or "linked" not in state:
        apply_resolved_reviews(conn, "opta")
        linked = dict(
            conn.execute(
                "SELECT provider_key, entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND is_current"
            ).fetchall()
        )
        used_vega_ids = set(linked.values())
        dob_index: dict[date, list[tuple[int, str]]] = defaultdict(list)
        vega_players: dict[int, tuple[str | None, date | None, str | None, int | None]] = {}
        for pid, pname, dob, country, height in conn.execute(
            "SELECT id, name, birth_date, country_code, height_cm FROM core.players WHERE merged_into IS NULL"
        ):
            vega_players[pid] = (pname, dob, country, height)
            if pid not in used_vega_ids and pname and dob:
                dob_index[dob].append((pid, pname))
        if state is not None:
            state["linked"] = linked
            state["used_vega_ids"] = used_vega_ids
            state["dob_index"] = dob_index
            state["vega_players"] = vega_players
            state["enriched_pids"] = set()
    else:
        linked = state["linked"]
        used_vega_ids = state["used_vega_ids"]
        dob_index = state["dob_index"]
        vega_players = state["vega_players"]
    enriched_pids = state["enriched_pids"] if state is not None else set()

    # Group appearances by unlinked Opta player_id
    by_opta_pid: dict[str, list[dict]] = defaultdict(list)
    all_pids = set()
    for app in appearances:
        opid = app["player_id"]
        if not opid:
            continue
        all_pids.add(opid)
        if opid not in linked:
            by_opta_pid[opid].append(app)

    # Enrich already-linked players once per sync if bios available
    if bio_map:
        for opid in all_pids:
            if opid in linked and opid in bio_map and opid not in enriched_pids:
                b = bio_map[opid]
                _enrich_player_bio(conn, linked[opid], b["player_name"], b["dob"], b["country_code"], b["height_cm"], vega_players, country_cache)
                enriched_pids.add(opid)

    if not by_opta_pid:
        return linked

    # Fetch existing core.lineup_players on the matched Vega matches touched by unlinked players
    touched_mids = sorted({a["vega_match_id"] for rows in by_opta_pid.values() for a in rows if a.get("vega_match_id")})
    match_lineups: dict[tuple[int, int], list[tuple[int, str, int | None]]] = defaultdict(list)
    if touched_mids:
        for i in range(0, len(touched_mids), 5000):
            chunk = touched_mids[i : i + 5000]
            for mid, tid, pid, pname, shirt in conn.execute(
                """SELECT lp.match_id, lp.team_id, lp.player_id, p.name, lp.shirt_number
                   FROM core.lineup_players lp
                   JOIN core.players p ON p.id = lp.player_id
                   WHERE lp.match_id = ANY(%s)""",
                (chunk,),
            ):
                if tid and pname:
                    match_lineups[(mid, tid)].append((pid, pname, shirt))

    new_links: list[tuple[str, int]] = []
    to_create: list[tuple[str, str | None, date | None, str | None, int | None]] = []

    for opid in sorted(by_opta_pid):
        rows = by_opta_pid[opid]
        bio = bio_map.get(opid)
        canonical_name = (bio["player_name"] if bio and bio.get("player_name") else None) or next(
            (r["player_name"] for r in rows if r.get("player_name")), None
        )
        dob = bio.get("dob") if bio else None
        country = bio.get("country_code") if bio else None
        height = bio.get("height_cm") if bio else None

        # Stage 2: corroborate against existing PitchAPI lineups on shared (match_id, team_id)
        # Deduplicate per (match_id, team_id) so one match votes at most once per candidate.
        votes: Counter = Counter()
        shirt_only_votes: Counter = Counter()
        seen_mt: set[tuple[int, int]] = set()
        for r in rows:
            mid, tid = r.get("vega_match_id"), r.get("vega_team_id")
            if not mid or not tid or (mid, tid) in seen_mt:
                continue
            seen_mt.add((mid, tid))
            shirt = r.get("shirt_number")
            obs_name = r.get("player_name") or canonical_name or ""
            for vpid, vname, vshirt in match_lineups.get((mid, tid), ()):
                if vpid in used_vega_ids:
                    continue
                same_shirt = _valid_same_shirt(shirt, vshirt)
                if _player_names_compatible(obs_name, vname, same_shirt=same_shirt):
                    votes[vpid] += 3 if same_shirt else 1
                elif same_shirt:
                    shirt_only_votes[vpid] += 1

        chosen = None
        if votes:
            top = votes.most_common(2)
            if len(top) == 1 or top[0][1] > top[1][1]:
                chosen = top[0][0]
            else:
                record_review(
                    conn, "player", "opta", opid, canonical_name or opid,
                    [p for p, _ in top], "AMBIGUOUS_PLAYER_LINEUP",
                )
                continue
        elif shirt_only_votes:
            # Multi-match exact (match_id, team_id, shirt_number) consensus links nicknames (e.g. Koke <-> Jorge Resurrección)
            top = shirt_only_votes.most_common(2)
            if top[0][1] >= 2 and (len(top) == 1 or top[0][1] > top[1][1]):
                chosen = top[0][0]

        # Stage 3: global (birth_date, compatible name) match
        if chosen is None and canonical_name and dob:
            dob_cands = [
                p for p, vn in dob_index.get(dob, ())
                if p not in used_vega_ids and _player_names_compatible(canonical_name, vn, same_shirt=False)
            ]
            if len(dob_cands) == 1:
                chosen = dob_cands[0]
            elif len(dob_cands) > 1:
                record_review(conn, "player", "opta", opid, canonical_name, dob_cands, "AMBIGUOUS_PLAYER_DOB")
                continue

        if chosen is not None:
            new_links.append((opid, chosen))
            _enrich_player_bio(conn, chosen, canonical_name, dob, country, height, vega_players, country_cache)
            linked[opid] = chosen
            used_vega_ids.add(chosen)
            enriched_pids.add(opid)
        else:
            # Stage 4: queue truly new Opta-only player for bulk TEMP COPY insert
            ensure_country(conn, country, country_cache)
            to_create.append((opid, canonical_name, dob, country, height))

    with conn.cursor() as cur:
        if to_create:
            cur.execute("DROP TABLE IF EXISTS pg_temp._panna_new_players")
            cur.execute(
                """CREATE TEMP TABLE _panna_new_players (
                     idx integer PRIMARY KEY,
                     name text,
                     birth_date date,
                     country_code text,
                     height_cm smallint
                   ) ON COMMIT DROP"""
            )
            with cur.copy("COPY pg_temp._panna_new_players (idx, name, birth_date, country_code, height_cm) FROM STDIN") as copy:
                for idx, (_opid, cname, dob, country, height) in enumerate(to_create):
                    copy.write_row((idx, cname, dob, country, height))
            cur.execute(
                """INSERT INTO core.players(name, birth_date, country_code, height_cm)
                   SELECT name, birth_date, country_code, height_cm
                   FROM pg_temp._panna_new_players ORDER BY idx
                   RETURNING id"""
            )
            new_pids = [row[0] for row in cur.fetchall()]
            for new_pid, (opid, cname, dob, country, height) in zip(new_pids, to_create):
                new_links.append((opid, new_pid))
                linked[opid] = new_pid
                used_vega_ids.add(new_pid)
                vega_players[new_pid] = (cname, dob, country, height)
                enriched_pids.add(opid)

        if new_links:
            cur.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   SELECT 'player'::core.entity_type, 'opta'::core.provider, k, i, true
                   FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                   ON CONFLICT DO NOTHING""",
                ([p[0] for p in new_links], [p[1] for p in new_links]),
            )

    return linked


# ---------------------------------------------------------------------------
# PN-37 / PN-40: Deterministic production repair of duplicate Opta players
# ---------------------------------------------------------------------------

def _load_player_fks(conn) -> list[tuple[str, str, str]]:
    """Return (schema, table, column) for every non-partition FK referencing core.players."""
    return [
        (r[0], r[1], r[2])
        for r in conn.execute(
            """SELECT ns.nspname, cl.relname, a.attname
               FROM pg_constraint c
               JOIN pg_class cl ON cl.oid = c.conrelid
               JOIN pg_namespace ns ON ns.oid = cl.relnamespace
               JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
               WHERE c.confrelid = 'core.players'::regclass AND c.contype = 'f'
                 AND NOT EXISTS (SELECT 1 FROM pg_inherits i WHERE i.inhrelid = c.conrelid)
               ORDER BY 1, 2, 3"""
        ).fetchall()
    ]


def repair_duplicate_players(conn, *, calc_conn=None, dry_run: bool = False) -> dict:
    """Detect and merge Opta-only duplicate core.players rows into their canonical PitchAPI players (PN-37/PN-40)."""
    # Step 1: Identify Opta-only players sharing (match_id, team_id) appearances with unlinked PitchAPI players.
    lineup_votes: dict[int, Counter] = defaultdict(Counter)
    lineup_shirt_votes: dict[int, Counter] = defaultdict(Counter)
    player_names: dict[int, str] = {}

    for dup_pid, dup_name, dup_shirt, canon_pid, canon_name, canon_shirt, cnt in conn.execute(
        """WITH opta_only AS (
             SELECT pi.entity_id AS pid, p.name
             FROM core.provider_ids pi
             JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
             WHERE pi.entity_type = 'player' AND pi.provider = 'opta' AND pi.is_current
               AND NOT EXISTS (
                 SELECT 1 FROM core.provider_ids pa
                 WHERE pa.entity_type = 'player' AND pa.provider = 'pitchapi' AND pa.is_current AND pa.entity_id = pi.entity_id
               )
           ),
           pitch_unlinked AS (
             SELECT pi.entity_id AS pid, p.name
             FROM core.provider_ids pi
             JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
             WHERE pi.entity_type = 'player' AND pi.provider = 'pitchapi' AND pi.is_current
               AND NOT EXISTS (
                 SELECT 1 FROM core.provider_ids op
                 WHERE op.entity_type = 'player' AND op.provider = 'opta' AND op.is_current AND op.entity_id = pi.entity_id
               )
           )
           SELECT lp1.player_id, oo.name, lp1.shirt_number,
                  lp2.player_id, pu.name, lp2.shirt_number,
                  count(*)::int
           FROM core.lineup_players lp1
           JOIN opta_only oo ON oo.pid = lp1.player_id
           JOIN core.lineup_players lp2
             ON lp2.season_id = lp1.season_id AND lp2.match_id = lp1.match_id
            AND lp2.team_id = lp1.team_id AND lp2.player_id <> lp1.player_id
           JOIN pitch_unlinked pu ON pu.pid = lp2.player_id
           WHERE lp1.season_id >= 2021
           GROUP BY 1, 2, 3, 4, 5, 6"""
    ).fetchall():
        player_names[dup_pid] = dup_name or ""
        player_names[canon_pid] = canon_name or ""
        if dup_shirt is not None and canon_shirt is not None and dup_shirt > 0 and canon_shirt > 0 and dup_shirt != canon_shirt:
            continue
        same_shirt = _valid_same_shirt(dup_shirt, canon_shirt)
        if _player_names_compatible(dup_name or "", canon_name or "", same_shirt=same_shirt):
            lineup_votes[dup_pid][canon_pid] += (3 if same_shirt else 1) * cnt
        elif same_shirt:
            lineup_shirt_votes[dup_pid][canon_pid] += cnt

    # Also check shared core.player_match_stats appearances (catches matches missing lineup_players)
    for dup_pid, dup_name, canon_pid, canon_name, cnt in conn.execute(
        """WITH opta_only AS (
             SELECT pi.entity_id AS pid, p.name
             FROM core.provider_ids pi
             JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
             WHERE pi.entity_type = 'player' AND pi.provider = 'opta' AND pi.is_current
               AND NOT EXISTS (
                 SELECT 1 FROM core.provider_ids pa
                 WHERE pa.entity_type = 'player' AND pa.provider = 'pitchapi' AND pa.is_current AND pa.entity_id = pi.entity_id
               )
           ),
           pitch_unlinked AS (
             SELECT pi.entity_id AS pid, p.name
             FROM core.provider_ids pi
             JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
             WHERE pi.entity_type = 'player' AND pi.provider = 'pitchapi' AND pi.is_current
               AND NOT EXISTS (
                 SELECT 1 FROM core.provider_ids op
                 WHERE op.entity_type = 'player' AND op.provider = 'opta' AND op.is_current AND op.entity_id = pi.entity_id
               )
           )
           SELECT s1.player_id, oo.name, s2.player_id, pu.name, count(*)::int
           FROM core.player_match_stats s1
           JOIN opta_only oo ON oo.pid = s1.player_id
           JOIN core.player_match_stats s2
             ON s2.season_id = s1.season_id AND s2.match_id = s1.match_id
            AND s2.team_id = s1.team_id AND s2.player_id <> s1.player_id
           JOIN pitch_unlinked pu ON pu.pid = s2.player_id
           WHERE s1.season_id >= 2021 AND s1.minutes_played > 0 AND s2.minutes_played > 0
           GROUP BY 1, 2, 3, 4"""
    ).fetchall():
        player_names[dup_pid] = dup_name or ""
        player_names[canon_pid] = canon_name or ""
        if _player_names_compatible(dup_name or "", canon_name or "", same_shirt=False):
            lineup_votes[dup_pid][canon_pid] += cnt

    # Resolve unambiguous 1:1 winners from lineup/stats corroboration (highest score wins if two dups target one canon)
    scored_pairs: list[tuple[int, int, int, str]] = []  # (score, dup_pid, canon_pid, method)
    for dup_pid in set(lineup_votes) | set(lineup_shirt_votes):
        v = lineup_votes.get(dup_pid)
        if v:
            top = v.most_common(2)
            if len(top) == 1 or top[0][1] > top[1][1]:
                scored_pairs.append((top[0][1], dup_pid, top[0][0], "lineup"))
                continue
        sv = lineup_shirt_votes.get(dup_pid)
        if sv:
            top = sv.most_common(2)
            if top[0][1] >= 2 and (len(top) == 1 or top[0][1] > top[1][1]):
                scored_pairs.append((top[0][1], dup_pid, top[0][0], "shirt_consensus"))

    scored_pairs.sort(key=lambda x: (-x[0], x[1], x[2]))
    merge_map: dict[int, int] = {}
    claimed_canon: set[int] = set()
    by_lineup = 0
    for _score, dup_pid, canon_pid, _method in scored_pairs:
        if dup_pid in merge_map or canon_pid in claimed_canon:
            continue
        merge_map[dup_pid] = canon_pid
        claimed_canon.add(canon_pid)
        by_lineup += 1

    # Step 2: Global DOB + compatible name for remaining Opta-only players (e.g. Opta-only cup players)
    opta_dob: list[tuple[int, str, date]] = conn.execute(
        """SELECT pi.entity_id, p.name, p.birth_date
           FROM core.provider_ids pi
           JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
           WHERE pi.entity_type = 'player' AND pi.provider = 'opta' AND pi.is_current
             AND p.birth_date IS NOT NULL AND p.name IS NOT NULL
             AND NOT EXISTS (
               SELECT 1 FROM core.provider_ids pa
               WHERE pa.entity_type = 'player' AND pa.provider = 'pitchapi' AND pa.is_current AND pa.entity_id = pi.entity_id
             )"""
    ).fetchall()
    pitch_by_dob: dict[date, list[tuple[int, str]]] = defaultdict(list)
    for pid, pname, dob in conn.execute(
        """SELECT pi.entity_id, p.name, p.birth_date
           FROM core.provider_ids pi
           JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
           WHERE pi.entity_type = 'player' AND pi.provider = 'pitchapi' AND pi.is_current
             AND p.birth_date IS NOT NULL AND p.name IS NOT NULL
             AND NOT EXISTS (
               SELECT 1 FROM core.provider_ids op
               WHERE op.entity_type = 'player' AND op.provider = 'opta' AND op.is_current AND op.entity_id = pi.entity_id
             )"""
    ).fetchall():
        if pid not in claimed_canon:
            pitch_by_dob[dob].append((pid, pname))
            player_names[pid] = pname

    by_dob = 0
    for dup_pid, dup_name, dob in opta_dob:
        if dup_pid in merge_map:
            continue
        cands = [
            cpid for cpid, cname in pitch_by_dob.get(dob, ())
            if cpid not in claimed_canon and _player_names_compatible(dup_name, cname, same_shirt=False)
        ]
        if len(cands) == 1:
            merge_map[dup_pid] = cands[0]
            claimed_canon.add(cands[0])
            player_names[dup_pid] = dup_name
            by_dob += 1

    # Step 2.5: Same (season_id, team_id) + compatible name + non-conflicting DOB (catches players who only met across different comps of the same club-season)
    ts_votes: dict[int, Counter] = defaultdict(Counter)
    for dup_pid, dup_name, dup_dob, dup_shirt, canon_pid, canon_name, canon_dob, canon_shirt, cnt in conn.execute(
        """WITH opta_only AS (
             SELECT pi.entity_id AS pid, p.name, p.birth_date
             FROM core.provider_ids pi
             JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
             WHERE pi.entity_type = 'player' AND pi.provider = 'opta' AND pi.is_current
               AND NOT EXISTS (
                 SELECT 1 FROM core.provider_ids pa
                 WHERE pa.entity_type = 'player' AND pa.provider = 'pitchapi' AND pa.is_current AND pa.entity_id = pi.entity_id
               )
           ),
           pitch_unlinked AS (
             SELECT pi.entity_id AS pid, p.name, p.birth_date
             FROM core.provider_ids pi
             JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
             WHERE pi.entity_type = 'player' AND pi.provider = 'pitchapi' AND pi.is_current
               AND NOT EXISTS (
                 SELECT 1 FROM core.provider_ids op
                 WHERE op.entity_type = 'player' AND op.provider = 'opta' AND op.is_current AND op.entity_id = pi.entity_id
               )
           ),
           opta_ts AS (
             SELECT DISTINCT lp.season_id, lp.team_id, lp.player_id, lp.shirt_number, oo.name, oo.birth_date
             FROM core.lineup_players lp
             JOIN opta_only oo ON oo.pid = lp.player_id
             WHERE lp.season_id >= 2021 AND lp.team_id IS NOT NULL
           ),
           pitch_ts AS (
             SELECT DISTINCT lp.season_id, lp.team_id, lp.player_id, lp.shirt_number, pu.name, pu.birth_date
             FROM core.lineup_players lp
             JOIN pitch_unlinked pu ON pu.pid = lp.player_id
             WHERE lp.season_id >= 2021 AND lp.team_id IS NOT NULL
           )
           SELECT o.player_id, o.name, o.birth_date, o.shirt_number,
                  p.player_id, p.name, p.birth_date, p.shirt_number,
                  count(*)::int
           FROM opta_ts o
           JOIN pitch_ts p
             ON p.season_id = o.season_id AND p.team_id = o.team_id AND p.player_id <> o.player_id
           WHERE (o.birth_date IS NULL OR p.birth_date IS NULL OR o.birth_date = p.birth_date)
           GROUP BY 1, 2, 3, 4, 5, 6, 7, 8"""
    ).fetchall():
        if dup_pid in merge_map or canon_pid in claimed_canon:
            continue
        same_shirt = _valid_same_shirt(dup_shirt, canon_shirt)
        if _player_names_compatible(dup_name or "", canon_name or "", same_shirt=same_shirt):
            ts_votes[dup_pid][canon_pid] += (3 if same_shirt else 1) * cnt
            player_names[dup_pid] = dup_name or ""
            player_names[canon_pid] = canon_name or ""

    by_team_season = 0
    ts_scored = []
    for dup_pid, v in ts_votes.items():
        top = v.most_common(2)
        if len(top) == 1 or top[0][1] > top[1][1]:
            ts_scored.append((top[0][1], dup_pid, top[0][0]))
    ts_scored.sort(key=lambda x: (-x[0], x[1], x[2]))
    for _score, dup_pid, canon_pid in ts_scored:
        if dup_pid in merge_map or canon_pid in claimed_canon:
            continue
        merge_map[dup_pid] = canon_pid
        claimed_canon.add(canon_pid)
        by_team_season += 1

    # Step 2.6: Reclaim homonym mis-links (e.g. Marquinhos, Bruno Fernandes) where an Opta-only duplicate shares an
    # exact (match_id, team_id) lineup with a canonical PitchAPI player that already carries another 'opta' key from
    # a different club (zero core.opta_lineup_details rows for canon_pid on that season/team).
    # Require compatible names, no birth_date conflict, no positive shirt conflict, and (positive same_shirt OR >= 2 shared matches).
    reclaim_votes: dict[int, Counter] = defaultdict(Counter)
    reclaim_shirt_ok: set[tuple[int, int]] = set()
    reclaim_shirt_conflict: set[tuple[int, int]] = set()
    reclaim_cnt: dict[tuple[int, int], int] = defaultdict(int)
    for dup_pid, dup_name, dup_shirt, canon_pid, canon_name, canon_shirt, cnt in conn.execute(
        """WITH opta_only AS (
             SELECT pi.entity_id AS pid, p.name, p.birth_date
             FROM core.provider_ids pi
             JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
             WHERE pi.entity_type = 'player' AND pi.provider = 'opta' AND pi.is_current
               AND NOT EXISTS (
                 SELECT 1 FROM core.provider_ids pa
                 WHERE pa.entity_type = 'player' AND pa.provider = 'pitchapi' AND pa.is_current AND pa.entity_id = pi.entity_id
               )
           ),
           pitch_linked AS (
             SELECT pi.entity_id AS pid, p.name, p.birth_date
             FROM core.provider_ids pi
             JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
             WHERE pi.entity_type = 'player' AND pi.provider = 'pitchapi' AND pi.is_current
               AND EXISTS (
                 SELECT 1 FROM core.provider_ids op
                 WHERE op.entity_type = 'player' AND op.provider = 'opta' AND op.is_current AND op.entity_id = pi.entity_id
               )
           )
           SELECT lp1.player_id, oo.name, lp1.shirt_number,
                  lp2.player_id, pl.name, lp2.shirt_number,
                  count(*)::int
           FROM core.lineup_players lp1
           JOIN opta_only oo ON oo.pid = lp1.player_id
           JOIN core.lineup_players lp2
             ON lp2.season_id = lp1.season_id AND lp2.match_id = lp1.match_id
            AND lp2.team_id = lp1.team_id AND lp2.player_id <> lp1.player_id
           JOIN pitch_linked pl ON pl.pid = lp2.player_id
           WHERE lp1.season_id >= 2021
             AND (oo.birth_date IS NULL OR pl.birth_date IS NULL OR oo.birth_date = pl.birth_date)
             AND NOT EXISTS (
               SELECT 1 FROM core.opta_lineup_details old
               WHERE old.season_id = lp1.season_id AND old.team_id = lp1.team_id AND old.player_id = lp2.player_id
             )
           GROUP BY 1, 2, 3, 4, 5, 6"""
    ).fetchall():
        if dup_pid in merge_map or canon_pid in claimed_canon:
            continue
        if dup_shirt is not None and canon_shirt is not None and dup_shirt > 0 and canon_shirt > 0 and dup_shirt != canon_shirt:
            reclaim_shirt_conflict.add((dup_pid, canon_pid))
            continue
        same_shirt = _valid_same_shirt(dup_shirt, canon_shirt)
        if _player_names_compatible(dup_name or "", canon_name or "", same_shirt=same_shirt):
            reclaim_votes[dup_pid][canon_pid] += (3 if same_shirt else 1) * cnt
            reclaim_cnt[(dup_pid, canon_pid)] += cnt
            if same_shirt:
                reclaim_shirt_ok.add((dup_pid, canon_pid))
            player_names[dup_pid] = dup_name or ""
            player_names[canon_pid] = canon_name or ""

    by_reclaim = 0
    reclaim_dups: set[int] = set()
    rec_scored = []
    for dup_pid, v in reclaim_votes.items():
        filtered = Counter({cp: sc for cp, sc in v.items() if (dup_pid, cp) not in reclaim_shirt_conflict})
        if not filtered:
            continue
        top = filtered.most_common(2)
        cp = top[0][0]
        if (len(top) == 1 or top[0][1] > top[1][1]) and ((dup_pid, cp) in reclaim_shirt_ok or reclaim_cnt[(dup_pid, cp)] >= 2):
            rec_scored.append((top[0][1], dup_pid, cp))
    rec_scored.sort(key=lambda x: (-x[0], x[1], x[2]))
    for _score, dup_pid, canon_pid in rec_scored:
        if dup_pid in merge_map or canon_pid in claimed_canon:
            continue
        merge_map[dup_pid] = canon_pid
        claimed_canon.add(canon_pid)
        reclaim_dups.add(dup_pid)
        by_reclaim += 1

    # Count phantom bench rows in core.player_match_stats created by load_xmetrics (PN-39)
    phantom_pms_found = conn.execute(
        """SELECT count(*)::int FROM core.player_match_stats
           WHERE minutes_played IS NULL AND touches IS NULL AND goals IS NULL
             AND shots_on_target IS NULL AND accurate_passes IS NULL"""
    ).fetchone()[0]

    sample = [
        {"dup_id": dp, "dup_name": player_names.get(dp), "canon_id": cp, "canon_name": player_names.get(cp)}
        for dp, cp in list(merge_map.items())[:30]
    ]
    summary = {
        "pairs_found": len(merge_map),
        "by_lineup": by_lineup,
        "by_dob": by_dob,
        "by_team_season": by_team_season,
        "by_reclaim": by_reclaim,
        "merged": 0,
        "phantom_pms_found": phantom_pms_found,
        "phantom_pms_deleted": 0,
        "agg_rows_deleted": 0,
        "match_actions_repointed": 0,
        "sample_pairs": sample,
    }
    if dry_run:
        return summary

    merged_existing_ids = [
        r[0] for r in conn.execute("SELECT id FROM core.players WHERE merged_into IS NOT NULL").fetchall()
    ]
    if not merge_map and phantom_pms_found == 0 and not merged_existing_ids:
        return summary

    # Discover all FKs referencing core.players across agg.*, core.*, ops.*
    all_fks = _load_player_fks(conn)
    agg_fks = [(s, t, c) for s, t, c in all_fks if s == "agg"]
    handled_core = {
        ("core", "players", "merged_into"),
        ("core", "lineup_players", "player_id"),
        ("core", "player_match_stats", "player_id"),
        ("core", "player_match_advanced", "player_id"),
        ("core", "match_events", "player_id"),
        ("core", "match_events", "related_player_id"),
        ("core", "shots", "player_id"),
        ("core", "shots", "keeper_id"),
    }
    other_core_ops_fks = [(s, t, c) for s, t, c in all_fks if s in ("core", "ops") and (s, t, c) not in handled_core]

    pairs = sorted(merge_map.items())
    dup_ids_all = [dp for dp, _ in pairs]
    canon_ids_all = [cp for _, cp in pairs]

    # Collect affected matches and editions BEFORE mutating duplicate rows (UNION of lineup_players + player_match_stats, Codex #315)
    touched_matches: list[tuple[int, int, int]] = []
    if dup_ids_all:
        touched_matches = conn.execute(
            """SELECT DISTINCT x.season_id, x.match_id, m.competition_season_id
               FROM (
                 SELECT season_id, match_id FROM core.lineup_players WHERE player_id = ANY(%s)
                 UNION
                 SELECT season_id, match_id FROM core.player_match_stats WHERE player_id = ANY(%s)
               ) x
               JOIN core.matches m ON m.id = x.match_id AND m.season_id = x.season_id""",
            (dup_ids_all, dup_ids_all),
        ).fetchall()

    def _rlog(step: str, **kw):
        print(json.dumps({"event": "repair_progress", "step": step, **kw}, default=str), file=sys.stderr, flush=True)

    # Step 3: Single-pass per season partition on core.match_actions (119M rows) using partial index (player_id IS NOT NULL)
    seasons_2021 = [r[0] for r in conn.execute("SELECT id FROM core.seasons WHERE id >= 2021 ORDER BY id").fetchall()]
    if pairs:
        for sid in seasons_2021:
            t_s = time.monotonic()
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DROP TABLE IF EXISTS pg_temp._panna_ma_map")
                    cur.execute("CREATE TEMP TABLE _panna_ma_map (dup_pid integer PRIMARY KEY, canon_pid integer NOT NULL) ON COMMIT DROP")
                    with cur.copy("COPY pg_temp._panna_ma_map (dup_pid, canon_pid) FROM STDIN") as copy:
                        for dp, cp in pairs:
                            copy.write_row((dp, cp))
                    cur.execute("ANALYZE pg_temp._panna_ma_map")
                    cur.execute(
                        """UPDATE core.match_actions a
                           SET player_id = m.canon_pid
                           FROM pg_temp._panna_ma_map m
                           WHERE a.season_id = %s AND a.player_id IS NOT NULL AND a.player_id = m.dup_pid""",
                        (sid,),
                    )
                    n_upd = cur.rowcount or 0
                    summary["match_actions_repointed"] += n_upd
            _rlog("step4_match_actions_season", season_id=sid, repointed=n_upd, seconds=round(time.monotonic() - t_s, 1))

    # Step 4: Repoint all remaining core.* tables, provider_ids, entity_names, and mark duplicate core.players merged_into
    if pairs:
        t_s = time.monotonic()
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS pg_temp._panna_merge_map")
                cur.execute("CREATE TEMP TABLE _panna_merge_map (dup_pid integer PRIMARY KEY, canon_pid integer NOT NULL, reclaim_opta boolean NOT NULL DEFAULT false) ON COMMIT DROP")
                with cur.copy("COPY pg_temp._panna_merge_map (dup_pid, canon_pid, reclaim_opta) FROM STDIN") as copy:
                    for dp, cp in pairs:
                        copy.write_row((dp, cp, dp in reclaim_dups))
                cur.execute("ANALYZE pg_temp._panna_merge_map")

                # 5a. core.provider_ids: for homonym reclaims drop canon_pid's stale Opta key so dup_pid's verified key takes over,
                # then avoid remaining UNIQUE(entity_type, entity_id, provider) collisions and rebind
                t_sub = time.monotonic()
                cur.execute(
                    """DELETE FROM core.provider_ids c
                       USING pg_temp._panna_merge_map m
                       WHERE m.reclaim_opta
                         AND c.entity_type = 'player' AND c.provider = 'opta' AND c.entity_id = m.canon_pid"""
                )
                cur.execute(
                    """DELETE FROM core.provider_ids d
                       USING pg_temp._panna_merge_map m
                       WHERE d.entity_type = 'player' AND d.entity_id = m.dup_pid
                         AND EXISTS (
                           SELECT 1 FROM core.provider_ids c
                           WHERE c.entity_type = 'player' AND c.provider = d.provider AND c.entity_id = m.canon_pid
                         )"""
                )
                cur.execute(
                    """UPDATE core.provider_ids p
                       SET entity_id = m.canon_pid
                       FROM pg_temp._panna_merge_map m
                       WHERE p.entity_type = 'player' AND p.entity_id = m.dup_pid"""
                )
                _rlog("step5a_provider_ids", rebound=cur.rowcount or 0, seconds=round(time.monotonic() - t_sub, 1))

                # 5b. core.entity_names: keep distinct duplicate spellings as aliases on canon_pid
                t_sub = time.monotonic()
                cur.execute(
                    """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                       SELECT 'player'::core.entity_type, m.canon_pid, dp.name, lower(dp.name), 'source_spelling', 'opta'
                       FROM pg_temp._panna_merge_map m
                       JOIN core.players dp ON dp.id = m.dup_pid
                       JOIN core.players cp ON cp.id = m.canon_pid
                       WHERE dp.name IS NOT NULL AND dp.name <> coalesce(cp.name, '')
                       ON CONFLICT DO NOTHING"""
                )
                cur.execute(
                    """DELETE FROM core.entity_names e
                       USING pg_temp._panna_merge_map m
                       WHERE e.entity_type = 'player' AND e.entity_id = m.dup_pid"""
                )
                _rlog("step5b_entity_names", seconds=round(time.monotonic() - t_sub, 1))

                # 5c. PitchAPI-calibrated per-match tables: preserve canon_pid row on shared matches, move Opta-only matches
                t_sub = time.monotonic()
                for tbl in ("lineup_players", "player_match_stats", "player_match_advanced"):
                    cur.execute(
                        sql.SQL(
                            """DELETE FROM core.{t} d
                               USING pg_temp._panna_merge_map m
                               WHERE d.player_id = m.dup_pid
                                 AND EXISTS (
                                   SELECT 1 FROM core.{t} c
                                   WHERE c.season_id = d.season_id AND c.match_id = d.match_id AND c.player_id = m.canon_pid
                                 )"""
                        ).format(t=sql.Identifier(tbl))
                    )
                    cur.execute(
                        sql.SQL(
                            """UPDATE core.{t} d
                               SET player_id = m.canon_pid
                               FROM pg_temp._panna_merge_map m
                               WHERE d.player_id = m.dup_pid"""
                        ).format(t=sql.Identifier(tbl))
                    )
                _rlog("step5c_pitch_tables", seconds=round(time.monotonic() - t_sub, 1))

                # 5d. Opta/FBref/Understat per-match tables: keep Opta/FBref/Understat data on canon_pid
                t_sub = time.monotonic()
                for tbl in (
                    "opta_player_match_extra",
                    "opta_player_xmetrics",
                    "opta_lineup_details",
                    "opta_shot_aggregates",
                    "fbref_player_match_stats",
                    "understat_player_match_stats",
                ):
                    cur.execute(
                        sql.SQL(
                            """DELETE FROM core.{t} d
                               USING pg_temp._panna_merge_map m
                               WHERE d.season_id >= 2021 AND d.player_id = m.dup_pid
                                 AND EXISTS (
                                   SELECT 1 FROM core.{t} c
                                   WHERE c.season_id = d.season_id AND c.match_id = d.match_id AND c.player_id = m.canon_pid
                                 )"""
                        ).format(t=sql.Identifier(tbl))
                    )
                    cur.execute(
                        sql.SQL(
                            """UPDATE core.{t} d
                               SET player_id = m.canon_pid
                               FROM pg_temp._panna_merge_map m
                               WHERE d.season_id >= 2021 AND d.player_id = m.dup_pid"""
                        ).format(t=sql.Identifier(tbl))
                    )
                _rlog("step5d_opta_tables", seconds=round(time.monotonic() - t_sub, 1))

                # 5e. Events & shots tables (single pass each)
                t_sub = time.monotonic()
                for tbl, col in (
                    ("match_events", "player_id"),
                    ("match_events", "related_player_id"),
                    ("shots", "player_id"),
                    ("shots", "keeper_id"),
                    ("fbref_shots", "player_id"),
                    ("understat_shots", "player_id"),
                ):
                    cur.execute(
                        sql.SQL(
                            """UPDATE core.{t} d
                               SET {c} = m.canon_pid
                               FROM pg_temp._panna_merge_map m
                               WHERE d.season_id >= 2021 AND d.{c} = m.dup_pid"""
                        ).format(t=sql.Identifier(tbl), c=sql.Identifier(col))
                    )
                _rlog("step5e_events_shots", seconds=round(time.monotonic() - t_sub, 1))

                # 5f. Preserve non-conflicting Transfermarkt history onto canon_pid (Codex #314), then clean remaining conflicts & core/ops FKs
                t_sub = time.monotonic()
                cur.execute(
                    """UPDATE core.player_contracts d
                       SET player_id = m.canon_pid, updated_at = now()
                       FROM pg_temp._panna_merge_map m
                       WHERE d.player_id = m.dup_pid
                         AND NOT EXISTS (
                           SELECT 1 FROM core.player_contracts c
                           WHERE c.player_id = m.canon_pid AND c.team_id = d.team_id AND c.start_date = d.start_date
                         )"""
                )
                cur.execute(
                    """UPDATE core.player_market_values d
                       SET player_id = m.canon_pid, updated_at = now()
                       FROM pg_temp._panna_merge_map m
                       WHERE d.player_id = m.dup_pid
                         AND NOT EXISTS (
                           SELECT 1 FROM core.player_market_values c
                           WHERE c.player_id = m.canon_pid AND c.valued_at = d.valued_at AND c.source = d.source
                         )"""
                )
                cur.execute(
                    """UPDATE core.player_transfers d
                       SET player_id = m.canon_pid, updated_at = now()
                       FROM pg_temp._panna_merge_map m
                       WHERE d.player_id = m.dup_pid
                         AND NOT (
                           d.source = 'transfermarkt' AND d.source_key IS NOT NULL AND EXISTS (
                             SELECT 1 FROM core.player_transfers c
                             WHERE c.player_id = m.canon_pid AND c.source = 'transfermarkt' AND c.source_key = d.source_key
                           )
                         )"""
                )
                cur.execute(
                    """UPDATE core.player_fact_observations d
                       SET player_id = m.canon_pid
                       FROM pg_temp._panna_merge_map m
                       WHERE d.player_id = m.dup_pid
                         AND NOT EXISTS (
                           SELECT 1 FROM core.player_fact_observations c
                           WHERE c.source = d.source AND c.player_id = m.canon_pid
                         )"""
                )
                cur.execute("SET LOCAL vega.allow_history_delete = 'on'")
                for schema, tbl, col in other_core_ops_fks:
                    cur.execute(
                        sql.SQL("DELETE FROM {}.{} d USING pg_temp._panna_merge_map m WHERE d.{} = m.dup_pid").format(
                            sql.Identifier(schema), sql.Identifier(tbl), sql.Identifier(col)
                        )
                    )
                _rlog("step5f_other_fks", tables=len(other_core_ops_fks), seconds=round(time.monotonic() - t_sub, 1))

                # 5g. Enrich canonical bio where NULL (never touch photo_asset_id, position_id, or fuller name)
                t_sub = time.monotonic()
                cur.execute(
                    """UPDATE core.players c
                       SET birth_date = coalesce(c.birth_date, d.birth_date),
                           country_code = coalesce(c.country_code, d.country_code),
                           height_cm = coalesce(c.height_cm, d.height_cm),
                           updated_at = now()
                       FROM pg_temp._panna_merge_map m
                       JOIN core.players d ON d.id = m.dup_pid
                       WHERE c.id = m.canon_pid"""
                )
                _rlog("step5g_bio_enrich", seconds=round(time.monotonic() - t_sub, 1))

                # 5h. Mark duplicate core.players rows merged_into canon_pid (193_player_merges.sql, mirroring 094 for teams; avoids 32 unindexed FK scans per deleted row)
                t_sub = time.monotonic()
                cur.execute(
                    """UPDATE core.players p
                       SET merged_into = m.canon_pid, updated_at = now()
                       FROM pg_temp._panna_merge_map m
                       WHERE p.merged_into = m.dup_pid"""
                )
                cur.execute(
                    """UPDATE core.players p
                       SET merged_into = m.canon_pid, updated_at = now()
                       FROM pg_temp._panna_merge_map m
                       WHERE p.id = m.dup_pid"""
                )
                summary["merged"] = cur.rowcount or 0
                _rlog("step5h_merged_into", merged=summary["merged"], seconds=round(time.monotonic() - t_sub, 1))
        _rlog("step5_core_done", merged=summary["merged"], seconds=round(time.monotonic() - t_s, 1))

    # Step 5: Delete phantom bench rows in core.player_match_stats (PN-39) per season partition
    for sid in seasons_2021:
        t_s = time.monotonic()
        with conn.transaction():
            del_res = conn.execute(
                """DELETE FROM core.player_match_stats
                   WHERE season_id = %s AND minutes_played IS NULL AND touches IS NULL
                     AND goals IS NULL AND shots_on_target IS NULL AND accurate_passes IS NULL""",
                (sid,),
            )
            n_del = del_res.rowcount or 0
            summary["phantom_pms_deleted"] += n_del
        if n_del:
            _rlog("step6_phantom_season", season_id=sid, deleted=n_del, seconds=round(time.monotonic() - t_s, 1))

    # Step 6: Self-healing agg.* cleanup AFTER core.* commits (runs for BOTH newly merged & any prior merged_into rows,
    # even when pairs_found == 0, so crashed retries or concurrent arrival_grades writes are always purged; zero downtime).
    agg_target = calc_conn or conn
    has_agg_schema = agg_target.execute(
        "SELECT has_schema_privilege(current_user, 'agg', 'USAGE')"
    ).fetchone()[0]
    can_del_agg = bool(has_agg_schema) and agg_target.execute(
        "SELECT has_table_privilege(current_user, 'agg.player_match_grades', 'DELETE')"
    ).fetchone()[0]
    agg_cleanup_ids = sorted(set(dup_ids_all) | set(merged_existing_ids))
    if agg_cleanup_ids and can_del_agg:
        t_s = time.monotonic()
        with agg_target.transaction():
            stale_arrival_mids = agg_target.execute(
                """SELECT DISTINCT season_id, match_id
                   FROM agg.player_match_grades
                   WHERE season_id >= 2025 AND player_id = ANY(%s)""",
                (agg_cleanup_ids,),
            ).fetchall()
            for schema, tbl, col in agg_fks:
                res = agg_target.execute(
                    sql.SQL("DELETE FROM {}.{} WHERE {} = ANY(%s)").format(
                        sql.Identifier(schema), sql.Identifier(tbl), sql.Identifier(col)
                    ),
                    (agg_cleanup_ids,),
                )
                summary["agg_rows_deleted"] += res.rowcount or 0
            # Clear arrival grade watermarks for affected recent matches so worker re-grades canonical players cleanly
            recent_mids = sorted(
                {(s, m) for s, m, _ in touched_matches if s >= 2025}
                | {(int(s), int(m)) for s, m in stale_arrival_mids}
            )
            if recent_mids:
                agg_target.execute(
                    """DELETE FROM agg.match_grade_arrivals
                       WHERE (season_id, match_id) IN (SELECT * FROM unnest(%s::smallint[], %s::integer[]))""",
                    ([x[0] for x in recent_mids], [x[1] for x in recent_mids]),
                )
        _rlog("step7_agg_done", deleted=summary["agg_rows_deleted"], seconds=round(time.monotonic() - t_s, 1))

    # Step 7: Bump resource versions and dirty scopes so API caches invalidate and worker recalculates affected editions
    with conn.transaction():
        dirty_editions = sorted({ed for s, _, ed in touched_matches if ed and s >= 2025})
        dirty_mids = sorted({m for s, m, _ in touched_matches if s >= 2025})
        ver_kinds = ["home"] + (["competition_season"] * len(dirty_editions)) + (["match"] * len(dirty_mids)) + (["player"] * len(canon_ids_all))
        ver_ids = [1] + dirty_editions + dirty_mids + sorted(set(canon_ids_all))
        if ver_ids:
            conn.execute(
                """INSERT INTO ops.resource_versions(resource_kind, resource_id)
                   SELECT k::ops.resource_kind, i FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                   ON CONFLICT (resource_kind, resource_id) DO UPDATE
                   SET version = ops.resource_versions.version + 1, updated_at = now()""",
                (ver_kinds, ver_ids),
            )
        if dirty_editions:
            conn.execute(
                """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
                   SELECT 'competition_season'::ops.scope_kind, NULL::integer, NULL::integer, e FROM unnest(%s::integer[]) AS e
                   ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
                   SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
                (dirty_editions,),
            )

    return summary


def unmerge_incompatible_merges(
    conn,
    *,
    since: str = "2026-11-30T10:00:00Z",
    dry_run: bool = False,
) -> dict:
    """Safely unmerge rows with incompatible names or conflicting birth_date merged after `since` (shirt_number=0 / Step 2.6 false positives)."""
    rows = conn.execute(
        """SELECT dp.id, dp.name, dp.birth_date, cp.id, cp.name, cp.birth_date
           FROM core.players dp
           JOIN core.players cp ON cp.id = dp.merged_into
           WHERE dp.merged_into IS NOT NULL AND dp.updated_at >= %s::timestamptz
           ORDER BY dp.id""",
        (since,),
    ).fetchall()
    bad = [
        (dp_id, dp_name, cp_id, cp_name)
        for dp_id, dp_name, dp_dob, cp_id, cp_name, cp_dob in rows
        if (not _player_names_compatible(dp_name or "", cp_name or "", same_shirt=False))
        or (dp_dob is not None and cp_dob is not None and dp_dob != cp_dob)
    ]
    summary = {
        "since": since,
        "checked": len(rows),
        "found": len(bad),
        "unmerged": 0,
        "opta_links_reset": 0,
        "sample_pairs": [
            {"dup_id": dp_id, "dup_name": dp_name, "canon_id": cp_id, "canon_name": cp_name}
            for dp_id, dp_name, cp_id, cp_name in bad[:30]
        ],
    }
    if dry_run or not bad:
        return summary

    bad_dup_ids = [r[0] for r in bad]
    bad_canon_ids = sorted({r[2] for r in bad})
    bad_aliases = [(r[2], r[1]) for r in bad if r[1]]
    with conn.transaction():
        with conn.cursor() as cur:
            # 1. Restore merged_into = NULL on falsely merged rows
            cur.execute(
                "UPDATE core.players SET merged_into = NULL, updated_at = now() WHERE id = ANY(%s)",
                (bad_dup_ids,),
            )
            summary["unmerged"] = cur.rowcount or 0
            # 2. Remove erroneous opta source_spelling aliases added onto canon_pid
            if bad_aliases:
                cur.execute(
                    """DELETE FROM core.entity_names e
                       WHERE e.entity_type = 'player' AND e.kind = 'source_spelling' AND e.source = 'opta'
                         AND (e.entity_id, e.name) IN (SELECT * FROM unnest(%s::integer[], %s::text[]))""",
                    ([x[0] for x in bad_aliases], [x[1] for x in bad_aliases]),
                )
            # 3. Detach overwritten opta provider_id on affected canon_pids so next sync re-links both cleanly
            cur.execute(
                """DELETE FROM core.provider_ids
                   WHERE entity_type = 'player' AND provider = 'opta' AND entity_id = ANY(%s)""",
                (bad_canon_ids,),
            )
            summary["opta_links_reset"] = cur.rowcount or 0
    return summary
