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


_PRE_TRANSLITERATE = str.maketrans({
    "ß": "ss", "ẞ": "ss",
    "ø": "o", "Ø": "o",
    "ł": "l", "Ł": "l",
    "đ": "d", "Đ": "d",
    "ð": "d", "Ð": "d",
    "æ": "ae", "Æ": "ae",
    "œ": "oe", "Œ": "oe",
    "þ": "th", "Þ": "th",
    "ı": "i", "İ": "i",
    "ħ": "h", "Ħ": "h",
})


def _name_tokens(name: str) -> list[str]:
    pre = (name or "").casefold().translate(_PRE_TRANSLITERATE)
    folded = unicodedata.normalize("NFKD", pre).encode("ascii", "ignore").decode()
    return [t for t in re.split(r"[^a-z0-9]+", folded) if t]


def _surname_skeleton(tok: str) -> str:
    """Phonetic transliteration skeleton for context-gated surname matching (Hegazy/Hegazi, Laabidi/Labidi, Youssif/Youssef)."""
    if len(tok) < 4:
        return tok
    s = re.sub(r"(.)\1+", r"\1", tok)
    s = s.replace("ph", "f").replace("ck", "k").replace("q", "k")
    s = s.replace("y", "i").replace("e", "i").replace("o", "u")
    return re.sub(r"(.)\1+", r"\1", s)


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


_ABBREV_NAME_RE = re.compile(r"^[^\W\d_]\.\s+", re.UNICODE)


def _is_abbreviated_player_name(name: str | None) -> bool:
    return bool(_ABBREV_NAME_RE.match((name or "").strip()))


def _valid_same_shirt(shirt_a: int | None, shirt_b: int | None) -> bool:
    """Return True only for matching positive shirt numbers (0 means missing/unknown in qualifiers)."""
    return bool(shirt_a is not None and shirt_b is not None and shirt_a > 0 and shirt_b > 0 and shirt_a == shirt_b)


def _first_names_compatible(fa: str, fb: str) -> bool:
    """True only if tokens are equal OR one is a 1-letter initial matching a >=2-char token's first letter."""
    if fa == fb:
        return True
    if not fa or not fb or fa[0] != fb[0]:
        return False
    if len(fa) == 1 and len(fb) == 1:
        return False
    return (len(fa) == 1 and len(fb) >= 2) or (len(fb) == 1 and len(fa) >= 2)


def _tokens_match_injective(short: list[str], long: list[str], *, allow_skeleton: bool = False) -> bool:
    """Every token in `short` must match a distinct token in `long`, with at least one exact/skeleton surname token (>= 3 chars)."""
    n_s, n_l = len(short), len(long)
    if n_s == 0 or n_s > n_l:
        return False
    # Reject exact 2-token reversed full-name swaps ("Ahmed Hassan" vs "Hassan Ahmed"); preserves 3-token East Asian rotations ("Son Heung-Min" vs "Heung-Min Son")
    if n_s == 2 and n_l == 2 and short[0] == long[1] and short[1] == long[0] and short[0] != short[1]:
        return False

    # Backtracking bipartite matching (n_s <= 6 in practice -> instantaneous)
    used = [False] * n_l

    def _bt(idx: int, has_full_anchor: bool) -> bool:
        if idx == n_s:
            return has_full_anchor
        ts = short[idx]
        for j in range(n_l):
            if used[j]:
                continue
            tl = long[j]
            is_exact_or_skel = (ts == tl) or (
                allow_skeleton and len(ts) >= 4 and len(tl) >= 4 and _surname_skeleton(ts) == _surname_skeleton(tl)
            )
            if is_exact_or_skel:
                used[j] = True
                if _bt(idx + 1, has_full_anchor or len(ts) >= 3):
                    return True
                used[j] = False
            elif _first_names_compatible(ts, tl):
                # Initial / shortened given-name token only allowed if another token provides the >=3-char surname anchor
                used[j] = True
                if _bt(idx + 1, has_full_anchor):
                    return True
                used[j] = False
        return False

    return _bt(0, False)


def _player_names_compatible(
    name_a: str,
    name_b: str,
    *,
    same_shirt: bool = False,
    allow_skeleton: bool = False,
) -> bool:
    """Compare two player names using Unicode transliteration and injective token-subset matching (PN-46)."""
    ta, tb = _name_tokens(name_a), _name_tokens(name_b)
    if not ta or not tb:
        return False
    if ta == tb:
        return True
    short, long = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    skel = bool(same_shirt or allow_skeleton)

    # Single-token mononym / nickname (e.g. "Beni" vs "Beni Mukendi", "Jair" vs "Jair Cunha")
    if len(short) == 1:
        tok = short[0]
        if len(tok) < 3:
            return False
        if tok == long[0] or tok == long[-1]:
            return True
        if skel and len(tok) >= 4 and (
            _surname_skeleton(tok) == _surname_skeleton(long[0])
            or _surname_skeleton(tok) == _surname_skeleton(long[-1])
        ):
            return True
        if same_shirt and len(tok) >= 4 and any(
            len(lt) >= 4 and (lt.startswith(tok) or tok.startswith(lt)) for lt in long
        ):
            return True
        return False

    # Multi-token injective subset rule: EVERY token of the shorter name matches a distinct token of the longer name.
    # Preserves "L. Díaz" / "Luis Díaz Marulanda" and "H. Son" / "Son Heung-Min";
    # REJECTS "Kim Min-Jae" / "Kim Kyeong-Min", "Salah Mohsen" / "Mohamed Salah", "Abdulelah" / "Abdulmalik".
    return _tokens_match_injective(short, long, allow_skeleton=skel)


def _is_weak_player_name(name_a: str, name_b: str) -> bool:
    """True when either name is a single-token mononym or carries a 1-letter initial (e.g. 'M. Sangaré')."""
    ta, tb = _name_tokens(name_a), _name_tokens(name_b)
    if len(ta) <= 1 or len(tb) <= 1:
        return True
    return any(len(t) == 1 for t in ta) or any(len(t) == 1 for t in tb)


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


_RECOGNIZED_UNPLAYED_RAW_STATUSES = frozenset({
    "", "fixture", "scheduled", "not_started", "not started", "upcoming", "pre-match", "prematch", "tbd", "postponed",
})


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
    if s in ("suspended", "interrupted"):
        return "suspended"
    if s in ("awarded",):
        return "awarded"
    return "not_started"


def _is_recognized_unplayed_raw(raw: str | None) -> bool:
    return (raw or "").strip().lower() in _RECOGNIZED_UNPLAYED_RAW_STATUSES


_PLAYOFF_ROUND_RE = re.compile(
    r"\b(play[\s-]?off|championship\s+group|relegation\s+group|promotion|knockout|quarter[\s-]?final|semi[\s-]?final|final|1/16|1/8|1/4|1/2|round\s+of\s+\d+|group\s+[a-z0-9]|apertura|clausura|torneo|liguilla)\b",
    re.IGNORECASE,
)


def _find_played_fact_mids(conn, sid_mid_pairs: list[tuple[int, int]]) -> set[int]:
    """Partition-pruned (season_id, match_id) EXISTS check across ALL played-fact tables (never scans 119M match_actions!)."""
    if not sid_mid_pairs:
        return set()
    sids = [int(s) for s, _m in sid_mid_pairs]
    mids = [int(m) for _s, m in sid_mid_pairs]
    return {
        r[0]
        for r in conn.execute(
            """SELECT c.mid
               FROM unnest(%s::smallint[], %s::integer[]) AS c(sid, mid)
               WHERE EXISTS (SELECT 1 FROM core.lineup_players x WHERE x.season_id = c.sid AND x.match_id = c.mid)
                  OR EXISTS (SELECT 1 FROM core.team_match_stats x WHERE x.season_id = c.sid AND x.match_id = c.mid)
                  OR EXISTS (SELECT 1 FROM core.player_match_stats x WHERE x.season_id = c.sid AND x.match_id = c.mid)
                  OR EXISTS (SELECT 1 FROM core.match_events x WHERE x.season_id = c.sid AND x.match_id = c.mid)
                  OR EXISTS (SELECT 1 FROM core.shots x WHERE x.season_id = c.sid AND x.match_id = c.mid)
                  OR EXISTS (SELECT 1 FROM core.match_actions x WHERE x.season_id = c.sid AND x.match_id = c.mid)
                  OR EXISTS (SELECT 1 FROM core.opta_lineup_details x WHERE x.season_id = c.sid AND x.match_id = c.mid)
                  OR EXISTS (SELECT 1 FROM core.opta_player_match_extra x WHERE x.season_id = c.sid AND x.match_id = c.mid)
                  OR EXISTS (SELECT 1 FROM core.opta_player_xmetrics x WHERE x.season_id = c.sid AND x.match_id = c.mid)
                  OR EXISTS (SELECT 1 FROM core.opta_shot_aggregates x WHERE x.season_id = c.sid AND x.match_id = c.mid)""",
            (sids, mids),
        )
    }


def _find_playoff_editions(conn, ed_ids: list[int]) -> set[int]:
    """Evaluate non-regular stage & playoff/knockout/split round guards in Python (avoids PostgreSQL POSIX regex \\b trap!)."""
    if not ed_ids:
        return set()
    out: set[int] = set()
    for ed_id, stage, rname in conn.execute(
        "SELECT competition_season_id, stage::text, name FROM core.rounds WHERE competition_season_id = ANY(%s)",
        (ed_ids,),
    ):
        if (stage is not None and stage != "regular") or _PLAYOFF_ROUND_RE.search(rname or ""):
            out.add(ed_id)
    return out


def _find_regular_edition_reschedules(
    ed_meta: dict[int, tuple[str | None, str | None, bool]],
    pitch_rows_by_ed: dict[int, list[tuple]],
    opta_rows_by_ed: dict[int, list[tuple]],
    linked_pitch_mids: set[int],
    linked_opta_ids: set,
) -> list[tuple]:
    """Pure data-driven Tier 5 regularity sweep for long-range unplayed reschedules (> 21d, PN-49).

    Row tuple format: (row_id, season_id, home_team_id, away_team_id, match_date, status, home_score, away_score, has_played_facts).
    Returns [(opta_id, pitch_mid, season_id, edition_id), ...].
    """
    unplayed = {"not_started", "postponed"}
    matches_out: list[tuple] = []

    for ed_id in sorted(set(pitch_rows_by_ed) & set(opta_rows_by_ed)):
        comp_kind, comp_name, has_playoff = ed_meta.get(ed_id, (None, None, True))
        if comp_kind == "cup" or _is_domestic_cup_comp(comp_name or "") or has_playoff:
            continue

        p_rows = pitch_rows_by_ed[ed_id]
        o_rows = opta_rows_by_ed[ed_id]
        if not p_rows or not o_rows:
            continue

        unlinked_p = [r for r in p_rows if r[0] not in linked_pitch_mids]
        unlinked_o = [r for r in o_rows if r[0] not in linked_opta_ids]
        if not unlinked_p or not unlinked_o or len(unlinked_p) != len(unlinked_o):
            continue

        p_teams = {r[2] for r in p_rows} | {r[3] for r in p_rows}
        o_teams = {r[2] for r in o_rows} | {r[3] for r in o_rows}
        if p_teams != o_teams or len(p_teams) < 6:
            continue
        n_teams = len(p_teams)
        expected_pairs = n_teams * (n_teams - 1)

        p_pair_counts = Counter((r[2], r[3]) for r in p_rows if r[2] != r[3])
        o_pair_counts = Counter((r[2], r[3]) for r in o_rows if r[2] != r[3])
        if len(p_pair_counts) != expected_pairs or len(o_pair_counts) != expected_pairs:
            continue
        k_vals = set(p_pair_counts.values()) | set(o_pair_counts.values())
        if len(k_vals) != 1:
            continue
        k = next(iter(k_vals))
        if k not in (1, 2):
            continue
        if len(p_rows) != expected_pairs * k or len(o_rows) != expected_pairs * k:
            continue

        # All-or-nothing 1-to-1 pairing of unlinked unplayed fixtures (must empty BOTH providers' unlinked sets!)
        up_by_pair: dict[tuple[int, int], list[tuple]] = defaultdict(list)
        uo_by_pair: dict[tuple[int, int], list[tuple]] = defaultdict(list)
        for r in unlinked_p:
            up_by_pair[(r[2], r[3])].append(r)
        for r in unlinked_o:
            uo_by_pair[(r[2], r[3])].append(r)

        if set(up_by_pair) != set(uo_by_pair):
            continue

        ed_pairs: list[tuple] = []
        valid_ed = True
        for pair_key in sorted(up_by_pair):
            plist = up_by_pair[pair_key]
            olist = uo_by_pair[pair_key]
            if len(plist) != 1 or len(olist) != 1:
                valid_ed = False
                break
            pr, orow = plist[0], olist[0]
            # Strictly unplayed/postponed, NULL scores, zero played facts on BOTH sides!
            if pr[5] not in unplayed or orow[5] not in unplayed:
                valid_ed = False
                break
            if pr[6] is not None or pr[7] is not None or orow[6] is not None or orow[7] is not None:
                valid_ed = False
                break
            if pr[8] or orow[8]:
                valid_ed = False
                break
            ed_pairs.append((orow[0], pr[0], pr[1], ed_id))

        if valid_ed:
            matches_out.extend(ed_pairs)

    return matches_out


