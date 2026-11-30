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


_GENERIC_CLUB_FORMS = frozenset({"fc", "fk", "cf"})


def _name_keys(name: str) -> tuple[set[str], str, frozenset[str]]:
    """Return (expanded normalized name keys including aliases, club_core, club_forms)."""
    norm = normalize(name)
    keys = {norm} if norm else set()
    if norm in _ALIAS_GROUPS:
        keys.update(_ALIAS_GROUPS[norm])
    core, forms = club_parts(name)
    # Never expand core-only aliases when a club carries a distinguishing non-generic prefix/form
    # (e.g. "SC Wolves" must NOT alias into "Wolverhampton Wanderers", nor "AFC Liverpool" into "Liverpool FC").
    if core in _ALIAS_GROUPS and (not forms or forms <= _GENERIC_CLUB_FORMS):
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
    """Map every Opta competition code to a single core.competitions.id (PN-41: deterministic ranking, zero duplicates)."""
    # Load ALL Opta competition mappings (including non-current aliases like Saudi_League alongside Saudi_Pro_League)
    linked: dict[str, int] = {}
    used_comp_ids: set[int] = set()
    for pkey, eid, is_cur in conn.execute(
        "SELECT provider_key, entity_id, is_current FROM core.provider_ids WHERE entity_type='competition' AND provider='opta' ORDER BY is_current DESC"
    ).fetchall():
        linked.setdefault(pkey, eid)
        if is_cur:
            used_comp_ids.add(eid)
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
    pitch_comp_ids = {
        r[0]
        for r in conn.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type='competition' AND provider='pitchapi' AND is_current"
        )
    }
    comp_match_counts: Counter = Counter()
    for cid, cnt in conn.execute(
        """SELECT cs.competition_id, count(*)::int
           FROM core.matches m
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
           WHERE m.season_id >= 2021
           GROUP BY 1"""
    ):
        comp_match_counts[cid] = cnt

    comp_index = []
    for cid, cname, ccountry, ckind in existing:
        names = {normalize(cname)} | extra_names.get(cid, set())
        comp_index.append((cid, cname, names, ccountry, ckind))

    for code in missing:
        name, country, kind, tier, cal_year, _is_nat, aliases = competition_meta(code)
        target_names = {normalize(name), normalize(code.replace("_", " "))} | {normalize(a) for a in aliases}
        target_womens = bool(_WOMENS_COMP_RE.search(code) or _WOMENS_COMP_RE.search(name))
        target_youth = bool(_YOUTH_RESERVE_RE.search(name))
        unused_hits = []
        alias_hits = []
        for cid, cname, names, ccountry, ckind in comp_index:
            if not (target_names & names):
                continue
            if kind and ckind and ckind != kind:
                continue
            if target_womens != bool(_WOMENS_COMP_RE.search(cname or "") or _WOMENS_NAME_RE.search(cname or "")):
                continue
            if target_youth != _is_youth_name(cname):
                continue
            if country and ccountry and country != ccountry:
                continue
            if not country and kind in ("cup", "international") and ccountry and not ccountry.startswith("INT") and ccountry not in ("EUR", "WLD"):
                continue
            exact_country = 1 if (country and ccountry == country) or (not country and (ccountry is None or ccountry.startswith("INT"))) else 0
            score = (
                exact_country,
                1 if cid in pitch_comp_ids else 0,
                comp_match_counts.get(cid, 0),
                -cid,
                cid,
            )
            if cid in used_comp_ids:
                # Allow an alias Opta code (e.g. Saudi_League alongside Saudi_Pro_League) to attach as non-current
                # instead of spawning a duplicate competition row.
                if exact_country == 1:
                    alias_hits.append(score)
            else:
                unused_hits.append(score)
        is_current_link = True
        if unused_hits:
            unused_hits.sort(reverse=True)
            cid = unused_hits[0][4]
        elif alias_hits:
            alias_hits.sort(reverse=True)
            cid = alias_hits[0][4]
            is_current_link = False
        else:
            ensure_country(conn, country, country_cache)
            cid = conn.execute(
                """INSERT INTO core.competitions(name, country_code, kind, tier, calendar_year)
                   VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                (name, country, kind, tier, cal_year),
            ).fetchone()[0]
            comp_index.append((cid, name, target_names, country, kind))
        conn.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
               VALUES ('competition', 'opta', %s, %s, %s) ON CONFLICT DO NOTHING""",
            (code, cid, is_current_link),
        )
        linked[code] = cid
        if is_current_link:
            used_comp_ids.add(cid)
    return linked