def reconcile_matches(
    conn,
    fixtures: list[dict],
    comp_map: dict[str, int],
    team_map: dict[str, int],
    season_cache: set[int],
) -> tuple[dict[str, tuple[int, int]], dict]:
    """Reconcile eligible Opta fixtures into core.matches using shared slot locks, tiered windows, and Tier 5 regularity sweep (PN-43/PN-48/PN-49)."""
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

    # Preload competition_seasons & venues/referees
    editions = {
        (cid, sid): eid
        for eid, cid, sid in conn.execute("SELECT id, competition_id, season_id FROM core.competition_seasons")
    }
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
    unplayed_statuses = {"not_started", "postponed"}

    # Prepare deduplicated eligible fixtures first so we can acquire shared edition locks in deterministic order!
    prepared: list[dict] = []
    slot_keys: set[int] = set()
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
        slot_keys.add(ed_id)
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

    # PN-48: Acquire bounded, sorted EDITION-level advisory locks (identical to Store.save_matches & repair)
    # BEFORE reading DB match state or taking parent locks (zero lock-pool exhaustion & zero AB/BA deadlock!).
    for ed_id in sorted(slot_keys):
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"fixture_ed:{ed_id}",))

    # Preload ALL Opta-linked matches (current AND historical is_current=false aliases so demoted keys never recreate duplicates!)
    linked: dict[str, tuple[int, int]] = {}
    alias_opta_keys: set[str] = set()
    existing_rows: dict[int, tuple] = {}
    opta_keys_by_ed: dict[int, dict[str, tuple]] = defaultdict(dict)
    for (
        pkey, is_cur, mid, sid, status, mday, hs, as_, hs_ht, as_ht, vid, rid, att, src, ed_id, htid, atid, fin_at
    ) in conn.execute(
        """SELECT p.provider_key, p.is_current, m.id, m.season_id, m.status::text, m.match_date,
                  m.home_score, m.away_score, m.home_score_ht, m.away_score_ht,
                  m.venue_id, m.referee_id, m.attendance, m.source::text, m.competition_season_id,
                  m.home_team_id, m.away_team_id, m.first_finished_at
           FROM core.provider_ids p
           JOIN core.matches m ON m.id = p.entity_id
           WHERE p.entity_type='match' AND p.provider='opta'
           ORDER BY p.is_current DESC, p.updated_at DESC"""
    ):
        if pkey not in linked:
            linked[pkey] = (mid, sid)
            if not is_cur:
                alias_opta_keys.add(pkey)
        chtid, catid = _canon_team(htid), _canon_team(atid)
        if mid not in existing_rows:
            existing_rows[mid] = (status, mday, hs, as_, hs_ht, as_ht, vid, rid, att, src, ed_id, sid, chtid, catid)
        if is_cur and ed_id and chtid and catid and pkey not in opta_keys_by_ed[ed_id]:
            opta_keys_by_ed[ed_id][pkey] = (
                pkey, sid, chtid, catid, mday, status, hs, as_,
                bool(fin_at is not None or hs_ht is not None or as_ht is not None),
            )
    opta_linked_mids: set[int] = {mid for pkey, (mid, _) in linked.items() if pkey not in alias_opta_keys}

    pitch_mids: set[int] = {
        r[0]
        for r in conn.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND is_current"
        )
    }

    # Governed half-time scores (core.match_score_selections, 186): never overwrite selected arbitration cells.
    governed_ht_mids: set[int] = {
        r[0]
        for r in conn.execute("SELECT match_id FROM core.match_score_selections WHERE score_phase = 'half_time'")
    }

    # Preload all Vega matches (season >= 2021) for O(1) schedule lookup & Tier 5 regularity sweep
    by_teams: dict[tuple[int, int], list[tuple[int, int, int, date | None, int | None, int | None, str]]] = defaultdict(list)
    pitch_rows_by_ed: dict[int, list[tuple]] = defaultdict(list)
    for (
        mid, sid, htid, atid, mday, hs, as_, status, hs_ht, as_ht, vid, rid, att, src, ed_id, fin_at
    ) in conn.execute(
        """SELECT id, season_id, home_team_id, away_team_id, match_date, home_score, away_score,
                  status::text, home_score_ht, away_score_ht, venue_id, referee_id, attendance,
                  source::text, competition_season_id, first_finished_at
           FROM core.matches WHERE season_id >= 2021"""
    ):
        chtid, catid = _canon_team(htid), _canon_team(atid)
        if chtid and catid:
            by_teams[(chtid, catid)].append((mid, sid, ed_id, mday, hs, as_, status))
            if mid in pitch_mids and ed_id:
                pitch_rows_by_ed[ed_id].append((
                    mid, sid, chtid, catid, mday, status, hs, as_,
                    bool(fin_at is not None or hs_ht is not None or as_ht is not None),
                ))
        if mid not in existing_rows:
            existing_rows[mid] = (status, mday, hs, as_, hs_ht, as_ht, vid, rid, att, src, ed_id, sid, chtid, catid)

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

    quarantined_opta_mids: set[str] = set()
    prepared_by_key = {it["opta_mid"]: it for it in prepared}

    def _resolve_two_way_match_pass(proposals: dict[str, list[tuple[int, int, int]]]):
        """Two-directional ambiguity check (Astra P1 #4): record ALL minimum-distance edges at BOTH ends BEFORE
        filtering left-ambiguous Opta keys so an ambiguous left fixture still blocks a contested right target!"""
        left_ambiguous: set[str] = set()
        by_vega: dict[int, list[tuple[int, str, int]]] = defaultdict(list)
        for opta_mid, cands in proposals.items():
            cands.sort(key=lambda x: (x[0], x[1]))
            min_dd = cands[0][0]
            # Record ALL minimum-distance candidates on the reverse side before quarantining left-ambiguous Opta keys!
            for dd, vmid, esid in cands:
                if dd == min_dd:
                    by_vega[vmid].append((dd, opta_mid, esid))
            if len(cands) > 1:
                left_ambiguous.add(opta_mid)
                it = prepared_by_key[opta_mid]
                fx = it["fx"]
                record_review(
                    conn, "match", "opta", opta_mid, f"{fx['home_team']} vs {fx['away_team']}",
                    [c[1] for c in cands], "AMBIGUOUS_MATCH_CANDIDATES", context=f"date={it['mday']}"
                )
                stats["quarantined_match"] += 1
                quarantined_opta_mids.add(opta_mid)

        for vmid, ops in by_vega.items():
            ops.sort(key=lambda x: (x[0], x[1]))
            if len(ops) == 1:
                _dd, opta_mid, esid = ops[0]
                if opta_mid in left_ambiguous:
                    continue
                new_links.append((opta_mid, vmid))
                linked[opta_mid] = (vmid, esid)
                opta_linked_mids.add(vmid)
                stats["matched_existing"] += 1
            else:
                if ops[0][0] < ops[1][0]:
                    _dd, opta_mid, esid = ops[0]
                    if opta_mid in left_ambiguous:
                        continue
                    new_links.append((opta_mid, vmid))
                    linked[opta_mid] = (vmid, esid)
                    opta_linked_mids.add(vmid)
                    stats["matched_existing"] += 1
                else:
                    # Equidistant collision targeting the same PitchAPI match -> quarantine ALL tied Opta fixtures!
                    for _dd, opta_mid, _esid in ops:
                        if opta_mid in quarantined_opta_mids:
                            continue
                        it = prepared_by_key[opta_mid]
                        fx = it["fx"]
                        record_review(
                            conn, "match", "opta", opta_mid, f"{fx['home_team']} vs {fx['away_team']}",
                            [vmid], "AMBIGUOUS_MATCH_CANDIDATES", context=f"date={it['mday']};tie_target={vmid}"
                        )
                        stats["quarantined_match"] += 1
                        quarantined_opta_mids.add(opta_mid)

    # Pass 1 (Global Tier 1: ±2d same edition, or ±1d cross-edition with exact scores/same day) — two-directional!
    p1_proposals: dict[str, list[tuple[int, int, int]]] = {}
    for item in prepared:
        opta_mid = item["opta_mid"]
        if opta_mid in linked or not item["mday"]:
            continue
        htid, atid, sid, ed_id = item["htid"], item["atid"], item["sid"], item["ed_id"]
        mday, hs, as_, status = item["mday"], item["hs"], item["as_"], item["status"]
        pool = [c for c in by_teams.get((htid, atid), ()) if c[0] not in opta_linked_mids]
        cands = [
            (abs((mday - em_day).days), mid, m_sid)
            for mid, m_sid, em_ed_id, em_day, em_hs, em_as, _em_st in pool
            if em_ed_id == ed_id and em_day and abs((mday - em_day).days) <= 2 and _scores_ok(hs, as_, em_hs, em_as)
        ]
        if not cands:
            cands = [
                (abs((mday - em_day).days), mid, m_sid)
                for mid, m_sid, _em_ed_id, em_day, em_hs, em_as, em_st in pool
                if m_sid == sid and em_day and abs((mday - em_day).days) <= 1
                and (
                    (hs is not None and as_ is not None and (em_hs, em_as) == (hs, as_))
                    or (em_day == mday and status in unplayed_statuses and em_st in unplayed_statuses)
                )
            ]
        if cands:
            p1_proposals[opta_mid] = cands
    _resolve_two_way_match_pass(p1_proposals)

    # Pass 2 (Tiers 2-4 on remaining unlinked fixtures) — two-directional!
    p2_proposals: dict[str, list[tuple[int, int, int]]] = {}
    for item in prepared:
        opta_mid = item["opta_mid"]
        if opta_mid in quarantined_opta_mids or opta_mid in linked or not item["mday"]:
            continue
        fx = item["fx"]
        sid, ed_id, htid, atid = item["sid"], item["ed_id"], item["htid"], item["atid"]
        status, mday, hs, as_ = item["status"], item["mday"], item["hs"], item["as_"]
        pool = [c for c in by_teams.get((htid, atid), ()) if c[0] not in opta_linked_mids]
        candidates: list[tuple[int, int, int]] = []
        # Tier 2 (PN-43): same edition, ±14 days with exact matching non-NULL scores
        if hs is not None and as_ is not None:
            candidates = [
                (abs((mday - em_day).days), mid, m_sid)
                for mid, m_sid, em_ed_id, em_day, em_hs, em_as, _em_st in pool
                if em_ed_id == ed_id and em_day and abs((mday - em_day).days) <= 14 and (em_hs, em_as) == (hs, as_)
            ]
        # Tier 3 (PN-43): same edition, ±21 days when BOTH sides are unplayed/postponed (never attach future fixture to finished match!)
        if not candidates and status in unplayed_statuses:
            candidates = [
                (abs((mday - em_day).days), mid, m_sid)
                for mid, m_sid, em_ed_id, em_day, em_hs, em_as, em_st in pool
                if em_ed_id == ed_id and em_day and abs((mday - em_day).days) <= 21
                and em_st in unplayed_statuses and _scores_ok(hs, as_, em_hs, em_as)
            ]
        # Tier 4 (PN-43): neutral-venue swapped home/away within ±2 days with exact reversed scores
        if not candidates and fx.get("venue_neutral") and hs is not None and as_ is not None:
            for mid, m_sid, em_ed_id, em_day, em_hs, em_as, _em_st in by_teams.get((atid, htid), ()):
                if mid not in opta_linked_mids and em_ed_id == ed_id and em_day and abs((mday - em_day).days) <= 2 and (em_hs, em_as) == (as_, hs):
                    candidates.append((abs((mday - em_day).days), mid, m_sid))
        if candidates:
            p2_proposals[opta_mid] = candidates
    _resolve_two_way_match_pass(p2_proposals)

    # Pass 3 (Tier 5, PN-49): Data-driven edition regularity sweep for long-range unplayed reschedules (> 21 days)
    tier5_linked_mids: set[int] = set()
    tier5_cand_eds = sorted({
        item["ed_id"]
        for item in prepared
        if item["opta_mid"] not in linked
        and item["opta_mid"] not in quarantined_opta_mids
        and item["status"] in unplayed_statuses
        and _is_recognized_unplayed_raw(item["fx"].get("match_status"))
        and item["ed_id"] in pitch_rows_by_ed
    })
    if tier5_cand_eds:
        # Pre-filter to structurally regular editions BEFORE querying DB fact tables!
        ed_meta: dict[int, tuple[str | None, str | None, bool]] = {}
        playoff_eds = _find_playoff_editions(conn, tier5_cand_eds)
        for ed_id, ckind, cname in conn.execute(
            """SELECT cs.id, c.kind::text, c.name
               FROM core.competition_seasons cs
               JOIN core.competitions c ON c.id = cs.competition_id
               WHERE cs.id = ANY(%s)""",
            (tier5_cand_eds,),
        ):
            ed_meta[ed_id] = (ckind, cname, ed_id in playoff_eds)

        t5_opta_by_ed: dict[int, list[tuple]] = {}
        for ed_id in tier5_cand_eds:
            merged_opta = dict(opta_keys_by_ed.get(ed_id, {}))
            for item in prepared:
                if item["ed_id"] == ed_id and item["opta_mid"] not in quarantined_opta_mids and item["opta_mid"] not in alias_opta_keys:
                    # Unknown raw status string (e.g. 'Interrupted') is treated as non-unplayed for Tier 5!
                    eff_t5_status = item["status"] if (item["status"] not in unplayed_statuses or _is_recognized_unplayed_raw(item["fx"].get("match_status"))) else "unknown"
                    merged_opta[item["opta_mid"]] = (
                        item["opta_mid"], item["sid"], item["htid"], item["atid"],
                        item["mday"], eff_t5_status, item["hs"], item["as_"],
                        bool(item["hs_ht"] is not None or item["as_ht"] is not None),
                    )
            t5_opta_by_ed[ed_id] = list(merged_opta.values())

        # First pass in-memory regularity filter (cheap!) so we only probe played facts on actually qualifying editions
        pre_pairs = _find_regular_edition_reschedules(
            ed_meta,
            {ed_id: pitch_rows_by_ed[ed_id] for ed_id in tier5_cand_eds},
            t5_opta_by_ed,
            opta_linked_mids,
            set(linked.keys()) - alias_opta_keys,
        )
        if pre_pairs:
            qual_eds = sorted({ed_id for _om, _pm, _sid, ed_id in pre_pairs})
            cand_sid_mids = [(sid, pm) for _om, pm, sid, _ed in pre_pairs]
            played_fact_mids = _find_played_fact_mids(conn, cand_sid_mids)
            t5_pitch_checked = {
                ed_id: [(*r[:8], bool(r[8] or r[0] in played_fact_mids)) for r in pitch_rows_by_ed[ed_id]]
                for ed_id in qual_eds
            }
            for opta_mid, vega_mid, existing_sid, _ed_id in _find_regular_edition_reschedules(
                ed_meta, t5_pitch_checked, {ed_id: t5_opta_by_ed[ed_id] for ed_id in qual_eds},
                opta_linked_mids, set(linked.keys()) - alias_opta_keys,
            ):
                new_links.append((opta_mid, vega_mid))
                linked[opta_mid] = (vega_mid, existing_sid)
                opta_linked_mids.add(vega_mid)
                tier5_linked_mids.add(vega_mid)
                stats["matched_existing"] += 1

    # Flush new_links FIRST with RETURNING verification (Astra P1 #9) so updates only run on confirmed bindings!
    if new_links:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   SELECT 'match'::core.entity_type, 'opta'::core.provider, k, i, true
                   FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                   ON CONFLICT DO NOTHING
                   RETURNING provider_key, entity_id""",
                ([p[0] for p in new_links], [p[1] for p in new_links]),
            )
            confirmed_keys = {k for k, _ in cur.fetchall()}
            missed = [k for k, _ in new_links if k not in confirmed_keys]
            if missed:
                actual_rows = {
                    pkey: (amid, asid, ais_cur)
                    for pkey, amid, asid, ais_cur in cur.execute(
                        """SELECT p.provider_key, m.id, m.season_id, p.is_current
                           FROM core.provider_ids p
                           JOIN core.matches m ON m.id = p.entity_id
                           WHERE p.entity_type = 'match' AND p.provider = 'opta' AND p.provider_key = ANY(%s)""",
                        (missed,),
                    ).fetchall()
                }
                need_load_mids: list[int] = []
                for k in missed:
                    if k in actual_rows:
                        amid, asid, ais_cur = actual_rows[k]
                        linked[k] = (amid, asid)
                        if not ais_cur:
                            alias_opta_keys.add(k)
                        elif amid not in existing_rows:
                            need_load_mids.append(amid)
                    else:
                        # Lost 008 partial unique race (target match already holds another current Opta key) -> quarantine!
                        bad_mid = linked.pop(k, (None, None))[0]
                        it = prepared_by_key.get(k)
                        if it:
                            fx = it["fx"]
                            record_review(
                                conn, "match", "opta", k, f"{fx['home_team']} vs {fx['away_team']}",
                                [bad_mid] if bad_mid else [], "MATCH_LINK_CONFLICT", context=f"date={it['mday']}"
                            )
                            stats["quarantined_match"] += 1
                            quarantined_opta_mids.add(k)
                if need_load_mids:
                    for mid, st, mday, hs, as_, hs_ht, as_ht, vid, rid, att, src, ed_id, sid, htid, atid in cur.execute(
                        """SELECT id, status::text, match_date, home_score, away_score, home_score_ht, away_score_ht,
                                  venue_id, referee_id, attendance, source::text, competition_season_id, season_id,
                                  home_team_id, away_team_id
                           FROM core.matches WHERE id = ANY(%s)""",
                        (need_load_mids,),
                    ).fetchall():
                        existing_rows[mid] = (st, mday, hs, as_, hs_ht, as_ht, vid, rid, att, src, ed_id, sid, htid, atid)

    # Pass 4: Build updates & inserts from confirmed links (historical Opta aliases resolve only, NEVER overwrite!)
    rescheduled_watch_updates: list[tuple[date, int]] = []
    for item in prepared:
        opta_mid = item["opta_mid"]
        if opta_mid in quarantined_opta_mids or opta_mid in alias_opta_keys:
            continue
        sid, ed_id, htid, atid = item["sid"], item["ed_id"], item["htid"], item["atid"]
        status, mday, hs, as_, hs_ht, as_ht, att, vid, rid = (
            item["status"], item["mday"], item["hs"], item["as_"],
            item["hs_ht"], item["as_ht"], item["att"], item["vid"], item["rid"],
        )
        vega_mid = linked[opta_mid][0] if opta_mid in linked else None

        if vega_mid is not None:
            cur = existing_rows[vega_mid]
            # Normalize score orientation whenever the canonical match stores home/away reversed (neutral venue!)
            reversed_orient = (cur[12] == atid and cur[13] == htid)
            eff_hs, eff_as = (as_, hs) if reversed_orient else (hs, as_)
            eff_hs_ht, eff_as_ht = (as_ht, hs_ht) if reversed_orient else (hs_ht, as_ht)
            if vega_mid in governed_ht_mids:
                eff_hs_ht, eff_as_ht = cur[4], cur[5]
            new_day = mday or cur[1]
            # Fable P2 / Astra P2: preserve PitchAPI schedule authority on Tier 5 unplayed reschedules so PitchAPI can still publish kickoff_at!
            preserve_source = (vega_mid in tier5_linked_mids and status in unplayed_statuses and cur[0] in unplayed_statuses)
            eff_source = cur[9] if preserve_source else "opta"
            new_vals = (
                status,
                new_day,
                eff_hs if eff_hs is not None else cur[2],
                eff_as if eff_as is not None else cur[3],
                eff_hs_ht if eff_hs_ht is not None else cur[4],
                eff_as_ht if eff_as_ht is not None else cur[5],
                vid if vid is not None else cur[6],
                rid if rid is not None else cur[7],
                att if att is not None else cur[8],
                eff_source,
            )
            if new_vals != cur[:10]:
                updates.append((*new_vals[:9], eff_source, new_day, new_day, status, vega_mid))
                if new_day is not None and new_day != cur[1] and status in unplayed_statuses:
                    rescheduled_watch_updates.append((new_day, vega_mid))
                existing_rows[vega_mid] = (*new_vals, cur[10], cur[11], cur[12], cur[13])
                stats["updated"] += 1
                dirty_matches.add(vega_mid)
                dirty_editions.add(cur[10])
                dirty_team_editions.add((cur[10], cur[12] or htid))
                dirty_team_editions.add((cur[10], cur[13] or atid))
            coverage_pairs.add((cur[11], vega_mid))
            if not preserve_source:
                prov_mids.add(vega_mid)
            team_seasons_pairs.add((cur[12] or htid, cur[10]))
            team_seasons_pairs.add((cur[13] or atid, cur[10]))
        else:
            inserts.append((ed_id, sid, mday, status, htid, atid, hs, as_, hs_ht, as_ht, vid, rid, att, status))
            insert_opta_keys.append((opta_mid, sid, ed_id, htid, atid, mday, hs, as_, status))

    # Flush bulk updates, bulk inserts (via TEMP COPY -> INSERT RETURNING), and deduplicated metadata
    with conn.cursor() as cur:
        if updates:
            # Evaluate core.match_score_selections INSIDE SQL under row lock (kills concurrent HT overwrite!)
            # and cast %s::date explicitly (kills 42P18 on undated fixtures!)
            cur.executemany(
                """UPDATE core.matches
                   SET status=%s, match_date=%s, home_score=%s, away_score=%s,
                       home_score_ht = CASE
                         WHEN EXISTS (SELECT 1 FROM core.match_score_selections s WHERE s.match_id = core.matches.id AND s.score_phase = 'half_time')
                           THEN core.matches.home_score_ht
                         ELSE %s
                       END,
                       away_score_ht = CASE
                         WHEN EXISTS (SELECT 1 FROM core.match_score_selections s WHERE s.match_id = core.matches.id AND s.score_phase = 'half_time')
                           THEN core.matches.away_score_ht
                         ELSE %s
                       END,
                       venue_id=%s, referee_id=%s,
                       attendance=%s, source=%s::core.provider,
                       kickoff_at = CASE WHEN kickoff_at IS NOT NULL AND %s::date IS NOT NULL AND (kickoff_at AT TIME ZONE 'UTC')::date <> %s::date THEN NULL ELSE kickoff_at END,
                       first_finished_at = CASE WHEN %s = 'finished' THEN coalesce(first_finished_at, now()) ELSE first_finished_at END,
                       revision = revision + 1, updated_at = now()
                   WHERE id=%s""",
                updates,
            )
        if rescheduled_watch_updates:
            # Move any existing ops.match_watch to the rescheduled match_date so live polling tracks the new date (Astra P2 #1)!
            cur.executemany(
                """UPDATE ops.match_watch
                   SET kickoff_at = %s::date::timestamp AT TIME ZONE 'UTC',
                       next_check_at = least(next_check_at, %s::date::timestamp AT TIME ZONE 'UTC'),
                       updated_at = now()
                   WHERE match_id = %s""",
                [(d, d, m) for d, m in rescheduled_watch_updates],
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
            created_by_key = {
                meta[0]: (vega_mid, meta)
                for vega_mid, meta in zip(new_ids, insert_opta_keys)
            }
            # Claim provider_ids WITH RETURNING (Astra P1 match_claim_created): delete any orphan newly created row that lost a race!
            cur.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   SELECT 'match'::core.entity_type, 'opta'::core.provider, k, i, true
                   FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                   ON CONFLICT DO NOTHING
                   RETURNING provider_key, entity_id""",
                ([meta[0] for meta in insert_opta_keys], new_ids),
            )
            claimed_created = dict(cur.fetchall())
            lost_created_keys = [meta[0] for meta in insert_opta_keys if meta[0] not in claimed_created]
            for opta_mid, vega_mid in claimed_created.items():
                _, sid, ed_id, htid, atid, mday, hs, as_, status_val = created_by_key[opta_mid][1]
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
            stats["created"] += len(claimed_created)
            if lost_created_keys:
                orphan_mids = [created_by_key[k][0] for k in lost_created_keys]
                cur.execute("DELETE FROM core.matches WHERE id = ANY(%s)", (orphan_mids,))
                for pkey, amid, asid in cur.execute(
                    """SELECT p.provider_key, m.id, m.season_id
                       FROM core.provider_ids p
                       JOIN core.matches m ON m.id = p.entity_id
                       WHERE p.entity_type = 'match' AND p.provider = 'opta' AND p.provider_key = ANY(%s)""",
                    (lost_created_keys,),
                ).fetchall():
                    linked[pkey] = (amid, asid)
                    opta_linked_mids.add(amid)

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


def _load_opta_player_links(conn) -> tuple[dict[str, int], set[int]]:
    """Load ALL Opta player keys (current AND historical is_current=false aliases), following core.players.merged_into (PN-46)."""
    merged_map = dict(
        conn.execute("SELECT id, merged_into FROM core.players WHERE merged_into IS NOT NULL").fetchall()
    )

    def _root_pid(pid: int) -> int:
        seen = set()
        while pid in merged_map and pid not in seen:
            seen.add(pid)
            pid = merged_map[pid]
        return pid

    linked: dict[str, int] = {}
    for pkey, eid in conn.execute(
        """SELECT provider_key, entity_id
           FROM core.provider_ids
           WHERE entity_type = 'player' AND provider = 'opta'
           ORDER BY is_current DESC, updated_at DESC"""
    ):
        if pkey not in linked:
            linked[pkey] = _root_pid(eid)
    return linked, set(linked.values())


def reconcile_players_from_bios(conn, bio_rows: list[dict], country_cache: set[str]) -> tuple[dict[str, int], dict]:
    """Reconcile Opta players via already-linked IDs (including historical aliases) and (birth_date, compatible name) matches (PN-36/PN-46)."""
    apply_resolved_reviews(conn, "opta")
    linked, used_vega_ids = _load_opta_player_links(conn)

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
                if p not in used_vega_ids and _player_names_compatible(name, vn, same_shirt=False, allow_skeleton=True)
            ]
            if len(cands) == 1:
                cand_pid = cands[0]
                claimed = conn.execute(
                    """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                       VALUES ('player', 'opta', %s, %s, true)
                       ON CONFLICT DO NOTHING
                       RETURNING entity_id""",
                    (opta_pid, cand_pid),
                ).fetchone()
                if claimed:
                    vega_pid = claimed[0]
                    linked[opta_pid] = vega_pid
                    used_vega_ids.add(vega_pid)
                    stats["linked_by_dob"] += 1
                else:
                    actual = conn.execute(
                        """SELECT coalesce(p.merged_into, pi.entity_id)
                           FROM core.provider_ids pi
                           JOIN core.players p ON p.id = pi.entity_id
                           WHERE pi.entity_type = 'player' AND pi.provider = 'opta' AND pi.provider_key = %s""",
                        (opta_pid,),
                    ).fetchone()
                    if actual:
                        vega_pid = actual[0]
                        linked[opta_pid] = vega_pid
                        used_vega_ids.add(vega_pid)
            elif len(cands) > 1:
                record_review(
                    conn, "player", "opta", opta_pid, name, cands, "AMBIGUOUS_PLAYER_DOB", context=f"dob={dob}"
                )
                stats["ambiguous_dob"] += 1
                continue

        if vega_pid is not None:
            _enrich_player_bio(conn, vega_pid, name, dob, country, height, vega_players, country_cache, opta_pid=opta_pid)
            stats["enriched"] += 1

    return linked, stats


def _enrich_player_bio(
    conn,
    vega_pid,
    name,
    dob,
    country,
    height,
    vega_players,
    country_cache,
    *,
    opta_pid: str | None = None,
    skip_name_check: bool = False,
):
    """Strict non-destructive bio enrichment (PN-46): fresh locked read, SQL COALESCE-only fields, upgrade abbreviated->full only, review on conflicts."""
    live = conn.execute(
        "SELECT name, birth_date, country_code, height_cm FROM core.players WHERE id = %s FOR UPDATE",
        (vega_pid,),
    ).fetchone()
    if live is None:
        return
    cur_name, cur_dob, cur_country, cur_height = live
    vega_players[vega_pid] = (cur_name, cur_dob, cur_country, cur_height)
    review_key = opta_pid or f"pid:{vega_pid}"

    # Hard guard 1: never overwrite or write through a conflicting DOB (> 1 day difference)
    if dob is not None and cur_dob is not None and abs((dob - cur_dob).days) > 1:
        record_review(
            conn, "player", "opta", review_key, name or cur_name or review_key,
            [vega_pid], "PLAYER_BIO_CONFLICT", context=f"cur_dob={cur_dob};incoming_dob={dob}",
        )
        return

    # Hard guard 2: never overwrite or write through an incompatible name (unless binding was corroborated by multi-match shirt nickname consensus!)
    name_compat = not (name and cur_name) or _player_names_compatible(name, cur_name, same_shirt=False, allow_skeleton=True)
    if not name_compat and not skip_name_check:
        record_review(
            conn, "player", "opta", review_key, name,
            [vega_pid], "PLAYER_BIO_CONFLICT", context=f"cur_name={cur_name};incoming_name={name}",
        )
        return

    # Persist distinct compatible Opta spelling (or corroborated nickname) if not yet stored (avoids write amplification via WHERE NOT EXISTS)
    if name and cur_name and name != cur_name and (name_compat or skip_name_check):
        conn.execute(
            """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
               SELECT 'player'::core.entity_type, %s, %s, lower(%s), 'source_spelling'::core.name_kind, 'opta'::core.provider
               WHERE NOT EXISTS (
                 SELECT 1 FROM core.entity_names
                 WHERE entity_type = 'player' AND entity_id = %s AND normalized = lower(%s)
               )
               ON CONFLICT DO NOTHING""",
            (vega_pid, name, name, vega_pid, name),
        )

    # Upgrade display name ONLY from empty or abbreviated initial ("A. Güler") -> compatible full name ("Arda Güler")
    if not cur_name:
        new_name = name
    elif name and name_compat and _is_abbreviated_player_name(cur_name) and not _is_abbreviated_player_name(name):
        new_name = name
    else:
        new_name = cur_name

    # Strict COALESCE-only for bio fields (never overwrite existing DOB, country_code, or height_cm)
    new_dob = cur_dob or dob
    new_country = cur_country or country
    new_height = cur_height or height

    if (new_name, new_dob, new_country, new_height) == (cur_name, cur_dob, cur_country, cur_height):
        return

    if new_country:
        ensure_country(conn, new_country, country_cache)
    updated = conn.execute(
        """UPDATE core.players
           SET name = %s,
               birth_date = coalesce(birth_date, %s),
               country_code = coalesce(country_code, %s),
               height_cm = coalesce(height_cm, %s),
               updated_at = now()
           WHERE id = %s
           RETURNING name, birth_date, country_code, height_cm""",
        (new_name, dob, country, height, vega_pid),
    ).fetchone()
    if updated:
        vega_players[vega_pid] = updated