def reconcile_teams(conn, fixtures: list[dict], country_cache: set[str], *, dry_run: bool = False) -> tuple[dict[str, int], dict]:
    """Reconcile all Opta team IDs in `fixtures` against core.teams (PN-35, PN-42: schedule-first & anti-hijack)."""
    apply_resolved_reviews(conn, "opta")

    linked = dict(
        conn.execute(
            """SELECT p.provider_key, coalesce(t.merged_into, p.entity_id)
               FROM core.provider_ids p
               LEFT JOIN core.teams t ON t.id = p.entity_id
               WHERE p.entity_type='team' AND p.provider='opta' AND p.is_current"""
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

    # Load existing Vega matches (season >= 2021) following merged_into for schedule corroboration,
    # plus active PitchAPI bindings and D1-D3 / continental team history for PN-35/PN-42 rules.
    vega_matches_by_day: dict[date, list[tuple[int, int, int | None, int | None]]] = defaultdict(list)
    for mday, htid, atid, hs, as_ in conn.execute(
        """SELECT m.match_date,
                  coalesce(th.merged_into, m.home_team_id),
                  coalesce(ta.merged_into, m.away_team_id),
                  m.home_score, m.away_score
           FROM core.matches m
           LEFT JOIN core.teams th ON th.id = m.home_team_id
           LEFT JOIN core.teams ta ON ta.id = m.away_team_id
           WHERE m.season_id >= 2021 AND m.match_date IS NOT NULL"""
    ):
        if htid and atid:
            vega_matches_by_day[mday].append((htid, atid, hs, as_))

    pitch_bound = {
        r[0]
        for r in conn.execute(
            """SELECT coalesce(t.merged_into, p.entity_id)
               FROM core.provider_ids p
               LEFT JOIN core.teams t ON t.id = p.entity_id
               WHERE p.entity_type='team' AND p.provider='pitchapi' AND p.is_current"""
        )
    }
    tier3_team_ids = {
        r[0]
        for r in conn.execute(
            """SELECT DISTINCT tid FROM (
                 SELECT coalesce(th.merged_into, m.home_team_id) AS tid FROM core.matches m
                 LEFT JOIN core.teams th ON th.id = m.home_team_id
                 JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                 JOIN core.competitions c ON c.id = cs.competition_id
                 WHERE m.season_id >= 2021 AND m.home_team_id IS NOT NULL
                   AND (
                     (coalesce(c.kind::text, 'league') <> 'cup' AND coalesce(c.tier, 99) <= 3)
                     OR c.country_code IS NULL
                     OR EXISTS (
                       SELECT 1 FROM core.provider_ids pc
                       WHERE pc.entity_type = 'competition' AND pc.provider = 'pitchapi' AND pc.entity_id = c.id AND pc.is_current
                     )
                   )
                 UNION
                 SELECT coalesce(ta.merged_into, m.away_team_id) AS tid FROM core.matches m
                 LEFT JOIN core.teams ta ON ta.id = m.away_team_id
                 JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                 JOIN core.competitions c ON c.id = cs.competition_id
                 WHERE m.season_id >= 2021 AND m.away_team_id IS NOT NULL
                   AND (
                     (coalesce(c.kind::text, 'league') <> 'cup' AND coalesce(c.tier, 99) <= 3)
                     OR c.country_code IS NULL
                     OR EXISTS (
                       SELECT 1 FROM core.provider_ids pc
                       WHERE pc.entity_type = 'competition' AND pc.provider = 'pitchapi' AND pc.entity_id = c.id AND pc.is_current
                     )
                   )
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
        exclude_tier3: bool = False,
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
            if exclude_tier3 and tid in tier3_team_ids:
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
            for delta in (0, -1, 1, -2, 2):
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

    def _commit_team_link(opta_tid: str, chosen: int, canonical_name: str, *, allow_rename: bool = True):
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
            if allow_rename and old_name and old_name != canonical_name:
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

    # Precompute traits & competition priority for every unlinked Opta team (PN-42)
    traits: dict[str, dict] = {}
    for opta_tid in unlinked:
        canonical_name = team_names[opta_tid].most_common(1)[0][0]
        comps = team_comps[opta_tid]
        country, is_nat = _infer_team_traits(opta_tid, canonical_name)
        is_youth = _is_youth_name(canonical_name)
        min_tier = min((competition_meta(c)[3] or 99) for c in comps) if comps else 99
        traits[opta_tid] = {
            "name": canonical_name,
            "comps": comps,
            "country": country,
            "is_nat": is_nat,
            "is_youth": is_youth,
            "is_top10_youth": _is_top10_tier3_youth(canonical_name, country),
            "womens_only": _is_womens_only(comps),
            "non_euro_comp": _is_non_euro_comp(comps),
            "cup_only": _is_domestic_cup_only(comps),
            "min_tier": min_tier,
            "n_matches": len(team_schedule[opta_tid]),
        }

    # Phase A (PN-42): Iterative schedule-corroborated pass FIRST in descending vote order.
    # Amateur cup clubs (0 schedule votes) can NEVER hijack D1-D3 clubs with corroborated matches.
    remaining = list(unlinked)
    for _pass in range(3):
        scored_links: list[tuple[int, bool, int, int, str, int]] = []
        for opta_tid in remaining:
            tr = traits[opta_tid]
            votes = _schedule_votes(
                opta_tid, tr["is_nat"],
                is_youth=tr["is_youth"], womens_only=tr["womens_only"], non_euro_comp=tr["non_euro_comp"],
            )
            if not votes:
                continue
            top_votes = votes.most_common(2)
            best_tid, best_cnt = top_votes[0]
            second_cnt = top_votes[1][1] if len(top_votes) > 1 else 0
            if best_cnt <= second_cnt:
                continue
            if best_cnt < 2:
                cands = _name_candidates(
                    tr["name"], tr["country"], tr["is_nat"],
                    is_youth=tr["is_youth"], womens_only=tr["womens_only"], non_euro_comp=tr["non_euro_comp"],
                )
                if best_tid not in cands:
                    continue
            scored_links.append((-best_cnt, tr["cup_only"], tr["min_tier"], -tr["n_matches"], opta_tid, best_tid))
        if not scored_links:
            break
        scored_links.sort()
        linked_this_pass: set[str] = set()
        for _neg_cnt, _cup, _tier, _neg_m, opta_tid, best_tid in scored_links:
            if best_tid in used_vega_ids:
                continue
            _commit_team_link(opta_tid, best_tid, traits[opta_tid]["name"], allow_rename=True)
            linked_this_pass.add(opta_tid)
        if not linked_this_pass:
            break
        remaining = [t for t in remaining if t not in linked_this_pass]

    # Phase B (PN-42): Priority name / tier resolution for remaining unlinked teams (league/high-tier before cup-only).
    remaining.sort(key=lambda tid: (traits[tid]["cup_only"], traits[tid]["min_tier"], -traits[tid]["n_matches"], tid))
    for opta_tid in remaining:
        tr = traits[opta_tid]
        canonical_name = tr["name"]
        comps = tr["comps"]
        country = tr["country"]
        is_nat = tr["is_nat"]
        is_youth = tr["is_youth"]
        is_top10_youth = tr["is_top10_youth"]
        womens_only = tr["womens_only"]
        non_euro_comp = tr["non_euro_comp"]
        cup_only = tr["cup_only"]

        votes = _schedule_votes(
            opta_tid, is_nat,
            is_youth=is_youth, womens_only=womens_only, non_euro_comp=non_euro_comp,
        )
        low_div_or_cup = cup_only or tr["min_tier"] > 3
        cands = _name_candidates(
            canonical_name, country, is_nat,
            is_youth=is_youth, womens_only=womens_only, non_euro_comp=non_euro_comp,
        )
        # PN-42 anti-hijack guard (per-candidate!): a cup_only or D4+ club with 0 schedule votes for `tid`
        # can NEVER match a tier <= 3 club `tid` by name alone, even if it has votes for some other team.
        if low_div_or_cup:
            cands = {tid for tid in cands if not (tid in tier3_team_ids and votes.get(tid, 0) == 0)}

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
            if len(active_tier3) == 1 and not (low_div_or_cup and votes.get(active_tier3[0], 0) == 0):
                chosen = active_tier3[0]

        if chosen is not None:
            allow_rename = not (low_div_or_cup and votes.get(chosen, 0) == 0 and chosen in pitch_bound)
            _commit_team_link(opta_tid, chosen, canonical_name, allow_rename=allow_rename)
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
    """Reconcile eligible Opta fixtures into core.matches using bulk reads & two-pass tiered windows (PN-43)."""
    # Preload merged team redirects (PN-43)
    team_merged = dict(
        conn.execute("SELECT id, merged_into FROM core.teams WHERE merged_into IS NOT NULL").fetchall()
    )

    def _canon_team(tid: int | None) -> int | None:
        seen = set()
        while tid is not None and tid in team_merged and tid not in seen:
            seen.add(tid)
            tid = team_merged[tid]
        return tid

    # Preload existing Opta-linked matches in ONE query (including home/away team IDs for orientation normalization!)
    linked: dict[str, tuple[int, int]] = {}
    existing_rows: dict[int, tuple] = {}
    for (
        pkey, mid, sid, status, mday, hs, as_, hs_ht, as_ht, vid, rid, att, src, ed_id, htid, atid
    ) in conn.execute(
        """SELECT p.provider_key, m.id, m.season_id, m.status::text, m.match_date,
                  m.home_score, m.away_score, m.home_score_ht, m.away_score_ht,
                  m.venue_id, m.referee_id, m.attendance, m.source::text, m.competition_season_id,
                  m.home_team_id, m.away_team_id
           FROM core.provider_ids p
           JOIN core.matches m ON m.id = p.entity_id
           WHERE p.entity_type='match' AND p.provider='opta' AND p.is_current"""
    ):
        linked[pkey] = (mid, sid)
        existing_rows[mid] = (status, mday, hs, as_, hs_ht, as_ht, vid, rid, att, src, ed_id, sid, _canon_team(htid), _canon_team(atid))
    opta_linked_mids: set[int] = {mid for mid, _ in linked.values()}

    # Governed half-time scores (core.match_score_selections, 186): never overwrite selected arbitration cells.
    governed_ht_mids: set[int] = {
        r[0]
        for r in conn.execute("SELECT match_id FROM core.match_score_selections WHERE score_phase = 'half_time'")
    }

    # Preload competition_seasons
    editions = {
        (cid, sid): eid
        for eid, cid, sid in conn.execute("SELECT id, competition_id, season_id FROM core.competition_seasons")
    }

    # Preload all Vega matches (season >= 2021) for O(1) schedule lookup & comparison
    by_teams: dict[tuple[int, int], list[tuple[int, int, int, date | None, int | None, int | None, str]]] = defaultdict(list)
    for (
        mid, sid, htid, atid, mday, hs, as_, status, hs_ht, as_ht, vid, rid, att, src, ed_id
    ) in conn.execute(
        """SELECT id, season_id, home_team_id, away_team_id, match_date, home_score, away_score,
                  status::text, home_score_ht, away_score_ht, venue_id, referee_id, attendance,
                  source::text, competition_season_id
           FROM core.matches WHERE season_id >= 2021"""
    ):
        chtid, catid = _canon_team(htid), _canon_team(atid)
        if chtid and catid:
            by_teams[(chtid, catid)].append((mid, sid, ed_id, mday, hs, as_, status))
        if mid not in existing_rows:
            existing_rows[mid] = (status, mday, hs, as_, hs_ht, as_ht, vid, rid, att, src, ed_id, sid, chtid, catid)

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
    unplayed_statuses = {"not_started", "postponed", "suspended"}

    new_links: list[tuple[str, int]] = []
    updates: list[tuple] = []
    inserts: list[tuple] = []
    insert_opta_keys: list[tuple[str, int, int, int, int, date | None, int | None, int | None, str]] = []
    coverage_pairs: set[tuple[int, int]] = set()
    prov_mids: set[int] = set()
    team_seasons_pairs: set[tuple[int, int]] = set()
    dirty_matches: set[int] = set()
    dirty_editions: set[int] = set()
    dirty_team_editions: set[tuple[int, int]] = set()

    def _scores_ok(hs, as_, em_hs, em_as) -> bool:
        return (
            (hs is None or em_hs is None or hs == em_hs)
            and (as_ is None or em_as is None or as_ == em_as)
        )

    # Prepare deduplicated eligible fixtures first so Tier 1 runs globally before Tiers 2-4 (order-independent!).
    prepared: list[dict] = []
    for fx in fixtures:
        opta_mid = fx["match_id"]
        if opta_mid in seen_opta_mids:
            continue
        seen_opta_mids.add(opta_mid)
        sid = fx["season_id"]
        comp_id = comp_map.get(fx["competition"])
        htid = _canon_team(team_map.get(fx["home_team_id"]))
        atid = _canon_team(team_map.get(fx["away_team_id"]))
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
        prepared.append({
            "fx": fx,
            "opta_mid": opta_mid,
            "sid": sid,
            "ed_id": ed_id,
            "htid": htid,
            "atid": atid,
            "status": _map_status(fx["match_status"]),
            "mday": fx["match_date"],
            "hs": fx["home_score"],
            "as_": fx["away_score"],
            "hs_ht": fx["home_score_ht"],
            "as_ht": fx["away_score_ht"],
            "att": fx["attendance"],
            "vid": _resolve_venue(conn, fx.get("venue_id"), fx.get("venue_name"), fx.get("venue_latitude"), fx.get("venue_longitude"), venue_cache),
            "rid": _resolve_referee(conn, fx.get("referee_id"), fx.get("referee_name"), ref_cache),
        })

    # Pass 1 (Global Tier 1: ±2d same edition, or ±1d cross-edition with exact scores/same day) before Tiers 2-4
    quarantined_opta_mids: set[str] = set()
    for item in prepared:
        opta_mid = item["opta_mid"]
        if opta_mid in linked or not item["mday"]:
            continue
        htid, atid, sid, ed_id = item["htid"], item["atid"], item["sid"], item["ed_id"]
        mday, hs, as_, status = item["mday"], item["hs"], item["as_"], item["status"]
        pool = [c for c in by_teams.get((htid, atid), ()) if c[0] not in opta_linked_mids]
        t1_ed = [
            (mid, m_sid)
            for mid, m_sid, em_ed_id, em_day, em_hs, em_as, _em_st in pool
            if em_ed_id == ed_id and em_day and abs((mday - em_day).days) <= 2 and _scores_ok(hs, as_, em_hs, em_as)
        ]
        cands = t1_ed
        if not cands:
            cands = [
                (mid, m_sid)
                for mid, m_sid, _em_ed_id, em_day, em_hs, em_as, em_st in pool
                if m_sid == sid and em_day and abs((mday - em_day).days) <= 1
                and (
                    (hs is not None and as_ is not None and (em_hs, em_as) == (hs, as_))
                    or (em_day == mday and status in unplayed_statuses and em_st in unplayed_statuses)
                )
            ]
        if len(cands) == 1:
            vega_mid, existing_sid = cands[0]
            new_links.append((opta_mid, vega_mid))
            linked[opta_mid] = (vega_mid, existing_sid)
            opta_linked_mids.add(vega_mid)
            stats["matched_existing"] += 1
        elif len(cands) > 1:
            fx = item["fx"]
            record_review(
                conn, "match", "opta", opta_mid, f"{fx['home_team']} vs {fx['away_team']}",
                [c[0] for c in cands], "AMBIGUOUS_MATCH_CANDIDATES", context=f"date={mday}"
            )
            stats["quarantined_match"] += 1
            quarantined_opta_mids.add(opta_mid)

    # Pass 2 (Tiers 2-4 on remaining unlinked fixtures) + apply updates / inserts
    for item in prepared:
        opta_mid = item["opta_mid"]
        if opta_mid in quarantined_opta_mids:
            continue
        fx = item["fx"]
        sid, ed_id, htid, atid = item["sid"], item["ed_id"], item["htid"], item["atid"]
        status, mday, hs, as_, hs_ht, as_ht, att, vid, rid = (
            item["status"], item["mday"], item["hs"], item["as_"],
            item["hs_ht"], item["as_ht"], item["att"], item["vid"], item["rid"],
        )

        vega_mid = None
        if opta_mid in linked:
            vega_mid, _ = linked[opta_mid]
        elif mday:
            pool = [c for c in by_teams.get((htid, atid), ()) if c[0] not in opta_linked_mids]
            candidates = []
            # Tier 2 (PN-43): same edition, ±14 days with exact matching non-NULL scores
            if hs is not None and as_ is not None:
                candidates = [
                    (mid, m_sid)
                    for mid, m_sid, em_ed_id, em_day, em_hs, em_as, _em_st in pool
                    if em_ed_id == ed_id and em_day and abs((mday - em_day).days) <= 14 and (em_hs, em_as) == (hs, as_)
                ]
            # Tier 3 (PN-43): same edition, ±21 days when BOTH sides are unplayed/postponed (never attach future fixture to finished match!)
            if not candidates and status in unplayed_statuses:
                candidates = [
                    (mid, m_sid)
                    for mid, m_sid, em_ed_id, em_day, em_hs, em_as, em_st in pool
                    if em_ed_id == ed_id and em_day and abs((mday - em_day).days) <= 21
                    and em_st in unplayed_statuses and _scores_ok(hs, as_, em_hs, em_as)
                ]
            # Tier 4 (PN-43): neutral-venue swapped home/away within ±2 days with exact reversed scores
            if not candidates and fx.get("venue_neutral") and hs is not None and as_ is not None:
                for mid, m_sid, em_ed_id, em_day, em_hs, em_as, _em_st in by_teams.get((atid, htid), ()):
                    if mid not in opta_linked_mids and em_ed_id == ed_id and em_day and abs((mday - em_day).days) <= 2 and (em_hs, em_as) == (as_, hs):
                        candidates.append((mid, m_sid))

            if len(candidates) == 1:
                vega_mid, existing_sid = candidates[0]
                new_links.append((opta_mid, vega_mid))
                linked[opta_mid] = (vega_mid, existing_sid)
                opta_linked_mids.add(vega_mid)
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
            # Normalize score orientation whenever the canonical match stores home/away reversed (neutral venue!)
            reversed_orient = (cur[12] == atid and cur[13] == htid)
            eff_hs, eff_as = (as_, hs) if reversed_orient else (hs, as_)
            eff_hs_ht, eff_as_ht = (as_ht, hs_ht) if reversed_orient else (hs_ht, as_ht)
            if vega_mid in governed_ht_mids:
                eff_hs_ht, eff_as_ht = cur[4], cur[5]
            new_vals = (
                status,
                mday or cur[1],
                eff_hs if eff_hs is not None else cur[2],
                eff_as if eff_as is not None else cur[3],
                eff_hs_ht if eff_hs_ht is not None else cur[4],
                eff_as_ht if eff_as_ht is not None else cur[5],
                vid if vid is not None else cur[6],
                rid if rid is not None else cur[7],
                att if att is not None else cur[8],
                "opta",
            )
            if new_vals != cur[:10]:
                updates.append((*new_vals[:9], status, vega_mid))
                existing_rows[vega_mid] = (*new_vals, cur[10], cur[11], cur[12], cur[13])
                stats["updated"] += 1
                dirty_matches.add(vega_mid)
                dirty_editions.add(cur[10])
                dirty_team_editions.add((cur[10], cur[12] or htid))
                dirty_team_editions.add((cur[10], cur[13] or atid))
            coverage_pairs.add((cur[11], vega_mid))
            prov_mids.add(vega_mid)
            team_seasons_pairs.add((cur[12] or htid, cur[10]))
            team_seasons_pairs.add((cur[13] or atid, cur[10]))
        else:
            inserts.append((ed_id, sid, mday, status, htid, atid, hs, as_, hs_ht, as_ht, vid, rid, att, status))
            insert_opta_keys.append((opta_mid, sid, ed_id, htid, atid, mday, hs, as_, status))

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
            for vega_mid, (opta_mid, sid, ed_id, htid, atid, mday, hs, as_, status_val) in zip(new_ids, insert_opta_keys):
                created_links.append((opta_mid, vega_mid))
                linked[opta_mid] = (vega_mid, sid)
                opta_linked_mids.add(vega_mid)
                by_teams[(htid, atid)].append((vega_mid, sid, ed_id, mday, hs, as_, status_val))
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


def _load_fk_refs(conn, target_regclass: str, schema_name: str) -> list[tuple[str, str, str]]:
    """Return (schema, table, column) for every FK in `schema_name` referencing `target_regclass(id)`."""
    return [
        (r[0], r[1], r[2])
        for r in conn.execute(
            """SELECT DISTINCT n.nspname, c.relname, a.attname
               FROM pg_constraint con
               JOIN pg_class c ON c.oid = con.conrelid
               JOIN pg_namespace n ON n.oid = c.relnamespace
               JOIN unnest(con.conkey) WITH ORDINALITY u(attnum, ord) ON true
               JOIN unnest(con.confkey) WITH ORDINALITY f(fattnum, ord) ON f.ord = u.ord
               JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = u.attnum
               JOIN pg_attribute fa ON fa.attrelid = con.confrelid AND fa.attnum = f.fattnum
               WHERE con.contype = 'f'
                 AND con.confrelid = %s::regclass
                 AND con.conparentid = 0
                 AND fa.attname = 'id'
                 AND n.nspname = %s
               ORDER BY 1, 2, 3""",
            (target_regclass, schema_name),
        ).fetchall()
    ]


_PER_MATCH_TEAM_PK_TABLES = (
    ("lineups", ()),
    ("team_match_stats", ("period",)),
    ("team_match_advanced", ()),
    ("team_heatmaps", ()),
    ("pass_network_teams", ()),
)

_PER_MATCH_TEAM_COL_TABLES = (
    "lineup_players",
    "player_match_stats",
    "player_match_advanced",
    "player_match_half_stats",
    "player_physical_match",
    "player_heatmaps",
    "pass_network_nodes",
    "pass_network_edges",
    "match_events",
    "shots",
    "match_actions",
    "opta_lineup_details",
    "opta_player_match_extra",
    "opta_player_xmetrics",
    "opta_shot_aggregates",
    "fbref_player_match_stats",
    "fbref_shots",
    "understat_player_match_stats",
    "understat_shots",
)


def _repoint_team_on_matches(cur, from_tid: int, to_tid: int, matches_by_season: dict[int, list[int]]):
    """Repoint a team across core.matches and all 25 per-match tables using indexed (season_id, match_id) lookups."""
    if not matches_by_season:
        return
    all_mids = [mid for mids in matches_by_season.values() for mid in mids]
    cur.execute(
        "UPDATE core.matches SET home_team_id = %s, updated_at = now() WHERE id = ANY(%s) AND home_team_id = %s",
        (to_tid, all_mids, from_tid),
    )
    cur.execute(
        "UPDATE core.matches SET away_team_id = %s, updated_at = now() WHERE id = ANY(%s) AND away_team_id = %s",
        (to_tid, all_mids, from_tid),
    )
    for sid, mids in sorted(matches_by_season.items()):
        for tbl, extra_pk in _PER_MATCH_TEAM_PK_TABLES:
            extra_cond = sql.SQL("").join(
                sql.SQL(" AND c.{col} = d.{col}").format(col=sql.Identifier(col))
                for col in extra_pk
            )
            cur.execute(
                sql.SQL(
                    """DELETE FROM core.{t} d
                       WHERE d.season_id = %s AND d.match_id = ANY(%s) AND d.team_id = %s
                         AND EXISTS (
                           SELECT 1 FROM core.{t} c
                           WHERE c.season_id = d.season_id AND c.match_id = d.match_id AND c.team_id = %s{extra}
                         )"""
                ).format(t=sql.Identifier(tbl), extra=extra_cond),
                (sid, mids, from_tid, to_tid),
            )
            cur.execute(
                sql.SQL(
                    "UPDATE core.{t} SET team_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND team_id = %s"
                ).format(t=sql.Identifier(tbl)),
                (to_tid, sid, mids, from_tid),
            )
        for tbl in _PER_MATCH_TEAM_COL_TABLES:
            cur.execute(
                sql.SQL(
                    "UPDATE core.{t} SET team_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND team_id = %s"
                ).format(t=sql.Identifier(tbl)),
                (to_tid, sid, mids, from_tid),
            )
        cur.execute(
            "UPDATE core.match_h2h_meetings SET home_team_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND home_team_id = %s",
            (to_tid, sid, mids, from_tid),
        )
        cur.execute(
            "UPDATE core.match_h2h_meetings SET away_team_id = %s WHERE season_id = %s AND match_id = ANY(%s) AND away_team_id = %s",
            (to_tid, sid, mids, from_tid),
        )


def _can_delete_agg(target_conn) -> bool:
    has_agg = target_conn.execute(
        "SELECT has_schema_privilege(current_user, 'agg', 'USAGE')"
    ).fetchone()[0]
    if not has_agg:
        return False
    for tbl in ("agg.editions", "agg.league_levels", "agg.team_elo", "agg.match_grade_arrivals"):
        if not target_conn.execute("SELECT to_regclass(%s) IS NOT NULL", (tbl,)).fetchone()[0]:
            continue
        if not target_conn.execute("SELECT has_table_privilege(current_user, %s, 'DELETE')", (tbl,)).fetchone()[0]:
            return False
    return True


def _rebind_provider_ids(cur, entity_type: str, dup_id: int, canon_id: int):
    """Move all provider keys from dup_id -> canon_id while preserving historical is_current=false keys."""
    cur.execute(
        """WITH moved AS (
             SELECT p.provider, p.provider_key, p.is_current,
                    row_number() OVER (PARTITION BY p.provider ORDER BY p.is_current DESC, p.provider_key) AS rn
             FROM core.provider_ids p
             WHERE p.entity_type = %s AND p.entity_id = %s
           )
           UPDATE core.provider_ids p
           SET entity_id = %s,
               is_current = (
                 moved.is_current
                 AND moved.rn = 1
                 AND NOT EXISTS (
                   SELECT 1 FROM core.provider_ids c
                   WHERE c.entity_type = %s AND c.entity_id = %s
                     AND c.provider = moved.provider AND c.is_current
                 )
               ),
               updated_at = now()
           FROM moved
           WHERE p.entity_type = %s AND p.provider = moved.provider AND p.provider_key = moved.provider_key""",
        (entity_type, dup_id, canon_id, entity_type, canon_id, entity_type),
    )


def repair_duplicate_entities(conn, *, calc_conn=None, dry_run: bool = False) -> dict:
    """Exhaustive 3-stage top-down repair of duplicate competitions, hijacked/duplicate clubs, and duplicate matches (PN-45)."""
    def _rlog(step: str, **kw):
        print(json.dumps({"event": "repair_entities_progress", "step": step, **kw}, default=str), file=sys.stderr, flush=True)

    agg_target = calc_conn or conn
    can_del_agg = _can_delete_agg(agg_target)
    if not dry_run and not can_del_agg:
        raise RuntimeError("CALC_CONN_REQUIRED_FOR_AGG_CLEANUP: pass --calc-database-url / V2_CALC_DATABASE_URL before modifying entities")

    summary = {
        "dry_run": dry_run,
        "competitions_found": 0,
        "competitions_merged": 0,
        "teams_found": 0,
        "teams_hijacked_found": 0,
        "teams_merged": 0,
        "teams_unhijacked": 0,
        "teams_amateur_isolated": 0,
        "matches_found": 0,
        "matches_merged": 0,
        "agg_rows_deleted": 0,
        "unmatched_close_pairs_count": 0,
        "sample_competitions": [],
        "sample_teams": [],
        "sample_matches": [],
        "unmatched_close_pairs_sample": [],
    }

    # =========================================================================
    # STAGE 1: DUPLICATE COMPETITIONS (Opta-only l_v* -> canonical PitchAPI l_*)
    # =========================================================================
    protected_cids = {
        r[0]
        for r in conn.execute("SELECT DISTINCT competition_id FROM core.family_artwork_qualifications")
    } | {
        r[0]
        for r in conn.execute(
            """SELECT DISTINCT cs.competition_id
               FROM core.edition_artwork_provenance eap
               JOIN core.competition_seasons cs ON cs.id = eap.competition_season_id"""
        )
    }
    comp_rows = conn.execute(
        "SELECT id, name, country_code, kind::text FROM core.competitions ORDER BY id"
    ).fetchall()
    comp_meta_by_id = {cid: (name, country, kind) for cid, name, country, kind in comp_rows}
    comp_names_by_id: dict[int, set[str]] = {cid: {normalize(name)} for cid, name, _cc, _k in comp_rows}
    for cid, ename in conn.execute("SELECT entity_id, name FROM core.entity_names WHERE entity_type='competition'"):
        if cid in comp_names_by_id:
            comp_names_by_id[cid].add(normalize(ename))

    comp_pitch_keys: dict[int, str] = dict(
        conn.execute(
            "SELECT entity_id, provider_key FROM core.provider_ids WHERE entity_type='competition' AND provider='pitchapi' AND is_current"
        ).fetchall()
    )
    comp_opta_keys: dict[int, list[str]] = defaultdict(list)
    for cid, pkey in conn.execute(
        "SELECT entity_id, provider_key FROM core.provider_ids WHERE entity_type='competition' AND provider='opta' AND is_current"
    ):
        comp_opta_keys[cid].append(pkey)

    comp_match_counts: Counter = Counter()
    for cid, cnt in conn.execute(
        """SELECT cs.competition_id, count(*)::int
           FROM core.matches m
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
           WHERE m.season_id >= 2021
           GROUP BY 1"""
    ):
        comp_match_counts[cid] = cnt

    comp_merge_pairs: list[tuple[int, int]] = []
    claimed_canon_comps: set[int] = set()
    for dup_cid, (dname, dcountry, dkind) in sorted(comp_meta_by_id.items()):
        if dup_cid in comp_pitch_keys or dup_cid not in comp_opta_keys or dup_cid in protected_cids:
            continue
        d_target = set(comp_names_by_id[dup_cid])
        eff_dcountry = dcountry
        d_womens = bool(_WOMENS_COMP_RE.search(dname or "") or _WOMENS_NAME_RE.search(dname or ""))
        d_youth = _is_youth_name(dname)
        for ocode in comp_opta_keys[dup_cid]:
            m_name, m_cc, _m_kind, _m_tier, _m_cal, _m_nat, m_aliases = competition_meta(ocode)
            if not eff_dcountry and m_cc:
                eff_dcountry = m_cc
            d_target.add(normalize(m_name))
            d_target.add(normalize(ocode.replace("_", " ")))
            for al in m_aliases:
                d_target.add(normalize(al))
        hits = []
        for canon_cid, (cname, ccountry, ckind) in comp_meta_by_id.items():
            if canon_cid == dup_cid or canon_cid not in comp_pitch_keys or canon_cid in claimed_canon_comps:
                continue
            # PitchAPI competitions frequently have kind IS NULL (backend/vega/actions.py:21);
            # only reject an explicit kind mismatch, or a league matching a cup-named competition.
            if dkind and ckind and dkind != ckind:
                continue
            if dkind == "league" and ckind is None and _is_domestic_cup_comp(cname or ""):
                continue
            if d_womens != bool(_WOMENS_COMP_RE.search(cname or "") or _WOMENS_NAME_RE.search(cname or "")):
                continue
            if d_youth != _is_youth_name(cname):
                continue
            if not (d_target & comp_names_by_id[canon_cid]):
                continue
            if eff_dcountry:
                if ccountry != eff_dcountry:
                    continue
            else:
                if ccountry and not ccountry.startswith("INT") and ccountry not in ("EUR", "WLD"):
                    continue
            exact_cc = 1 if (eff_dcountry and ccountry == eff_dcountry) or (not eff_dcountry and (ccountry is None or ccountry.startswith("INT"))) else 0
            hits.append((exact_cc, comp_match_counts.get(canon_cid, 0), -canon_cid, canon_cid))
        if not hits:
            continue
        hits.sort(reverse=True)
        # Skip if genuinely ambiguous between two active PitchAPI competitions in the same country & kind
        active_hits = [h for h in hits if h[1] > 0]
        if len(active_hits) > 1 and active_hits[0][0] == active_hits[1][0]:
            continue
        canon_cid = hits[0][3]
        comp_merge_pairs.append((dup_cid, canon_cid))
        claimed_canon_comps.add(canon_cid)
        summary["sample_competitions"].append({
            "dup_cid": dup_cid,
            "dup_name": dname,
            "dup_opta_keys": comp_opta_keys[dup_cid],
            "dup_country": dcountry,
            "dup_matches": comp_match_counts.get(dup_cid, 0),
            "canon_cid": canon_cid,
            "canon_key": comp_pitch_keys.get(canon_cid),
            "canon_name": comp_meta_by_id[canon_cid][0],
            "canon_matches": comp_match_counts.get(canon_cid, 0),
        })

    summary["competitions_found"] = len(comp_merge_pairs)

    # Build virtual cs_map for dry-run Stage 3 simulation; apply Stage 1 for real when not dry_run
    virtual_cs_map: dict[int, int] = {}
    if comp_merge_pairs:
        cs_by_comp_season = {
            (cid, sid): cs_id
            for cs_id, cid, sid in conn.execute("SELECT id, competition_id, season_id FROM core.competition_seasons")
        }
        for dup_cid, canon_cid in comp_merge_pairs:
            for (c_id, sid), dup_cs_id in list(cs_by_comp_season.items()):
                if c_id == dup_cid and (canon_cid, sid) in cs_by_comp_season:
                    virtual_cs_map[dup_cs_id] = cs_by_comp_season[(canon_cid, sid)]

    touched_editions: set[int] = set()
    touched_teams: set[int] = set()
    touched_matches: set[int] = set()

    if not dry_run and comp_merge_pairs:
        t_s = time.monotonic()
        dup_cids = [d for d, _ in comp_merge_pairs]
        dup_cs_all: list[int] = []
        agg_comp_fks = _load_fk_refs(conn, "core.competitions", "agg")
        agg_cs_fks = _load_fk_refs(conn, "core.competition_seasons", "agg")

        # Beat 1 (core + ops): move facts off dup competitions/editions (KEEP provider_ids until Beat 3 so retries stay resumable!)
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '10s'")
                for dup_cid, canon_cid in comp_merge_pairs:
                    dup_editions = cur.execute(
                        "SELECT id, season_id, native_label FROM core.competition_seasons WHERE competition_id = %s ORDER BY season_id",
                        (dup_cid,),
                    ).fetchall()
                    for dup_cs_id, sid, native_label in dup_editions:
                        dup_cs_all.append(dup_cs_id)
                        canon_cs_id = cur.execute(
                            """INSERT INTO core.competition_seasons(competition_id, season_id, native_label)
                               VALUES (%s, %s, %s)
                               ON CONFLICT (competition_id, season_id) DO UPDATE
                               SET native_label = coalesce(core.competition_seasons.native_label, EXCLUDED.native_label)
                               RETURNING id""",
                            (canon_cid, sid, native_label),
                        ).fetchone()[0]
                        if sid >= 2025:
                            touched_editions.add(canon_cs_id)

                        # Merge core.rounds
                        dup_rounds = cur.execute(
                            "SELECT id, name FROM core.rounds WHERE competition_season_id = %s",
                            (dup_cs_id,),
                        ).fetchall()
                        for dup_rid, rname in dup_rounds:
                            canon_r = cur.execute(
                                "SELECT id FROM core.rounds WHERE competition_season_id = %s AND name = %s",
                                (canon_cs_id, rname),
                            ).fetchone()
                            if canon_r:
                                cur.execute(
                                    "UPDATE core.matches SET round_id = %s, updated_at = now() WHERE round_id = %s",
                                    (canon_r[0], dup_rid),
                                )
                                cur.execute("DELETE FROM core.rounds WHERE id = %s", (dup_rid,))
                            else:
                                cur.execute(
                                    "UPDATE core.rounds SET competition_season_id = %s WHERE id = %s",
                                    (canon_cs_id, dup_rid),
                                )

                        # Move core.matches onto canonical edition
                        cur.execute(
                            "UPDATE core.matches SET competition_season_id = %s, updated_at = now() WHERE competition_season_id = %s",
                            (canon_cs_id, dup_cs_id),
                        )

                        # Move core.team_seasons
                        cur.execute(
                            """INSERT INTO core.team_seasons(team_id, competition_season_id)
                               SELECT team_id, %s FROM core.team_seasons WHERE competition_season_id = %s
                               ON CONFLICT DO NOTHING""",
                            (canon_cs_id, dup_cs_id),
                        )
                        cur.execute("DELETE FROM core.team_seasons WHERE competition_season_id = %s", (dup_cs_id,))

                        # Move core.standings_official
                        cur.execute(
                            """DELETE FROM core.standings_official d
                               WHERE d.competition_season_id = %s
                                 AND EXISTS (
                                   SELECT 1 FROM core.standings_official c
                                   WHERE c.competition_season_id = %s
                                     AND c.stage IS NOT DISTINCT FROM d.stage
                                     AND c.group_name IS NOT DISTINCT FROM d.group_name
                                     AND c.team_id = d.team_id
                                     AND c.source = d.source
                                 )""",
                            (dup_cs_id, canon_cs_id),
                        )
                        cur.execute(
                            "UPDATE core.standings_official SET competition_season_id = %s WHERE competition_season_id = %s",
                            (canon_cs_id, dup_cs_id),
                        )

                        # Move core.competition_zones
                        cur.execute(
                            """DELETE FROM core.competition_zones d
                               WHERE d.competition_season_id = %s
                                 AND EXISTS (
                                   SELECT 1 FROM core.competition_zones c
                                   WHERE c.competition_season_id = %s AND c.zone = d.zone
                                 )""",
                            (dup_cs_id, canon_cs_id),
                        )
                        cur.execute(
                            "UPDATE core.competition_zones SET competition_season_id = %s WHERE competition_season_id = %s",
                            (canon_cs_id, dup_cs_id),
                        )

                        # Clean ops tables referencing dup_cs_id
                        for ops_tbl in ("collection_progress", "dirty_scopes", "dirty_editions", "fetch_jobs"):
                            cur.execute(
                                sql.SQL("DELETE FROM ops.{} WHERE competition_season_id = %s").format(sql.Identifier(ops_tbl)),
                                (dup_cs_id,),
                            )

                    # Copy entity_names & repoint remaining core competition_id tables
                    cur.execute(
                        """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                           SELECT 'competition', %s, name, normalized, kind, source
                           FROM core.entity_names WHERE entity_type = 'competition' AND entity_id = %s
                           ON CONFLICT DO NOTHING""",
                        (canon_cid, dup_cid),
                    )
                    cur.execute(
                        "DELETE FROM core.entity_names WHERE entity_type = 'competition' AND entity_id = %s",
                        (dup_cid,),
                    )
                    cur.execute(
                        """DELETE FROM core.league_player_seasons d
                           WHERE d.competition_id = %s
                             AND EXISTS (
                               SELECT 1 FROM core.league_player_seasons c
                               WHERE c.competition_id = %s AND c.season_id = d.season_id
                                 AND c.player_key = d.player_key AND c.club_key = d.club_key
                             )""",
                        (dup_cid, canon_cid),
                    )
                    cur.execute(
                        "UPDATE core.league_player_seasons SET competition_id = %s WHERE competition_id = %s",
                        (canon_cid, dup_cid),
                    )
                    cur.execute(
                        """DELETE FROM core.player_honours d
                           WHERE d.competition_id = %s
                             AND EXISTS (
                               SELECT 1 FROM core.player_honours c
                               WHERE c.player_id = d.player_id AND c.competition_id = %s
                                 AND c.season_id = d.season_id AND c.honour = d.honour
                             )""",
                        (dup_cid, canon_cid),
                    )
                    cur.execute(
                        "UPDATE core.player_honours SET competition_id = %s WHERE competition_id = %s",
                        (canon_cid, dup_cid),
                    )
                    cur.execute(
                        "UPDATE core.player_suspensions SET competition_id = %s WHERE competition_id = %s",
                        (canon_cid, dup_cid),
                    )

        # Beat 2 (agg): purge all agg.* rows referencing dup editions & dup competitions BEFORE deleting parents
        if dup_cs_all or dup_cids:
            with agg_target.transaction():
                if dup_cs_all:
                    for schema, tbl, col in agg_cs_fks:
                        res = agg_target.execute(
                            sql.SQL("DELETE FROM {}.{} WHERE {} = ANY(%s)").format(
                                sql.Identifier(schema), sql.Identifier(tbl), sql.Identifier(col)
                            ),
                            (dup_cs_all,),
                        )
                        summary["agg_rows_deleted"] += res.rowcount or 0
                if dup_cids:
                    for schema, tbl, col in agg_comp_fks:
                        res = agg_target.execute(
                            sql.SQL("DELETE FROM {}.{} WHERE {} = ANY(%s)").format(
                                sql.Identifier(schema), sql.Identifier(tbl), sql.Identifier(col)
                            ),
                            (dup_cids,),
                        )
                        summary["agg_rows_deleted"] += res.rowcount or 0

        # Beat 3 (core): atomically rebind provider_ids (preserving historical keys) AND delete dead editions/competitions
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '10s'")
                for dup_cid, canon_cid in comp_merge_pairs:
                    _rebind_provider_ids(cur, "competition", dup_cid, canon_cid)
                if dup_cs_all:
                    cur.execute("DELETE FROM core.competition_seasons WHERE id = ANY(%s)", (dup_cs_all,))
                del_c = cur.execute("DELETE FROM core.competitions WHERE id = ANY(%s)", (dup_cids,))
                summary["competitions_merged"] = del_c.rowcount or 0
        _rlog("stage1_competitions_done", merged=summary["competitions_merged"], seconds=round(time.monotonic() - t_s, 1))

    # =========================================================================
    # STAGE 2: HIJACKED & DUPLICATE CLUBS (t_v* -> canonical PitchAPI t_*)
    # =========================================================================
    active_teams = {}
    for tid, name, country, is_nat in conn.execute(
        "SELECT id, name, country_code, coalesce(is_national, false) FROM core.teams WHERE merged_into IS NULL"
    ):
        active_teams[tid] = {
            "name": name,
            "country": country,
            "is_national": is_nat,
            "all_names": {name} if name else set(),
            "pitch_spelling": None,
        }
    for tid, ename, ekind, esrc in conn.execute(
        "SELECT entity_id, name, kind::text, source::text FROM core.entity_names WHERE entity_type='team'"
    ):
        if tid in active_teams and ename:
            active_teams[tid]["all_names"].add(ename)
            if ekind == "source_spelling" and esrc == "pitchapi" and active_teams[tid]["pitch_spelling"] is None:
                active_teams[tid]["pitch_spelling"] = ename

    team_pitch_keys: dict[int, str] = dict(
        conn.execute(
            "SELECT entity_id, provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND is_current"
        ).fetchall()
    )
    team_opta_keys: dict[int, str] = dict(
        conn.execute(
            "SELECT entity_id, provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND is_current"
        ).fetchall()
    )
    tier3_team_ids = {
        r[0]
        for r in conn.execute(
            """SELECT DISTINCT tid FROM (
                 SELECT m.home_team_id AS tid FROM core.matches m
                 JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                 JOIN core.competitions c ON c.id = cs.competition_id
                 WHERE m.season_id >= 2021 AND m.home_team_id IS NOT NULL
                   AND (
                     (coalesce(c.kind::text, 'league') <> 'cup' AND coalesce(c.tier, 99) <= 3)
                     OR c.country_code IS NULL
                     OR EXISTS (
                       SELECT 1 FROM core.provider_ids pc
                       WHERE pc.entity_type = 'competition' AND pc.provider = 'pitchapi' AND pc.entity_id = c.id AND pc.is_current
                     )
                   )
                 UNION
                 SELECT m.away_team_id AS tid FROM core.matches m
                 JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                 JOIN core.competitions c ON c.id = cs.competition_id
                 WHERE m.season_id >= 2021 AND m.away_team_id IS NOT NULL
                   AND (
                     (coalesce(c.kind::text, 'league') <> 'cup' AND coalesce(c.tier, 99) <= 3)
                     OR c.country_code IS NULL
                     OR EXISTS (
                       SELECT 1 FROM core.provider_ids pc
                       WHERE pc.entity_type = 'competition' AND pc.provider = 'pitchapi' AND pc.entity_id = c.id AND pc.is_current
                     )
                   )
               ) t"""
        )
    }

    # Preload match provider flags and all matches >= 2021 for schedule overlap + never-played-each-other guard
    pitch_mids = {
        r[0]
        for r in conn.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND is_current"
        )
    }
    opta_mids = {
        r[0]
        for r in conn.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND is_current"
        )
    }
    played_against: set[tuple[int, int]] = set()
    for htid, atid in conn.execute(
        "SELECT DISTINCT home_team_id, away_team_id FROM core.matches WHERE home_team_id IS NOT NULL AND away_team_id IS NOT NULL"
    ):
        if htid != atid:
            played_against.add((min(htid, atid), max(htid, atid)))

    # Per-team match lists & dual-provider shared match counts (season >= 2021)
    canon_shared_counts: Counter = Counter()
    canon_amateur_counts: Counter = Counter()
    dup_cup_only_flags: dict[int, bool] = {}
    dup_comp_kinds: dict[int, set[str]] = defaultdict(set)
    # Index PitchAPI-only matches by (date, is_home, opp_tid) -> [(canon_tid, hs, as_)]
    pitch_only_matches_by_key: dict[tuple[date, bool, int], list[tuple[int, int | None, int | None]]] = defaultdict(list)
    opta_only_team_matches: dict[int, list[tuple[int, date, bool, int, int | None, int | None]]] = defaultdict(list)

    for mid, mday, htid, atid, hs, as_, msrc, ckind in conn.execute(
        """SELECT m.id, m.match_date, m.home_team_id, m.away_team_id, m.home_score, m.away_score, m.source::text, c.kind::text
           FROM core.matches m
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
           JOIN core.competitions c ON c.id = cs.competition_id
           WHERE m.season_id >= 2021 AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL"""
    ):
        is_p = mid in pitch_mids
        is_o = mid in opta_mids
        for tid in (htid, atid):
            if tid in active_teams:
                dup_comp_kinds[tid].add(ckind)
                if is_p and is_o:
                    canon_shared_counts[tid] += 1
                elif is_o and not is_p and msrc == "opta" and tid in team_pitch_keys:
                    canon_amateur_counts[tid] += 1
        if mday is None:
            continue
        if is_p and not is_o:
            if htid in team_pitch_keys and htid in active_teams:
                pitch_only_matches_by_key[(mday, True, atid)].append((htid, hs, as_))
            if atid in team_pitch_keys and atid in active_teams:
                pitch_only_matches_by_key[(mday, False, htid)].append((atid, hs, as_))
        elif is_o and not is_p:
            if htid in team_opta_keys and htid not in team_pitch_keys and htid in active_teams:
                opta_only_team_matches[htid].append((mid, mday, True, atid, hs, as_))
            if atid in team_opta_keys and atid not in team_pitch_keys and atid in active_teams:
                opta_only_team_matches[atid].append((mid, mday, False, htid, hs, as_))

    for tid, kinds in dup_comp_kinds.items():
        dup_cup_only_flags[tid] = bool(kinds) and kinds == {"cup"}

    opta_only_tids = sorted(
        tid for tid in active_teams if tid in team_opta_keys and tid not in team_pitch_keys
    )
    pitch_canon_tids = sorted(
        tid for tid in active_teams if tid in team_pitch_keys
    )

    def _teams_trait_compatible(dup_tid: int, canon_tid: int) -> bool:
        if (min(dup_tid, canon_tid), max(dup_tid, canon_tid)) in played_against:
            return False
        d = active_teams[dup_tid]
        c = active_teams[canon_tid]
        if d["is_national"] != c["is_national"]:
            return False
        if not d["is_national"] and d["country"] and c["country"] and d["country"] != c["country"]:
            return False
        c_ref_name = c["pitch_spelling"] or c["name"] or ""
        if _is_youth_name(d["name"]) != _is_youth_name(c_ref_name):
            return False
        if bool(_WOMENS_NAME_RE.search(d["name"] or "")) != bool(_WOMENS_NAME_RE.search(c_ref_name)):
            return False
        return True

    # Method 1: Multi-pass schedule overlap (counting DISTINCT Opta match IDs; handles hijacked & unlinked clubs!)
    team_merge_map: dict[int, tuple[int, str, bool, int]] = {}  # dup_tid -> (canon_tid, method, reclaim_opta, overlap)
    claimed_canon_teams: set[int] = set()

    for _pass in range(3):
        votes_mids_by_dup: dict[int, dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
        for dup_tid in opta_only_tids:
            if dup_tid in team_merge_map:
                continue
            for omid, mday, is_home, opp_tid, hs, as_ in opta_only_team_matches.get(dup_tid, ()):
                mapped_opp = team_merge_map[opp_tid][0] if opp_tid in team_merge_map else opp_tid
                for delta in (0, -1, 1, -2, 2):
                    for canon_tid, p_hs, p_as in pitch_only_matches_by_key.get((mday + timedelta(days=delta), is_home, mapped_opp), ()):
                        if canon_tid in claimed_canon_teams:
                            continue
                        if (hs is not None and p_hs is not None and hs != p_hs) or (as_ is not None and p_as is not None and as_ != p_as):
                            continue
                        if not _teams_trait_compatible(dup_tid, canon_tid):
                            continue
                        if canon_tid in team_opta_keys and canon_shared_counts[canon_tid] > 0:
                            # Never hijack a working canonical club that already shares PitchAPI+Opta matches!
                            continue
                        votes_mids_by_dup[dup_tid][canon_tid].add(omid)

        candidates_ranked = []
        for dup_tid, cand_sets in votes_mids_by_dup.items():
            counts = sorted(((len(mids), cid) for cid, mids in cand_sets.items()), reverse=True)
            best_cnt, best_canon = counts[0]
            second_cnt = counts[1][0] if len(counts) > 1 else 0
            if second_cnt > 0 and best_cnt < 2 * second_cnt:
                continue
            reclaim = best_canon in team_opta_keys
            if reclaim:
                if best_cnt < 2 or best_cnt <= canon_amateur_counts.get(best_canon, 0):
                    continue
            else:
                if best_cnt < 2:
                    dname = active_teams[dup_tid]["name"] or ""
                    if not any(_names_compatible(dname, cn) for cn in active_teams[best_canon]["all_names"]):
                        continue
            candidates_ranked.append((-best_cnt, dup_tid, best_canon, reclaim))

        if not candidates_ranked:
            break
        candidates_ranked.sort()
        added_any = False
        for neg_cnt, dup_tid, canon_tid, reclaim in candidates_ranked:
            if dup_tid in team_merge_map or canon_tid in claimed_canon_teams:
                continue
            team_merge_map[dup_tid] = (canon_tid, "schedule_hijack" if reclaim else "schedule_overlap", reclaim, -neg_cnt)
            claimed_canon_teams.add(canon_tid)
            added_any = True
        if not added_any:
            break

    # Method 2: Strict 1-to-1 same-country name match for remaining unlinked PitchAPI clubs (NEVER hijack!)
    unlinked_pitch_by_key: dict[tuple[bool, str | None, str], set[int]] = defaultdict(set)
    unlinked_pitch_by_core: dict[tuple[bool, str | None, str], list[tuple[int, frozenset[str]]]] = defaultdict(list)
    for canon_tid in pitch_canon_tids:
        if canon_tid in claimed_canon_teams or canon_tid in team_opta_keys:
            continue
        c = active_teams[canon_tid]
        cc = None if c["is_national"] else c["country"]
        if not c["is_national"] and not cc:
            continue
        for cname in c["all_names"]:
            ckeys, ccore, cforms = _name_keys(cname)
            for k in ckeys:
                unlinked_pitch_by_key[(c["is_national"], cc, k)].add(canon_tid)
            if ccore:
                unlinked_pitch_by_core[(c["is_national"], cc, ccore)].append((canon_tid, cforms))

    dup_to_name_cands: dict[int, set[int]] = {}
    canon_to_name_dups: dict[int, set[int]] = defaultdict(set)
    for dup_tid in opta_only_tids:
        if dup_tid in team_merge_map:
            continue
        d = active_teams[dup_tid]
        cc = None if d["is_national"] else d["country"]
        if not d["is_national"] and not cc:
            continue
        dkeys, dcore, dforms = _name_keys(d["name"] or "")
        hits: set[int] = set()
        for k in dkeys:
            hits.update(unlinked_pitch_by_key.get((d["is_national"], cc, k), ()))
        if dcore:
            for cid, cforms in unlinked_pitch_by_core.get((d["is_national"], cc, dcore), ()):
                forms_ok = (
                    (not dforms or dforms <= (cforms | _GENERIC_CLUB_FORMS))
                    and (not cforms or cforms <= (dforms | _GENERIC_CLUB_FORMS))
                    and (not dforms or not cforms or dforms <= cforms or cforms <= dforms)
                )
                if forms_ok:
                    hits.add(cid)
        valid = {
            cid for cid in hits
            if cid not in claimed_canon_teams
            and _teams_trait_compatible(dup_tid, cid)
            and not (dup_cup_only_flags.get(dup_tid, False) and cid in tier3_team_ids)
        }
        if len(valid) == 1:
            cid = next(iter(valid))
            dup_to_name_cands[dup_tid] = valid
            canon_to_name_dups[cid].add(dup_tid)

    for dup_tid, valid in sorted(dup_to_name_cands.items()):
        canon_tid = next(iter(valid))
        if len(canon_to_name_dups[canon_tid]) == 1 and canon_tid not in claimed_canon_teams:
            team_merge_map[dup_tid] = (canon_tid, "exact_name_country", False, 0)
            claimed_canon_teams.add(canon_tid)

    summary["teams_found"] = len(team_merge_map)
    summary["teams_hijacked_found"] = sum(1 for _c, _m, rec, _ov in team_merge_map.values() if rec)
    for dup_tid, (canon_tid, method, reclaim, overlap) in sorted(
        team_merge_map.items(), key=lambda x: (-int(x[1][2]), -x[1][3], x[0])
    )[:200]:
        summary["sample_teams"].append({
            "dup_tid": dup_tid,
            "dup_name": active_teams[dup_tid]["name"],
            "dup_country": active_teams[dup_tid]["country"],
            "canon_tid": canon_tid,
            "canon_key": team_pitch_keys.get(canon_tid),
            "canon_name": active_teams[canon_tid]["name"],
            "canon_pitch_spelling": active_teams[canon_tid]["pitch_spelling"],
            "method": method,
            "reclaim_opta": reclaim,
            "overlap_matches": overlap,
            "canon_amateur_opta_matches": canon_amateur_counts.get(canon_tid, 0),
        })

    if not dry_run and team_merge_map:
        t_s = time.monotonic()
        dup_tids_all = sorted(team_merge_map)
        isolated_amateur_mids: list[tuple[int, int]] = []
        agg_team_fks = _load_fk_refs(conn, "core.teams", "agg")
        agg_team_targets = sorted(
            set(agg_team_fks)
            | {("agg", "club_season_directory", "team_id"), ("agg", "edition_table_form", "team_id")}
        )

        # Beat 1 (core + ops): short per-club transactions (minimizes lock hold time against live vega-v2-worker!)
        for dup_tid in dup_tids_all:
            canon_tid, _method, reclaim, _overlap = team_merge_map[dup_tid]
            dup_info = active_teams[dup_tid]
            canon_info = active_teams[canon_tid]
            dup_name = dup_info["name"]
            old_canon_name = canon_info["name"]
            touched_teams.add(canon_tid)

            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL lock_timeout = '10s'")
                    cur.execute("SET LOCAL vega.allow_history_delete = 'on'")

                    if reclaim:
                        # Isolate any genuine amateur/women Opta-only matches (>= 2021) on canon_tid onto a clean separate team row
                        amateur_rows = cur.execute(
                            """SELECT m.id, m.season_id, m.competition_season_id, c.name
                               FROM core.matches m
                               JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                               JOIN core.competitions c ON c.id = cs.competition_id
                               WHERE m.season_id >= 2021
                                 AND (m.home_team_id = %s OR m.away_team_id = %s)
                                 AND m.source = 'opta'
                                 AND NOT EXISTS (
                                   SELECT 1 FROM core.provider_ids pa
                                   WHERE pa.entity_type = 'match' AND pa.provider = 'pitchapi' AND pa.entity_id = m.id
                                 )""",
                            (canon_tid, canon_tid),
                        ).fetchall()
                        old_opta_key = team_opta_keys.get(canon_tid)
                        if amateur_rows and old_opta_key:
                            am_comp_names = {r[3] or "" for r in amateur_rows}
                            all_womens = bool(am_comp_names) and all(
                                _WOMENS_COMP_RE.search(cn) or _WOMENS_NAME_RE.search(cn) for cn in am_comp_names
                            )
                            am_name = old_canon_name or f"Detached {old_opta_key}"
                            if all_womens and not _WOMENS_NAME_RE.search(am_name):
                                am_name = f"{am_name} Women"
                            amateur_tid = cur.execute(
                                "INSERT INTO core.teams(name, country_code, is_national) VALUES (%s, %s, %s) RETURNING id",
                                (am_name, canon_info["country"], canon_info["is_national"]),
                            ).fetchone()[0]
                            cur.execute(
                                "UPDATE core.provider_ids SET entity_id = %s, updated_at = now() WHERE entity_type = 'team' AND provider = 'opta' AND entity_id = %s AND is_current",
                                (amateur_tid, canon_tid),
                            )
                            am_by_season: dict[int, list[int]] = defaultdict(list)
                            am_editions: set[int] = set()
                            for mid, sid, ed_id, _cname in amateur_rows:
                                am_by_season[sid].append(mid)
                                isolated_amateur_mids.append((sid, mid))
                                if ed_id:
                                    am_editions.add(ed_id)
                            _repoint_team_on_matches(cur, canon_tid, amateur_tid, am_by_season)
                            for ed_id in sorted(am_editions):
                                cur.execute(
                                    "INSERT INTO core.team_seasons(team_id, competition_season_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                                    (amateur_tid, ed_id),
                                )
                                if not cur.execute(
                                    "SELECT 1 FROM core.matches WHERE competition_season_id = %s AND %s IN (home_team_id, away_team_id) LIMIT 1",
                                    (ed_id, canon_tid),
                                ).fetchone():
                                    cur.execute(
                                        "DELETE FROM core.team_seasons WHERE team_id = %s AND competition_season_id = %s",
                                        (canon_tid, ed_id),
                                    )
                            summary["teams_amateur_isolated"] += 1
                        else:
                            cur.execute(
                                "DELETE FROM core.provider_ids WHERE entity_type = 'team' AND provider = 'opta' AND entity_id = %s AND is_current",
                                (canon_tid,),
                            )
                        if old_canon_name and old_canon_name != dup_name:
                            cur.execute(
                                """DELETE FROM core.entity_names
                                   WHERE entity_type = 'team' AND entity_id = %s
                                     AND kind = 'official' AND source = 'opta' AND name = %s""",
                                (canon_tid, old_canon_name),
                            )
                        summary["teams_unhijacked"] += 1
                    elif old_canon_name and dup_name and old_canon_name != dup_name:
                        cur.execute(
                            """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                               VALUES ('team', %s, %s, lower(%s), 'source_spelling', 'pitchapi') ON CONFLICT DO NOTHING""",
                            (canon_tid, old_canon_name, old_canon_name),
                        )

                    # Restore/promote real Opta name on canon_tid and enrich NULL metadata (preserve crest!)
                    cur.execute(
                        """UPDATE core.teams c
                           SET name = coalesce(%s, c.name),
                               country_code = coalesce(c.country_code, d.country_code),
                               updated_at = now()
                           FROM core.teams d
                           WHERE c.id = %s AND d.id = %s""",
                        (dup_name, canon_tid, dup_tid),
                    )
                    if dup_name:
                        cur.execute(
                            """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                               VALUES ('team', %s, %s, lower(%s), 'official', 'opta') ON CONFLICT DO NOTHING""",
                            (canon_tid, dup_name, dup_name),
                        )

                    # Move provider_ids (preserving historical is_current=false keys!) & entity_names
                    _rebind_provider_ids(cur, "team", dup_tid, canon_tid)
                    cur.execute(
                        """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                           SELECT 'team', %s, name, normalized, kind, source
                           FROM core.entity_names WHERE entity_type = 'team' AND entity_id = %s
                           ON CONFLICT DO NOTHING""",
                        (canon_tid, dup_tid),
                    )
                    cur.execute(
                        "DELETE FROM core.entity_names WHERE entity_type = 'team' AND entity_id = %s",
                        (dup_tid,),
                    )

                    # Indexed per-match repointing (O(log N) on core.matches + all 25 per-match tables)
                    dup_match_rows = cur.execute(
                        "SELECT id, season_id, competition_season_id FROM core.matches WHERE home_team_id = %s OR away_team_id = %s",
                        (dup_tid, dup_tid),
                    ).fetchall()
                    by_season: dict[int, list[int]] = defaultdict(list)
                    for mid, sid, ed_id in dup_match_rows:
                        by_season[sid].append(mid)
                        if ed_id and sid >= 2025:
                            touched_editions.add(ed_id)
                    _repoint_team_on_matches(cur, dup_tid, canon_tid, by_season)

                    # Non-match team tables
                    cur.execute(
                        """INSERT INTO core.team_seasons(team_id, competition_season_id)
                           SELECT %s, competition_season_id FROM core.team_seasons WHERE team_id = %s
                           ON CONFLICT DO NOTHING""",
                        (canon_tid, dup_tid),
                    )
                    cur.execute("DELETE FROM core.team_seasons WHERE team_id = %s", (dup_tid,))

                    cur.execute(
                        """DELETE FROM core.standings_official d
                           WHERE d.team_id = %s
                             AND EXISTS (
                               SELECT 1 FROM core.standings_official c
                               WHERE c.competition_season_id = d.competition_season_id
                                 AND c.stage IS NOT DISTINCT FROM d.stage
                                 AND c.group_name IS NOT DISTINCT FROM d.group_name
                                 AND c.team_id = %s AND c.source = d.source
                             )""",
                        (dup_tid, canon_tid),
                    )
                    cur.execute("UPDATE core.standings_official SET team_id = %s WHERE team_id = %s", (canon_tid, dup_tid))

                    cur.execute("UPDATE core.league_player_seasons SET team_id = %s WHERE team_id = %s", (canon_tid, dup_tid))
                    cur.execute("UPDATE core.player_market_values SET team_id = %s WHERE team_id = %s", (canon_tid, dup_tid))
                    cur.execute("UPDATE core.player_transfers SET from_team_id = %s WHERE from_team_id = %s", (canon_tid, dup_tid))
                    cur.execute("UPDATE core.player_transfers SET to_team_id = %s WHERE to_team_id = %s", (canon_tid, dup_tid))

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
                        cur.execute(
                            sql.SQL(
                                """DELETE FROM core.{t} d
                                   WHERE d.team_id = %s
                                     AND EXISTS (SELECT 1 FROM core.{t} c WHERE c.team_id = %s AND {cond})"""
                            ).format(t=sql.Identifier(tbl), cond=cond),
                            (dup_tid, canon_tid),
                        )
                        cur.execute(
                            sql.SQL("UPDATE core.{t} SET team_id = %s WHERE team_id = %s").format(t=sql.Identifier(tbl)),
                            (canon_tid, dup_tid),
                        )

                    cur.execute("DELETE FROM ops.dirty_scopes WHERE team_id = %s", (dup_tid,))

                    # Mark merged_into (094_team_merges.sql, flatten chains, never DELETE core.teams)
                    cur.execute(
                        "UPDATE core.teams SET merged_into = %s, updated_at = now() WHERE id = %s OR merged_into = %s",
                        (canon_tid, dup_tid, dup_tid),
                    )
                    summary["teams_merged"] += 1

        # Beat 2 (agg): purge agg.* rows for newly merged teams (and any isolated amateur matches)
        with agg_target.transaction():
            for schema, tbl, col in agg_team_targets:
                res = agg_target.execute(
                    sql.SQL("DELETE FROM {}.{} WHERE {} = ANY(%s)").format(
                        sql.Identifier(schema), sql.Identifier(tbl), sql.Identifier(col)
                    ),
                    (dup_tids_all,),
                )
                summary["agg_rows_deleted"] += res.rowcount or 0
            if isolated_amateur_mids:
                agg_target.execute(
                    "DELETE FROM agg.team_elo WHERE (season_id, match_id) IN (SELECT * FROM unnest(%s::smallint[], %s::integer[]))",
                    ([x[0] for x in isolated_amateur_mids], [x[1] for x in isolated_amateur_mids]),
                )
        _rlog("stage2_teams_done", merged=summary["teams_merged"], unhijacked=summary["teams_unhijacked"], seconds=round(time.monotonic() - t_s, 1))

    # =========================================================================
    # STAGE 3: DUPLICATE MATCHES (Opta-only m_v* -> canonical PitchAPI m_*)
    # =========================================================================
    # Reload current matches & provider flags (in dry_run, virtually project Stage 1 & Stage 2!)
    v_team_map = {d: c for d, (c, _m, _r, _o) in team_merge_map.items()} if dry_run else {}
    v_cs_map = virtual_cs_map if dry_run else {}

    team_name_lookup = dict(conn.execute("SELECT id, name FROM core.teams").fetchall())
    pitch_mids_now = {
        r[0]
        for r in conn.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND is_current"
        )
    }
    opta_mids_now = {
        r[0]
        for r in conn.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND is_current"
        )
    }

    unplayed_statuses = {"not_started", "postponed", "suspended"}
    all_m_rows = conn.execute(
        """SELECT id, season_id, competition_season_id, match_date, home_team_id, away_team_id,
                  home_score, away_score, status::text
           FROM core.matches
           WHERE season_id >= 2021 AND home_team_id IS NOT NULL AND away_team_id IS NOT NULL AND match_date IS NOT NULL
           ORDER BY id"""
    ).fetchall()

    pitch_unlinked_by_teams: dict[tuple[int, int, int], list[tuple]] = defaultdict(list)
    opta_only_matches: list[tuple] = []
    all_by_teams: dict[tuple[int, int, int], list[tuple]] = defaultdict(list)

    for mid, sid, ed_id, mday, htid, atid, hs, as_, st in all_m_rows:
        p_ed = v_cs_map.get(ed_id, ed_id)
        p_h = v_team_map.get(htid, htid)
        p_a = v_team_map.get(atid, atid)
        rec = (mid, sid, p_ed, mday, p_h, p_a, hs, as_, st)
        all_by_teams[(sid, p_h, p_a)].append(rec)
        is_p = mid in pitch_mids_now
        is_o = mid in opta_mids_now
        if is_p and not is_o:
            pitch_unlinked_by_teams[(sid, p_h, p_a)].append(rec)
        elif is_o and not is_p:
            opta_only_matches.append(rec)

    protected_mids = {
        r[0] for r in conn.execute("SELECT DISTINCT match_id FROM core.team_side_corrections")
    } | {
        r[0] for r in conn.execute("SELECT DISTINCT match_id FROM core.archive_match_attestations")
    }
    governed_ht_mids = {
        r[0] for r in conn.execute("SELECT match_id FROM core.match_score_selections WHERE score_phase = 'half_time'")
    }

    def _match_scores_ok(hs1, as1, hs2, as2) -> bool:
        return (
            (hs1 is None or hs2 is None or hs1 == hs2)
            and (as1 is None or as2 is None or as1 == as2)
        )

    # Strict same-edition matching (Stage 1 already merged duplicate competitions!), NO silent neutral swap,
    # and skip ambiguous best-tier collisions instead of breaking ties by ID!
    per_dup_cands: dict[int, list[tuple[int, int, int, int, str, tuple, tuple]]] = defaultdict(list)
    for dup_rec in opta_only_matches:
        d_mid, d_sid, d_ed, d_day, d_h, d_a, d_hs, d_as, d_st = dup_rec
        if d_mid in protected_mids:
            continue
        for c_rec in pitch_unlinked_by_teams.get((d_sid, d_h, d_a), ()):
            c_mid, _c_sid, c_ed, c_day, _c_h, _c_a, c_hs, c_as, c_st = c_rec
            if d_ed != c_ed:
                continue
            dd = abs((d_day - c_day).days)
            rule = None
            tier = 99
            if dd <= 2 and _match_scores_ok(d_hs, d_as, c_hs, c_as):
                rule, tier = "date_2d", 1
            elif dd <= 14 and d_hs is not None and d_as is not None and (d_hs, d_as) == (c_hs, c_as):
                rule, tier = "score_14d", 2
            elif dd <= 21 and d_st in unplayed_statuses and c_st in unplayed_statuses and _match_scores_ok(d_hs, d_as, c_hs, c_as):
                rule, tier = "unplayed_21d", 3
            if rule:
                per_dup_cands[d_mid].append((tier, dd, c_mid, d_sid, rule, dup_rec, c_rec))

    match_cands: list[tuple[int, int, int, int, int, str, tuple, tuple]] = []
    for d_mid, cands in per_dup_cands.items():
        cands.sort(key=lambda x: (x[0], x[1], x[2]))
        best_tier = cands[0][0]
        best_group = [c for c in cands if c[0] == best_tier]
        if len(best_group) > 1 and best_group[0][1] == best_group[1][1]:
            # Genuinely ambiguous tie at same tier & same day-delta -> skip!
            continue
        tier, dd, c_mid, d_sid, rule, d_rec, c_rec = best_group[0]
        match_cands.append((tier, dd, d_mid, c_mid, d_sid, rule, d_rec, c_rec))

    match_cands.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
    match_merge_pairs: list[tuple[int, int, int, str, tuple, tuple]] = []
    used_dup_mids: set[int] = set()
    used_canon_mids: set[int] = set()
    for _tier, _dd, d_mid, c_mid, sid, rule, d_rec, c_rec in match_cands:
        if d_mid in used_dup_mids or c_mid in used_canon_mids:
            continue
        used_dup_mids.add(d_mid)
        used_canon_mids.add(c_mid)
        match_merge_pairs.append((d_mid, c_mid, sid, rule, d_rec, c_rec))

    summary["matches_found"] = len(match_merge_pairs)
    for d_mid, c_mid, sid, rule, d_rec, c_rec in match_merge_pairs[:40]:
        summary["sample_matches"].append({
            "dup_mid": d_mid,
            "canon_mid": c_mid,
            "season_id": sid,
            "rule": rule,
            "dup_date": str(d_rec[3]),
            "canon_date": str(c_rec[3]),
            "home_team": team_name_lookup.get(c_rec[4]),
            "away_team": team_name_lookup.get(c_rec[5]),
            "dup_score": [d_rec[6], d_rec[7]],
            "canon_score": [c_rec[6], c_rec[7]],
            "dup_status": d_rec[8],
            "canon_status": c_rec[8],
        })

    # Audit any remaining close pairs (same season/home/away within ±2d) NOT covered by match_merge_pairs
    unmatched_close = []
    for (sid, htid, atid), recs in all_by_teams.items():
        rem = [r for r in recs if r[0] not in used_dup_mids]
        if len(rem) < 2:
            continue
        rem.sort(key=lambda r: (r[3], r[0]))
        for i in range(len(rem)):
            for j in range(i + 1, len(rem)):
                if abs((rem[i][3] - rem[j][3]).days) <= 2:
                    unmatched_close.append({
                        "season_id": sid,
                        "mid_a": rem[i][0],
                        "mid_b": rem[j][0],
                        "date_a": str(rem[i][3]),
                        "date_b": str(rem[j][3]),
                        "ed_a": rem[i][2],
                        "ed_b": rem[j][2],
                        "home_team": team_name_lookup.get(htid),
                        "away_team": team_name_lookup.get(atid),
                        "a_providers": [p for p, s in (("pitchapi", pitch_mids_now), ("opta", opta_mids_now)) if rem[i][0] in s],
                        "b_providers": [p for p, s in (("pitchapi", pitch_mids_now), ("opta", opta_mids_now)) if rem[j][0] in s],
                    })
    summary["unmatched_close_pairs_count"] = len(unmatched_close)
    summary["unmatched_close_pairs_sample"] = unmatched_close[:20]

    if not dry_run and match_merge_pairs:
        t_s = time.monotonic()
        dup_mids_all = [d for d, _c, _s, _r, _dr, _cr in match_merge_pairs]
        dup_sid_mid_all = [(sid, d) for d, _c, sid, _r, _dr, _cr in match_merge_pairs]
        canon_recent_mids = sorted({(sid, c) for _d, c, sid, _r, _dr, _cr in match_merge_pairs if sid >= 2025})

        per_player_tables = (
            "lineup_players",
            "player_match_stats",
            "player_match_advanced",
            "opta_lineup_details",
            "opta_player_match_extra",
            "opta_player_xmetrics",
            "opta_shot_aggregates",
            "fbref_player_match_stats",
            "understat_player_match_stats",
        )
        whole_match_tables = (
            ("match_actions", None),
            ("match_events", "events"),
            ("shots", "shots"),
            ("fbref_shots", None),
            ("understat_shots", None),
            ("understat_match_stats", None),
            ("match_momentum", "momentum"),
            ("match_h2h", "h2h"),
            ("match_h2h_meetings", "h2h"),
            ("match_odds", None),
            ("player_match_half_stats", "player_halves"),
            ("player_physical_match", None),
            ("player_heatmaps", "heatmaps"),
            ("pass_network_nodes", "network"),
            ("pass_network_edges", "network"),
        )
        non_fk_whole_tables = {"match_actions", "fbref_shots", "understat_shots", "understat_match_stats"}

        # Beat 1 (core + ops): move match facts (KEEP match provider_ids until Beat 3 so crash-retries remain resumable!)
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '10s'")
                for d_mid, c_mid, sid, _rule, d_rec, c_rec in match_merge_pairs:
                    touched_matches.add(c_mid)
                    if c_rec[2] and sid >= 2025:
                        touched_editions.add(c_rec[2])
                    touched_teams.add(c_rec[4])
                    touched_teams.add(c_rec[5])

                    # 1. Enrich canonical core.matches row (respecting core.match_score_selections!)
                    ht_governed = c_mid in governed_ht_mids
                    summary_moved = False
                    if d_rec[8] == "finished" and c_rec[8] != "finished":
                        summary_moved = True
                        cur.execute(
                            """UPDATE core.matches c
                               SET status = d.status,
                                   match_date = coalesce(d.match_date, c.match_date),
                                   home_score = coalesce(d.home_score, c.home_score),
                                   away_score = coalesce(d.away_score, c.away_score),
                                   home_score_ht = CASE WHEN %s THEN c.home_score_ht ELSE coalesce(d.home_score_ht, c.home_score_ht) END,
                                   away_score_ht = CASE WHEN %s THEN c.away_score_ht ELSE coalesce(d.away_score_ht, c.away_score_ht) END,
                                   venue_id = coalesce(d.venue_id, c.venue_id),
                                   referee_id = coalesce(d.referee_id, c.referee_id),
                                   attendance = coalesce(d.attendance, c.attendance),
                                   source = 'opta',
                                   first_finished_at = coalesce(c.first_finished_at, d.first_finished_at, now()),
                                   revision = c.revision + 1,
                                   updated_at = now()
                               FROM core.matches d
                               WHERE c.id = %s AND d.id = %s""",
                            (ht_governed, ht_governed, c_mid, d_mid),
                        )
                    else:
                        cur.execute(
                            """UPDATE core.matches c
                               SET home_score = coalesce(c.home_score, d.home_score),
                                   away_score = coalesce(c.away_score, d.away_score),
                                   home_score_ht = CASE WHEN %s THEN c.home_score_ht ELSE coalesce(c.home_score_ht, d.home_score_ht) END,
                                   away_score_ht = CASE WHEN %s THEN c.away_score_ht ELSE coalesce(c.away_score_ht, d.away_score_ht) END,
                                   venue_id = coalesce(c.venue_id, d.venue_id),
                                   referee_id = coalesce(c.referee_id, d.referee_id),
                                   attendance = coalesce(c.attendance, d.attendance),
                                   revision = c.revision + 1,
                                   updated_at = now()
                               FROM core.matches d
                               WHERE c.id = %s AND d.id = %s""",
                            (ht_governed, ht_governed, c_mid, d_mid),
                        )

                    # 2. Coalesce Opta xMetrics on shared player_match_stats AND team_match_stats rows before deduping
                    cur.execute(
                        """UPDATE core.player_match_stats c
                           SET xg = coalesce(c.xg, d.xg),
                               npxg = coalesce(c.npxg, d.npxg),
                               xgot = coalesce(c.xgot, d.xgot),
                               xa = coalesce(c.xa, d.xa),
                               goals_prevented = coalesce(c.goals_prevented, d.goals_prevented),
                               xgot_faced = coalesce(c.xgot_faced, d.xgot_faced)
                           FROM core.player_match_stats d
                           WHERE c.season_id = %s AND c.match_id = %s
                             AND d.season_id = %s AND d.match_id = %s
                             AND d.player_id = c.player_id""",
                        (sid, c_mid, sid, d_mid),
                    )
                    cur.execute(
                        """UPDATE core.team_match_stats c
                           SET xg = coalesce(c.xg, d.xg),
                               npxg = coalesce(c.npxg, d.npxg),
                               xgot = coalesce(c.xgot, d.xgot)
                           FROM core.team_match_stats d
                           WHERE c.season_id = %s AND c.match_id = %s
                             AND d.season_id = %s AND d.match_id = %s
                             AND d.team_id = c.team_id AND d.period = c.period""",
                        (sid, c_mid, sid, d_mid),
                    )

                    # 3. Per-player tables: preserve canonical rows on same player_id, move Opta-only players (unlocking repair_duplicate_players!)
                    moved_families: set[str] = set()
                    if summary_moved:
                        moved_families.add("summary")
                    for tbl in per_player_tables:
                        canon_had = cur.execute(
                            sql.SQL("SELECT EXISTS (SELECT 1 FROM core.{t} WHERE season_id = %s AND match_id = %s)").format(
                                t=sql.Identifier(tbl)
                            ),
                            (sid, c_mid),
                        ).fetchone()[0]
                        cur.execute(
                            sql.SQL(
                                """DELETE FROM core.{t} d
                                   WHERE d.season_id = %s AND d.match_id = %s
                                     AND EXISTS (
                                       SELECT 1 FROM core.{t} c
                                       WHERE c.season_id = %s AND c.match_id = %s AND c.player_id = d.player_id
                                     )"""
                            ).format(t=sql.Identifier(tbl)),
                            (sid, d_mid, sid, c_mid),
                        )
                        upd = cur.execute(
                            sql.SQL(
                                "UPDATE core.{t} SET match_id = %s WHERE season_id = %s AND match_id = %s"
                            ).format(t=sql.Identifier(tbl)),
                            (c_mid, sid, d_mid),
                        )
                        if not canon_had and (upd.rowcount or 0) > 0:
                            fam = {"lineup_players": "lineups", "player_match_stats": "player_stats", "player_match_advanced": "advanced_players"}.get(tbl)
                            if fam:
                                moved_families.add(fam)

                    # 4. Per-team tables
                    for tbl, extra_pk in _PER_MATCH_TEAM_PK_TABLES:
                        canon_had = cur.execute(
                            sql.SQL("SELECT EXISTS (SELECT 1 FROM core.{t} WHERE season_id = %s AND match_id = %s)").format(
                                t=sql.Identifier(tbl)
                            ),
                            (sid, c_mid),
                        ).fetchone()[0]
                        extra_cond = sql.SQL("").join(
                            sql.SQL(" AND c.{col} = d.{col}").format(col=sql.Identifier(col))
                            for col in extra_pk
                        )
                        cur.execute(
                            sql.SQL(
                                """DELETE FROM core.{t} d
                                   WHERE d.season_id = %s AND d.match_id = %s
                                     AND EXISTS (
                                       SELECT 1 FROM core.{t} c
                                       WHERE c.season_id = %s AND c.match_id = %s AND c.team_id = d.team_id{extra}
                                     )"""
                            ).format(t=sql.Identifier(tbl), extra=extra_cond),
                            (sid, d_mid, sid, c_mid),
                        )
                        upd = cur.execute(
                            sql.SQL(
                                "UPDATE core.{t} SET match_id = %s WHERE season_id = %s AND match_id = %s"
                            ).format(t=sql.Identifier(tbl)),
                            (c_mid, sid, d_mid),
                        )
                        if not canon_had and (upd.rowcount or 0) > 0:
                            fam = {"lineups": "lineups", "team_match_stats": "team_stats", "team_match_advanced": "advanced", "team_heatmaps": "heatmaps", "pass_network_teams": "network"}.get(tbl)
                            if fam:
                                moved_families.add(fam)

                    # 5. Whole-match tables: move only when canon_mid has 0 rows yet; else purge non-FK dup rows
                    for tbl, fam in whole_match_tables:
                        canon_has = cur.execute(
                            sql.SQL("SELECT EXISTS (SELECT 1 FROM core.{t} WHERE season_id = %s AND match_id = %s)").format(
                                t=sql.Identifier(tbl)
                            ),
                            (sid, c_mid),
                        ).fetchone()[0]
                        if not canon_has:
                            upd = cur.execute(
                                sql.SQL("UPDATE core.{t} SET match_id = %s WHERE season_id = %s AND match_id = %s").format(
                                    t=sql.Identifier(tbl)
                                ),
                                (c_mid, sid, d_mid),
                            )
                            if fam and (upd.rowcount or 0) > 0:
                                moved_families.add(fam)
                        elif tbl in non_fk_whole_tables:
                            cur.execute(
                                sql.SQL("DELETE FROM core.{t} WHERE season_id = %s AND match_id = %s").format(
                                    t=sql.Identifier(tbl)
                                ),
                                (sid, d_mid),
                            )

                    # 6. Auxiliary core match links (guard UNIQUE(match_id)), coverage merge, and ops cleanup
                    for aux_tbl in ("footballdata_matches", "worldcup_matches"):
                        cur.execute(
                            sql.SQL(
                                """UPDATE core.{t} SET match_id = %s
                                   WHERE match_id = %s
                                     AND NOT EXISTS (SELECT 1 FROM core.{t} WHERE match_id = %s)"""
                            ).format(t=sql.Identifier(aux_tbl)),
                            (c_mid, d_mid, c_mid),
                        )
                        cur.execute(
                            sql.SQL("UPDATE core.{t} SET match_id = NULL WHERE match_id = %s").format(t=sql.Identifier(aux_tbl)),
                            (d_mid,),
                        )
                    cur.execute(
                        "INSERT INTO core.match_coverage(season_id, match_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                        (sid, c_mid),
                    )
                    if moved_families:
                        cov_sets = [
                            sql.SQL("{col} = 'ok'").format(col=sql.Identifier(fam))
                            for fam in sorted(moved_families)
                            if fam in ("shots", "events", "lineups", "momentum", "team_stats", "player_stats", "player_halves", "advanced", "advanced_players", "network", "heatmaps", "h2h")
                        ]
                        if cov_sets:
                            cur.execute(
                                sql.SQL("UPDATE core.match_coverage SET {}, updated_at = now() WHERE season_id = %s AND match_id = %s").format(
                                    sql.SQL(", ").join(cov_sets)
                                ),
                                (sid, c_mid),
                            )
                        # Only copy provenance for families whose rows were ACTUALLY moved from d_mid -> c_mid
                        cur.execute(
                            """INSERT INTO ops.family_provenance(match_id, family, provider, updated_at)
                               SELECT %s, fp.family, fp.provider, now()
                               FROM ops.family_provenance fp
                               WHERE fp.match_id = %s AND fp.family::text = ANY(%s)
                               ON CONFLICT (match_id, family) DO NOTHING""",
                            (c_mid, d_mid, sorted(moved_families)),
                        )
                    cur.execute("DELETE FROM ops.family_provenance WHERE match_id = %s", (d_mid,))
                    cur.execute("DELETE FROM ops.match_watch WHERE match_id = %s", (d_mid,))
                    cur.execute("DELETE FROM ops.live_discrepancies WHERE match_id = %s", (d_mid,))
                    cur.execute("DELETE FROM ops.fetch_jobs WHERE entity_type = 'match' AND entity_id = %s", (d_mid,))

        # Beat 2 (agg): season-scoped purge of all agg.* rows (FK + non-FK) for dup matches & invalidate arrivals for canon
        agg_match_fks = _load_fk_refs(conn, "core.matches", "agg")
        agg_match_targets = sorted(
            set(agg_match_fks)
            | {
                ("agg", "league_round_matches", "match_id"),
                ("agg", "match_forecasts", "match_id"),
                ("agg", "match_zeros", "match_id"),
                ("agg", "player_grade_exclusions", "match_id"),
                ("agg", "player_match_grades", "match_id"),
                ("agg", "player_power_matches", "match_id"),
                ("agg", "round_teams", "match_id"),
                ("agg", "team_elo", "match_id"),
            }
        )
        agg_tables_with_season = {
            r[0]
            for r in conn.execute(
                "SELECT table_name FROM information_schema.columns WHERE table_schema = 'agg' AND column_name = 'season_id'"
            )
        }
        with agg_target.transaction():
            for schema, tbl, col in agg_match_targets:
                if tbl in agg_tables_with_season:
                    res = agg_target.execute(
                        sql.SQL(
                            "DELETE FROM {}.{} WHERE (season_id, {}) IN (SELECT * FROM unnest(%s::smallint[], %s::integer[]))"
                        ).format(sql.Identifier(schema), sql.Identifier(tbl), sql.Identifier(col)),
                        ([x[0] for x in dup_sid_mid_all], [x[1] for x in dup_sid_mid_all]),
                    )
                else:
                    res = agg_target.execute(
                        sql.SQL("DELETE FROM {}.{} WHERE {} = ANY(%s)").format(
                            sql.Identifier(schema), sql.Identifier(tbl), sql.Identifier(col)
                        ),
                        (dup_mids_all,),
                    )
                summary["agg_rows_deleted"] += res.rowcount or 0
            if canon_recent_mids:
                agg_target.execute(
                    """DELETE FROM agg.match_grade_arrivals
                       WHERE (season_id, match_id) IN (SELECT * FROM unnest(%s::smallint[], %s::integer[]))""",
                    ([x[0] for x in canon_recent_mids], [x[1] for x in canon_recent_mids]),
                )

        # Beat 3 (core): atomically rebind match provider_ids (preserving historical keys) AND delete merged dup matches
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '10s'")
                for d_mid, c_mid, _sid, _rule, _dr, _cr in match_merge_pairs:
                    _rebind_provider_ids(cur, "match", d_mid, c_mid)
                del_m = cur.execute("DELETE FROM core.matches WHERE id = ANY(%s)", (dup_mids_all,))
                summary["matches_merged"] = del_m.rowcount or 0
        _rlog("stage3_matches_done", merged=summary["matches_merged"], seconds=round(time.monotonic() - t_s, 1))

    # =========================================================================
    # FINAL: INVALIDATE RESOURCE VERSIONS (sorted identically to Store._flush_versions!) & DIRTY SCOPES
    # =========================================================================
    if not dry_run and (touched_editions or touched_teams or touched_matches):
        with conn.transaction():
            ver_pairs = sorted(
                {("home", 1)}
                | {("competition_season", e) for e in touched_editions}
                | {("team", t) for t in touched_teams}
                | {("match", m) for m in touched_matches}
            )
            conn.execute(
                """INSERT INTO ops.resource_versions(resource_kind, resource_id)
                   SELECT k::ops.resource_kind, i FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                   ON CONFLICT (resource_kind, resource_id) DO UPDATE
                   SET version = ops.resource_versions.version + 1, updated_at = now()""",
                ([k for k, _ in ver_pairs], [i for _, i in ver_pairs]),
            )
            if touched_editions:
                conn.execute(
                    """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
                       SELECT 'competition_season'::ops.scope_kind, NULL::integer, NULL::integer, e
                       FROM unnest(%s::integer[]) AS e
                       ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
                       SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
                    (sorted(touched_editions),),
                )

    return summary