def reconcile_players_for_appearances(
    conn,
    appearances: list[dict],
    bio_map: dict[str, dict],
    country_cache: set[str],
    *,
    state: dict | None = None,
) -> dict[str, int]:
    """Resolve Opta player IDs using non-greedy mutual-best lineup corroboration, DOB veto, coverage check, claim-before-enrich, or batched creation (PN-36/PN-46)."""
    if state is None or "linked" not in state:
        apply_resolved_reviews(conn, "opta")
        linked, used_vega_ids = _load_opta_player_links(conn)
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

    # Group appearances by unlinked Opta player_id — ALSO check bio-first pre-linked players for hard positive shirt
    # conflicts against PitchAPI lineups when the player has ZERO prior core.opta_lineup_details (Astra P1 bio_first_veto)!
    by_opta_pid: dict[str, list[dict]] = defaultdict(list)
    linked_apps_by_opid: dict[str, list[dict]] = defaultdict(list)
    all_pids = set()
    for app in appearances:
        opid = app["player_id"]
        if not opid:
            continue
        all_pids.add(opid)
        if opid not in linked:
            by_opta_pid[opid].append(app)
        else:
            linked_apps_by_opid[opid].append(app)

    if linked_apps_by_opid:
        linked_check_mids = sorted({
            a["vega_match_id"]
            for rows in linked_apps_by_opid.values()
            for a in rows
            if a.get("vega_match_id") and (a.get("shirt_number") or 0) > 0
        })
        if linked_check_mids:
            # Find which pre-linked vpids already have a different positive shirt on the same (match_id, team_id)
            linked_vpids = sorted({linked[opid] for opid in linked_apps_by_opid})
            pitch_shirt_by_mtp: dict[tuple[int, int, int], int] = {}
            for mid, tid, pid, sh in conn.execute(
                """SELECT match_id, team_id, player_id, shirt_number
                   FROM core.lineup_players
                   WHERE match_id = ANY(%s) AND player_id = ANY(%s) AND shirt_number > 0""",
                (linked_check_mids, linked_vpids),
            ).fetchall():
                pitch_shirt_by_mtp[(mid, tid, pid)] = sh
            suspect_opids: list[tuple[str, int, int, int]] = []
            for opid, rows in linked_apps_by_opid.items():
                vpid = linked[opid]
                same_sh = 0
                diff_sh = 0
                sample_pair = (0, 0)
                for a in rows:
                    mid, tid, sh = a.get("vega_match_id"), a.get("vega_team_id"), a.get("shirt_number")
                    if not mid or not tid or not sh or sh <= 0:
                        continue
                    psh = pitch_shirt_by_mtp.get((mid, tid, vpid))
                    if psh and psh > 0:
                        if psh == sh:
                            same_sh += 1
                        else:
                            diff_sh += 1
                            sample_pair = (psh, sh)
                if diff_sh > 0 and same_sh == 0:
                    suspect_opids.append((opid, vpid, sample_pair[0], sample_pair[1]))
            if suspect_opids:
                sus_vpids = sorted({v for _o, v, _p, _s in suspect_opids})
                has_opta_hist = {
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT player_id FROM core.opta_lineup_details WHERE player_id = ANY(%s)",
                        (sus_vpids,),
                    ).fetchall()
                }
                for opid, vpid, psh, osh in suspect_opids:
                    if vpid in has_opta_hist:
                        continue
                    # Bio-only pre-link contradicted by live lineup positive shirt -> revoke bio link & quarantine!
                    conn.execute(
                        "DELETE FROM core.provider_ids WHERE entity_type = 'player' AND provider = 'opta' AND provider_key = %s AND entity_id = %s",
                        (opid, vpid),
                    )
                    linked.pop(opid, None)
                    used_vega_ids.discard(vpid)
                    b = bio_map.get(opid) or {}
                    cname = b.get("player_name") or next((r.get("player_name") for r in linked_apps_by_opid[opid] if r.get("player_name")), opid)
                    record_review(
                        conn, "player", "opta", opid, cname, [vpid],
                        "BIO_LINEUP_SHIRT_CONFLICT", context=f"pitch_shirt={psh};opta_shirt={osh}",
                    )

    # Enrich already-linked players once per sync if bios available
    if bio_map:
        for opid in all_pids:
            if opid in linked and opid in bio_map and opid not in enriched_pids:
                b = bio_map[opid]
                _enrich_player_bio(
                    conn, linked[opid], b["player_name"], b["dob"], b["country_code"], b["height_cm"],
                    vega_players, country_cache, opta_pid=opid,
                )
                enriched_pids.add(opid)

    if not by_opta_pid:
        return linked

    # Fetch existing active core.lineup_players on the matched Vega matches touched by unlinked players
    touched_mids = sorted({a["vega_match_id"] for rows in by_opta_pid.values() for a in rows if a.get("vega_match_id")})
    match_lineups: dict[tuple[int, int], list[tuple[int, str, int | None]]] = defaultdict(list)
    if touched_mids:
        for i in range(0, len(touched_mids), 5000):
            chunk = touched_mids[i : i + 5000]
            for mid, tid, pid, pname, shirt in conn.execute(
                """SELECT lp.match_id, lp.team_id, lp.player_id, p.name, lp.shirt_number
                   FROM core.lineup_players lp
                   JOIN core.players p ON p.id = lp.player_id AND p.merged_into IS NULL
                   WHERE lp.match_id = ANY(%s)""",
                (chunk,),
            ):
                if tid and pname:
                    match_lineups[(mid, tid)].append((pid, pname, shirt))

    # Extract per-opid metadata and build ALL candidate (opid, vpid) edges globally (non-greedy!)
    opta_meta: dict[str, tuple[str | None, str | None, date | None, str | None, int | None]] = {}
    name_edges: dict[str, dict[int, int]] = defaultdict(dict)       # opid -> {vpid: score}
    shirt_edges: dict[str, dict[int, int]] = defaultdict(dict)      # opid -> {vpid: shirt_only_cnt}
    global_vetoed_pairs: set[tuple[str, int]] = set()               # retained across ALL stages including DOB fallback (Astra P1 #8)!
    quarantined_opids: set[str] = set()

    for opid, rows in by_opta_pid.items():
        bio = bio_map.get(opid)
        bio_name = bio["player_name"] if bio and bio.get("player_name") else None
        obs_fallback = next((r["player_name"] for r in rows if r.get("player_name")), None)
        canonical_name = bio_name or obs_fallback
        dob = bio.get("dob") if bio else None
        country = bio.get("country_code") if bio else None
        height = bio.get("height_cm") if bio else None
        opta_meta[opid] = (canonical_name, bio_name, dob, country, height)

        # Deduplicate appearances per (match_id, team_id)
        mt_obs: dict[tuple[int, int], tuple[str, int | None]] = {}
        for r in rows:
            mid, tid = r.get("vega_match_id"), r.get("vega_team_id")
            if not mid or not tid or (mid, tid) in mt_obs:
                continue
            mt_obs[(mid, tid)] = (r.get("player_name") or canonical_name or "", r.get("shirt_number"))

        pitch_mts = [mt for mt in mt_obs if mt in match_lineups]
        if not pitch_mts:
            continue

        cand_shared: Counter = Counter()
        cand_same_shirt: Counter = Counter()
        cand_shirt_conflict: Counter = Counter()
        cand_name_score: Counter = Counter()
        cand_shirt_only: Counter = Counter()
        cand_vetoed: set[int] = set()
        cand_vname: dict[int, str] = {}

        for mt in pitch_mts:
            obs_name, shirt = mt_obs[mt]
            for vpid, vname, vshirt in match_lineups[mt]:
                if vpid in used_vega_ids:
                    continue
                cand_vname[vpid] = vname
                cand_shared[vpid] += 1
                # Hard DOB veto (> 1 day difference)
                v_info = vega_players.get(vpid)
                v_dob = v_info[1] if v_info else None
                if dob is not None and v_dob is not None and abs((dob - v_dob).days) > 1:
                    cand_vetoed.add(vpid)
                    global_vetoed_pairs.add((opid, vpid))
                    continue
                # Track positive shirt conflicts; ratio-vetoed below (allows 1 noisy shirt out of 9 agreements, blocks 0/1 or 1/1!)
                if shirt is not None and vshirt is not None and shirt > 0 and vshirt > 0 and shirt != vshirt:
                    cand_shirt_conflict[vpid] += 1
                    continue
                same_shirt = _valid_same_shirt(shirt, vshirt)
                if same_shirt:
                    cand_same_shirt[vpid] += 1
                obs_compat = _player_names_compatible(obs_name, vname, same_shirt=same_shirt, allow_skeleton=same_shirt)
                # If bio provides a full name, require it to ALSO be compatible so an abbreviated lineup name ("M. Sangaré")
                # can never sneak past a contradicting full bio name ("Mustapha Sangaré" vs "Mamadou Sangaré")!
                bio_compat = (
                    True
                    if not bio_name or _is_abbreviated_player_name(bio_name)
                    else _player_names_compatible(bio_name, vname, same_shirt=same_shirt, allow_skeleton=same_shirt)
                )
                if obs_compat and bio_compat:
                    cand_name_score[vpid] += 3 if same_shirt else 1
                elif same_shirt:
                    cand_shirt_only[vpid] += 1

        n_pitch_mts = len(pitch_mts)
        for vpid, shared_cnt in cand_shared.items():
            if vpid in cand_vetoed:
                continue
            # Shirt-conflict ratio veto (Fable P2): tolerate isolated noisy shirt only with >= 3 same-shirt matches & <= 20% conflict rate!
            sh_conf = cand_shirt_conflict.get(vpid, 0)
            sh_same = cand_same_shirt.get(vpid, 0)
            if sh_conf > 0 and (sh_same < 3 or (sh_conf / (sh_same + sh_conf)) > 0.20):
                global_vetoed_pairs.add((opid, vpid))
                continue
            # Coverage check (PN-46): when Opta player has >= 2 PitchAPI-covered matches, candidate must appear on >= 75%
            if n_pitch_mts >= 2 and (shared_cnt / n_pitch_mts) < 0.75:
                continue
            v_info = vega_players.get(vpid)
            v_dob = v_info[1] if v_info else None
            dob_eq = dob is not None and v_dob is not None and abs((dob - v_dob).days) <= 1
            vname_cur = cand_vname.get(vpid, "")
            ref_name = canonical_name or ""
            if cand_name_score.get(vpid, 0) > 0:
                weak = _is_weak_player_name(ref_name, vname_cur)
                if weak and not (
                    dob_eq
                    or sh_same >= 2
                    or shared_cnt >= 3
                    or (sh_same >= 1 and n_pitch_mts == 1)
                ):
                    continue
                name_edges[opid][vpid] = cand_name_score[vpid] + (5 if dob_eq else 0)
            elif cand_shirt_only.get(vpid, 0) >= 2:
                # Shirt-only nickname consensus (e.g. "Koke" <-> "Jorge Resurrección"): only allowed when DOB agrees
                # OR at least one side is a mononym/nickname/abbreviated name — NEVER override two distinct incompatible full names (Astra P1 #8)!
                t_ref, t_v = _name_tokens(ref_name), _name_tokens(vname_cur)
                both_full_multi = (
                    len(t_ref) >= 2 and len(t_v) >= 2
                    and not _is_abbreviated_player_name(ref_name)
                    and not _is_abbreviated_player_name(vname_cur)
                )
                if dob_eq or not both_full_multi:
                    shirt_edges[opid][vpid] = cand_shirt_only[vpid]

    chosen_map: dict[str, int] = {}
    shirt_only_chosen: set[str] = set()

    def _assign_mutual_best(edge_dict: dict[str, dict[int, int]], *, record_ties: bool, mark_shirt_only: bool = False):
        while True:
            active: dict[str, dict[int, int]] = {}
            by_vpid: dict[int, list[tuple[int, str]]] = defaultdict(list)
            for opid, targets in edge_dict.items():
                if opid in chosen_map or opid in quarantined_opids:
                    continue
                rem = {vpid: sc for vpid, sc in targets.items() if vpid not in used_vega_ids}
                if rem:
                    active[opid] = rem
                    for vpid, sc in rem.items():
                        by_vpid[vpid].append((sc, opid))
            if not active:
                break

            best_op_for_vpid: dict[int, str] = {}
            tied_vpids: dict[int, list[str]] = {}
            for vpid, ops in by_vpid.items():
                ops.sort(key=lambda x: (-x[0], x[1]))
                if len(ops) == 1 or ops[0][0] > ops[1][0]:
                    best_op_for_vpid[vpid] = ops[0][1]
                else:
                    tied_vpids[vpid] = [op for sc, op in ops if sc == ops[0][0]]

            round_matched = False
            for opid in sorted(active):
                targets = sorted(active[opid].items(), key=lambda x: (-x[1], x[0]))
                if len(targets) > 1 and targets[0][1] == targets[1][1]:
                    if record_ties:
                        cname = opta_meta[opid][0] or opid
                        record_review(
                            conn, "player", "opta", opid, cname,
                            [v for v, _ in targets[:2]], "AMBIGUOUS_PLAYER_LINEUP",
                        )
                        quarantined_opids.add(opid)
                    continue
                best_vpid = targets[0][0]
                if best_op_for_vpid.get(best_vpid) == opid:
                    chosen_map[opid] = best_vpid
                    if mark_shirt_only:
                        shirt_only_chosen.add(opid)
                    used_vega_ids.add(best_vpid)
                    round_matched = True
            if not round_matched:
                # Quarantine competing Opta IDs tied for the same Vega player rather than creating duplicates (Fable P2)!
                if record_ties:
                    for vpid, tied_ops in sorted(tied_vpids.items()):
                        for opid in tied_ops:
                            if opid not in chosen_map and opid not in quarantined_opids:
                                cname = opta_meta[opid][0] or opid
                                record_review(
                                    conn, "player", "opta", opid, cname,
                                    [vpid], "AMBIGUOUS_PLAYER_LINEUP", context=f"tied_vpid={vpid}",
                                )
                                quarantined_opids.add(opid)
                break

    # Pass 2a: Name+lineup mutual-best assignment (order-independent!)
    _assign_mutual_best(name_edges, record_ties=True)
    # Pass 2b: Multi-match exact positive shirt consensus for nicknames (e.g. Koke <-> Jorge Resurrección); quarantine ties too!
    _assign_mutual_best(shirt_edges, record_ties=True, mark_shirt_only=True)

    # Stage 3: Global (birth_date, compatible name) match for remaining unlinked, non-quarantined players (honoring global_vetoed_pairs!)
    dob_cands_by_op: dict[str, list[int]] = {}
    dob_ops_by_vp: dict[int, list[str]] = defaultdict(list)
    for opid in sorted(by_opta_pid):
        if opid in chosen_map or opid in quarantined_opids:
            continue
        canonical_name, _bio_name, dob, _country, _height = opta_meta[opid]
        if not canonical_name or not dob:
            continue
        cands = [
            p for p, vn in dob_index.get(dob, ())
            if p not in used_vega_ids
            and (opid, p) not in global_vetoed_pairs
            and _player_names_compatible(canonical_name, vn, same_shirt=False, allow_skeleton=True)
        ]
        if len(cands) == 1:
            dob_cands_by_op[opid] = cands
            dob_ops_by_vp[cands[0]].append(opid)
        elif len(cands) > 1:
            record_review(conn, "player", "opta", opid, canonical_name, cands, "AMBIGUOUS_PLAYER_DOB")
            quarantined_opids.add(opid)

    for opid, cands in sorted(dob_cands_by_op.items()):
        vpid = cands[0]
        if len(dob_ops_by_vp[vpid]) == 1 and vpid not in used_vega_ids:
            chosen_map[opid] = vpid
            used_vega_ids.add(vpid)
        else:
            cname = opta_meta[opid][0] or opid
            record_review(conn, "player", "opta", opid, cname, [vpid], "AMBIGUOUS_PLAYER_DOB")
            quarantined_opids.add(opid)

    existing_links: list[tuple[str, int]] = []
    to_create: list[tuple[str, str | None, date | None, str | None, int | None]] = []

    for opid in sorted(by_opta_pid):
        if opid in quarantined_opids:
            continue
        canonical_name, _bio_name, dob, country, height = opta_meta[opid]
        chosen = chosen_map.get(opid)
        if chosen is not None:
            existing_links.append((opid, chosen))
        else:
            # Stage 4: queue truly new Opta-only player for bulk TEMP COPY insert
            ensure_country(conn, country, country_cache)
            to_create.append((opid, canonical_name, dob, country, height))

    created_by_opid: dict[str, int] = {}
    with conn.cursor() as cur:
        new_links = list(existing_links)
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
                created_by_opid[opid] = new_pid
                vega_players[new_pid] = (cname, dob, country, height)

        # Claim provider_ids BEFORE enriching or populating linked[] (Astra P1 #9, Fable P1 #10)!
        if new_links:
            cur.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   SELECT 'player'::core.entity_type, 'opta'::core.provider, k, i, true
                   FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                   ON CONFLICT DO NOTHING
                   RETURNING provider_key, entity_id""",
                ([p[0] for p in new_links], [p[1] for p in new_links]),
            )
            confirmed = dict(cur.fetchall())
            for k, eid in confirmed.items():
                linked[k] = eid
                used_vega_ids.add(eid)
                if k not in created_by_opid:
                    cname, _bn, dob, country, height = opta_meta[k]
                    _enrich_player_bio(
                        conn, eid, cname, dob, country, height, vega_players, country_cache,
                        opta_pid=k, skip_name_check=(k in shirt_only_chosen),
                    )
                enriched_pids.add(k)

            missed_keys = [k for k, _ in new_links if k not in confirmed]
            if missed_keys:
                found_actual = dict(
                    cur.execute(
                        """SELECT pi.provider_key, coalesce(p.merged_into, pi.entity_id)
                           FROM core.provider_ids pi
                           JOIN core.players p ON p.id = pi.entity_id
                           WHERE pi.entity_type = 'player' AND pi.provider = 'opta' AND pi.provider_key = ANY(%s)""",
                        (missed_keys,),
                    ).fetchall()
                )
                orphan_new_pids = []
                for k in missed_keys:
                    if k in created_by_opid:
                        orphan_new_pids.append(created_by_opid[k])
                    if k in found_actual:
                        actual_eid = found_actual[k]
                        linked[k] = actual_eid
                        used_vega_ids.add(actual_eid)
                    else:
                        # Lost 008 unique-current race on target entity_id -> NEVER return unpersisted binding; quarantine!
                        cname = opta_meta[k][0] or k
                        bad_target = chosen_map.get(k)
                        record_review(
                            conn, "player", "opta", k, cname,
                            [bad_target] if bad_target else [], "PLAYER_LINK_CONFLICT",
                        )
                if orphan_new_pids:
                    cur.execute("DELETE FROM core.players WHERE id = ANY(%s)", (orphan_new_pids,))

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


def _find_opta_colisted_pairs(conn, cand_pairs: set[tuple[int, int]]) -> set[tuple[int, int]]:
    """Return the subset of (a, b) player-ID pairs that EVER co-appeared in core.opta_lineup_details on the same match.

    Uses ONE batch query across the distinct candidate player IDs instead of correlated SQL self-joins.
    """
    if not cand_pairs:
        return set()
    cand_pids = sorted({p for a, b in cand_pairs for p in (a, b)})
    matches_by_pid: dict[int, set[tuple[int, int]]] = defaultdict(set)
    for pid, sid, mid in conn.execute(
        "SELECT player_id, season_id, match_id FROM core.opta_lineup_details WHERE player_id = ANY(%s)",
        (cand_pids,),
    ).fetchall():
        matches_by_pid[pid].add((sid, mid))
    return {
        (a, b)
        for a, b in cand_pairs
        if matches_by_pid.get(a) and (matches_by_pid[a] & matches_by_pid.get(b, set()))
    }


def _find_shirt_conflict_pairs(conn, cand_pairs: set[tuple[int, int]]) -> set[tuple[int, int]]:
    """Return (a, b) pairs that ever appeared in the same (season_id, match_id) with distinct positive shirt numbers."""
    if not cand_pairs:
        return set()
    cand_pids = sorted({p for a, b in cand_pairs for p in (a, b)})
    shirts_by_pid: dict[int, dict[tuple[int, int], set[int]]] = defaultdict(lambda: defaultdict(set))
    for pid, sid, mid, sh in conn.execute(
        "SELECT player_id, season_id, match_id, shirt_number FROM core.lineup_players WHERE player_id = ANY(%s) AND shirt_number > 0",
        (cand_pids,),
    ).fetchall():
        shirts_by_pid[pid][(sid, mid)].add(sh)
    conflicts: set[tuple[int, int]] = set()
    for a, b in cand_pairs:
        sa = shirts_by_pid.get(a)
        sb = shirts_by_pid.get(b)
        if not sa or not sb:
            continue
        for mk in sa.keys() & sb.keys():
            if any(x != y for x in sa[mk] for y in sb[mk]):
                conflicts.add((a, b))
                break
    return conflicts


def repair_duplicate_players(conn, *, calc_conn=None, dry_run: bool = False) -> dict:
    """Detect and repair hijacked (Step 2.4) and duplicate Opta-only core.players rows into canonical PitchAPI players (PN-37/PN-40/PN-47)."""
    # Hard same-provider co-listing veto: players who EVER co-appear in core.opta_lineup_details on the same match
    # are distinct people (e.g. brothers/teammates Abdulelah #8 vs Abdulmalik Al Khaibari #33) and must NEVER merge!
    # Step 1: Identify Opta-only players sharing (match_id, team_id) appearances with unlinked PitchAPI players.
    lineup_votes: dict[int, Counter] = defaultdict(Counter)
    lineup_shirt_votes: dict[int, Counter] = defaultdict(Counter)
    lineup_shirt_conflict: set[tuple[int, int]] = set()
    player_names: dict[int, str] = {}

    step1_lp_rows = conn.execute(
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
           )
           SELECT lp1.player_id, oo.name, oo.birth_date, lp1.shirt_number,
                  lp2.player_id, pu.name, pu.birth_date, lp2.shirt_number,
                  count(*)::int
           FROM core.lineup_players lp1
           JOIN opta_only oo ON oo.pid = lp1.player_id
           JOIN core.lineup_players lp2
             ON lp2.season_id = lp1.season_id AND lp2.match_id = lp1.match_id
            AND lp2.team_id = lp1.team_id AND lp2.player_id <> lp1.player_id
           JOIN pitch_unlinked pu ON pu.pid = lp2.player_id
           WHERE lp1.season_id >= 2021
             AND (oo.birth_date IS NULL OR pu.birth_date IS NULL OR abs(oo.birth_date - pu.birth_date) <= 1)
           GROUP BY 1, 2, 3, 4, 5, 6, 7, 8"""
    ).fetchall()
    step1_pms_rows = conn.execute(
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
           )
           SELECT s1.player_id, oo.name, s2.player_id, pu.name, count(*)::int
           FROM core.player_match_stats s1
           JOIN opta_only oo ON oo.pid = s1.player_id
           JOIN core.player_match_stats s2
             ON s2.season_id = s1.season_id AND s2.match_id = s1.match_id
            AND s2.team_id = s1.team_id AND s2.player_id <> s1.player_id
           JOIN pitch_unlinked pu ON pu.pid = s2.player_id
           WHERE s1.season_id >= 2021 AND s1.minutes_played > 0 AND s2.minutes_played > 0
             AND (oo.birth_date IS NULL OR pu.birth_date IS NULL OR abs(oo.birth_date - pu.birth_date) <= 1)
           GROUP BY 1, 2, 3, 4"""
    ).fetchall()

    step1_colisted = _find_opta_colisted_pairs(
        conn,
        {(r[0], r[4]) for r in step1_lp_rows} | {(r[0], r[2]) for r in step1_pms_rows},
    )

    for dup_pid, dup_name, dup_dob, dup_shirt, canon_pid, canon_name, canon_dob, canon_shirt, cnt in step1_lp_rows:
        if (dup_pid, canon_pid) in step1_colisted:
            continue
        player_names[dup_pid] = dup_name or ""
        player_names[canon_pid] = canon_name or ""
        if dup_shirt is not None and canon_shirt is not None and dup_shirt > 0 and canon_shirt > 0 and dup_shirt != canon_shirt:
            lineup_shirt_conflict.add((dup_pid, canon_pid))
            continue
        same_shirt = _valid_same_shirt(dup_shirt, canon_shirt)
        if _player_names_compatible(dup_name or "", canon_name or "", same_shirt=same_shirt, allow_skeleton=same_shirt):
            lineup_votes[dup_pid][canon_pid] += (3 if same_shirt else 1) * cnt
        elif same_shirt:
            # Allow nickname shirt consensus (e.g. 'Koke' vs 'Jorge Resurrección'), but block two distinct incompatible
            # multi-token full names unless DOB agrees (prevents unrelated players sharing a shirt from merging!)
            dob_agree = dup_dob is not None and canon_dob is not None and abs((dup_dob - canon_dob).days) <= 1
            ta = _name_tokens(dup_name or "")
            tb = _name_tokens(canon_name or "")
            if dob_agree or not (len(ta) >= 2 and len(tb) >= 2 and not _is_abbreviated_player_name(dup_name or "") and not _is_abbreviated_player_name(canon_name or "")):
                lineup_shirt_votes[dup_pid][canon_pid] += cnt

    # Also check shared core.player_match_stats appearances (catches matches missing lineup_players)
    for dup_pid, dup_name, canon_pid, canon_name, cnt in step1_pms_rows:
        if (dup_pid, canon_pid) in step1_colisted:
            continue
        player_names[dup_pid] = dup_name or ""
        player_names[canon_pid] = canon_name or ""
        if (dup_pid, canon_pid) in lineup_shirt_conflict:
            continue
        if _player_names_compatible(dup_name or "", canon_name or "", same_shirt=False):
            lineup_votes[dup_pid][canon_pid] += cnt

    # Resolve unambiguous 1:1 winners from lineup/stats corroboration (highest score wins if two dups target one canon)
    scored_pairs: list[tuple[int, int, int, str]] = []  # (score, dup_pid, canon_pid, method)
    for dup_pid in set(lineup_votes) | set(lineup_shirt_votes):
        v = Counter({cp: sc for cp, sc in lineup_votes.get(dup_pid, {}).items() if (dup_pid, cp) not in lineup_shirt_conflict})
        if v:
            top = v.most_common(2)
            if len(top) == 1 or top[0][1] > top[1][1]:
                scored_pairs.append((top[0][1], dup_pid, top[0][0], "lineup"))
                continue
        sv = Counter({cp: sc for cp, sc in lineup_shirt_votes.get(dup_pid, {}).items() if (dup_pid, cp) not in lineup_shirt_conflict})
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
    # MUST also obey Opta co-listing veto AND positive shirt-conflict veto!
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

    dob_raw_cands: dict[int, list[int]] = {}
    dob_all_pairs: set[tuple[int, int]] = set()
    for dup_pid, dup_name, dob in opta_dob:
        if dup_pid in merge_map:
            continue
        cands = [
            cpid for cpid, cname in pitch_by_dob.get(dob, ())
            if cpid not in claimed_canon and _player_names_compatible(dup_name, cname, same_shirt=False, allow_skeleton=True)
        ]
        if cands:
            dob_raw_cands[dup_pid] = cands
            for cpid in cands:
                dob_all_pairs.add((dup_pid, cpid))

    dob_vetoed = _find_opta_colisted_pairs(conn, dob_all_pairs) | _find_shirt_conflict_pairs(conn, dob_all_pairs) | lineup_shirt_conflict
    # Two-directional ambiguity check (Astra P1 reverse_dob_repair): if 2+ Opta-only players propose the SAME canon_pid, skip ALL!
    dob_surviving: dict[int, int] = {}
    dob_canon_votes: dict[int, list[int]] = defaultdict(list)
    for dup_pid, dup_name, _dob in opta_dob:
        if dup_pid in merge_map or dup_pid not in dob_raw_cands:
            continue
        cands = [cpid for cpid in dob_raw_cands[dup_pid] if cpid not in claimed_canon and (dup_pid, cpid) not in dob_vetoed]
        if len(cands) == 1:
            dob_surviving[dup_pid] = cands[0]
            dob_canon_votes[cands[0]].append(dup_pid)
            player_names[dup_pid] = dup_name

    by_dob = 0
    for dup_pid, cpid in sorted(dob_surviving.items()):
        if len(dob_canon_votes[cpid]) != 1 or cpid in claimed_canon or dup_pid in merge_map:
            continue
        merge_map[dup_pid] = cpid
        claimed_canon.add(cpid)
        by_dob += 1

    # Step 2.4 (PN-47): Player Un-Hijack (true distinct-person hijack isolation) + Same-Person 2-Opta-Key Alias Collapse.
    # Aggregated in SQL with shirt_number > 0 so memory stays bounded on 4 GB Fargate!
    uh_stats: dict[tuple[int, int], dict] = {}
    uh_meta: dict[int, tuple[str | None, date | None, str]] = {}  # pid -> (name, dob, current_opta_key)
    uh_raw_rows = conn.execute(
        """WITH opta_only AS (
             SELECT pi.entity_id AS pid, pi.provider_key AS opta_key, p.name, p.birth_date
             FROM core.provider_ids pi
             JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
             WHERE pi.entity_type = 'player' AND pi.provider = 'opta' AND pi.is_current
               AND NOT EXISTS (
                 SELECT 1 FROM core.provider_ids pa
                 WHERE pa.entity_type = 'player' AND pa.provider = 'pitchapi' AND pa.is_current AND pa.entity_id = pi.entity_id
               )
           ),
           pitch_linked AS (
             SELECT pi.entity_id AS pid, op.provider_key AS opta_key, p.name, p.birth_date
             FROM core.provider_ids pi
             JOIN core.provider_ids op
               ON op.entity_type = 'player' AND op.provider = 'opta' AND op.is_current AND op.entity_id = pi.entity_id
             JOIN core.players p ON p.id = pi.entity_id AND p.merged_into IS NULL
             WHERE pi.entity_type = 'player' AND pi.provider = 'pitchapi' AND pi.is_current
           )
           SELECT lp1.player_id, oo.name, oo.birth_date, oo.opta_key,
                  lp2.player_id, pl.name, pl.birth_date, pl.opta_key,
                  count(*) FILTER (WHERE lp1.shirt_number = lp2.shirt_number)::int AS same_shirt,
                  count(*) FILTER (WHERE lp1.shirt_number <> lp2.shirt_number)::int AS shirt_conflict,
                  count(*) FILTER (
                    WHERE lp1.shirt_number = lp2.shirt_number
                      AND lp1.is_starter IS NOT NULL AND lp2.is_starter IS NOT NULL
                  )::int AS slot_checked,
                  count(*) FILTER (
                    WHERE lp1.shirt_number = lp2.shirt_number
                      AND lp1.is_starter IS NOT NULL AND lp2.is_starter IS NOT NULL
                      AND lp1.is_starter = lp2.is_starter
                      AND (
                        coalesce(s1.minutes_played, old1.minutes_played) IS NULL
                        OR s2.minutes_played IS NULL
                        OR abs(coalesce(s1.minutes_played, old1.minutes_played) - s2.minutes_played) <= 3
                      )
                  )::int AS slot_matched,
                  array_agg(DISTINCT lp1.team_id) FILTER (
                    WHERE lp1.shirt_number = lp2.shirt_number AND lp1.team_id IS NOT NULL
                  ) AS shared_teams,
                  array_agg(DISTINCT (lp1.season_id::text || ':' || lp1.team_id::text)) FILTER (
                    WHERE lp1.shirt_number = lp2.shirt_number AND lp1.team_id IS NOT NULL
                  ) AS shared_st
           FROM core.lineup_players lp1
           JOIN opta_only oo ON oo.pid = lp1.player_id
           JOIN core.lineup_players lp2
             ON lp2.season_id = lp1.season_id AND lp2.match_id = lp1.match_id
            AND lp2.team_id = lp1.team_id AND lp2.player_id <> lp1.player_id
           JOIN pitch_linked pl ON pl.pid = lp2.player_id
           LEFT JOIN core.player_match_stats s1
             ON s1.season_id = lp1.season_id AND s1.match_id = lp1.match_id AND s1.player_id = lp1.player_id
           LEFT JOIN core.opta_lineup_details old1
             ON old1.season_id = lp1.season_id AND old1.match_id = lp1.match_id AND old1.player_id = lp1.player_id
           LEFT JOIN core.player_match_stats s2
             ON s2.season_id = lp2.season_id AND s2.match_id = lp2.match_id AND s2.player_id = lp2.player_id
           WHERE lp1.season_id >= 2021
             AND lp1.shirt_number > 0 AND lp2.shirt_number > 0
             AND NOT EXISTS (
               SELECT 1 FROM core.opta_lineup_details oc
               WHERE oc.season_id = lp2.season_id AND oc.match_id = lp2.match_id AND oc.player_id = lp2.player_id
             )
           GROUP BY 1, 2, 3, 4, 5, 6, 7, 8
           HAVING count(*) FILTER (WHERE lp1.shirt_number = lp2.shirt_number) >= 2"""
    ).fetchall()

    uh_colisted = _find_opta_colisted_pairs(conn, {(r[0], r[4]) for r in uh_raw_rows})
    for (
        d_pid, d_name, d_dob, k_d, c_pid, c_name, c_dob, k_h,
        same_sh, conflict_sh, slot_chk, slot_mat, shared_t_arr, shared_st_arr,
    ) in uh_raw_rows:
        if (d_pid, c_pid) in uh_colisted:
            continue
        if d_pid in merge_map or c_pid in claimed_canon:
            continue
        player_names[d_pid] = d_name or ""
        player_names[c_pid] = c_name or ""
        uh_meta[d_pid] = (d_name, d_dob, k_d)
        uh_meta[c_pid] = (c_name, c_dob, k_h)
        st_pairs = set()
        for item in (shared_st_arr or ()):
            s_part, t_part = item.split(":", 1)
            st_pairs.add((int(s_part), int(t_part)))
        uh_stats[(d_pid, c_pid)] = {
            "same_shirt": same_sh,
            "shirt_conflict": conflict_sh,
            "slot_checked": slot_chk,
            "slot_matched": slot_mat,
            "shared_teams": set(shared_t_arr or ()),
            "shared_st": st_pairs,
            "k_d": k_d,
            "k_h": k_h,
        }

    # Prefilter candidate canon_pids for entity_names & opta_lineup_details club checks (ALL seasons!)
    uh_cand_cids = sorted({
        c_pid for (_d_pid, c_pid), st in uh_stats.items()
        if st["shirt_conflict"] == 0 and st["same_shirt"] >= 3
    })
    canon_enames_map: dict[int, list[tuple[str, str | None]]] = defaultdict(list)
    canon_opta_teams: dict[int, set[tuple[int, int]]] = defaultdict(set)
    canon_opta_cnt: Counter = Counter()
    if uh_cand_cids:
        for cid, ename, esrc in conn.execute(
            "SELECT entity_id, name, source::text FROM core.entity_names WHERE entity_type = 'player' AND entity_id = ANY(%s)",
            (uh_cand_cids,),
        ):
            if ename:
                canon_enames_map[cid].append((ename, esrc))
        for cid, sid, tid, cnt in conn.execute(
            """SELECT player_id, season_id, team_id, count(*)::int
               FROM core.opta_lineup_details
               WHERE player_id = ANY(%s) AND team_id IS NOT NULL
               GROUP BY 1, 2, 3""",
            (uh_cand_cids,),
        ):
            canon_opta_teams[cid].add((sid, tid))
            canon_opta_cnt[cid] += cnt

    uh_by_dup: dict[int, list[tuple[int, int, int, dict, str]]] = defaultdict(list)
    uh_by_canon: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    step24_quarantined: set[tuple[int, int]] = set()
    for (d_pid, c_pid), st in uh_stats.items():
        if st["shirt_conflict"] > 0 or st["same_shirt"] < 3:
            continue
        # Astra P1 #5: MUST have >= 3 measured starter/minutes slot comparisons (0 measured slots NEVER passes!)
        if st["slot_checked"] < 3:
            continue
        slot_ratio = st["slot_matched"] / st["slot_checked"]
        if slot_ratio < 0.80:
            continue
        # Ensure C has ZERO opta_lineup_details on the shared (season_id, team_id) club pairs!
        if st["shared_st"] & canon_opta_teams.get(c_pid, set()):
            continue
        d_name, d_dob, _kd = uh_meta[d_pid]
        c_name, c_dob, _kh = uh_meta[c_pid]
        c_enames = canon_enames_map.get(c_pid, [])
        name_incompat = bool(d_name and c_name and not _player_names_compatible(d_name, c_name, same_shirt=True, allow_skeleton=True))
        dob_conflict = bool(d_dob is not None and c_dob is not None and abs((d_dob - c_dob).days) > 1)
        has_other_club_opta = any(tid not in st["shared_teams"] for _s, tid in canon_opta_teams.get(c_pid, set()))
        ename_matches_d = any(
            _player_names_compatible(d_name or "", en, same_shirt=True, allow_skeleton=True)
            for en, _src in c_enames
        )
        c_name_matches_d = bool(d_name and c_name and _player_names_compatible(d_name, c_name, same_shirt=True, allow_skeleton=True))
        dob_confirmed_same = bool(d_dob is not None and c_dob is not None and abs((d_dob - c_dob).days) <= 1)

        if dob_conflict or (name_incompat and not dob_confirmed_same and (has_other_club_opta or canon_opta_cnt.get(c_pid, 0) > 0)):
            # TRUE DISTINCT-PERSON HIJACK: corroborate victim identity via preserved name OR >=5 >=90% physical slot proof!
            if not (c_name_matches_d or ename_matches_d or (st["same_shirt"] >= 5 and st["slot_matched"] >= 5 and slot_ratio >= 0.90)):
                continue
            mode = "isolate_hijack"
        elif dob_confirmed_same or (not has_other_club_opta and canon_opta_cnt.get(c_pid, 0) == 0):
            # Same person (matching DOB like Koke/Jorge Resurrección, OR zero displaced-key appearances!) -> NEVER invent a 2nd row H!
            # Collapse D -> C directly keeping BOTH Opta keys as aliases!
            if name_incompat and not (dob_confirmed_same or ename_matches_d or (st["same_shirt"] >= 5 and st["slot_matched"] >= 5 and slot_ratio >= 0.90)):
                continue
            mode = "alias_collapse"
        else:
            # Compatible name + missing DOB on one side + other-club Opta rows: inconclusive homonym vs transfer -> quarantine!
            step24_quarantined.add((d_pid, c_pid))
            continue

        score = st["same_shirt"] * 10 + st["slot_matched"]
        uh_by_dup[d_pid].append((score, c_pid, d_pid, st, mode))
        uh_by_canon[c_pid].append((score, d_pid, c_pid))

    unhijack_map: dict[int, tuple[int, dict]] = {}  # dup_pid -> (canon_pid, stats_dict) [TRUE HIJACKS ONLY!]
    alias_collapse_dups: set[int] = set()  # dup_pid where D -> C preserves BOTH Opta keys (D promoted to current, C's old key historical)
    uh_candidates = []
    for d_pid, clist in uh_by_dup.items():
        clist.sort(key=lambda x: (-x[0], x[1]))
        if len(clist) > 1 and clist[0][0] == clist[1][0]:
            continue
        score, c_pid, _dp, st, mode = clist[0]
        c_ops = sorted(uh_by_canon[c_pid], key=lambda x: (-x[0], x[1]))
        if len(c_ops) > 1 and c_ops[0][0] == c_ops[1][0]:
            continue
        if c_ops[0][1] != d_pid:
            continue
        uh_candidates.append((-score, d_pid, c_pid, st, mode))
    uh_candidates.sort()
    by_alias_collapse = 0
    for _neg, d_pid, c_pid, st, mode in uh_candidates:
        if d_pid in merge_map or c_pid in claimed_canon:
            continue
        if mode == "isolate_hijack":
            unhijack_map[d_pid] = (c_pid, st)
        else:
            alias_collapse_dups.add(d_pid)
            by_alias_collapse += 1
        merge_map[d_pid] = c_pid
        claimed_canon.add(c_pid)

    # Step 2.5: Same (season_id, team_id) + compatible name + non-conflicting DOB (catches players who only met across different comps of the same club-season)
    ts_raw_rows = conn.execute(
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
           WHERE (o.birth_date IS NULL OR p.birth_date IS NULL OR abs(o.birth_date - p.birth_date) <= 1)
           GROUP BY 1, 2, 3, 4, 5, 6, 7, 8"""
    ).fetchall()
    ts_colisted = _find_opta_colisted_pairs(conn, {(r[0], r[4]) for r in ts_raw_rows})
    ts_votes: dict[int, Counter] = defaultdict(Counter)
    for dup_pid, dup_name, dup_dob, dup_shirt, canon_pid, canon_name, canon_dob, canon_shirt, cnt in ts_raw_rows:
        if (dup_pid, canon_pid) in ts_colisted or (dup_pid, canon_pid) in lineup_shirt_conflict:
            continue
        if dup_pid in merge_map or canon_pid in claimed_canon:
            continue
        same_shirt = _valid_same_shirt(dup_shirt, canon_shirt)
        if _player_names_compatible(dup_name or "", canon_name or "", same_shirt=same_shirt, allow_skeleton=same_shirt):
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

    # Step 2.6: Reclaim homonym mis-links (e.g. Marquinhos, Bruno Fernandes, Koke) where an Opta-only duplicate shares an
    # exact (match_id, team_id) lineup with a canonical PitchAPI player that already carries another 'opta' key from
    # a different club (zero core.opta_lineup_details rows for canon_pid on that season/team, never Opta co-listed).
    reclaim_raw_rows = conn.execute(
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
             AND (oo.birth_date IS NULL OR pl.birth_date IS NULL OR abs(oo.birth_date - pl.birth_date) <= 1)
             AND NOT EXISTS (
               SELECT 1 FROM core.opta_lineup_details old
               WHERE old.season_id = lp1.season_id AND old.team_id = lp1.team_id AND old.player_id = lp2.player_id
             )
           GROUP BY 1, 2, 3, 4, 5, 6"""
    ).fetchall()
    reclaim_colisted = _find_opta_colisted_pairs(conn, {(r[0], r[3]) for r in reclaim_raw_rows})
    reclaim_votes: dict[int, Counter] = defaultdict(Counter)
    reclaim_shirt_ok: set[tuple[int, int]] = set()
    reclaim_shirt_conflict: set[tuple[int, int]] = set()
    reclaim_cnt: dict[tuple[int, int], int] = defaultdict(int)
    for dup_pid, dup_name, dup_shirt, canon_pid, canon_name, canon_shirt, cnt in reclaim_raw_rows:
        if (dup_pid, canon_pid) in reclaim_colisted or (dup_pid, canon_pid) in step24_quarantined:
            continue
        if dup_pid in merge_map or canon_pid in claimed_canon:
            continue
        if dup_shirt is not None and canon_shirt is not None and dup_shirt > 0 and canon_shirt > 0 and dup_shirt != canon_shirt:
            reclaim_shirt_conflict.add((dup_pid, canon_pid))
            continue
        same_shirt = _valid_same_shirt(dup_shirt, canon_shirt)
        if _player_names_compatible(dup_name or "", canon_name or "", same_shirt=same_shirt, allow_skeleton=same_shirt):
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

    sample_unhijacks = [
        {
            "dup_id": dp,
            "dup_name": uh_meta[dp][0],
            "dup_dob": str(uh_meta[dp][1]) if uh_meta[dp][1] else None,
            "canon_id": cp,
            "canon_name": uh_meta[cp][0],
            "canon_dob": str(uh_meta[cp][1]) if uh_meta[cp][1] else None,
            "canon_entity_names": [en for en, _s in canon_enames_map.get(cp, [])],
            "shared_positive_shirt_matches": st["same_shirt"],
            "slot_checked": st["slot_checked"],
            "slot_matched": st["slot_matched"],
            "hijacker_opta_matches": canon_opta_cnt.get(cp, 0),
        }
        for dp, (cp, st) in list(unhijack_map.items())[:40]
    ]
    sample = [
        {"dup_id": dp, "dup_name": player_names.get(dp), "canon_id": cp, "canon_name": player_names.get(cp)}
        for dp, cp in list(merge_map.items())[:40]
    ]

    # Dry-run diagnostic for remaining stuck Opta-only duplicates sharing >= 2 positive-shirt matches with any PitchAPI player
    stuck_opta_players: list[dict] = []
    if dry_run:
        for (dp, cp), st in sorted(uh_stats.items(), key=lambda x: (-x[1]["same_shirt"], x[0])):
            if dp in merge_map or st["same_shirt"] < 2:
                continue
            d_name, d_dob, _kd = uh_meta.get(dp, (None, None, ""))
            c_name, c_dob, _kh = uh_meta.get(cp, (None, None, ""))
            if st["shirt_conflict"] > 0:
                reason = "shirt_conflict"
            elif st["slot_checked"] < 3:
                reason = "insufficient_slot_evidence"
            elif st["shared_st"] & canon_opta_teams.get(cp, set()):
                reason = "canon_has_opta_on_same_club"
            elif (dp, cp) in step24_quarantined:
                reason = "ambiguous_other_club_missing_dob"
            elif d_dob and c_dob and abs((d_dob - c_dob).days) > 1:
                reason = "dob_conflict"
            elif d_name and c_name and not _player_names_compatible(d_name, c_name, same_shirt=True, allow_skeleton=True):
                reason = "name_incompatible"
            else:
                reason = "canon_has_opta_key"
            stuck_opta_players.append({
                "dup_id": dp, "dup_name": d_name, "canon_id": cp, "canon_name": c_name,
                "shared_same_shirt": st["same_shirt"], "slot_checked": st["slot_checked"],
                "slot_matched": st["slot_matched"], "reason": reason,
            })
            if len(stuck_opta_players) >= 30:
                break

    summary = {
        "pairs_found": len(merge_map),
        "by_lineup": by_lineup,
        "by_dob": by_dob,
        "by_team_season": by_team_season,
        "by_reclaim": by_reclaim,
        "by_alias_collapse": by_alias_collapse,
        "unhijack_found": len(unhijack_map),
        "unhijack_repaired": 0,
        "merged": 0,
        "phantom_pms_found": phantom_pms_found,
        "phantom_pms_deleted": 0,
        "agg_rows_deleted": 0,
        "match_actions_repointed": 0,
        "sample_unhijacks": sample_unhijacks,
        "sample_pairs": sample,
        "stuck_opta_players": stuck_opta_players,
    }
    if dry_run:
        return summary

    # Persist quarantine reviews for inconclusive Step 2.4 cases (compatible name + missing DOB + other-club Opta rows)
    if step24_quarantined:
        with conn.transaction():
            for dp, cp in sorted(step24_quarantined):
                d_name, _dd, kd = uh_meta[dp]
                c_name, _cd, kh = uh_meta[cp]
                record_review(
                    conn, "player", "opta", kd, d_name or f"Opta {kd}", [cp, dp],
                    "UNHIJACK_INCONCLUSIVE_OTHER_CLUB",
                    context=f"canon={cp}({c_name}) canon_opta={kh} missing_dob",
                )

    merged_existing_ids = [
        r[0] for r in conn.execute("SELECT id FROM core.players WHERE merged_into IS NOT NULL").fetchall()
    ]
    recently_touched_players = [
        r[0]
        for r in conn.execute(
            """SELECT DISTINCT id FROM (
                 SELECT merged_into AS id FROM core.players WHERE merged_into IS NOT NULL AND updated_at >= now() - interval '7 days'
                 UNION
                 SELECT id FROM core.players WHERE merged_into IS NULL AND updated_at >= now() - interval '1 day'
               ) x WHERE id IS NOT NULL"""
        ).fetchall()
    ]
    if not merge_map and phantom_pms_found == 0 and not merged_existing_ids and not recently_touched_players:
        return summary

    def _rlog(step: str, **kw):
        print(json.dumps({"event": "repair_progress", "step": step, **kw}, default=str), file=sys.stderr, flush=True)

    def _bump_player_invalidation(cur, dirty_ed_ids: set[int], dirty_m_ids: set[int], dirty_p_ids: set[int]):
        ver_pairs = sorted(
            {("home", 1)}
            | {("competition_season", e) for e in dirty_ed_ids if e}
            | {("match", m) for m in dirty_m_ids if m}
            | {("player", p) for p in dirty_p_ids if p}
        )
        if ver_pairs:
            cur.execute(
                """INSERT INTO ops.resource_versions(resource_kind, resource_id)
                   SELECT k::ops.resource_kind, i FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                   ON CONFLICT (resource_kind, resource_id) DO UPDATE
                   SET version = ops.resource_versions.version + 1, updated_at = now()""",
                ([k for k, _ in ver_pairs], [i for _, i in ver_pairs]),
            )
        ed_list = sorted(e for e in dirty_ed_ids if e)
        if ed_list:
            cur.execute(
                """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
                   SELECT 'competition_season'::ops.scope_kind, NULL::integer, NULL::integer, e FROM unnest(%s::integer[]) AS e
                   ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
                   SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
                (ed_list,),
            )

    # Step 2.4 Execution (PN-47): Atomically isolate each TRUE hijacker onto a clean new player row H and restore victim C's identity
    # BEFORE Steps 3-7 merge D -> C! Re-verifies merged_into IS NULL AND expected (k_h, k_d) under FOR UPDATE locks!
    isolated_hijacker_ids: list[int] = []
    hijacker_touched_matches: list[tuple[int, int, int]] = []
    skipped_unhijack_dups: set[int] = set()
    if unhijack_map:
        t_uh = time.monotonic()
        for d_pid, (c_pid, uh_st) in sorted(unhijack_map.items()):
            shared_teams = uh_st["shared_teams"]
            exp_kh = uh_st["k_h"]
            exp_kd = uh_st["k_d"]
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL lock_timeout = '10s'")
                    cur.execute("SET LOCAL vega.allow_history_delete = 'on'")
                    # Astra P1 player_match_lock_inversion: discover & lock affected core.matches FOR KEY SHARE FIRST
                    # (BEFORE locking core.players FOR UPDATE) so lock order matches Store.save_family (matches -> players)!
                    c_opta_slices = cur.execute(
                        """SELECT DISTINCT x.season_id, x.match_id, x.team_id, m.competition_season_id,
                                  NOT EXISTS (
                                    SELECT 1 FROM core.provider_ids mp
                                    WHERE mp.entity_type = 'match' AND mp.provider = 'pitchapi' AND mp.entity_id = x.match_id
                                  ) AS is_pure_opta_match
                           FROM (
                             SELECT season_id, match_id, team_id FROM core.opta_lineup_details WHERE player_id = %s
                             UNION
                             SELECT season_id, match_id, team_id FROM core.opta_player_match_extra WHERE player_id = %s
                             UNION
                             SELECT season_id, match_id, team_id FROM core.opta_player_xmetrics WHERE player_id = %s
                             UNION
                             SELECT season_id, match_id, team_id FROM core.opta_shot_aggregates WHERE player_id = %s
                             UNION
                             SELECT season_id, match_id, team_id FROM core.match_actions WHERE player_id = %s
                           ) x
                           JOIN core.matches m ON m.id = x.match_id AND m.season_id = x.season_id""",
                        (c_pid, c_pid, c_pid, c_pid, c_pid),
                    ).fetchall()
                    uh_match_ids = sorted({r[1] for r in c_opta_slices})
                    if uh_match_ids:
                        cur.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR KEY SHARE", (uh_match_ids,))

                    locked = {
                        r[0]: r[1:]
                        for r in cur.execute(
                            "SELECT id, name, birth_date, country_code, height_cm, merged_into FROM core.players WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
                            ([d_pid, c_pid],),
                        ).fetchall()
                    }
                    if c_pid not in locked or d_pid not in locked:
                        skipped_unhijack_dups.add(d_pid)
                        continue
                    c_name, c_dob, c_country, c_height, c_merged = locked[c_pid]
                    d_name, d_dob, d_country, d_height, d_merged = locked[d_pid]
                    if c_merged is not None or d_merged is not None:
                        skipped_unhijack_dups.add(d_pid)
                        continue

                    # Astra P1 #7: verify BOTH expected Opta keys STILL belong to C and D under lock!
                    k_h_row = cur.execute(
                        "SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND entity_id=%s AND is_current",
                        (c_pid,),
                    ).fetchone()
                    k_d_row = cur.execute(
                        "SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND entity_id=%s AND is_current",
                        (d_pid,),
                    ).fetchone()
                    if not k_h_row or not k_d_row or k_h_row[0] != exp_kh or k_d_row[0] != exp_kd:
                        skipped_unhijack_dups.add(d_pid)
                        continue
                    k_h = k_h_row[0]

                    # Determine victim C's restored canonical name from PitchAPI entity_names or D's bio
                    c_enames = cur.execute(
                        "SELECT name, source::text FROM core.entity_names WHERE entity_type='player' AND entity_id=%s",
                        (c_pid,),
                    ).fetchall()
                    compat_pitch_names = [
                        en for en, src in c_enames
                        if en and src == "pitchapi" and _player_names_compatible(d_name or "", en, same_shirt=True, allow_skeleton=True)
                    ]
                    compat_full_pitch = [en for en in compat_pitch_names if not _is_abbreviated_player_name(en)]
                    if compat_full_pitch:
                        restored_name = compat_full_pitch[0]
                    elif d_name and not _is_abbreviated_player_name(d_name):
                        restored_name = d_name
                    elif compat_pitch_names:
                        restored_name = compat_pitch_names[0]
                    else:
                        restored_name = d_name or c_name

                    name_was_hijacked = bool(
                        c_name and restored_name and not _player_names_compatible(c_name, restored_name, same_shirt=True, allow_skeleton=True)
                    )
                    dob_was_hijacked = bool(d_dob is not None and c_dob is not None and abs((d_dob - c_dob).days) > 1)
                    if not (name_was_hijacked or dob_was_hijacked):
                        skipped_unhijack_dups.add(d_pid)
                        continue

                    # 1. Create clean hijacker row H with C's hijacked Opta bio
                    h_name = c_name if name_was_hijacked else (c_name or f"Opta {k_h}")
                    h_pid = cur.execute(
                        "INSERT INTO core.players(name, birth_date, country_code, height_cm) VALUES (%s, %s, %s, %s) RETURNING id",
                        (h_name, c_dob, c_country, c_height),
                    ).fetchone()[0]
                    isolated_hijacker_ids.append(h_pid)

                    # 2. Move hijacker's Opta provider_id K_h from C -> H (frees C's Opta is_current slot!)
                    cur.execute(
                        """UPDATE core.provider_ids
                           SET entity_id = %s, updated_at = now()
                           WHERE entity_type = 'player' AND provider = 'opta' AND provider_key = %s AND entity_id = %s""",
                        (h_pid, k_h, c_pid),
                    )
                    # Astra P1 external_key: clear Transfermarkt/Wikidata link ONLY if its source profile in core.provider_players
                    # does NOT identify victim restored_name (preserves verified victim external keys like Marcus West's 490024!)
                    ext_rows = cur.execute(
                        """SELECT pi.provider::text, pi.provider_key, pp.name
                           FROM core.provider_ids pi
                           LEFT JOIN core.provider_players pp
                             ON pp.provider = pi.provider AND pp.provider_key = pi.provider_key
                           WHERE pi.entity_type = 'player' AND pi.entity_id = %s
                             AND pi.provider IN ('transfermarkt', 'wikidata')""",
                        (c_pid,),
                    ).fetchall()
                    for ext_prov, ext_key, ext_name in ext_rows:
                        if ext_name and restored_name and _player_names_compatible(ext_name, restored_name, same_shirt=True, allow_skeleton=True):
                            continue
                        cur.execute(
                            "DELETE FROM core.provider_ids WHERE entity_type='player' AND provider=%s::core.provider AND provider_key=%s AND entity_id=%s",
                            (ext_prov, ext_key, c_pid),
                        )

                    # 3. Re-read per-family provenance on uh_match_ids so mixed PitchAPI/Opta matches NEVER move PitchAPI families (Astra P0 mixed_pitch_goals!)
                    opta_prov_by_mf: set[tuple[int, str]] = set()
                    if uh_match_ids:
                        opta_prov_by_mf = {
                            (r[0], r[1])
                            for r in cur.execute(
                                "SELECT match_id, family::text FROM ops.family_provenance WHERE match_id = ANY(%s) AND provider = 'opta'",
                                (uh_match_ids,),
                            ).fetchall()
                        }

                    # Move ALL Opta-native core.opta_* rows (NO season_id >= 2021 filter! Fable P0 #2)
                    for opta_tbl in ("opta_lineup_details", "opta_player_match_extra", "opta_player_xmetrics", "opta_shot_aggregates"):
                        cur.execute(
                            sql.SQL("UPDATE core.{t} SET player_id = %s WHERE player_id = %s").format(
                                t=sql.Identifier(opta_tbl)
                            ),
                            (h_pid, c_pid),
                        )

                    # 4. Identify pure hijacker slices:
                    # - core.match_actions is Opta-native -> move all non-victim slices ((sid, mid) not in d_match_set & team not shared)
                    # - shared PitchAPI/Opta tables -> ONLY move on pure-Opta matches OR when THAT SPECIFIC family's provenance == 'opta'!
                    d_match_set = {
                        (r[0], r[1])
                        for r in cur.execute(
                            "SELECT DISTINCT season_id, match_id FROM core.lineup_players WHERE player_id = %s",
                            (d_pid,),
                        ).fetchall()
                    }
                    opta_action_slices: list[tuple[int, int, int | None]] = []
                    shared_table_slices: list[tuple[int, int, int | None, bool]] = []
                    uh_local_eds: set[int] = set()
                    uh_local_mids: set[int] = set()
                    for sid, mid, tid, ed_id, is_pure_opta in c_opta_slices:
                        hijacker_touched_matches.append((sid, mid, ed_id))
                        if sid >= 2025:
                            if ed_id:
                                uh_local_eds.add(ed_id)
                            uh_local_mids.add(mid)
                        if (sid, mid) not in d_match_set and (tid is None or tid not in shared_teams):
                            opta_action_slices.append((sid, mid, tid))
                            shared_table_slices.append((sid, mid, tid, bool(is_pure_opta)))

                    for sid, mid, tid in opta_action_slices:
                        if tid is not None:
                            cur.execute(
                                "UPDATE core.match_actions SET player_id = %s WHERE season_id = %s AND match_id = %s AND team_id = %s AND player_id = %s",
                                (h_pid, sid, mid, tid, c_pid),
                            )
                        else:
                            cur.execute(
                                "UPDATE core.match_actions SET player_id = %s WHERE season_id = %s AND match_id = %s AND player_id = %s",
                                (h_pid, sid, mid, c_pid),
                            )

                    for sid, mid, tid, is_pure_opta in shared_table_slices:
                        for tbl, fam in (
                            ("lineup_players", "lineups"),
                            ("player_match_stats", "player_stats"),
                            ("player_match_advanced", "advanced_players"),
                            ("player_match_half_stats", "player_halves"),
                            ("player_physical_match", "player_stats"),
                            ("player_heatmaps", "heatmaps"),
                            ("pass_network_nodes", "network"),
                        ):
                            if not is_pure_opta and (mid, fam) not in opta_prov_by_mf:
                                continue
                            if tid is not None:
                                cur.execute(
                                    sql.SQL(
                                        "UPDATE core.{t} SET player_id = %s WHERE season_id = %s AND match_id = %s AND team_id = %s AND player_id = %s"
                                    ).format(t=sql.Identifier(tbl)),
                                    (h_pid, sid, mid, tid, c_pid),
                                )
                            else:
                                cur.execute(
                                    sql.SQL(
                                        "UPDATE core.{t} SET player_id = %s WHERE season_id = %s AND match_id = %s AND player_id = %s"
                                    ).format(t=sql.Identifier(tbl)),
                                    (h_pid, sid, mid, c_pid),
                                )
                        for tbl, col, fam in (
                            ("pass_network_edges", "from_player_id", "network"),
                            ("pass_network_edges", "to_player_id", "network"),
                            ("match_events", "player_id", "events"),
                            ("match_events", "related_player_id", "events"),
                            ("shots", "player_id", "shots"),
                            ("shots", "keeper_id", "shots"),
                        ):
                            if not is_pure_opta and (mid, fam) not in opta_prov_by_mf:
                                continue
                            if tid is not None and col in ("from_player_id", "to_player_id", "player_id"):
                                cur.execute(
                                    sql.SQL(
                                        "UPDATE core.{t} SET {c} = %s WHERE season_id = %s AND match_id = %s AND team_id = %s AND {c} = %s"
                                    ).format(t=sql.Identifier(tbl), c=sql.Identifier(col)),
                                    (h_pid, sid, mid, tid, c_pid),
                                )
                            else:
                                cur.execute(
                                    sql.SQL(
                                        "UPDATE core.{t} SET {c} = %s WHERE season_id = %s AND match_id = %s AND {c} = %s"
                                    ).format(t=sql.Identifier(tbl), c=sql.Identifier(col)),
                                    (h_pid, sid, mid, c_pid),
                                )

                    # 5. Clean hijacker entity_names off C (moving incompatible aliases onto H) and restore C's canonical bio!
                    for en, esrc in c_enames:
                        if en and restored_name and not _player_names_compatible(en, restored_name, same_shirt=True, allow_skeleton=True):
                            cur.execute(
                                """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                                   VALUES ('player', %s, %s, lower(%s), 'source_spelling', coalesce(%s::core.provider, 'opta'::core.provider))
                                   ON CONFLICT DO NOTHING""",
                                (h_pid, en, en, esrc),
                            )
                            cur.execute(
                                "DELETE FROM core.entity_names WHERE entity_type='player' AND entity_id=%s AND name=%s",
                                (c_pid, en),
                            )
                    restored_dob = d_dob if d_dob is not None else None
                    restored_country = d_country if d_country is not None else None
                    restored_height = d_height if d_height is not None else None
                    cur.execute(
                        """UPDATE core.players
                           SET name = %s, birth_date = %s, country_code = %s, height_cm = %s, updated_at = now()
                           WHERE id = %s""",
                        (restored_name, restored_dob, restored_country, restored_height, c_pid),
                    )
                    _bump_player_invalidation(cur, uh_local_eds, uh_local_mids, {c_pid, h_pid})
                    summary["unhijack_repaired"] += 1
        _rlog("step2_4_unhijack_done", repaired=summary["unhijack_repaired"], seconds=round(time.monotonic() - t_uh, 1))

    # Drop any Step 2.4 pair whose lock recheck failed (concurrent repair already processed it!)
    for dp in skipped_unhijack_dups:
        merge_map.pop(dp, None)
        unhijack_map.pop(dp, None)

    # Discover all FKs referencing core.players across agg.*, core.*, ops.*
    all_fks = _load_player_fks(conn)
    agg_fks = [(s, t, c) for s, t, c in all_fks if s == "agg"]
    handled_core = {
        ("core", "players", "merged_into"),
        ("core", "lineup_players", "player_id"),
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
        ("core", "international_goals", "player_id"),
        ("core", "league_player_seasons", "player_id"),
    }
    other_core_ops_fks = [(s, t, c) for s, t, c in all_fks if s in ("core", "ops") and (s, t, c) not in handled_core]

    pairs = sorted(merge_map.items())
    dup_ids_all = [dp for dp, _ in pairs]
    canon_ids_all = [cp for _, cp in pairs]

    # Collect affected matches and editions BEFORE mutating duplicate rows (UNION of lineup_players + player_match_stats, Codex #315)
    touched_matches: list[tuple[int, int, int]] = list(hijacker_touched_matches)
    if dup_ids_all:
        touched_matches.extend(
            conn.execute(
                """SELECT DISTINCT x.season_id, x.match_id, m.competition_season_id
                   FROM (
                     SELECT season_id, match_id FROM core.lineup_players WHERE player_id = ANY(%s)
                     UNION
                     SELECT season_id, match_id FROM core.player_match_stats WHERE player_id = ANY(%s)
                   ) x
                   JOIN core.matches m ON m.id = x.match_id AND m.season_id = x.season_id""",
                (dup_ids_all, dup_ids_all),
            ).fetchall()
        )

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

    # Step 4: Repoint all remaining core.* tables, provider_ids, entity_names, mark duplicate core.players merged_into,
    # AND bump ops.resource_versions + ops.dirty_scopes IN THIS SAME COMMIT (Astra P1 #7)!
    if pairs:
        t_s = time.monotonic()
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '10s'")
                # Lock all involved core.players in ascending ID order and keep only pairs where both are still active
                all_pair_pids = sorted({p for dp, cp in pairs for p in (dp, cp)})
                active_pids = {
                    r[0]
                    for r in cur.execute(
                        "SELECT id FROM core.players WHERE id = ANY(%s) AND merged_into IS NULL ORDER BY id FOR UPDATE",
                        (all_pair_pids,),
                    ).fetchall()
                }
                live_pairs = [(dp, cp) for dp, cp in pairs if dp in active_pids and cp in active_pids]
                if not live_pairs:
                    summary["merged"] = 0
                else:
                    cur.execute("DROP TABLE IF EXISTS pg_temp._panna_merge_map")
                    cur.execute(
                        """CREATE TEMP TABLE _panna_merge_map (
                             dup_pid integer PRIMARY KEY,
                             canon_pid integer NOT NULL,
                             reclaim_opta boolean NOT NULL DEFAULT false,
                             promote_opta_alias boolean NOT NULL DEFAULT false
                           ) ON COMMIT DROP"""
                    )
                    with cur.copy("COPY pg_temp._panna_merge_map (dup_pid, canon_pid, reclaim_opta, promote_opta_alias) FROM STDIN") as copy:
                        for dp, cp in live_pairs:
                            copy.write_row((dp, cp, dp in reclaim_dups, dp in alias_collapse_dups))
                    cur.execute("ANALYZE pg_temp._panna_merge_map")

                    # 5a. core.provider_ids:
                    # - For homonym reclaims & same-person 2-Opta-key alias collapse: DEMOTE canon_pid's prior Opta key
                    #   to is_current=false (NEVER delete it — preserves Morgan Bell's prior key as a historical resolving alias!),
                    #   so dup_pid's active key becomes is_current=true on canon_pid!
                    # - For all other merges: demote conflicting dup_pid keys to is_current=false before repointing entity_id.
                    t_sub = time.monotonic()
                    cur.execute(
                        """UPDATE core.provider_ids c
                           SET is_current = false, updated_at = now()
                           FROM pg_temp._panna_merge_map m
                           WHERE (m.reclaim_opta OR m.promote_opta_alias)
                             AND c.entity_type = 'player' AND c.provider = 'opta'
                             AND c.entity_id = m.canon_pid AND c.is_current"""
                    )
                    cur.execute(
                        """UPDATE core.provider_ids d
                           SET is_current = false, updated_at = now()
                           FROM pg_temp._panna_merge_map m
                           WHERE d.entity_type = 'player' AND d.entity_id = m.dup_pid AND d.is_current
                             AND EXISTS (
                               SELECT 1 FROM core.provider_ids c
                               WHERE c.entity_type = 'player' AND c.provider = d.provider AND c.entity_id = m.canon_pid AND c.is_current
                             )"""
                    )
                    cur.execute(
                        """UPDATE core.provider_ids p
                           SET entity_id = m.canon_pid, updated_at = now()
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

                    # 5c. PitchAPI-calibrated per-match tables: coalesce Opta xMetrics onto canon_pid BEFORE deduping,
                    # then reparent all per-player match tables including half-stats, physical, heatmaps, & pass network (Astra P1 #6)!
                    t_sub = time.monotonic()
                    cur.execute(
                        """UPDATE core.player_match_stats c
                           SET xg = coalesce(c.xg, d.xg),
                               npxg = coalesce(c.npxg, d.npxg),
                               xgot = coalesce(c.xgot, d.xgot),
                               xa = coalesce(c.xa, d.xa),
                               goals_prevented = coalesce(c.goals_prevented, d.goals_prevented),
                               xgot_faced = coalesce(c.xgot_faced, d.xgot_faced)
                           FROM pg_temp._panna_merge_map m
                           JOIN core.player_match_stats d ON d.player_id = m.dup_pid
                           WHERE c.season_id = d.season_id AND c.match_id = d.match_id AND c.player_id = m.canon_pid"""
                    )
                    for tbl in (
                        "lineup_players",
                        "player_match_stats",
                        "player_match_advanced",
                        "player_physical_match",
                        "player_heatmaps",
                        "pass_network_nodes",
                    ):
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
                    # player_match_half_stats has PK (season_id, match_id, player_id, period)
                    cur.execute(
                        """DELETE FROM core.player_match_half_stats d
                           USING pg_temp._panna_merge_map m
                           WHERE d.player_id = m.dup_pid
                             AND EXISTS (
                               SELECT 1 FROM core.player_match_half_stats c
                               WHERE c.season_id = d.season_id AND c.match_id = d.match_id
                                 AND c.player_id = m.canon_pid AND c.period = d.period
                             )"""
                    )
                    cur.execute(
                        """UPDATE core.player_match_half_stats d
                           SET player_id = m.canon_pid
                           FROM pg_temp._panna_merge_map m
                           WHERE d.player_id = m.dup_pid"""
                    )
                    # pass_network_edges has PK (season_id, match_id, from_player_id, to_player_id)
                    cur.execute(
                        """DELETE FROM core.pass_network_edges d
                           USING pg_temp._panna_merge_map m
                           WHERE d.from_player_id = m.dup_pid
                             AND (
                               d.to_player_id = m.canon_pid
                               OR EXISTS (
                                 SELECT 1 FROM core.pass_network_edges c
                                 WHERE c.season_id = d.season_id AND c.match_id = d.match_id
                                   AND c.from_player_id = m.canon_pid AND c.to_player_id = d.to_player_id
                               )
                             )"""
                    )
                    cur.execute(
                        """UPDATE core.pass_network_edges d
                           SET from_player_id = m.canon_pid
                           FROM pg_temp._panna_merge_map m
                           WHERE d.from_player_id = m.dup_pid"""
                    )
                    cur.execute(
                        """DELETE FROM core.pass_network_edges d
                           USING pg_temp._panna_merge_map m
                           WHERE d.to_player_id = m.dup_pid
                             AND (
                               d.from_player_id = m.canon_pid
                               OR EXISTS (
                                 SELECT 1 FROM core.pass_network_edges c
                                 WHERE c.season_id = d.season_id AND c.match_id = d.match_id
                                   AND c.from_player_id = d.from_player_id AND c.to_player_id = m.canon_pid
                               )
                             )"""
                    )
                    cur.execute(
                        """UPDATE core.pass_network_edges d
                           SET to_player_id = m.canon_pid
                           FROM pg_temp._panna_merge_map m
                           WHERE d.to_player_id = m.dup_pid"""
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
                    _rlog("step5d_opta_tables", seconds=round(time.monotonic() - t_sub, 1))

                    # 5e. Events, shots, international_goals & league_player_seasons (repoint, never drop history!)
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
                                   WHERE d.{c} = m.dup_pid"""
                            ).format(t=sql.Identifier(tbl), c=sql.Identifier(col))
                        )
                    cur.execute(
                        """UPDATE core.international_goals d
                           SET player_id = m.canon_pid, updated_at = now()
                           FROM pg_temp._panna_merge_map m
                           WHERE d.player_id = m.dup_pid"""
                    )
                    cur.execute(
                        """UPDATE core.league_player_seasons d
                           SET player_id = m.canon_pid
                           FROM pg_temp._panna_merge_map m
                           WHERE d.player_id = m.dup_pid"""
                    )
                    _rlog("step5e_events_shots", seconds=round(time.monotonic() - t_sub, 1))

                    # 5f. Preserve non-conflicting player history onto canon_pid (Transfermarkt + injuries/suspensions/honours/caps/nationalities/career),
                    # then clean remaining conflicts & core/ops FKs (Astra P0 injury_history!)
                    t_sub = time.monotonic()
                    cur.execute(
                        """UPDATE core.player_injuries d
                           SET player_id = m.canon_pid, updated_at = now()
                           FROM pg_temp._panna_merge_map m
                           WHERE d.player_id = m.dup_pid"""
                    )
                    cur.execute(
                        """UPDATE core.player_suspensions d
                           SET player_id = m.canon_pid, updated_at = now()
                           FROM pg_temp._panna_merge_map m
                           WHERE d.player_id = m.dup_pid"""
                    )
                    cur.execute(
                        """UPDATE core.player_honours d
                           SET player_id = m.canon_pid
                           FROM pg_temp._panna_merge_map m
                           WHERE d.player_id = m.dup_pid
                             AND NOT EXISTS (
                               SELECT 1 FROM core.player_honours c
                               WHERE c.player_id = m.canon_pid AND c.competition_id = d.competition_id
                                 AND c.season_id = d.season_id AND c.honour = d.honour
                             )"""
                    )
                    cur.execute(
                        """UPDATE core.player_honour_titles d
                           SET player_id = m.canon_pid
                           FROM pg_temp._panna_merge_map m
                           WHERE d.player_id = m.dup_pid
                             AND NOT EXISTS (
                               SELECT 1 FROM core.player_honour_titles c
                               WHERE c.player_id = m.canon_pid AND c.seq = d.seq
                             )"""
                    )
                    cur.execute(
                        """UPDATE core.player_national_caps d
                           SET player_id = m.canon_pid
                           FROM pg_temp._panna_merge_map m
                           WHERE d.player_id = m.dup_pid
                             AND NOT EXISTS (
                               SELECT 1 FROM core.player_national_caps c
                               WHERE c.player_id = m.canon_pid AND c.team_id = d.team_id AND c.as_of = d.as_of
                             )"""
                    )
                    cur.execute(
                        """UPDATE core.player_nationalities d
                           SET player_id = m.canon_pid
                           FROM pg_temp._panna_merge_map m
                           WHERE d.player_id = m.dup_pid
                             AND NOT EXISTS (
                               SELECT 1 FROM core.player_nationalities c
                               WHERE c.player_id = m.canon_pid AND c.country_code = d.country_code
                             )"""
                    )
                    cur.execute(
                        """UPDATE core.player_career_seasons d
                           SET player_id = m.canon_pid
                           FROM pg_temp._panna_merge_map m
                           WHERE d.player_id = m.dup_pid
                             AND NOT EXISTS (
                               SELECT 1 FROM core.player_career_seasons c
                               WHERE c.player_id = m.canon_pid AND c.season_label = d.season_label
                                 AND c.team_id = d.team_id AND c.competition_name = d.competition_name
                             )"""
                    )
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

                    # 5h. Mark duplicate core.players rows merged_into canon_pid (193_player_merges.sql, mirroring 094 for teams)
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

                    # 5i. Atomically bump resource versions & dirty scopes INSIDE core commit so crash before agg never loses invalidation!
                    dirty_editions = {ed for s, _, ed in touched_matches if ed and s >= 2025}
                    dirty_mids = {m for s, m, _ in touched_matches if s >= 2025}
                    _bump_player_invalidation(cur, dirty_editions, dirty_mids, set(canon_ids_all) | set(isolated_hijacker_ids))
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

    # Step 6: Self-healing agg.* cleanup AFTER core.* commits (runs for newly merged, un-hijacked victims/hijackers,
    # prior merged_into rows, AND orphan grades on recently touched players if a previous run crashed between core & calc!)
    agg_target = calc_conn or conn
    has_agg_schema = agg_target.execute(
        "SELECT has_schema_privilege(current_user, 'agg', 'USAGE')"
    ).fetchone()[0]
    can_del_agg = bool(has_agg_schema) and agg_target.execute(
        "SELECT has_table_privilege(current_user, 'agg.player_match_grades', 'DELETE')"
    ).fetchone()[0]
    unhijacked_canon_ids = [cp for cp, _st in unhijack_map.values()]
    agg_cleanup_ids = sorted(set(dup_ids_all) | set(merged_existing_ids) | set(unhijacked_canon_ids) | set(isolated_hijacker_ids))
    orphan_check_ids = sorted(set(recently_touched_players) | set(canon_ids_all) | set(unhijacked_canon_ids))
    if (agg_cleanup_ids or orphan_check_ids) and can_del_agg:
        t_s = time.monotonic()
        with agg_target.transaction():
            stale_arrival_mids: list[tuple[int, int]] = []
            if agg_cleanup_ids:
                stale_arrival_mids.extend(
                    agg_target.execute(
                        """SELECT DISTINCT season_id, match_id
                           FROM agg.player_match_grades
                           WHERE season_id >= 2025 AND player_id = ANY(%s)""",
                        (agg_cleanup_ids,),
                    ).fetchall()
                )
                for schema, tbl, col in agg_fks:
                    res = agg_target.execute(
                        sql.SQL("DELETE FROM {}.{} WHERE {} = ANY(%s)").format(
                            sql.Identifier(schema), sql.Identifier(tbl), sql.Identifier(col)
                        ),
                        (agg_cleanup_ids,),
                    )
                    summary["agg_rows_deleted"] += res.rowcount or 0
            # Retry-safe self-healing (Astra P1 #7): purge any stale match grade OR edition grade on a recently touched
            # canonical player after an interruption between core commit and calc cleanup!
            if orphan_check_ids:
                orphan_rows = agg_target.execute(
                    """DELETE FROM agg.player_match_grades pmg
                       WHERE pmg.season_id >= 2021
                         AND pmg.player_id = ANY(%s)
                         AND NOT EXISTS (
                           SELECT 1 FROM core.lineup_players lp
                           WHERE lp.season_id = pmg.season_id AND lp.match_id = pmg.match_id AND lp.player_id = pmg.player_id
                         )
                         AND NOT EXISTS (
                           SELECT 1 FROM core.player_match_stats pms
                           WHERE pms.season_id = pmg.season_id AND pms.match_id = pmg.match_id AND pms.player_id = pmg.player_id
                         )
                       RETURNING pmg.season_id, pmg.match_id""",
                    (orphan_check_ids,),
                ).fetchall()
                summary["agg_rows_deleted"] += len(orphan_rows)
                stale_arrival_mids.extend((s, m) for s, m in orphan_rows if s >= 2025)

                # Also purge stale agg.player_grade_editions for recently touched players on queued dirty editions!
                dirty_cs_ids = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT competition_season_id FROM ops.dirty_scopes WHERE scope_kind = 'competition_season' AND competition_season_id IS NOT NULL"
                    ).fetchall()
                ]
                if dirty_cs_ids:
                    res_ed = agg_target.execute(
                        """DELETE FROM agg.player_grade_editions
                           WHERE player_id = ANY(%s) AND competition_season_id = ANY(%s)""",
                        (orphan_check_ids, dirty_cs_ids),
                    )
                    summary["agg_rows_deleted"] += res_ed.rowcount or 0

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
    """Move all provider keys from dup_id -> canon_id while preserving historical is_current=false keys.

    Uses TWO separate SQL statements (demote conflicting current keys FIRST, then repoint entity_id)
    so partial unique index provider_ids_current (008) is satisfied at every statement boundary.
    """
    cur.execute(
        """WITH ranked AS (
             SELECT p.provider, p.provider_key,
                    row_number() OVER (PARTITION BY p.provider ORDER BY p.provider_key) AS rn
             FROM core.provider_ids p
             WHERE p.entity_type = %s AND p.entity_id = %s AND p.is_current
           )
           UPDATE core.provider_ids p
           SET is_current = false, updated_at = now()
           FROM ranked r
           WHERE p.entity_type = %s AND p.provider = r.provider AND p.provider_key = r.provider_key
             AND (
               r.rn > 1
               OR EXISTS (
                 SELECT 1 FROM core.provider_ids c
                 WHERE c.entity_type = %s AND c.entity_id = %s
                   AND c.provider = r.provider AND c.is_current
               )
             )""",
        (entity_type, dup_id, entity_type, entity_type, canon_id),
    )
    cur.execute(
        """UPDATE core.provider_ids
           SET entity_id = %s, updated_at = now()
           WHERE entity_type = %s AND entity_id = %s""",
        (canon_id, entity_type, dup_id),
    )


_REBUILDABLE_AGG_MATCH_TABLES = (
    "league_round_matches",
    "match_forecasts",
    "match_grade_arrivals",
    "match_probable_lineup_players",
    "match_probable_lineups",
    "match_zeros",
    "performance_values",
    "player_grade_exclusions",
    "player_match_grades",
    "player_power_matches",
    "round_teams",
    "shot_xg",
    "team_elo",
)


def _execute_match_merges(
    conn,
    agg_target,
    match_merge_pairs: list[tuple[int, int, int, str, tuple, tuple]],
    governed_ht_mids: set[int],
    touched_matches: set[int],
    touched_editions: set[int],
    touched_teams: set[int],
    summary: dict,
    *,
    adopt_opta_date: bool = False,
) -> int:
    """Execute atomic, zero-loss match merge:
    Step A (agg_target): reparent immutable forecast logs & clear rebuildable agg allowlist (metadata queried on agg_target!).
    Step B (conn, SINGLE atomic tx): sorted fixture_ed locks -> FOR UPDATE parent matches -> recheck protected/scores/rounds ->
      move core facts (preserving distinct match_actions by event_id & international_goals) -> non-leased fetch_jobs cleanup ->
      rebind provider_ids (promoting live replacement PitchAPI key when postponed) -> core.match_redirects (mandatory 195) ->
      DELETE losers -> bump ops.resource_versions & ops.dirty_scopes IN THIS SAME COMMIT!
    Step C (agg_target): final idempotent rebuildable agg cleanup for concurrently written rows.
    """
    if not match_merge_pairs:
        return 0

    # Astra P1 #2: migration 195 (core.match_redirects) is MANDATORY before deleting duplicate matches!
    if not conn.execute("SELECT to_regclass('core.match_redirects') IS NOT NULL").fetchone()[0]:
        raise RuntimeError("MIGRATION_195_REQUIRED: core.match_redirects must exist before merging matches")

    unplayed_statuses = {"not_started", "postponed"}
    dup_mids_all = [d for d, _c, _s, _r, _dr, _cr in match_merge_pairs]
    all_parent_mids = sorted(
        {d for d, _c, _s, _r, _dr, _cr in match_merge_pairs}
        | {c for _d, c, _s, _r, _dr, _cr in match_merge_pairs}
    )
    ed_lock_ids = sorted(
        {ed for _d, _c, _s, _r, dr, cr in match_merge_pairs for ed in (dr[2], cr[2]) if ed is not None}
    )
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
    non_fk_whole_tables = {"fbref_shots", "understat_shots", "understat_match_stats"}

    # Query agg schema metadata on agg_target (vega_calc!), NOT conn (vega_collect sees 0 agg columns! Astra P1 #13)
    agg_existing_tables = {
        r[0]
        for r in agg_target.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'agg' AND table_type = 'BASE TABLE'"
        )
    }
    agg_tables_with_season = {
        r[0]
        for r in agg_target.execute(
            "SELECT table_name FROM information_schema.columns WHERE table_schema = 'agg' AND column_name = 'season_id'"
        )
    }

    def _purge_rebuildable_agg(target_dup_sid_mid: list[tuple[int, int]], target_dup_mids: list[int], target_canon_recent: list[tuple[int, int]]):
        if not target_dup_mids and not target_canon_recent:
            return
        with agg_target.transaction():
            for tbl in _REBUILDABLE_AGG_MATCH_TABLES:
                if tbl not in agg_existing_tables or not target_dup_mids:
                    continue
                if tbl in agg_tables_with_season:
                    res = agg_target.execute(
                        sql.SQL(
                            "DELETE FROM agg.{t} WHERE (season_id, match_id) IN (SELECT * FROM unnest(%s::smallint[], %s::integer[]))"
                        ).format(t=sql.Identifier(tbl)),
                        ([x[0] for x in target_dup_sid_mid], [x[1] for x in target_dup_sid_mid]),
                    )
                else:
                    res = agg_target.execute(
                        sql.SQL("DELETE FROM agg.{t} WHERE match_id = ANY(%s)").format(t=sql.Identifier(tbl)),
                        (target_dup_mids,),
                    )
                summary["agg_rows_deleted"] += res.rowcount or 0
            if target_canon_recent and "match_grade_arrivals" in agg_existing_tables:
                agg_target.execute(
                    """DELETE FROM agg.match_grade_arrivals
                       WHERE (season_id, match_id) IN (SELECT * FROM unnest(%s::smallint[], %s::integer[]))""",
                    ([x[0] for x in target_canon_recent], [x[1] for x in target_canon_recent]),
                )

    # Step B (conn, SINGLE atomic core+ops tx):
    # Acquire fixture_ed locks -> lock core.matches FOR NO KEY UPDATE (blocks concurrent writers while remaining
    # compatible with agg_target's FOR KEY SHARE FK checks!) -> re-verify fixture identity, FT/HT scores, round, leg,
    # and dual published forecasts -> run agg_target forecast reparent + rebuildable purge ONLY for verified pairs ->
    # move core facts (preserving distinct match_actions incl. NULL event_id, match_events, shots, international_goals) ->
    # rebind provider_ids -> persist match_redirects -> DELETE losers -> bump resource_versions & dirty_scopes atomically!
    live_dup_mids: list[int] = []
    live_dup_sid_mid: list[tuple[int, int]] = []
    live_canon_recent: list[tuple[int, int]] = []
    merged_count = 0
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout = '10s'")
            # 1. Acquire sorted edition-level locks FIRST (identical lock & order to Store.save_matches & reconcile_matches!)
            if ed_lock_ids:
                cur.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended('fixture_ed:' || e::text, 0)) FROM unnest(%s::integer[]) AS e",
                    (ed_lock_ids,),
                )
            # 2. Lock ALL parent core.matches in ascending ID order FOR NO KEY UPDATE and re-read full live state!
            live_matches = {
                r[0]: r[1:]
                for r in cur.execute(
                    """SELECT id, season_id, competition_season_id, match_date, kickoff_at,
                              status::text, home_team_id, away_team_id, home_score, away_score,
                              home_score_ht, away_score_ht, round_id, leg,
                              home_score_90, away_score_90, home_score_et, away_score_et,
                              home_penalty_score, away_penalty_score
                       FROM core.matches
                       WHERE id = ANY(%s)
                       ORDER BY id
                       FOR NO KEY UPDATE""",
                    (all_parent_mids,),
                ).fetchall()
            }
            # 3. Re-verify under lock that NO loser became score-governed, attested, or side-corrected concurrently!
            locked_protected = {
                r[0]
                for r in cur.execute(
                    """SELECT match_id FROM core.match_score_selections WHERE match_id = ANY(%s)
                       UNION
                       SELECT match_id FROM core.archive_match_attestations WHERE match_id = ANY(%s)
                       UNION
                       SELECT match_id FROM core.team_side_corrections WHERE match_id = ANY(%s)""",
                    (dup_mids_all, dup_mids_all, dup_mids_all),
                ).fetchall()
            }
            locked_governed_ht = set(governed_ht_mids) | {
                r[0]
                for r in cur.execute(
                    "SELECT match_id FROM core.match_score_selections WHERE score_phase = 'half_time' AND match_id = ANY(%s)",
                    (all_parent_mids,),
                ).fetchall()
            }
            loser_has_pitch_key = {
                r[0]
                for r in cur.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND is_current AND entity_id = ANY(%s)",
                    (dup_mids_all,),
                ).fetchall()
            }

            # Verify ALL pairs under lock BEFORE touching agg.match_forecast_log / agg.match_lineup_forecasts!
            verified_pairs: list[tuple[int, int, int, str, tuple, tuple]] = []
            for d_mid, c_mid, sid, rule, d_rec, c_rec in match_merge_pairs:
                if d_mid not in live_matches or c_mid not in live_matches or d_mid in locked_protected:
                    continue
                (
                    d_sid, d_ed, d_day, _d_ko, d_st, d_ht, d_at, d_hs, d_as,
                    d_hht, d_aht, d_rid, d_leg, d_h90, d_a90, d_het, d_aet, d_hpen, d_apen,
                ) = live_matches[d_mid]
                (
                    c_sid, c_ed, c_day, _c_ko, c_st, c_ht, c_at, c_hs, c_as,
                    c_hht, c_aht, c_rid, c_leg, c_h90, c_a90, c_het, c_aet, c_hpen, c_apen,
                ) = live_matches[c_mid]
                if d_sid != c_sid:
                    continue
                # Verify fixture identity has NOT changed since planning (Astra P0 stale_match_plan!)
                if (d_sid, d_ed, d_ht, d_at, d_day) != (d_rec[1], d_rec[2], d_rec[4], d_rec[5], d_rec[3]):
                    continue
                if (c_sid, c_ed, c_ht, c_at, c_day) != (c_rec[1], c_rec[2], c_rec[4], c_rec[5], c_rec[3]):
                    continue
                # Re-verify ALL score phases (FT, HT, 90, ET, penalties), round_id, and leg consistency under lock!
                if any(
                    a is not None and b is not None and a != b
                    for a, b in (
                        (d_hs, c_hs), (d_as, c_as),
                        (d_hht, c_hht), (d_aht, c_aht),
                        (d_h90, c_h90), (d_a90, c_a90),
                        (d_het, c_het), (d_aet, c_aet),
                        (d_hpen, c_hpen), (d_apen, c_apen),
                        (d_rid, c_rid), (d_leg, c_leg),
                    )
                ):
                    continue
                verified_pairs.append((d_mid, c_mid, sid, rule, d_rec, c_rec))

            # Check BOTH retained forecast tables on agg_target while holding FOR NO KEY UPDATE:
            # If BOTH c_mid and d_mid carry distinct retained forecasts (match_forecast_log OR match_lineup_forecasts),
            # skip deletion so published evaluation evidence is NEVER dropped by ON DELETE CASCADE!
            final_pairs: list[tuple[int, int, int, str, tuple, tuple]] = []
            if verified_pairs:
                ver_all_mids = sorted({m for d, c, _s, _r, _dr, _cr in verified_pairs for m in (d, c)})
                forecast_mids: set[int] = set()
                if "match_forecast_log" in agg_existing_tables:
                    forecast_mids = {
                        r[0]
                        for r in agg_target.execute(
                            "SELECT match_id FROM agg.match_forecast_log WHERE match_id = ANY(%s)",
                            (ver_all_mids,),
                        ).fetchall()
                    }
                lineup_forecast_mids: set[tuple[int, int]] = set()
                if "match_lineup_forecasts" in agg_existing_tables:
                    lineup_forecast_mids = {
                        (int(r[0]), int(r[1]))
                        for r in agg_target.execute(
                            "SELECT season_id, match_id FROM agg.match_lineup_forecasts WHERE match_id = ANY(%s)",
                            (ver_all_mids,),
                        ).fetchall()
                    }
                for item in verified_pairs:
                    d_mid, c_mid, sid = item[0], item[1], item[2]
                    if d_mid in forecast_mids and c_mid in forecast_mids:
                        record_review(
                            conn, "match", "pitchapi", f"dual_forecast:{d_mid}", f"match {d_mid} -> {c_mid}",
                            [c_mid, d_mid], "DUAL_PUBLISHED_FORECAST_LOG",
                        )
                        continue
                    if (sid, d_mid) in lineup_forecast_mids and (sid, c_mid) in lineup_forecast_mids:
                        record_review(
                            conn, "match", "pitchapi", f"dual_lineup_forecast:{d_mid}", f"match {d_mid} -> {c_mid}",
                            [c_mid, d_mid], "DUAL_LINEUP_FORECAST",
                        )
                        continue
                    final_pairs.append(item)

            if final_pairs:
                # Reparent immutable forecast logs & purge rebuildable agg ONLY for final verified pairs (FOR KEY SHARE compatible with FOR NO KEY UPDATE!)
                with agg_target.transaction():
                    if "match_forecast_log" in agg_existing_tables:
                        for d_mid, c_mid, sid, _rule, _dr, _cr in final_pairs:
                            agg_target.execute(
                                """UPDATE agg.match_forecast_log
                                   SET match_id = %s
                                   WHERE match_id = %s AND season_id = %s
                                     AND NOT EXISTS (SELECT 1 FROM agg.match_forecast_log c WHERE c.match_id = %s)""",
                                (c_mid, d_mid, sid, c_mid),
                            )
                    if "match_lineup_forecasts" in agg_existing_tables:
                        for d_mid, c_mid, sid, _rule, _dr, _cr in final_pairs:
                            agg_target.execute(
                                """UPDATE agg.match_lineup_forecasts
                                   SET match_id = %s
                                   WHERE match_id = %s AND season_id = %s
                                     AND NOT EXISTS (SELECT 1 FROM agg.match_lineup_forecasts c WHERE c.season_id = %s AND c.match_id = %s)""",
                                (c_mid, d_mid, sid, sid, c_mid),
                            )
                _purge_rebuildable_agg(
                    [(sid, d) for d, _c, sid, _r, _dr, _cr in final_pairs],
                    [d for d, _c, _s, _r, _dr, _cr in final_pairs],
                    sorted({(sid, c) for _d, c, sid, _r, _dr, _cr in final_pairs if sid >= 2025}),
                )

            local_touched_mids: set[int] = set()
            local_touched_eds: set[int] = set()
            local_touched_teams: set[int] = set()

            for d_mid, c_mid, sid, rule, d_rec, c_rec in final_pairs:
                d_st = live_matches[d_mid][4]
                c_ed = live_matches[c_mid][1]
                c_st = live_matches[c_mid][4]

                live_dup_mids.append(d_mid)
                live_dup_sid_mid.append((sid, d_mid))
                if sid >= 2025:
                    live_canon_recent.append((sid, c_mid))

                touched_matches.add(c_mid)
                local_touched_mids.add(c_mid)
                if c_ed and sid >= 2025:
                    touched_editions.add(c_ed)
                    local_touched_eds.add(c_ed)
                touched_teams.add(c_rec[4])
                touched_teams.add(c_rec[5])
                local_touched_teams.add(c_rec[4])
                local_touched_teams.add(c_rec[5])

                # 4. Enrich canonical core.matches row (preserving ALL score phases: FT/HT/90/ET/penalties,
                #    respecting match_score_selections, clearing obsolete kickoff_at on day change,
                #    and promoting live replacement PitchAPI key ONLY when d_mid actually holds a current PitchAPI key!)
                ht_governed = c_mid in locked_governed_ht
                summary_moved = False
                is_live_progression = (
                    (c_st == "postponed" and d_st in ("not_started", "in_play", "finished"))
                    or (c_st == "not_started" and d_st in ("in_play", "finished"))
                    or (c_st == "in_play" and d_st == "finished")
                )
                promote_loser_pitch_key = bool(rule.startswith("pitch_") and is_live_progression and d_mid in loser_has_pitch_key)
                if is_live_progression:
                    summary_moved = True
                    cur.execute(
                        """UPDATE core.matches c
                           SET status = d.status,
                               match_date = coalesce(d.match_date, c.match_date),
                               kickoff_at = CASE
                                 WHEN d.match_date IS DISTINCT FROM c.match_date THEN d.kickoff_at
                                 ELSE coalesce(d.kickoff_at, c.kickoff_at)
                               END,
                               home_score = coalesce(d.home_score, c.home_score),
                               away_score = coalesce(d.away_score, c.away_score),
                               home_score_ht = CASE WHEN %s THEN c.home_score_ht ELSE coalesce(d.home_score_ht, c.home_score_ht) END,
                               away_score_ht = CASE WHEN %s THEN c.away_score_ht ELSE coalesce(d.away_score_ht, c.away_score_ht) END,
                               home_score_90 = coalesce(d.home_score_90, c.home_score_90),
                               away_score_90 = coalesce(d.away_score_90, c.away_score_90),
                               home_score_et = coalesce(d.home_score_et, c.home_score_et),
                               away_score_et = coalesce(d.away_score_et, c.away_score_et),
                               home_penalty_score = coalesce(d.home_penalty_score, c.home_penalty_score),
                               away_penalty_score = coalesce(d.away_penalty_score, c.away_penalty_score),
                               venue_id = coalesce(d.venue_id, c.venue_id),
                               referee_id = coalesce(d.referee_id, c.referee_id),
                               round_id = coalesce(c.round_id, d.round_id),
                               attendance = coalesce(d.attendance, c.attendance),
                               note = coalesce(c.note, d.note),
                               source = CASE WHEN %s AND d.status = 'finished' THEN 'opta'::core.provider ELSE c.source END,
                               first_finished_at = CASE WHEN d.status = 'finished' THEN coalesce(c.first_finished_at, d.first_finished_at, now()) ELSE c.first_finished_at END,
                               revision = c.revision + 1,
                               updated_at = now()
                           FROM core.matches d
                           WHERE c.id = %s AND d.id = %s""",
                        (ht_governed, ht_governed, adopt_opta_date, c_mid, d_mid),
                    )
                elif adopt_opta_date and d_st in unplayed_statuses and c_st in unplayed_statuses:
                    summary_moved = True
                    # Astra P2 #1: clear obsolete kickoff_at when match_date shifts to a different calendar day!
                    # Fable P2: preserve c.source on Tier 5 so PitchAPI can still deliver kickoff_at once rescheduled!
                    keep_src = (rule == "regular_edition_tier5")
                    cur.execute(
                        """UPDATE core.matches c
                           SET status = d.status,
                               match_date = coalesce(d.match_date, c.match_date),
                               kickoff_at = CASE
                                 WHEN d.match_date IS DISTINCT FROM c.match_date THEN d.kickoff_at
                                 ELSE coalesce(d.kickoff_at, c.kickoff_at)
                               END,
                               venue_id = coalesce(c.venue_id, d.venue_id),
                               referee_id = coalesce(c.referee_id, d.referee_id),
                               round_id = coalesce(c.round_id, d.round_id),
                               attendance = coalesce(c.attendance, d.attendance),
                               note = coalesce(c.note, d.note),
                               source = CASE WHEN %s THEN c.source ELSE 'opta'::core.provider END,
                               revision = c.revision + 1,
                               updated_at = now()
                           FROM core.matches d
                           WHERE c.id = %s AND d.id = %s""",
                        (keep_src, c_mid, d_mid),
                    )
                else:
                    cur.execute(
                        """UPDATE core.matches c
                           SET home_score = coalesce(c.home_score, d.home_score),
                               away_score = coalesce(c.away_score, d.away_score),
                               home_score_ht = CASE WHEN %s THEN c.home_score_ht ELSE coalesce(c.home_score_ht, d.home_score_ht) END,
                               away_score_ht = CASE WHEN %s THEN c.away_score_ht ELSE coalesce(c.away_score_ht, d.away_score_ht) END,
                               home_score_90 = coalesce(c.home_score_90, d.home_score_90),
                               away_score_90 = coalesce(c.away_score_90, d.away_score_90),
                               home_score_et = coalesce(c.home_score_et, d.home_score_et),
                               away_score_et = coalesce(c.away_score_et, d.away_score_et),
                               home_penalty_score = coalesce(c.home_penalty_score, d.home_penalty_score),
                               away_penalty_score = coalesce(c.away_penalty_score, d.away_penalty_score),
                               kickoff_at = CASE
                                 WHEN c.kickoff_at IS NOT NULL THEN c.kickoff_at
                                 WHEN d.match_date IS NOT DISTINCT FROM c.match_date THEN d.kickoff_at
                                 ELSE NULL
                               END,
                               venue_id = coalesce(c.venue_id, d.venue_id),
                               referee_id = coalesce(c.referee_id, d.referee_id),
                               round_id = coalesce(c.round_id, d.round_id),
                               attendance = coalesce(c.attendance, d.attendance),
                               note = coalesce(c.note, d.note),
                               revision = c.revision + 1,
                               updated_at = now()
                           FROM core.matches d
                           WHERE c.id = %s AND d.id = %s""",
                        (ht_governed, ht_governed, c_mid, d_mid),
                    )

                # 5. Coalesce Opta xMetrics on shared player_match_stats AND team_match_stats rows before deduping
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

                # 6. Per-player tables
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

                # 7. Per-team tables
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

                # 8. core.match_actions: merge DISTINCT rows (by event_id OR natural key when event_id IS NULL! Astra P0 history!)
                canon_has_actions = cur.execute(
                    "SELECT EXISTS (SELECT 1 FROM core.match_actions WHERE season_id = %s AND match_id = %s)",
                    (sid, c_mid),
                ).fetchone()[0]
                if not canon_has_actions:
                    cur.execute(
                        "UPDATE core.match_actions SET match_id = %s WHERE season_id = %s AND match_id = %s",
                        (c_mid, sid, d_mid),
                    )
                else:
                    cur.execute(
                        """WITH base AS (
                             SELECT coalesce(max(ordinal), -1) AS max_ord
                             FROM core.match_actions
                             WHERE season_id = %s AND match_id = %s
                           ),
                           to_move AS (
                             SELECT d.ordinal AS old_ord,
                                    (SELECT max_ord FROM base) + row_number() OVER (ORDER BY d.ordinal) AS new_ord
                             FROM core.match_actions d
                             WHERE d.season_id = %s AND d.match_id = %s
                               AND (
                                 (d.event_id IS NOT NULL AND NOT EXISTS (
                                   SELECT 1 FROM core.match_actions c
                                   WHERE c.season_id = %s AND c.match_id = %s AND c.event_id = d.event_id
                                 ))
                                 OR (d.event_id IS NULL AND NOT EXISTS (
                                   SELECT 1 FROM core.match_actions c
                                   WHERE c.season_id = %s AND c.match_id = %s
                                     AND c.event_id IS NULL
                                     AND c.type_code IS NOT DISTINCT FROM d.type_code
                                     AND c.period_code IS NOT DISTINCT FROM d.period_code
                                     AND c.minute IS NOT DISTINCT FROM d.minute
                                     AND c.second IS NOT DISTINCT FROM d.second
                                     AND c.team_id IS NOT DISTINCT FROM d.team_id
                                     AND c.player_id IS NOT DISTINCT FROM d.player_id
                                 ))
                               )
                           )
                           UPDATE core.match_actions d
                           SET match_id = %s, ordinal = tm.new_ord
                           FROM to_move tm
                           WHERE d.season_id = %s AND d.match_id = %s AND d.ordinal = tm.old_ord""",
                        (sid, c_mid, sid, d_mid, sid, c_mid, sid, c_mid, c_mid, sid, d_mid),
                    )
                    cur.execute(
                        "DELETE FROM core.match_actions WHERE season_id = %s AND match_id = %s",
                        (sid, d_mid),
                    )

                # 8b. core.match_events: preserve distinct timeline events by renumbering seq above max(seq) (Astra P0 history!)
                canon_has_events = cur.execute(
                    "SELECT EXISTS (SELECT 1 FROM core.match_events WHERE season_id = %s AND match_id = %s)",
                    (sid, c_mid),
                ).fetchone()[0]
                if not canon_has_events:
                    upd_ev = cur.execute(
                        "UPDATE core.match_events SET match_id = %s WHERE season_id = %s AND match_id = %s",
                        (c_mid, sid, d_mid),
                    )
                    if (upd_ev.rowcount or 0) > 0:
                        moved_families.add("events")
                else:
                    cur.execute(
                        """WITH base AS (
                             SELECT coalesce(max(seq), 0) AS max_seq
                             FROM core.match_events
                             WHERE season_id = %s AND match_id = %s
                           ),
                           to_move AS (
                             SELECT d.seq AS old_seq,
                                    (SELECT max_seq FROM base) + row_number() OVER (ORDER BY d.seq) AS new_seq
                             FROM core.match_events d
                             WHERE d.season_id = %s AND d.match_id = %s
                               AND NOT EXISTS (
                                 SELECT 1 FROM core.match_events c
                                 WHERE c.season_id = %s AND c.match_id = %s
                                   AND c.event_type IS NOT DISTINCT FROM d.event_type
                                   AND c.minute IS NOT DISTINCT FROM d.minute
                                   AND c.minute_added IS NOT DISTINCT FROM d.minute_added
                                   AND c.team_id IS NOT DISTINCT FROM d.team_id
                                   AND c.player_id IS NOT DISTINCT FROM d.player_id
                                   AND c.related_player_id IS NOT DISTINCT FROM d.related_player_id
                               )
                           )
                           UPDATE core.match_events d
                           SET match_id = %s, seq = tm.new_seq::smallint
                           FROM to_move tm
                           WHERE d.season_id = %s AND d.match_id = %s AND d.seq = tm.old_seq AND tm.new_seq <= 32767""",
                        (sid, c_mid, sid, d_mid, sid, c_mid, c_mid, sid, d_mid),
                    )

                # 8c. core.shots: preserve distinct shots by renumbering shot_no above max(shot_no)
                canon_has_shots = cur.execute(
                    "SELECT EXISTS (SELECT 1 FROM core.shots WHERE season_id = %s AND match_id = %s)",
                    (sid, c_mid),
                ).fetchone()[0]
                if not canon_has_shots:
                    upd_sh = cur.execute(
                        "UPDATE core.shots SET match_id = %s WHERE season_id = %s AND match_id = %s",
                        (c_mid, sid, d_mid),
                    )
                    if (upd_sh.rowcount or 0) > 0:
                        moved_families.add("shots")
                else:
                    cur.execute(
                        """WITH base AS (
                             SELECT coalesce(max(shot_no), 0) AS max_sn
                             FROM core.shots
                             WHERE season_id = %s AND match_id = %s
                           ),
                           to_move AS (
                             SELECT d.shot_no AS old_sn,
                                    (SELECT max_sn FROM base) + row_number() OVER (ORDER BY d.shot_no) AS new_sn
                             FROM core.shots d
                             WHERE d.season_id = %s AND d.match_id = %s
                               AND NOT EXISTS (
                                 SELECT 1 FROM core.shots c
                                 WHERE c.season_id = %s AND c.match_id = %s
                                   AND c.minute IS NOT DISTINCT FROM d.minute
                                   AND c.minute_added IS NOT DISTINCT FROM d.minute_added
                                   AND c.team_id IS NOT DISTINCT FROM d.team_id
                                   AND c.player_id IS NOT DISTINCT FROM d.player_id
                                   AND c.x IS NOT DISTINCT FROM d.x
                                   AND c.y IS NOT DISTINCT FROM d.y
                                   AND c.outcome IS NOT DISTINCT FROM d.outcome
                               )
                           )
                           UPDATE core.shots d
                           SET match_id = %s, shot_no = tm.new_sn::smallint
                           FROM to_move tm
                           WHERE d.season_id = %s AND d.match_id = %s AND d.shot_no = tm.old_sn AND tm.new_sn <= 32767""",
                        (sid, c_mid, sid, d_mid, sid, c_mid, c_mid, sid, d_mid),
                    )

                # 9. Other whole-match tables: move when canon_mid has 0 rows; else purge non-FK dup rows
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

                # 10. Reparent archived core.international_goals BEFORE core.matches cascade delete (Astra P0 #3!)
                canon_has_ig = cur.execute(
                    "SELECT EXISTS (SELECT 1 FROM core.international_goals WHERE match_id = %s)",
                    (c_mid,),
                ).fetchone()[0]
                if not canon_has_ig:
                    cur.execute(
                        "UPDATE core.international_goals SET match_id = %s, updated_at = now() WHERE match_id = %s",
                        (c_mid, d_mid),
                    )
                else:
                    cur.execute(
                        """WITH base AS (
                             SELECT coalesce(max(position), 0) AS max_pos
                             FROM core.international_goals
                             WHERE match_id = %s
                           ),
                           to_move AS (
                             SELECT d.position AS old_pos,
                                    (SELECT max_pos FROM base) + row_number() OVER (ORDER BY d.position) AS new_pos
                             FROM core.international_goals d
                             WHERE d.match_id = %s
                               AND NOT EXISTS (
                                 SELECT 1 FROM core.international_goals c
                                 WHERE c.match_id = %s
                                   AND c.side = d.side
                                   AND c.scorer IS NOT DISTINCT FROM d.scorer
                                   AND c.minute IS NOT DISTINCT FROM d.minute
                                   AND c.own_goal = d.own_goal
                                   AND c.penalty = d.penalty
                               )
                           )
                           UPDATE core.international_goals d
                           SET match_id = %s, position = tm.new_pos::smallint, updated_at = now()
                           FROM to_move tm
                           WHERE d.match_id = %s AND d.position = tm.old_pos AND tm.new_pos <= 99""",
                        (c_mid, d_mid, c_mid, c_mid, d_mid),
                    )

                # 11. Auxiliary core match links (guard UNIQUE(match_id)), coverage merge, and non-deadlocking ops cleanup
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
                # Astra P1 #1: NEVER delete state='leased' jobs while holding match locks (avoids AB/BA inversion with worker!)
                cur.execute("DELETE FROM ops.fetch_jobs WHERE entity_type = 'match' AND entity_id = %s AND state <> 'leased'", (d_mid,))

                # 12. Rebind provider_ids (promoting replacement PitchAPI key when needed) & persist match_redirects
                if promote_loser_pitch_key:
                    cur.execute(
                        """UPDATE core.provider_ids
                           SET is_current = false, updated_at = now()
                           WHERE entity_type = 'match' AND provider = 'pitchapi' AND entity_id = %s AND is_current""",
                        (c_mid,),
                    )
                _rebind_provider_ids(cur, "match", d_mid, c_mid)
                cur.execute("UPDATE core.match_redirects SET match_id = %s WHERE match_id = %s", (c_mid, d_mid))
                cur.execute(
                    """INSERT INTO core.match_redirects(old_match_id, match_id)
                       VALUES (%s, %s)
                       ON CONFLICT (old_match_id) DO UPDATE SET match_id = EXCLUDED.match_id""",
                    (d_mid, c_mid),
                )

            # 13. Delete losers AND bump ops.resource_versions + ops.dirty_scopes IN THIS SAME ATOMIC COMMIT (Astra P1 #2!)
            if live_dup_mids:
                del_m = cur.execute("DELETE FROM core.matches WHERE id = ANY(%s)", (live_dup_mids,))
                merged_count = del_m.rowcount or 0
                ver_pairs = sorted(
                    {("home", 1)}
                    | {("competition_season", e) for e in local_touched_eds}
                    | {("team", t) for t in local_touched_teams}
                    | {("match", m) for m in local_touched_mids}
                )
                cur.execute(
                    """INSERT INTO ops.resource_versions(resource_kind, resource_id)
                       SELECT k::ops.resource_kind, i FROM unnest(%s::text[], %s::integer[]) AS t(k, i)
                       ON CONFLICT (resource_kind, resource_id) DO UPDATE
                       SET version = ops.resource_versions.version + 1, updated_at = now()""",
                    ([k for k, _ in ver_pairs], [i for _, i in ver_pairs]),
                )
                if local_touched_eds:
                    cur.execute(
                        """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
                           SELECT 'competition_season'::ops.scope_kind, NULL::integer, NULL::integer, e
                           FROM unnest(%s::integer[]) AS e
                           ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
                           SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
                        (sorted(local_touched_eds),),
                    )

    # Step C (agg_target): final idempotent rebuildable sweep in case calc wrote concurrently between Step A and Step B
    _purge_rebuildable_agg(live_dup_sid_mid, live_dup_mids, sorted(set(live_canon_recent)))
    return merged_count


def repair_duplicate_entities(conn, *, calc_conn=None, dry_run: bool = False) -> dict:
    """Exhaustive top-down repair of duplicate competitions, hijacked/duplicate clubs, PitchAPI-vs-PitchAPI matches (Stage 3a), and Opta-vs-PitchAPI matches + Tier 5 (Stage 3b) (PN-45/PN-48/PN-49)."""
    def _rlog(step: str, **kw):
        print(json.dumps({"event": "repair_entities_progress", "step": step, **kw}, default=str), file=sys.stderr, flush=True)

    agg_target = calc_conn or conn
    can_del_agg = _can_delete_agg(agg_target)
    if not dry_run and not can_del_agg:
        raise RuntimeError("CALC_CONN_REQUIRED_FOR_AGG_CLEANUP: pass --calc-database-url / V2_CALC_DATABASE_URL before modifying entities")
    # Astra P1 pre195_partial: check Migration 195 BEFORE Stage 1 mutates competitions or teams!
    if not dry_run and not conn.execute("SELECT to_regclass('core.match_redirects') IS NOT NULL").fetchone()[0]:
        raise RuntimeError("MIGRATION_195_REQUIRED: core.match_redirects must exist before running repair_duplicate_entities")

    summary = {
        "dry_run": dry_run,
        "competitions_found": 0,
        "competitions_merged": 0,
        "teams_found": 0,
        "teams_hijacked_found": 0,
        "teams_merged": 0,
        "teams_unhijacked": 0,
        "teams_amateur_isolated": 0,
        "pitch_dup_matches_found": 0,
        "pitch_dup_matches_merged": 0,
        "matches_found": 0,
        "matches_merged": 0,
        "agg_rows_deleted": 0,
        "unmatched_close_pairs_count": 0,
        "sample_competitions": [],
        "sample_teams": [],
        "sample_pitch_dup_matches": [],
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
    # STAGE 3a: PITCHAPI-VS-PITCHAPI & KEYLESS-ARCHIVE DUPLICATE MATCHES (PN-48)
    # Runs BEFORE Stage 3b so 2-way PitchAPI duplicates unlock blocked Opta matches in the SAME pass!
    # =========================================================================
    v_team_map = {d: c for d, (c, _m, _r, _o) in team_merge_map.items()} if dry_run else {}
    v_cs_map = virtual_cs_map if dry_run else {}

    team_name_lookup = dict(conn.execute("SELECT id, name FROM core.teams").fetchall())
    # Astra P1 #3: exclude ALL score-governed, attested, and side-corrected matches as losers in BOTH Stage 3a & 3b!
    protected_mids = (
        {r[0] for r in conn.execute("SELECT DISTINCT match_id FROM core.team_side_corrections")}
        | {r[0] for r in conn.execute("SELECT DISTINCT match_id FROM core.archive_match_attestations")}
        | {r[0] for r in conn.execute("SELECT DISTINCT match_id FROM core.match_score_selections")}
    )
    governed_ht_mids = {
        r[0] for r in conn.execute("SELECT match_id FROM core.match_score_selections WHERE score_phase = 'half_time'")
    }
    unplayed_statuses = {"not_started", "postponed"}
    status_rank = {"finished": 5, "in_play": 4, "awarded": 3, "not_started": 2, "postponed": 1, "canceled": 0, "suspended": 3}

    def _match_scores_ok(hs1, as1, hs2, as2) -> bool:
        return (
            (hs1 is None or hs2 is None or hs1 == hs2)
            and (as1 is None or as2 is None or as1 == as2)
        )

    def _all_score_phases_ok(r1, r2) -> bool:
        return (
            _match_scores_ok(r1[6], r1[7], r2[6], r2[7])
            and _match_scores_ok(r1[11], r1[12], r2[11], r2[12])
            and _match_scores_ok(r1[14], r1[15], r2[14], r2[15])
            and _match_scores_ok(r1[16], r1[17], r2[16], r2[17])
            and _match_scores_ok(r1[18], r1[19], r2[18], r2[19])
        )

    def _load_match_snapshot():
        p_mids = {
            r[0]
            for r in conn.execute(
                "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND is_current"
            )
        }
        o_mids = {
            r[0]
            for r in conn.execute(
                "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND is_current"
            )
        }
        rows = conn.execute(
            """SELECT id, season_id, competition_season_id, match_date, home_team_id, away_team_id,
                      home_score, away_score, status::text, round_id, first_finished_at,
                      home_score_ht, away_score_ht, leg,
                      home_score_90, away_score_90, home_score_et, away_score_et,
                      home_penalty_score, away_penalty_score
               FROM core.matches
               WHERE season_id >= 2021 AND home_team_id IS NOT NULL AND away_team_id IS NOT NULL AND match_date IS NOT NULL
               ORDER BY id"""
        ).fetchall()
        projected = [
            (
                mid, sid, v_cs_map.get(ed_id, ed_id), mday, v_team_map.get(htid, htid), v_team_map.get(atid, atid),
                hs, as_, st, rid, fin_at, hs_ht, as_ht, leg, hs_90, as_90, hs_et, as_et, h_pen, a_pen,
            )
            for (
                mid, sid, ed_id, mday, htid, atid, hs, as_, st, rid, fin_at,
                hs_ht, as_ht, leg, hs_90, as_90, hs_et, as_et, h_pen, a_pen,
            ) in rows
        ]
        return p_mids, o_mids, projected

    pitch_mids_now, opta_mids_now, all_m_rows = _load_match_snapshot()

    # Group non-(Opta-only) matches by (ed_id, sid, home, away) — skip NULL editions! (Fable P0 #1)
    s3a_groups: dict[tuple[int, int, int, int], list[tuple]] = defaultdict(list)
    for rec in all_m_rows:
        mid = rec[0]
        if rec[2] is None:
            continue
        is_p = mid in pitch_mids_now
        is_o = mid in opta_mids_now
        if is_p or (not is_p and not is_o):
            s3a_groups[(rec[2], rec[1], rec[4], rec[5])].append(rec)

    raw_s3a_components: list[tuple[str, list[tuple]]] = []
    s3a_cand_sid_mids: set[tuple[int, int]] = set()
    for _gk, grp in sorted(s3a_groups.items()):
        if len(grp) < 2:
            continue
        grp.sort(key=lambda r: (r[3], r[0]))
        n = len(grp)
        adj: list[list[int]] = [[] for _ in range(n)]
        edge_rule: dict[tuple[int, int], str] = {}
        for i in range(n):
            ri = grp[i]
            for j in range(i + 1, n):
                rj = grp[j]
                # Conflicting non-NULL round_id, leg, or ANY score phase (FT/HT/90/ET/penalties) NEVER form an edge!
                if ri[9] is not None and rj[9] is not None and ri[9] != rj[9]:
                    continue
                if ri[13] is not None and rj[13] is not None and ri[13] != rj[13]:
                    continue
                if not _all_score_phases_ok(ri, rj):
                    continue
                dd = abs((ri[3] - rj[3]).days)
                rule = None
                if dd == 0:
                    rule = "pitch_same_day"
                elif dd <= 2:
                    both_fin = ri[8] == "finished" and rj[8] == "finished"
                    if not both_fin or (ri[6] is not None and ri[7] is not None and (ri[6], ri[7]) == (rj[6], rj[7])):
                        rule = "pitch_close_2d"
                elif n == 2:
                    # Astra P0 #2 & Fable P0 #1: postponed replacement requires POSITIVE fixture identity:
                    # non-NULL equal round_id, replacement dated AFTER postponed row, and NOT finished before postponed date!
                    if ri[9] is not None and ri[9] == rj[9]:
                        i_postp = ri[8] == "postponed" and ri[6] is None and ri[7] is None and ri[10] is None
                        j_postp = rj[8] == "postponed" and rj[6] is None and rj[7] is None and rj[10] is None
                        if i_postp and not j_postp and rj[8] in ("not_started", "in_play", "finished"):
                            if rj[3] > ri[3] and (rj[10] is None or rj[10].date() >= ri[3]):
                                rule = "pitch_postponed_replacement"
                        elif j_postp and not i_postp and ri[8] in ("not_started", "in_play", "finished"):
                            if ri[3] > rj[3] and (ri[10] is None or ri[10].date() >= rj[3]):
                                rule = "pitch_postponed_replacement"
                if rule:
                    adj[i].append(j)
                    adj[j].append(i)
                    edge_rule[(i, j)] = rule

        visited = [False] * n
        for start in range(n):
            if visited[start] or not adj[start]:
                continue
            comp_idx = []
            stack = [start]
            visited[start] = True
            while stack:
                u = stack.pop()
                comp_idx.append(u)
                for v in adj[u]:
                    if not visited[v]:
                        visited[v] = True
                        stack.append(v)
            comp_recs = [grp[idx] for idx in sorted(comp_idx)]
            comp_rules = {
                edge_rule[(min(a, b), max(a, b))]
                for a in comp_idx for b in adj[a] if a < b
            }
            if "pitch_postponed_replacement" not in comp_rules:
                # Reject date chains spanning > 2 days
                if (max(r[3] for r in comp_recs) - min(r[3] for r in comp_recs)).days > 2:
                    continue
            # Astra P0 #2 & legs_and_halves: component-wide veto on ANY contradictory score phase, round_id, or leg!
            conflict_score = False
            for a_i in range(len(comp_recs)):
                for b_i in range(a_i + 1, len(comp_recs)):
                    if not _all_score_phases_ok(comp_recs[a_i], comp_recs[b_i]):
                        conflict_score = True
                        break
                if conflict_score:
                    break
            if conflict_score:
                continue
            known_rounds = {r[9] for r in comp_recs if r[9] is not None}
            if len(known_rounds) > 1:
                continue
            known_legs = {r[13] for r in comp_recs if r[13] is not None}
            if len(known_legs) > 1:
                continue
            rule_name = sorted(comp_rules)[0]
            raw_s3a_components.append((rule_name, comp_recs))
            for r in comp_recs:
                s3a_cand_sid_mids.add((r[1], r[0]))

    # Partition-pruned (season_id, match_id) fact counts (Astra P1 #13!)
    s3a_fact_counts: Counter = Counter()
    if s3a_cand_sid_mids:
        cand_pairs = sorted(s3a_cand_sid_mids)
        c_sids = [int(s) for s, _m in cand_pairs]
        c_mids = [int(m) for _s, m in cand_pairs]
        for mid, cnt in conn.execute(
            """WITH cands(sid, mid) AS (
                 SELECT * FROM unnest(%s::smallint[], %s::integer[])
               )
               SELECT c.mid,
                 (SELECT count(*)::int FROM core.lineup_players lp WHERE lp.season_id = c.sid AND lp.match_id = c.mid)
                 + (SELECT count(*)::int FROM core.player_match_stats pms WHERE pms.season_id = c.sid AND pms.match_id = c.mid)
               FROM cands c""",
            (c_sids, c_mids),
        ):
            s3a_fact_counts[mid] = cnt

    pitch_dup_pairs: list[tuple[int, int, int, str, tuple, tuple]] = []
    stage3a_dup_mids: set[int] = set()
    for rule_name, comp_recs in raw_s3a_components:
        # Never merge if >1 protected/governed row OR >1 Opta-linked row in component
        if sum(1 for r in comp_recs if r[0] in protected_mids) > 1:
            continue
        if sum(1 for r in comp_recs if r[0] in opta_mids_now) > 1:
            continue
        if rule_name == "pitch_postponed_replacement":
            postp_rows = [r for r in comp_recs if r[8] == "postponed"]
            if len(postp_rows) != 1 or s3a_fact_counts.get(postp_rows[0][0], 0) > 0:
                continue
        winner = max(
            comp_recs,
            key=lambda r: (
                1 if r[0] in protected_mids else 0,
                1 if r[0] in opta_mids_now else 0,
                1 if r[0] in pitch_mids_now else 0,
                status_rank.get(r[8], 0),
                s3a_fact_counts.get(r[0], 0),
                1 if r[9] is not None else 0,
                -r[0],
            ),
        )
        for loser in comp_recs:
            if loser[0] == winner[0]:
                continue
            if loser[0] in protected_mids:
                continue
            pitch_dup_pairs.append((loser[0], winner[0], winner[1], rule_name, loser, winner))
            stage3a_dup_mids.add(loser[0])

    summary["pitch_dup_matches_found"] = len(pitch_dup_pairs)
    for d_mid, c_mid, sid, rule, d_rec, c_rec in pitch_dup_pairs[:40]:
        summary["sample_pitch_dup_matches"].append({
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

    if not dry_run and pitch_dup_pairs:
        t_s3a = time.monotonic()
        summary["pitch_dup_matches_merged"] = _execute_match_merges(
            conn, agg_target, pitch_dup_pairs, governed_ht_mids,
            touched_matches, touched_editions, touched_teams, summary,
            adopt_opta_date=False,
        )
        _rlog("stage3a_pitch_dup_matches_done", merged=summary["pitch_dup_matches_merged"], seconds=round(time.monotonic() - t_s3a, 1))
        # Reload live DB state after Stage 3a commit so Stage 3b sees newly unlocked single PitchAPI targets!
        pitch_mids_now, opta_mids_now, all_m_rows = _load_match_snapshot()
        stage3a_dup_mids = set()

    # =========================================================================
    # STAGE 3b: OPTA-VS-PITCHAPI DUPLICATE MATCHES + TIER 5 REGULARITY SWEEP (PN-45/PN-49)
    # =========================================================================
    pitch_unlinked_by_teams: dict[tuple[int, int, int], list[tuple]] = defaultdict(list)
    opta_only_matches: list[tuple] = []
    all_by_teams: dict[tuple[int, int, int], list[tuple]] = defaultdict(list)
    by_mid_rec: dict[int, tuple] = {}
    pitch_all_by_ed: dict[int, list[tuple]] = defaultdict(list)
    opta_all_by_ed: dict[int, list[tuple]] = defaultdict(list)
    dual_linked_mids: set[int] = set()

    for rec in all_m_rows:
        (
            mid, sid, p_ed, mday, p_h, p_a, hs, as_, st, _rid, fin_at,
            hs_ht, as_ht, _leg, _h90, _a90, _het, _aet, _hpen, _apen,
        ) = rec
        if mid in stage3a_dup_mids:
            continue
        by_mid_rec[mid] = rec
        all_by_teams[(sid, p_h, p_a)].append(rec)
        is_p = mid in pitch_mids_now
        is_o = mid in opta_mids_now
        has_played_sig = bool(
            fin_at is not None or hs_ht is not None or as_ht is not None
            or _h90 is not None or _het is not None or _hpen is not None
        )
        if is_p and p_ed is not None:
            pitch_all_by_ed[p_ed].append((mid, sid, p_h, p_a, mday, st, hs, as_, has_played_sig))
        if is_o and p_ed is not None:
            opta_all_by_ed[p_ed].append((mid, sid, p_h, p_a, mday, st, hs, as_, has_played_sig))
        if is_p and is_o:
            dual_linked_mids.add(mid)
        elif is_p and not is_o:
            pitch_unlinked_by_teams[(sid, p_h, p_a)].append(rec)
        elif is_o and not is_p:
            opta_only_matches.append(rec)

    # Strict same-edition matching with FULL TWO-DIRECTIONAL ambiguity check (Astra P1 incomplete_reverse_repair):
    # record ALL minimum-distance edges at BOTH ends BEFORE discarding left-ambiguous Opta matches!
    match_merge_pairs: list[tuple[int, int, int, str, tuple, tuple]] = []
    used_dup_mids: set[int] = set()
    used_canon_mids: set[int] = set()
    quarantined_s3b_dups: set[int] = set()

    for pass_tier, pass_rule in ((1, "date_2d"), (2, "score_14d"), (3, "unplayed_21d")):
        per_dup_pass: dict[int, list[tuple[int, int, int, tuple, tuple]]] = defaultdict(list)
        for dup_rec in opta_only_matches:
            d_mid, d_sid, d_ed, d_day, d_h, d_a, d_hs, d_as, d_st, _drid, _dfin, _dhht, _daht, _dleg = dup_rec[:14]
            if d_mid in used_dup_mids or d_mid in protected_mids or d_mid in quarantined_s3b_dups or d_ed is None:
                continue
            for c_rec in pitch_unlinked_by_teams.get((d_sid, d_h, d_a), ()):
                c_mid, _c_sid, c_ed, c_day, _c_h, _c_a, c_hs, c_as, c_st, _crid, _cfin, _chht, _caht, _cleg = c_rec[:14]
                if c_mid in used_canon_mids or d_ed != c_ed:
                    continue
                if _dleg is not None and _cleg is not None and _dleg != _cleg:
                    continue
                if not _all_score_phases_ok(dup_rec, c_rec):
                    continue
                dd = abs((d_day - c_day).days)
                ok = False
                if pass_tier == 1:
                    ok = dd <= 2 and _match_scores_ok(d_hs, d_as, c_hs, c_as)
                elif pass_tier == 2:
                    ok = dd <= 14 and d_hs is not None and d_as is not None and (d_hs, d_as) == (c_hs, c_as)
                elif pass_tier == 3:
                    ok = dd <= 21 and d_st in unplayed_statuses and c_st in unplayed_statuses and _match_scores_ok(d_hs, d_as, c_hs, c_as)
                if ok:
                    per_dup_pass[d_mid].append((dd, c_mid, d_sid, dup_rec, c_rec))

        # Direction 1 & Direction 2: populate by_canon_pass with ALL min-dd edges BEFORE rejecting left-ambiguous dups!
        left_ambig_pass: set[int] = set()
        by_canon_pass: dict[int, list[tuple[int, int, int, tuple, tuple]]] = defaultdict(list)
        for d_mid, cands in per_dup_pass.items():
            cands.sort(key=lambda x: (x[0], x[1]))
            min_dd = cands[0][0]
            for dd, c_mid, d_sid, d_rec, c_rec in cands:
                if dd == min_dd:
                    by_canon_pass[c_mid].append((dd, d_mid, d_sid, d_rec, c_rec))
            if len(cands) > 1 and cands[0][0] == cands[1][0]:
                left_ambig_pass.add(d_mid)
                quarantined_s3b_dups.add(d_mid)

        for c_mid, ops in sorted(by_canon_pass.items()):
            ops.sort(key=lambda x: (x[0], x[1]))
            if len(ops) > 1 and ops[0][0] == ops[1][0]:
                # Equidistant collision: skip ALL tied Opta matches targeting c_mid!
                for _dd, d_mid, _sid, _dr, _cr in ops:
                    quarantined_s3b_dups.add(d_mid)
                continue
            _dd, d_mid, sid, d_rec, c_rec = ops[0]
            if d_mid in left_ambig_pass or d_mid in used_dup_mids or c_mid in used_canon_mids:
                continue
            used_dup_mids.add(d_mid)
            used_canon_mids.add(c_mid)
            match_merge_pairs.append((d_mid, c_mid, sid, pass_rule, d_rec, c_rec))

    # Tier 5 (PN-49): Data-driven edition regularity sweep for remaining unlinked unplayed long-range reschedules (> 21d)
    tier5_cand_eds = sorted({
        r[2]
        for r in opta_only_matches
        if r[2] is not None and r[0] not in used_dup_mids and r[0] not in protected_mids and r[0] not in quarantined_s3b_dups
        and r[8] in unplayed_statuses and r[2] in pitch_all_by_ed
    })
    if tier5_cand_eds:
        ed_meta: dict[int, tuple[str | None, str | None, bool]] = {}
        # Astra P1 #12 & Fable P1 #6: Python regex evaluation (avoids Postgres \b backspace trap!)
        playoff_eds = _find_playoff_editions(conn, tier5_cand_eds)
        for ed_id, ckind, cname in conn.execute(
            """SELECT cs.id, c.kind::text, c.name
               FROM core.competition_seasons cs
               JOIN core.competitions c ON c.id = cs.competition_id
               WHERE cs.id = ANY(%s)""",
            (tier5_cand_eds,),
        ):
            ed_meta[ed_id] = (ckind, cname, ed_id in playoff_eds)

        linked_p_set = dual_linked_mids | used_canon_mids
        linked_o_set = dual_linked_mids | used_dup_mids

        # Pre-filter by edition regularity BEFORE running partition-pruned fact probes (Astra P1 #13!)
        prelim_t5 = _find_regular_edition_reschedules(
            ed_meta, pitch_all_by_ed, opta_all_by_ed, linked_p_set, linked_o_set,
        )
        prelim_eds = sorted({ed_id for _dm, _cm, _sid, ed_id in prelim_t5})
        if prelim_eds:
            unlinked_sid_mids = sorted(
                {(r[1], r[0]) for ed_id in prelim_eds for r in pitch_all_by_ed[ed_id] if r[0] not in linked_p_set}
                | {(r[1], r[0]) for ed_id in prelim_eds for r in opta_all_by_ed[ed_id] if r[0] not in linked_o_set}
            )
            played_fact_mids = _find_played_fact_mids(conn, unlinked_sid_mids)
            t5_pitch = {
                ed_id: [(*r[:8], bool(r[8] or r[0] in played_fact_mids)) for r in pitch_all_by_ed[ed_id]]
                for ed_id in prelim_eds
            }
            t5_opta = {
                ed_id: [(*r[:8], bool(r[8] or r[0] in played_fact_mids)) for r in opta_all_by_ed[ed_id]]
                for ed_id in prelim_eds
            }
            for d_mid, c_mid, sid, _ed_id in _find_regular_edition_reschedules(
                ed_meta, t5_pitch, t5_opta, linked_p_set, linked_o_set,
            ):
                if d_mid in protected_mids or d_mid in used_dup_mids or c_mid in used_canon_mids:
                    continue
                used_dup_mids.add(d_mid)
                used_canon_mids.add(c_mid)
                match_merge_pairs.append((d_mid, c_mid, sid, "regular_edition_tier5", by_mid_rec[d_mid], by_mid_rec[c_mid]))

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

    # Audit any remaining close pairs (same season/home/away within ±2d) NOT covered by Stage 3a or Stage 3b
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
        summary["matches_merged"] = _execute_match_merges(
            conn, agg_target, match_merge_pairs, governed_ht_mids,
            touched_matches, touched_editions, touched_teams, summary,
            adopt_opta_date=True,
        )
        _rlog("stage3b_matches_done", merged=summary["matches_merged"], seconds=round(time.monotonic() - t_s, 1))

    # Retry-safe self-healing (Astra P1 match_calc_retry): even when 0 new pairs are found on a retry after a crash
    # between core commit and calc cleanup, purge any stale agg.match_grade_arrivals marker on recently merged matches!
    if not dry_run and can_del_agg:
        recent_redir = conn.execute(
            """SELECT r.match_id, max(r.merged_at)
               FROM core.match_redirects r
               JOIN core.matches m ON m.id = r.match_id
               WHERE m.season_id >= 2025 AND r.merged_at >= now() - interval '7 days'
               GROUP BY 1"""
        ).fetchall()
        if recent_redir:
            with agg_target.transaction():
                res_arr = agg_target.execute(
                    """DELETE FROM agg.match_grade_arrivals a
                       USING unnest(%s::integer[], %s::timestamptz[]) AS r(mid, merged_at)
                       WHERE a.season_id >= 2025
                         AND a.match_id = r.mid
                         AND (
                           a.stats_at <= r.merged_at + interval '1 second'
                           OR a.players <> (
                             SELECT count(*)::int FROM core.player_match_stats pms
                             WHERE pms.season_id = a.season_id AND pms.match_id = a.match_id
                           )
                         )""",
                    ([r[0] for r in recent_redir], [r[1] for r in recent_redir]),
                )
                summary["agg_rows_deleted"] += res_arr.rowcount or 0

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
