"""Reep v1 Deterministic Stage 0 Entity Bridge & Read-Only Precision Auditor (GH #347 / VI-190, PN-57..PN-62).

Implements:
- Pinned supply-chain verification (REEP_RELEASE_STAMP, REEP_RELEASE_JSON_SHA256) BEFORE trusting per-file hashes.
- Off-transaction bounded streaming downloads (.part + atomic os.replace, >= 2 GiB free disk, byte ceiling, deadline).
- Full-release global 1:1 bijection per entity type (_MULTI sentinel BEFORE candidate filtering), collapsed FBref
  namespaces (fbref:person+fbref:player, fbref_dsg:match+fbref:match), redirect validation (cycles/dangling/cross-type),
  strict regex allowlists, missing-RG-stats conservative fallback, and compact entities.parquet metadata slicing.
- Shared pure read-only proposal builders & DB-enforced READ ONLY live precision/funnel auditor (--mode reep-audit).
- Atomic claim-with-RETURNING protocol + ops.reep_links ledger + zero circular self-corroboration.
- Phase 2 staged reverse Transfermarkt priority-9 queueing, post-fetch exact-0d-DOB promotion, & stub-merge reviews.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import gc
import hashlib
import json
import os
from pathlib import Path
import random
import re
import resource
import shutil
import sys
import time
import urllib.request

import psycopg
from psycopg import sql
import pyarrow.parquet as pq

from ..open_matchday_restore import IDS as _OMD_PROTECTED_IDS
from ..sources import normalize
from .catalog import normalize_country_code

# ---------------------------------------------------------------------------
# Pinned Supply Chain & Attribution Constants (PN-60, PN-62)
# ---------------------------------------------------------------------------

REEP_BASE_URL = "https://data.reep.football"
REEP_USER_AGENT = "vega-sport-panna-sync/1.0"
REEP_RELEASE_STAMP = "2026-11-23.1"
REEP_RELEASE_KEY = "releases/2026-11-23.1/release.json"
REEP_RELEASE_JSON_SHA256 = "7ca74fef0fad78304cd2aeaa1f6e7230e0cccc9001de217ca65427f7eaf85271"
REEP_RELEASE_JSON_MAX_BYTES = 1024 * 1024  # 1 MiB ceiling for release.json / latest.json
REEP_REQUIRED_FILES = (
    "redirects.parquet",
    "overlay_links.parquet",
    "entities.parquet",
    "bridges.parquet",
)

RULE_REEP_BRIDGE = "reep_bridge"  # Matches ops.provider_links CHECK (rule ~ '^[a-z_]{1,40}$')
MIN_FREE_DISK_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
DEFAULT_DOWNLOAD_DEADLINE_S = 120.0
DOWNLOAD_CHUNK_BYTES = 256 * 1024
PARQUET_BATCH_SIZE = 50_000

REEP_ATTRIBUTION = {
    "source": "reep",
    "name": "Reep v1 Football Entity Register",
    "url": "https://reep.football/downloads",
    "license": "CC0-1.0 (https://creativecommons.org/publicdomain/zero/1.0/legalcode)",
    "coverage": (
        "Deterministic Stage 0 cross-provider entity bridge "
        "(Opta, Transfermarkt, Wikidata, UEFA, FIFA, FBref, Understat)."
    ),
}

# Sentinel representing >= 2 distinct mapped values in global cardinality maps
_MULTI = object()

# Strict regex allowlists per entity_type & (provider, namespace) -> canonical provider key (PN-60)
_RE_OPTA = re.compile(r"^[a-z0-9]{20,26}$")
_RE_NUMERIC_ID = re.compile(r"^[0-9]{1,10}$")
_RE_WIKIDATA_QID = re.compile(r"^Q[1-9][0-9]{0,11}$")
_RE_FBREF_HEX = re.compile(r"^[0-9a-f]{8}$")

# (entity_type, raw_provider, raw_namespace) -> (canonical_provider, regex)
_BRIDGE_ALLOWLIST: dict[tuple[str, str, str], tuple[str, re.Pattern]] = {
    # Team
    ("team", "opta", "team"): ("opta", _RE_OPTA),
    ("team", "transfermarkt", "verein"): ("transfermarkt", _RE_NUMERIC_ID),
    ("team", "uefa", "team"): ("uefa", _RE_NUMERIC_ID),
    ("team", "fifa", "team"): ("fifa", _RE_NUMERIC_ID),
    ("team", "understat", "team"): ("understat", _RE_NUMERIC_ID),
    # Player (excludes coach/referee, person_numeric, transfermarkt:trainer; collapses fbref:person + fbref:player!)
    ("player", "opta", "person"): ("opta", _RE_OPTA),
    ("player", "transfermarkt", "spieler"): ("transfermarkt", _RE_NUMERIC_ID),
    ("player", "understat", "player"): ("understat", _RE_NUMERIC_ID),
    ("player", "fbref", "person"): ("fbref", _RE_FBREF_HEX),
    ("player", "fbref", "player"): ("fbref", _RE_FBREF_HEX),
    # Match (collapses fbref_dsg:match + fbref:match!)
    ("match", "opta", "match"): ("opta", _RE_OPTA),
    ("match", "fbref_dsg", "match"): ("fbref", _RE_FBREF_HEX),
    ("match", "fbref", "match"): ("fbref", _RE_FBREF_HEX),
    ("match", "understat", "match"): ("understat", _RE_NUMERIC_ID),
}

_RAW_PROVIDERS_BY_ENTITY: dict[str, set[str]] = {
    "team": {"opta", "transfermarkt", "uefa", "fifa", "understat"},
    "player": {"opta", "transfermarkt", "understat", "fbref"},
    "match": {"opta", "fbref", "fbref_dsg", "understat"},
}

_CANON_PROVIDERS_BY_ENTITY: dict[str, tuple[str, ...]] = {
    "team": ("opta", "transfermarkt", "uefa", "fifa", "understat", "wikidata"),
    "player": ("opta", "transfermarkt", "understat", "fbref", "wikidata"),
    "match": ("opta", "fbref", "understat"),
}

_REQUIRED_SCHEMAS: dict[str, set[str]] = {
    "redirects.parquet": {"from_id", "to_id"},
    "overlay_links.parquet": {"reep_id", "qid", "entity_type"},
    "entities.parquet": {"reep_id", "entity_type", "canonical_name", "gender", "country"},
    "bridges.parquet": {"reep_id", "provider", "namespace", "external_id", "entity_type"},
}


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class ReepError(RuntimeError):
    """Base error for Reep v1 release verification, download, or schema failure."""


class ReepIntegrityError(ReepError):
    """SHA-256 mismatch, byte ceiling violation, or unpinned release mismatch."""


class ReepSchemaError(ReepError):
    """Parquet file or release.json schema mismatch."""


class ReepDiskSpaceError(ReepError):
    """Insufficient free ephemeral disk space before downloading Reep files."""


class ReepTimeoutError(ReepError):
    """Wall-clock download deadline exceeded."""


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------

@dataclass
class ReepReleaseFiles:
    directory: Path
    stamp: str
    release_sha256: str
    is_ephemeral: bool
    verified_pin: bool
    latest_mode: bool
    files: dict[str, Path]


@dataclass
class ReepEntityMeta:
    reep_id: str
    entity_type: str
    canonical_name: str | None
    gender: str | None  # 'men' | 'women' | None (unknown — never defaulted to 'men'!)
    country: str | None


@dataclass
class ReepEntitySlice:
    entity_type: str
    ext_to_rid: dict[str, dict[str, object]] = field(default_factory=lambda: defaultdict(dict))
    rid_to_ext: dict[str, dict[str, object]] = field(default_factory=lambda: defaultdict(dict))
    upstream_opta_overlap: dict[str, int] = field(default_factory=dict)
    upstream_opta_union: int = 0


@dataclass
class ReepIndex:
    stamp: str
    release_sha256: str
    verified_pin: bool
    latest_mode: bool
    slices: dict[str, ReepEntitySlice]
    entities: dict[str, ReepEntityMeta]
    redirect_stats: dict[str, int] = field(default_factory=dict)

    def is_multi(self, entity_type: str, provider: str, external_id: str) -> bool:
        sl = self.slices.get(entity_type)
        if sl is None:
            return False
        rid = sl.ext_to_rid.get(provider, {}).get(external_id)
        if rid is _MULTI:
            return True
        if isinstance(rid, str):
            back = sl.rid_to_ext.get(provider, {}).get(rid)
            return back is _MULTI
        return False

    def resolve_reep_id(self, entity_type: str, provider: str, external_id: str) -> tuple[str | None, str | None]:
        """Resolve (entity_type, provider, external_id) -> (canonical_reep_id, error_reason).

        Works even when the canonical reep_id has NO Opta target key (required for multi-anchor dissent!).
        """
        sl = self.slices.get(entity_type)
        if sl is None or not external_id:
            return None, "missing"
        rid = sl.ext_to_rid.get(provider, {}).get(external_id)
        if rid is None:
            return None, "missing"
        if rid is _MULTI:
            return None, "cardinality_skip"
        back = sl.rid_to_ext.get(provider, {}).get(rid)
        if back is _MULTI or back != external_id:
            return None, "cardinality_skip"
        meta = self.entities.get(rid)
        if meta is None or meta.entity_type != entity_type:
            return None, "missing"
        return rid, None

    def resolve_1to1_detailed(
        self,
        entity_type: str,
        src_provider: str,
        src_key: str,
        dst_provider: str,
    ) -> tuple[str | None, str | None, str | None]:
        """Resolve strict global 1:1 bijection src_provider:src_key <-> reep_id <-> dst_provider:dst_key.

        Returns (reep_id, dst_key, veto_reason).
        """
        rid, err = self.resolve_reep_id(entity_type, src_provider, src_key)
        if err is not None or rid is None:
            return None, None, err
        sl = self.slices[entity_type]
        dst_key = sl.rid_to_ext.get(dst_provider, {}).get(rid)
        if dst_key is None:
            return rid, None, "missing_target"
        if dst_key is _MULTI:
            return rid, None, "cardinality_skip"
        dst_back = sl.ext_to_rid.get(dst_provider, {}).get(dst_key)
        if dst_back is _MULTI or dst_back != rid:
            return rid, None, "cardinality_skip"
        return rid, dst_key, None

    def resolve_1to1(
        self,
        entity_type: str,
        src_provider: str,
        src_key: str,
        dst_provider: str,
    ) -> tuple[str, str] | None:
        rid, dst_key, err = self.resolve_1to1_detailed(entity_type, src_provider, src_key, dst_provider)
        if err is None and rid is not None and dst_key is not None:
            return rid, dst_key
        return None

    def entity_meta(self, reep_id: str | None) -> ReepEntityMeta | None:
        if not reep_id:
            return None
        return self.entities.get(reep_id)


@dataclass
class ReepTeamProposal:
    opta_tid: str
    vega_tid: int
    reep_id: str
    anchor_tier: str
    anchor_provider: str
    anchor_key: str
    schedule_confirmed: bool
    schedule_votes: int


@dataclass
class ForwardTeamProposals:
    proposals: dict[str, ReepTeamProposal] = field(default_factory=dict)
    vetoed_opta_tids: dict[str, tuple[str, list[int], str]] = field(default_factory=dict)
    stub_merge_candidates: list[tuple[str, str, str, int, list[int], str]] = field(default_factory=list)
    veto_counts: Counter = field(default_factory=Counter)
    funnel: dict[str, int] = field(default_factory=dict)


@dataclass
class ReepPlayerProposal:
    opta_pid: str
    vega_pid: int
    reep_id: str
    anchor_tier: str
    anchor_provider: str
    anchor_key: str
    core_dob: date | None
    tm_dob: date | None
    vega_names: list[str]
    reep_gender: str | None
    vega_gender: str | None = None


@dataclass
class ForwardPlayerProposals:
    proposals: dict[str, ReepPlayerProposal] = field(default_factory=dict)
    vetoed_opta_pids: dict[str, tuple[str, list[int], str]] = field(default_factory=dict)
    discrepancies: list[dict] = field(default_factory=list)
    veto_counts: Counter = field(default_factory=Counter)
    funnel: dict[str, int] = field(default_factory=dict)


@dataclass
class ClaimResult:
    claimed: bool
    entity_id: int | None = None
    reason: str = ""


# ---------------------------------------------------------------------------
# Trait, Gender, Age-Band / Reserve & Name Helpers (PN-58)
# ---------------------------------------------------------------------------

_AGE_BAND_RE = re.compile(r"\b(?:u|under|sub)[\s-]?(1[5-9]|2[0-3])\b", re.IGNORECASE)
_JUVENIL_PRIMAVERA_RE = re.compile(r"\b(?:juvenil|primavera)\b", re.IGNORECASE)
# Reserve / B / II / C / III suffixes: never match leading "B. Mönchengladbach", "B-93", or "Hapoel B'nei Sakhnin"!
_RESERVE_B_RE = re.compile(
    r"(?:\s+(?:b|ii)(?:\s+(?:fc|cf|sc|sd|cd|ud|rc|ac|as|sv|tsv|vfb|vfl|fk|sk|bk|if|ik))?\s*$|\(\s*(?:b|ii)\s*\))",
    re.IGNORECASE,
)
_RESERVE_C_RE = re.compile(
    r"(?:\s+(?:c|iii)(?:\s+(?:fc|cf|sc|sd|cd|ud))?\s*$|\(\s*(?:c|iii)\s*\))",
    re.IGNORECASE,
)
# Only unambiguously reserve-exclusive keywords (NOT bare fortuna/futuro/sanse which hit Fortuna Düsseldorf/Sittard, Futuro Kings, UD Sanse!)
_RESERVE_KW_RE = re.compile(
    r"(?:\b(?:reserves?|espoirs?|castilla|next\s*gen|mestalla|promesas|vetusta|fabril|mirandilla|ilicitano|youth|academy)\b|^\s*jong\s+)",
    re.IGNORECASE,
)
_UNMARKED_RESERVES = frozenset(
    normalize(x)
    for x in (
        "bilbao athletic",
        "celta fortuna",
        "rc celta fortuna",
        "celta de vigo fortuna",
        "juventus next gen",
        "milan futuro",
        "ac milan futuro",
        "real madrid castilla",
        "barcelona atletic",
        "barca atletic",
        "fc barcelona atletic",
        "valencia mestalla",
        "valencia cf mestalla",
        "osasuna promesas",
        "ca osasuna promesas",
        "real oviedo vetusta",
        "deportivo fabril",
        "rc deportivo fabril",
        "cadiz mirandilla",
        "real sociedad sanse",
        "sevilla atletico",
        "betis deportivo",
        "betis deportivo balompie",
        "atletico madrileno",
        "atletico malagueno",
        "las palmas atletico",
        "sporting atletico",
        "real valladolid promesas",
        "valladolid promesas",
        "rayo cantabria",
        "deportivo aragon",
        "real zaragoza deportivo aragon",
        "recreativo granada",
        "elche ilicitano",
        "real murcia imperial",
        "murcia imperial",
        "levante atletico",
        "atletico levante",
        "jong ajax",
        "jong psv",
        "jong az",
        "jong utrecht",
        "jong fc utrecht",
    )
)
_SENIOR_ROMAN_ALLOWLIST = frozenset(
    normalize(x)
    for x in (
        "willem ii",
        "willem ii tilburg",
    )
)
_WOMENS_SIGNAL_RE = re.compile(
    r"(?:\b(?:women'?s?|woman|ladies|wfc|fcw|femminile|f[eé]minines?|f[eé]minin|frauen|femenino|femenina|femenil|feminino|damer|damallsvenskan|kvindeliga|toppserien|vrouwen|wsl|nwsl|uwcl|wwc|liga[\s_]f|arkema|frauen[\s_-]bundesliga|serie[\s_]a[\s_]femminile)\b|\(w\))",
    re.IGNORECASE,
)

# ISO-3166-1 alpha-2 / alpha-3 <-> FIFA / Vega country code canonicalization (P2-7 / R2-P2-2)
_ISO2_TO_FIFA: dict[str, str] = {
    "AD": "AND", "AE": "UAE", "AF": "AFG", "AL": "ALB", "AM": "ARM", "AO": "ANG",
    "AR": "ARG", "AT": "AUT", "AU": "AUS", "AZ": "AZE", "BA": "BIH", "BE": "BEL",
    "BF": "BFA", "BG": "BUL", "BH": "BHR", "BI": "BDI", "BJ": "BEN", "BO": "BOL",
    "BR": "BRA", "BW": "BOT", "BY": "BLR", "CA": "CAN", "CD": "COD", "CF": "CTA",
    "CG": "CGO", "CH": "SUI", "CI": "CIV", "CL": "CHI", "CM": "CMR", "CN": "CHN",
    "CO": "COL", "CR": "CRC", "CU": "CUB", "CV": "CPV", "CY": "CYP", "CZ": "CZE",
    "DE": "GER", "DK": "DEN", "DO": "DOM", "DZ": "ALG", "EC": "ECU", "EE": "EST",
    "EG": "EGY", "ES": "ESP", "ET": "ETH", "FI": "FIN", "FJ": "FIJ", "FO": "FRO",
    "FR": "FRA", "GA": "GAB", "GB": "GBR", "GE": "GEO", "GH": "GHA", "GI": "GIB",
    "GM": "GAM", "GN": "GUI", "GQ": "EQG", "GR": "GRE", "GT": "GUA", "GW": "GNB",
    "HK": "HKG", "HN": "HON", "HR": "CRO", "HT": "HAI", "HU": "HUN", "ID": "IDN",
    "IE": "IRL", "IL": "ISR", "IN": "IND", "IQ": "IRQ", "IR": "IRN", "IS": "ISL",
    "IT": "ITA", "JM": "JAM", "JO": "JOR", "JP": "JPN", "KE": "KEN", "KG": "KGZ",
    "KH": "CAM", "KM": "COM", "KP": "PRK", "KR": "KOR", "KW": "KUW", "KZ": "KAZ",
    "LB": "LBN", "LI": "LIE", "LK": "SRI", "LR": "LBR", "LS": "LES", "LT": "LTU",
    "LU": "LUX", "LV": "LVA", "LY": "LBY", "MA": "MAR", "MD": "MDA", "ME": "MNE",
    "MG": "MAD", "MK": "MKD", "ML": "MLI", "MM": "MYA", "MN": "MNG", "MR": "MTN",
    "MT": "MLT", "MU": "MRI", "MW": "MWI", "MX": "MEX", "MY": "MAS", "MZ": "MOZ",
    "NA": "NAM", "NE": "NIG", "NG": "NGA", "NI": "NCA", "NL": "NED", "NO": "NOR",
    "NP": "NEP", "NZ": "NZL", "OM": "OMA", "PA": "PAN", "PE": "PER", "PH": "PHI",
    "PK": "PAK", "PL": "POL", "PR": "PUR", "PS": "PLE", "PT": "POR", "PY": "PAR",
    "QA": "QAT", "RO": "ROU", "RS": "SRB", "RU": "RUS", "RW": "RWA", "SA": "KSA",
    "SB": "SOL", "SD": "SDN", "SE": "SWE", "SG": "SIN", "SI": "SLO", "SK": "SVK",
    "SL": "SLE", "SM": "SMR", "SN": "SEN", "SO": "SOM", "SR": "SUR", "SV": "SLV",
    "SY": "SYR", "TD": "CHA", "TG": "TOG", "TH": "THA", "TJ": "TJK", "TM": "TKM",
    "TN": "TUN", "TR": "TUR", "TT": "TRI", "TW": "TPE", "TZ": "TAN", "UA": "UKR",
    "UG": "UGA", "US": "USA", "UY": "URU", "UZ": "UZB", "VE": "VEN", "VN": "VIE",
    "VU": "VAN", "XK": "KOS", "YE": "YEM", "ZA": "RSA", "ZM": "ZAM", "ZW": "ZIM",
}
_ISO_TO_FIFA: dict[str, str] = {
    "DEU": "GER", "NLD": "NED", "PRT": "POR", "CHE": "SUI", "HRV": "CRO",
    "DNK": "DEN", "GRC": "GRE", "SVN": "SLO", "BGR": "BUL", "ZAF": "RSA",
    "ARE": "UAE", "SAU": "KSA", "DZA": "ALG", "AGO": "ANG", "CRI": "CRC",
    "GTM": "GUA", "HND": "HON", "MYS": "MAS", "MRT": "MTN", "MUS": "MRI",
    "NIC": "NCA", "OMN": "OMA", "PRY": "PAR", "PHL": "PHI", "PRI": "PUR",
    "SGP": "SIN", "TWN": "TPE", "TGO": "TOG", "VNM": "VIE", "ZMB": "ZAM",
    "ZWE": "ZIM", "URY": "URU", "IDN": "IDN", "LVA": "LVA", "SLV": "SLV",
    "NGA": "NGA", "ROU": "ROU", "IRN": "IRN", "LBY": "LBY", "CHL": "CHI",
    "TCD": "CHA", "BWA": "BOT", "BFA": "BFA", "KHM": "CAM", "CAF": "CTA",
    "COD": "COD", "COG": "CGO", "GNQ": "EQG", "FJI": "FIJ", "GMB": "GAM",
    "GIN": "GUI", "GNB": "GNB", "HTI": "HAI", "KWT": "KUW", "LBN": "LBN",
    "LSO": "LES", "MDG": "MAD", "MWI": "MWI", "MNG": "MNG", "MMR": "MYA",
    "NPL": "NEP", "NER": "NIG", "PSE": "PLE", "SLB": "SOL", "LKA": "SRI",
    "SDN": "SDN", "TZA": "TAN", "TTO": "TRI", "VUT": "VAN",
}
_UK_HOME_NATIONS = frozenset({"GBR", "ENG", "SCO", "WAL", "NIR"})
_KNOWN_COUNTRY_CODES = frozenset(
    set(_ISO2_TO_FIFA.keys())
    | set(_ISO2_TO_FIFA.values())
    | set(_ISO_TO_FIFA.keys())
    | set(_ISO_TO_FIFA.values())
    | _UK_HOME_NATIONS
)


def is_known_country_code(code: str | None) -> bool:
    """Return True strictly for known ISO2/ISO3/FIFA country codes (rejecting 'DFB', 'EFL', etc., R3-P1-2)."""
    if not code:
        return False
    return str(code).strip().upper() in _KNOWN_COUNTRY_CODES


def _canonical_country_code(code: str | None) -> str | None:
    if not code:
        return None
    raw = str(code).strip().upper()
    if not raw:
        return None
    if len(raw) == 2 and raw in _ISO2_TO_FIFA:
        return _ISO2_TO_FIFA[raw]
    norm = normalize_country_code(raw)
    if not norm:
        return None
    return _ISO_TO_FIFA.get(norm, norm)


def countries_compatible(code_a: str | None, code_b: str | None) -> bool:
    """ISO2/ISO3 <-> FIFA compatible country comparison (GBR <-> UK home nations & ENG <-> WAL only, R2-P2-2)."""
    if not code_a or not code_b:
        return True
    ca = _canonical_country_code(code_a)
    cb = _canonical_country_code(code_b)
    if not ca or not cb:
        return True
    if ca == cb:
        return True
    if (ca == "GBR" and cb in _UK_HOME_NATIONS) or (cb == "GBR" and ca in _UK_HOME_NATIONS):
        return True
    # Welsh clubs (Cardiff, Swansea, Wrexham, Newport) compete in the English league pyramid
    if {ca, cb} == {"ENG", "WAL"}:
        return True
    return False


def extract_team_age_band(name: str | None) -> str:
    """Return explicit age/reserve band: 'u15'..'u23', 'reserve', 'reserve_c', or 'senior' (PN-58)."""
    raw = (name or "").strip()
    if not raw:
        return "senior"
    norm = normalize(raw)
    if norm in _SENIOR_ROMAN_ALLOWLIST:
        return "senior"
    m_age = _AGE_BAND_RE.search(raw)
    if m_age:
        return f"u{m_age.group(1)}"
    if _JUVENIL_PRIMAVERA_RE.search(raw):
        return "u19"
    if norm in _UNMARKED_RESERVES or _RESERVE_KW_RE.search(raw):
        return "reserve"
    # Check trailing/parenthesized C / III tokens carefully (never match "F C", "S C", "A C")
    if _RESERVE_C_RE.search(raw):
        toks = re.findall(r"[a-z0-9]+", raw.casefold())
        if toks and (
            "iii" in toks[-2:]
            or (toks[-1] == "c" and len(toks) >= 2 and toks[-2] not in ("f", "s", "a", "r", "u", "v"))
            or (len(toks) >= 3 and toks[-2] == "c" and toks[-3] not in ("f", "s", "a", "r", "u", "v"))
        ):
            return "reserve_c"
    if _RESERVE_B_RE.search(raw):
        return "reserve"
    return "senior"


def team_age_band_from_names(names) -> str:
    """Return non-senior band if ANY name of the team marks youth/reserve, else 'senior'."""
    bands = [extract_team_age_band(n) for n in names if n]
    non_senior = [b for b in bands if b != "senior"]
    if not non_senior:
        return "senior"
    return Counter(non_senior).most_common(1)[0][0]


def is_womens_text(text: str | None) -> bool:
    return bool(_WOMENS_SIGNAL_RE.search(text or ""))


def infer_gender_signal(names, comps) -> str | None:
    """Tri-state gender signal: 'women', 'men', or None (unknown)."""
    if any(is_womens_text(n) for n in names if n) or any(is_womens_text(c) for c in comps if c):
        return "women"
    if comps:
        return "men"
    return None


def reep_gender_compatible(
    reep_gender: str | None,
    opta_gender: str | None,
    vega_gender: str | None,
    *,
    corroborated: bool,
) -> bool:
    """Strict tri-state gender compatibility for teams (PN-58): Reep None is 'unknown', NEVER defaulted to 'men'."""
    if reep_gender == "women":
        return opta_gender == "women" and vega_gender == "women"
    if reep_gender == "men":
        if opta_gender == "women" or vega_gender == "women":
            return False
        return True
    # reep_gender is None (unknown)
    if opta_gender == "women" or vega_gender == "women":
        if opta_gender != vega_gender:
            return False
    return bool(corroborated)


def reep_player_gender_compatible(
    reep_gender: str | None,
    opta_gender: str | None,
    vega_gender: str | None,
    *,
    corroborated: bool,
) -> tuple[bool, bool]:
    """Tri-state player gender compatibility returning (compatible, is_hard_contradiction) (R2-P1-1).

    core.players has no gender column, so a women's player seeded with 0 prior Vega matches has vega_gender=None;
    reep_gender='women' + opta_gender='women' + vega_gender=None is valid (NOT a contradiction)!
    Only explicit men-vs-women contradictions return is_hard_contradiction=True (for global_vetoed_pairs).
    """
    if opta_gender and vega_gender and opta_gender != vega_gender:
        return False, True
    if reep_gender == "women":
        if opta_gender == "men" or vega_gender == "men":
            return False, True
        if opta_gender == "women" or vega_gender == "women":
            return True, False
        return bool(corroborated), False
    if reep_gender == "men":
        if opta_gender == "women" or vega_gender == "women":
            return False, True
        return True, False
    # reep_gender is None (unknown)
    return bool(corroborated), False


def is_placeholder_dob(d: date | None) -> bool:
    return d is not None and d.month == 1 and d.day == 1


def _player_full_names_contradict(name_a: str | None, name_b: str | None) -> bool:
    from .ownership import _names_match_strict
    from .reconcile import _is_abbreviated_player_name, _name_tokens

    if not name_a or not name_b:
        return False
    ta, tb = _name_tokens(name_a), _name_tokens(name_b)
    if len(ta) < 2 or len(tb) < 2:
        return False
    if _is_abbreviated_player_name(name_a) or _is_abbreviated_player_name(name_b):
        return False
    if any(len(t) == 1 for t in ta) or any(len(t) == 1 for t in tb):
        return False
    return not _names_match_strict(name_a, name_b)


def _is_strong_full_player_name_pair(name_a: str | None, name_b: str | None) -> bool:
    from .ownership import _names_match_strict
    from .reconcile import _is_abbreviated_player_name, _name_tokens

    if not name_a or not name_b:
        return False
    ta, tb = _name_tokens(name_a), _name_tokens(name_b)
    if len(ta) < 2 or len(tb) < 2:
        return False
    if _is_abbreviated_player_name(name_a) or _is_abbreviated_player_name(name_b):
        return False
    if any(len(t) == 1 for t in ta) or any(len(t) == 1 for t in tb):
        return False
    return _names_match_strict(name_a, name_b)


def _rss_mib() -> float:
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports ru_maxrss in bytes; Linux reports KiB
    if sys.platform == "darwin":
        return round(raw / (1024 * 1024), 2)
    return round(raw / 1024.0, 2)


# ---------------------------------------------------------------------------
# Off-Transaction Supply-Chain Verification & Bounded Downloads (PN-60)
# ---------------------------------------------------------------------------

def _default_fetcher(url: str, timeout: float):
    req = urllib.request.Request(url, headers={"User-Agent": REEP_USER_AGENT})
    return urllib.request.urlopen(req, timeout=max(1.0, float(timeout)))


def _read_bounded_bytes(url: str, *, max_bytes: int, deadline: float, fetcher, max_retries: int = 3) -> bytes:
    last_exc: Exception | None = None
    for attempt in range(max(1, max_retries)):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ReepTimeoutError(f"Reep download deadline exceeded before fetching {url}")
        try:
            with fetcher(url, min(remaining, 30.0)) as resp:
                buf = bytearray()
                while True:
                    if time.monotonic() > deadline:
                        raise ReepTimeoutError(f"Reep download deadline exceeded while reading {url}")
                    chunk = resp.read(DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise ReepIntegrityError(f"Response for {url} exceeded byte ceiling {max_bytes}")
                return bytes(buf)
        except (ReepIntegrityError, ReepTimeoutError):
            raise
        except Exception as exc:
            last_exc = exc
            if attempt + 1 < max_retries:
                sleep_s = min(0.5 * (2 ** attempt) + random.uniform(0, 0.25), max(0.0, deadline - time.monotonic()))
                if sleep_s > 0:
                    time.sleep(sleep_s)
    raise ReepError(f"Failed fetching {url}: {last_exc}") from last_exc


def _download_verified_file(
    url: str,
    dest: Path,
    *,
    expected_bytes: int,
    expected_sha256: str,
    deadline: float,
    fetcher,
    max_retries: int = 3,
) -> None:
    part = dest.with_name(dest.name + ".part")
    last_exc: Exception | None = None
    for attempt in range(max(1, max_retries)):
        part.unlink(missing_ok=True)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ReepTimeoutError(f"Reep download deadline exceeded before {dest.name}")
        try:
            hasher = hashlib.sha256()
            written = 0
            with fetcher(url, min(remaining, 60.0)) as resp, part.open("wb") as out:
                while True:
                    if time.monotonic() > deadline:
                        raise ReepTimeoutError(f"Reep download deadline exceeded while streaming {dest.name}")
                    chunk = resp.read(DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > expected_bytes:
                        raise ReepIntegrityError(
                            f"{dest.name} exceeded declared byte ceiling ({written} > {expected_bytes})"
                        )
                    hasher.update(chunk)
                    out.write(chunk)
            digest = hasher.hexdigest()
            if written != expected_bytes:
                raise ReepIntegrityError(
                    f"{dest.name} byte length mismatch (got {written}, expected {expected_bytes})"
                )
            if digest != expected_sha256:
                raise ReepIntegrityError(
                    f"{dest.name} SHA-256 mismatch (got {digest}, expected {expected_sha256})"
                )
            os.replace(part, dest)
            return
        except (ReepIntegrityError, ReepTimeoutError):
            part.unlink(missing_ok=True)
            raise
        except Exception as exc:
            part.unlink(missing_ok=True)
            last_exc = exc
            if attempt + 1 < max_retries:
                sleep_s = min(0.5 * (2 ** attempt) + random.uniform(0, 0.25), max(0.0, deadline - time.monotonic()))
                if sleep_s > 0:
                    time.sleep(sleep_s)
    part.unlink(missing_ok=True)
    raise ReepError(f"Failed downloading {dest.name}: {last_exc}") from last_exc


def _sha256_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as f:
        while True:
            chunk = f.read(DOWNLOAD_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            h.update(chunk)
    return h.hexdigest(), total


def verify_and_prepare_reep_dir(
    reep_dir: Path | None = None,
    *,
    scratch_dir: Path | None = None,
    expected_stamp: str = REEP_RELEASE_STAMP,
    expected_release_sha256: str = REEP_RELEASE_JSON_SHA256,
    latest: bool = False,
    base_url: str = REEP_BASE_URL,
    min_free_bytes: int = MIN_FREE_DISK_BYTES,
    deadline_seconds: float = DEFAULT_DOWNLOAD_DEADLINE_S,
    fetcher=None,
    max_retries: int = 3,
) -> ReepReleaseFiles:
    """Verify pinned release.json BEFORE trusting per-file SHA-256 checksums and byte ceilings (PN-60).

    Runs strictly outside any DB transaction. Never downloads when `reep_dir` is provided.
    """
    fetch_fn = fetcher or _default_fetcher

    if reep_dir is not None:
        rdir = Path(reep_dir)
        rel_path = rdir / "release.json"
        if not rel_path.is_file():
            raise ReepSchemaError(f"Missing release.json in {rdir}")
        rel_bytes = rel_path.read_bytes()
        if len(rel_bytes) > REEP_RELEASE_JSON_MAX_BYTES:
            raise ReepIntegrityError("Local release.json exceeds size ceiling")
        actual_rel_sha = hashlib.sha256(rel_bytes).hexdigest()
        try:
            rel_doc = json.loads(rel_bytes.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ReepSchemaError(f"Invalid release.json: {exc}") from exc
        if not isinstance(rel_doc, dict) or rel_doc.get("schema") != "reep-public-release/v4":
            raise ReepSchemaError(f"Unexpected release.json schema: {rel_doc.get('schema') if isinstance(rel_doc, dict) else type(rel_doc)}")
        stamp = str(rel_doc.get("stamp") or "")
        if not latest:
            if expected_release_sha256 and actual_rel_sha != expected_release_sha256:
                raise ReepIntegrityError(
                    f"release.json SHA-256 pin mismatch (got {actual_rel_sha}, expected {expected_release_sha256})"
                )
            if expected_stamp and stamp != expected_stamp:
                raise ReepIntegrityError(
                    f"release.json stamp pin mismatch (got {stamp!r}, expected {expected_stamp!r})"
                )
        files_meta = rel_doc.get("files")
        if not isinstance(files_meta, dict):
            raise ReepSchemaError("release.json missing files dict")
        resolved: dict[str, Path] = {}
        for fname in REEP_REQUIRED_FILES:
            entry = files_meta.get(fname)
            if not isinstance(entry, dict) or "sha256" not in entry or "bytes" not in entry:
                raise ReepSchemaError(f"release.json missing entry for {fname}")
            fpath = rdir / fname
            if not fpath.is_file():
                raise ReepIntegrityError(f"Missing required Reep file: {fpath}")
            f_sha, f_len = _sha256_file(fpath)
            if f_len != int(entry["bytes"]):
                raise ReepIntegrityError(
                    f"{fname} byte size mismatch (got {f_len}, expected {entry['bytes']})"
                )
            if f_sha != str(entry["sha256"]):
                raise ReepIntegrityError(
                    f"{fname} SHA-256 mismatch (got {f_sha}, expected {entry['sha256']})"
                )
            resolved[fname] = fpath
        return ReepReleaseFiles(
            directory=rdir,
            stamp=stamp,
            release_sha256=actual_rel_sha,
            is_ephemeral=False,
            verified_pin=(not latest and actual_rel_sha == expected_release_sha256 and stamp == expected_stamp),
            latest_mode=latest,
            files=resolved,
        )

    # Remote download path into ephemeral scratch_dir/reep (always cleaned on partial/error!)
    base_scratch = Path(scratch_dir) if scratch_dir else Path("/tmp/panna-scratch")
    target_dir = base_scratch / "reep"
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        free_bytes = shutil.disk_usage(target_dir).free
        if free_bytes < min_free_bytes:
            raise ReepDiskSpaceError(
                f"Insufficient free ephemeral disk space for Reep download ({free_bytes} < {min_free_bytes} bytes)"
            )

        deadline = time.monotonic() + float(deadline_seconds)
        base = base_url.rstrip("/")

        if latest:
            latest_raw = _read_bounded_bytes(
                f"{base}/releases/latest.json",
                max_bytes=REEP_RELEASE_JSON_MAX_BYTES,
                deadline=deadline,
                fetcher=fetch_fn,
                max_retries=max_retries,
            )
            try:
                latest_doc = json.loads(latest_raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise ReepSchemaError(f"Invalid latest.json: {exc}") from exc
            if not isinstance(latest_doc, dict) or latest_doc.get("schema") != "reep-public-selection/v1":
                raise ReepSchemaError("Unexpected latest.json schema")
            rel_ref = latest_doc.get("release") or {}
            rel_key = str(rel_ref.get("key") or "")
            rel_expected_sha = str(rel_ref.get("sha256") or "")
            rel_expected_bytes = int(rel_ref.get("bytes") or 0)
            if not rel_key or len(rel_expected_sha) != 64 or rel_expected_bytes <= 0:
                raise ReepSchemaError("Malformed release pointer in latest.json")
            rel_raw = _read_bounded_bytes(
                f"{base}/{rel_key.lstrip('/')}",
                max_bytes=min(rel_expected_bytes, REEP_RELEASE_JSON_MAX_BYTES),
                deadline=deadline,
                fetcher=fetch_fn,
                max_retries=max_retries,
            )
            actual_rel_sha = hashlib.sha256(rel_raw).hexdigest()
            if len(rel_raw) != rel_expected_bytes or actual_rel_sha != rel_expected_sha:
                raise ReepIntegrityError("latest.json -> release.json hash/size mismatch")
        else:
            rel_key = f"releases/{expected_stamp}/release.json"
            rel_raw = _read_bounded_bytes(
                f"{base}/{rel_key}",
                max_bytes=REEP_RELEASE_JSON_MAX_BYTES,
                deadline=deadline,
                fetcher=fetch_fn,
                max_retries=max_retries,
            )
            actual_rel_sha = hashlib.sha256(rel_raw).hexdigest()
            if actual_rel_sha != expected_release_sha256:
                raise ReepIntegrityError(
                    f"Pinned release.json SHA-256 mismatch (got {actual_rel_sha}, expected {expected_release_sha256})"
                )

        try:
            rel_doc = json.loads(rel_raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ReepSchemaError(f"Invalid release.json: {exc}") from exc
        if not isinstance(rel_doc, dict) or rel_doc.get("schema") != "reep-public-release/v4":
            raise ReepSchemaError("Unexpected release.json schema")
        stamp = str(rel_doc.get("stamp") or "")
        if not latest and stamp != expected_stamp:
            raise ReepIntegrityError(f"Pinned stamp mismatch (got {stamp!r}, expected {expected_stamp!r})")

        files_meta = rel_doc.get("files")
        if not isinstance(files_meta, dict):
            raise ReepSchemaError("release.json missing files dict")

        # Persist verified release.json atomically
        rel_part = target_dir / "release.json.part"
        try:
            rel_part.write_bytes(rel_raw)
            os.replace(rel_part, target_dir / "release.json")
        finally:
            rel_part.unlink(missing_ok=True)

        resolved = {}
        for fname in REEP_REQUIRED_FILES:
            entry = files_meta.get(fname)
            if not isinstance(entry, dict) or not entry.get("key") or not entry.get("sha256") or not entry.get("bytes"):
                raise ReepSchemaError(f"release.json missing metadata for {fname}")
            dest = target_dir / fname
            exp_sha = str(entry["sha256"])
            exp_bytes = int(entry["bytes"])
            # Reuse already-verified file in scratch if present
            if dest.is_file():
                cur_sha, cur_len = _sha256_file(dest)
                if cur_len == exp_bytes and cur_sha == exp_sha:
                    resolved[fname] = dest
                    continue
            file_url = f"{base}/{str(entry['key']).lstrip('/')}"
            _download_verified_file(
                file_url,
                dest,
                expected_bytes=exp_bytes,
                expected_sha256=exp_sha,
                deadline=deadline,
                fetcher=fetch_fn,
                max_retries=max_retries,
            )
            resolved[fname] = dest

        return ReepReleaseFiles(
            directory=target_dir,
            stamp=stamp,
            release_sha256=actual_rel_sha,
            is_ephemeral=True,
            verified_pin=(not latest and actual_rel_sha == expected_release_sha256 and stamp == expected_stamp),
            latest_mode=latest,
            files=resolved,
        )
    except Exception:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise


# ---------------------------------------------------------------------------
# Full-Release Global Bijection Builder (PN-57, PN-60)
# ---------------------------------------------------------------------------

def _validate_parquet_schema(pf: pq.ParquetFile, fname: str) -> None:
    cols = set(pf.schema_arrow.names)
    missing = _REQUIRED_SCHEMAS[fname] - cols
    if missing:
        raise ReepSchemaError(f"{fname} missing required columns: {sorted(missing)}")


def _col_index_by_name(pf: pq.ParquetFile, name: str) -> int | None:
    schema = pf.schema_arrow
    idx = schema.get_field_index(name)
    return idx if idx >= 0 else None


def _decode_stat(val) -> str | None:
    if val is None:
        return None
    if isinstance(val, bytes):
        try:
            return val.decode("utf-8")
        except UnicodeDecodeError:
            return None
    return str(val)


def _rg_may_contain(rg_meta, col_idx: int | None, wanted: set[str]) -> bool:
    """Row-group pruning with conservative fallback when Parquet RG statistics are absent (PN-60)."""
    if col_idx is None or not wanted:
        return True
    try:
        col = rg_meta.column(col_idx)
        stats = col.statistics
    except Exception:
        return True
    if stats is None or not stats.has_min_max:
        return True
    lo = _decode_stat(stats.min)
    hi = _decode_stat(stats.max)
    if lo is None or hi is None:
        return True
    return any(lo <= w <= hi for w in wanted)


def _record_bijection(ext_to_rid: dict[str, object], rid_to_ext: dict[str, object], ext: str, rid: str) -> None:
    prev_r = ext_to_rid.get(ext)
    if prev_r is None:
        ext_to_rid[ext] = rid
    elif prev_r is not _MULTI and prev_r != rid:
        ext_to_rid[ext] = _MULTI

    prev_e = rid_to_ext.get(rid)
    if prev_e is None:
        rid_to_ext[rid] = ext
    elif prev_e is not _MULTI and prev_e != ext:
        rid_to_ext[rid] = _MULTI


def _load_and_validate_redirects(
    redirects_path: Path,
    entities_path: Path,
) -> tuple[dict[str, tuple[str, str]], set[str], dict[str, int]]:
    """Resolve redirects.parquet against entities.parquet, rejecting cycles, dangling targets & cross-type redirects (PN-57)."""
    pf_r = pq.ParquetFile(redirects_path)
    _validate_parquet_schema(pf_r, "redirects.parquet")
    raw_map: dict[str, str] = {}
    invalid_sources: set[str] = set()
    conflict_cnt = 0
    for batch in pf_r.iter_batches(batch_size=PARQUET_BATCH_SIZE, columns=["from_id", "to_id"]):
        cols = batch.to_pydict()
        for src, dst in zip(cols["from_id"], cols["to_id"]):
            if not src or not dst:
                continue
            s_src, s_dst = str(src), str(dst)
            if s_src == s_dst:
                invalid_sources.add(s_src)
                continue
            prev = raw_map.get(s_src)
            if prev is None:
                raw_map[s_src] = s_dst
            elif prev != s_dst:
                invalid_sources.add(s_src)
                conflict_cnt += 1

    # Resolve transitive chains and detect cycles (including chains terminating at a self-loop / conflicted target, P2-4)
    resolved_chains: dict[str, list[str]] = {}
    cycle_cnt = 0
    for src in list(raw_map):
        if src in invalid_sources:
            continue
        chain = [src]
        seen = {src}
        cur = raw_map[src]
        hops = 0
        ok = True
        while cur in raw_map:
            if cur in invalid_sources or cur in seen or hops >= 32:
                ok = False
                break
            chain.append(cur)
            seen.add(cur)
            cur = raw_map[cur]
            hops += 1
        if not ok or cur in seen or cur in invalid_sources:
            invalid_sources.update(seen)
            cycle_cnt += 1
        else:
            chain.append(cur)
            resolved_chains[src] = chain

    needed_ids: set[str] = set()
    for ch in resolved_chains.values():
        needed_ids.update(ch)
    ent_types: dict[str, str] = {}
    if needed_ids:
        pf_e = pq.ParquetFile(entities_path)
        _validate_parquet_schema(pf_e, "entities.parquet")
        for batch in pf_e.iter_batches(batch_size=PARQUET_BATCH_SIZE, columns=["reep_id", "entity_type"]):
            cols = batch.to_pydict()
            for rid, et in zip(cols["reep_id"], cols["entity_type"]):
                if rid in needed_ids and et:
                    ent_types[str(rid)] = str(et)

    valid_redirects: dict[str, tuple[str, str]] = {}
    dangling_cnt = 0
    cross_type_cnt = 0
    for src, chain in resolved_chains.items():
        dst = chain[-1]
        dst_et = ent_types.get(dst)
        if dst_et is None:
            invalid_sources.add(src)
            dangling_cnt += 1
            continue
        # Reject if ANY node along the redirect chain (source OR intermediate hop) has a different entity_type!
        if any(ent_types.get(node) is not None and ent_types[node] != dst_et for node in chain[:-1]):
            invalid_sources.add(src)
            cross_type_cnt += 1
            continue
        valid_redirects[src] = (dst, dst_et)

    return valid_redirects, invalid_sources, {
        "total_raw": len(raw_map),
        "valid": len(valid_redirects),
        "cycles": cycle_cnt,
        "dangling": dangling_cnt,
        "cross_type": cross_type_cnt,
        "conflicts": conflict_cnt,
    }


def _normalize_reep_gender(raw: str | None) -> str | None:
    if not raw:
        return None
    s = str(raw).strip().lower()
    if s in ("men", "male", "m"):
        return "men"
    if s in ("women", "female", "f", "w"):
        return "women"
    return None


def build_reep_index(
    release_files: ReepReleaseFiles,
    *,
    candidate_keys: dict[str, dict[str, set[str]]] | None = None,
    entity_types: tuple[str, ...] = ("team", "player", "match"),
) -> ReepIndex:
    """Build memory-bounded full-release global bijection slices + entities metadata slice (PN-57, PN-60).

    Pass 1 computes exact 100%-global cardinality (_MULTI sentinel) across ALL row groups of each entity type
    BEFORE projecting onto candidate_keys, then frees global dicts before scanning the next entity type.
    Pass 2 streams entities.parquet filtering strictly to surviving_reep_ids.
    """
    bridges_path = release_files.files["bridges.parquet"]
    overlay_path = release_files.files["overlay_links.parquet"]
    entities_path = release_files.files["entities.parquet"]
    redirects_path = release_files.files["redirects.parquet"]

    pf_b = pq.ParquetFile(bridges_path)
    _validate_parquet_schema(pf_b, "bridges.parquet")
    pf_o = pq.ParquetFile(overlay_path)
    _validate_parquet_schema(pf_o, "overlay_links.parquet")
    pf_e = pq.ParquetFile(entities_path)
    _validate_parquet_schema(pf_e, "entities.parquet")

    valid_redirects, invalid_redirect_sources, redirect_stats = _load_and_validate_redirects(
        redirects_path, entities_path,
    )

    b_et_col = _col_index_by_name(pf_b, "entity_type")
    b_pr_col = _col_index_by_name(pf_b, "provider")
    o_et_col = _col_index_by_name(pf_o, "entity_type")

    slices: dict[str, ReepEntitySlice] = {}

    for et in entity_types:
        raw_provs = _RAW_PROVIDERS_BY_ENTITY.get(et)
        if not raw_provs:
            continue
        ext_to_rid: dict[str, dict[str, object]] = {p: {} for p in _CANON_PROVIDERS_BY_ENTITY[et]}
        rid_to_ext: dict[str, dict[str, object]] = {p: {} for p in _CANON_PROVIDERS_BY_ENTITY[et]}

        # Stream bridges.parquet RG by RG for this entity_type
        for rg_idx in range(pf_b.num_row_groups):
            rg_meta = pf_b.metadata.row_group(rg_idx)
            if not _rg_may_contain(rg_meta, b_et_col, {et}):
                continue
            if not _rg_may_contain(rg_meta, b_pr_col, raw_provs):
                continue
            tbl = pf_b.read_row_group(
                rg_idx,
                columns=["reep_id", "provider", "namespace", "external_id", "entity_type"],
            )
            cols = tbl.to_pydict()
            rids = cols["reep_id"]
            provs = cols["provider"]
            nss = cols["namespace"]
            exts = cols["external_id"]
            ets = cols["entity_type"]
            for i in range(len(rids)):
                if ets[i] != et:
                    continue
                allow = _BRIDGE_ALLOWLIST.get((et, provs[i], nss[i]))
                if allow is None:
                    continue
                canon_prov, rx = allow
                ext_raw = exts[i]
                rid_raw = rids[i]
                if not ext_raw or not rid_raw:
                    continue
                ext_s = str(ext_raw).strip()
                if not rx.fullmatch(ext_s):
                    continue
                rid_s = str(rid_raw).strip()
                if rid_s in invalid_redirect_sources:
                    ext_to_rid[canon_prov][ext_s] = _MULTI
                    continue
                redir = valid_redirects.get(rid_s)
                if redir is not None:
                    target_rid, target_et = redir
                    if target_et != et:
                        ext_to_rid[canon_prov][ext_s] = _MULTI
                        continue
                    rid_s = target_rid
                _record_bijection(ext_to_rid[canon_prov], rid_to_ext[canon_prov], ext_s, rid_s)
            del tbl, cols

        # Stream overlay_links.parquet for Wikidata (team & player)
        if et in ("team", "player"):
            for rg_idx in range(pf_o.num_row_groups):
                rg_meta = pf_o.metadata.row_group(rg_idx)
                if not _rg_may_contain(rg_meta, o_et_col, {et}):
                    continue
                tbl = pf_o.read_row_group(rg_idx, columns=["reep_id", "qid", "entity_type"])
                cols = tbl.to_pydict()
                rids = cols["reep_id"]
                qids = cols["qid"]
                ets = cols["entity_type"]
                for i in range(len(rids)):
                    if ets[i] != et:
                        continue
                    qid_raw = qids[i]
                    rid_raw = rids[i]
                    if not qid_raw or not rid_raw:
                        continue
                    qid_s = str(qid_raw).strip()
                    if not _RE_WIKIDATA_QID.fullmatch(qid_s):
                        continue
                    rid_s = str(rid_raw).strip()
                    if rid_s in invalid_redirect_sources:
                        ext_to_rid["wikidata"][qid_s] = _MULTI
                        continue
                    redir = valid_redirects.get(rid_s)
                    if redir is not None:
                        target_rid, target_et = redir
                        if target_et != et:
                            ext_to_rid["wikidata"][qid_s] = _MULTI
                            continue
                        rid_s = target_rid
                    _record_bijection(ext_to_rid["wikidata"], rid_to_ext["wikidata"], qid_s, rid_s)
                del tbl, cols

        # Compute upstream Reep intersection counts with opta (per-provider AND deduplicated union, P2-6) before projection
        opta_rids = rid_to_ext.get("opta", {})
        overlap_counts: dict[str, int] = {}
        anchor_union_rids: set[str] = set()
        anchor_union_provs = {"transfermarkt", "uefa", "fifa", "wikidata"}
        for prov, rmap in rid_to_ext.items():
            if prov == "opta":
                overlap_counts["opta"] = sum(1 for v in rmap.values() if isinstance(v, str))
            else:
                hits = [r for r, v in rmap.items() if isinstance(v, str) and isinstance(opta_rids.get(r), str)]
                overlap_counts[prov] = len(hits)
                if prov in anchor_union_provs:
                    anchor_union_rids.update(hits)
        upstream_union_cnt = len(anchor_union_rids)

        # Project onto candidate_keys if supplied (retaining _MULTI sentinels and full 2-way edges on touched rids!)
        if candidate_keys is not None and et in candidate_keys:
            et_cands = candidate_keys[et]
            proj_e2r: dict[str, dict[str, object]] = {p: {} for p in _CANON_PROVIDERS_BY_ENTITY[et]}
            proj_r2e: dict[str, dict[str, object]] = {p: {} for p in _CANON_PROVIDERS_BY_ENTITY[et]}
            touched_rids: set[str] = set()
            for prov, keys in et_cands.items():
                g_e2r = ext_to_rid.get(prov)
                if not g_e2r:
                    continue
                for k in keys:
                    if k in g_e2r:
                        val = g_e2r[k]
                        proj_e2r[prov][k] = val
                        if isinstance(val, str):
                            touched_rids.add(val)
            # For every touched rid, preserve rid_to_ext across ALL providers + reverse ext_to_rid check!
            for prov in _CANON_PROVIDERS_BY_ENTITY[et]:
                g_r2e = rid_to_ext[prov]
                g_e2r = ext_to_rid[prov]
                p_r2e = proj_r2e[prov]
                p_e2r = proj_e2r[prov]
                for rid in touched_rids:
                    if rid in g_r2e:
                        ev = g_r2e[rid]
                        p_r2e[rid] = ev
                        if isinstance(ev, str) and ev in g_e2r:
                            p_e2r[ev] = g_e2r[ev]
            slices[et] = ReepEntitySlice(
                entity_type=et,
                ext_to_rid=proj_e2r,
                rid_to_ext=proj_r2e,
                upstream_opta_overlap=overlap_counts,
                upstream_opta_union=upstream_union_cnt,
            )
            del ext_to_rid, rid_to_ext
            gc.collect()
        else:
            slices[et] = ReepEntitySlice(
                entity_type=et,
                ext_to_rid=ext_to_rid,
                rid_to_ext=rid_to_ext,
                upstream_opta_overlap=overlap_counts,
                upstream_opta_union=upstream_union_cnt,
            )

    # Pass 2: Stream entities.parquet strictly for surviving_reep_ids
    surviving_rids: set[str] = set()
    for sl in slices.values():
        for rmap in sl.rid_to_ext.values():
            surviving_rids.update(rmap.keys())
        for emap in sl.ext_to_rid.values():
            for v in emap.values():
                if isinstance(v, str):
                    surviving_rids.add(v)

    entities: dict[str, ReepEntityMeta] = {}
    if surviving_rids:
        for batch in pf_e.iter_batches(
            batch_size=PARQUET_BATCH_SIZE,
            columns=["reep_id", "entity_type", "canonical_name", "gender", "country"],
        ):
            cols = batch.to_pydict()
            rids = cols["reep_id"]
            ets = cols["entity_type"]
            cnames = cols["canonical_name"]
            genders = cols["gender"]
            countries = cols["country"]
            for i in range(len(rids)):
                rid = rids[i]
                if rid in surviving_rids:
                    entities[str(rid)] = ReepEntityMeta(
                        reep_id=str(rid),
                        entity_type=str(ets[i] or ""),
                        canonical_name=str(cnames[i]).strip() if cnames[i] else None,
                        gender=_normalize_reep_gender(genders[i]),
                        country=normalize_country_code(countries[i]) if countries[i] else None,
                    )

    return ReepIndex(
        stamp=release_files.stamp,
        release_sha256=release_files.release_sha256,
        verified_pin=release_files.verified_pin,
        latest_mode=release_files.latest_mode,
        slices=slices,
        entities=entities,
        redirect_stats=redirect_stats,
    )


def collect_db_candidate_keys(
    conn,
    *,
    extra_opta_teams: set[str] | None = None,
    extra_opta_players: set[str] | None = None,
    extra_fbref_matches: set[str] | None = None,
    extra_understat_matches: set[str] | None = None,
    extra_understat_teams: set[str] | None = None,
    extra_understat_players: set[str] | None = None,
) -> dict[str, dict[str, set[str]]]:
    """Collect active Vega provider keys so build_reep_index projects global maps to compact memory footprint."""
    cands: dict[str, dict[str, set[str]]] = {
        "team": defaultdict(set),
        "player": defaultdict(set),
        "match": defaultdict(set),
    }
    for et, prov, pkey in conn.execute(
        """SELECT entity_type::text, provider::text, provider_key
           FROM core.provider_ids
           WHERE entity_type IN ('team', 'player', 'match')
             AND provider IN ('opta', 'transfermarkt', 'wikidata', 'uefa', 'fifa', 'fbref', 'understat')"""
    ):
        cands[et][prov].add(pkey)
    if extra_opta_teams:
        cands["team"]["opta"].update(extra_opta_teams)
    if extra_opta_players:
        cands["player"]["opta"].update(extra_opta_players)
    if extra_fbref_matches:
        cands["match"]["fbref"].update(extra_fbref_matches)
    if extra_understat_matches:
        cands["match"]["understat"].update(extra_understat_matches)
    if extra_understat_teams:
        cands["team"]["understat"].update(extra_understat_teams)
    if extra_understat_players:
        cands["player"]["understat"].update(extra_understat_players)
    return cands


# ---------------------------------------------------------------------------
# DB Guard Queries (PN-55, PN-57, PN-58, PN-59)
# ---------------------------------------------------------------------------

def _has_reep_links_table(conn) -> bool:
    return bool(conn.execute("SELECT to_regclass('ops.reep_links') IS NOT NULL").fetchone()[0])


def record_reep_attribution(conn, release_files: ReepReleaseFiles) -> None:
    """Record CC0-1.0 Reep attribution in core.source_revisions (PN-62)."""
    with conn.transaction():
        conn.execute(
            """INSERT INTO core.source_revisions
                 (source, name, url, license, revision, archive_sha256, coverage, retrieved_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, now())
               ON CONFLICT (source) DO UPDATE
               SET name = EXCLUDED.name,
                   url = EXCLUDED.url,
                   license = EXCLUDED.license,
                   revision = EXCLUDED.revision,
                   archive_sha256 = EXCLUDED.archive_sha256,
                   coverage = EXCLUDED.coverage,
                   retrieved_at = now()""",
            (
                REEP_ATTRIBUTION["source"],
                REEP_ATTRIBUTION["name"],
                REEP_ATTRIBUTION["url"],
                REEP_ATTRIBUTION["license"],
                release_files.stamp,
                release_files.release_sha256,
                REEP_ATTRIBUTION["coverage"],
            ),
        )


def load_pn55_protected_matches_and_teams(conn) -> tuple[set[int], set[int]]:
    """Return (protected_match_ids, protected_team_ids) enforcing the exact PN-55 archive/cup/OMD boundary (incl. mixed-use teams)."""
    omd_ids = list(_OMD_PROTECTED_IDS)
    protected_mids: set[int] = set(omd_ids)
    protected_tids: set[int] = set()

    for mid, htid, atid in conn.execute(
        """SELECT m.id,
                  coalesce(th.merged_into, m.home_team_id),
                  coalesce(ta.merged_into, m.away_team_id)
           FROM core.matches m
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
           LEFT JOIN core.teams th ON th.id = m.home_team_id
           LEFT JOIN core.teams ta ON ta.id = m.away_team_id
           WHERE m.archive_key IS NOT NULL
              OR cs.archive_key IS NOT NULL
              OR cs.cup_key IS NOT NULL
              OR m.source = 'open_matchday'::core.provider
              OR m.id = ANY(%s)
              OR EXISTS (SELECT 1 FROM core.archive_match_attestations a WHERE a.match_id = m.id)
              OR EXISTS (SELECT 1 FROM core.team_side_corrections t WHERE t.match_id = m.id)""",
        (omd_ids,),
    ):
        protected_mids.add(mid)
        if htid:
            protected_tids.add(htid)
        if atid:
            protected_tids.add(atid)

    for (tid,) in conn.execute(
        """SELECT DISTINCT coalesce(t.merged_into, ts.team_id)
           FROM core.team_seasons ts
           JOIN core.competition_seasons cs ON cs.id = ts.competition_season_id
           LEFT JOIN core.teams t ON t.id = ts.team_id
           WHERE cs.archive_key IS NOT NULL OR cs.cup_key IS NOT NULL"""
    ):
        if tid:
            protected_tids.add(tid)

    return protected_mids, protected_tids


def is_team_pn55_protected_live(conn, team_id: int) -> bool:
    """Re-verify PN-55 boundary for a single team (including teams merged into it) under lock before Stage 0 commit."""
    omd_ids = list(_OMD_PROTECTED_IDS)
    return bool(
        conn.execute(
            """WITH team_group AS (
                 SELECT %s::integer AS tid
                 UNION
                 SELECT id FROM core.teams WHERE merged_into = %s
               )
               SELECT EXISTS (
                 SELECT 1
                 FROM core.matches m
                 JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                 WHERE (m.home_team_id IN (SELECT tid FROM team_group) OR m.away_team_id IN (SELECT tid FROM team_group))
                   AND (
                     m.archive_key IS NOT NULL
                     OR cs.archive_key IS NOT NULL
                     OR cs.cup_key IS NOT NULL
                     OR m.source = 'open_matchday'::core.provider
                     OR m.id = ANY(%s)
                     OR EXISTS (SELECT 1 FROM core.archive_match_attestations a WHERE a.match_id = m.id)
                     OR EXISTS (SELECT 1 FROM core.team_side_corrections tc WHERE tc.match_id = m.id)
                   )
               ) OR EXISTS (
                 SELECT 1
                 FROM core.team_seasons ts
                 JOIN core.competition_seasons cs ON cs.id = ts.competition_season_id
                 WHERE ts.team_id IN (SELECT tid FROM team_group)
                   AND (cs.archive_key IS NOT NULL OR cs.cup_key IS NOT NULL)
               )""",
            (team_id, team_id, omd_ids),
        ).fetchone()[0]
    )


def load_reep_created_keys(conn, entity_type: str) -> set[tuple[str, str]]:
    """Return {(provider, provider_key)} created by reep_bridge (NEVER allowed as anchors for another Reep jump, PN-57)."""
    out: set[tuple[str, str]] = {
        (r[0], r[1])
        for r in conn.execute(
            "SELECT provider::text, provider_key FROM ops.provider_links WHERE entity_type = %s AND rule = %s",
            (entity_type, RULE_REEP_BRIDGE),
        )
    }
    if _has_reep_links_table(conn):
        for r in conn.execute(
            "SELECT target_provider::text, target_key FROM ops.reep_links WHERE entity_type = %s",
            (entity_type,),
        ):
            out.add((r[0], r[1]))
    return out


def load_quarantined_reep_keys(conn, entity_type: str, target_provider: str) -> set[str]:
    """Return target_keys quarantined in ops.reep_links, ops.provider_links, OR pending REEP_% hard-veto reviews (P0-1)."""
    out: set[str] = {
        r[0]
        for r in conn.execute(
            """SELECT provider_key FROM ops.provider_links
               WHERE entity_type = %s AND provider = %s AND quarantined_at IS NOT NULL""",
            (entity_type, target_provider),
        )
    }
    if _has_reep_links_table(conn):
        for (k,) in conn.execute(
            """SELECT target_key FROM ops.reep_links
               WHERE entity_type = %s AND target_provider = %s AND status = 'quarantined'""",
            (entity_type, target_provider),
        ):
            out.add(k)
    for (k,) in conn.execute(
        """SELECT provider_key FROM ops.identity_review
           WHERE entity_type = %s AND provider = %s AND status = 'pending'
             AND reason LIKE 'REEP\\_%%' ESCAPE '\\'
             AND reason <> 'REEP_STUB_MERGE_CANDIDATE'""",
        (entity_type, target_provider),
    ):
        out.add(k)
    return out


def load_unverified_reep_opta_players(conn) -> set[str]:
    """Return active Stage 0 Reep Opta player keys that have NOT yet been explicitly PitchAPI-lineup verified (R2-P0-3).

    NEVER infers verification retrospectively from core.opta_lineup_details JOIN core.lineup_players (because
    load_lineups writes BOTH tables!). Relies strictly on ops.reep_links.lineup_verified (and ops.provider_links.evidence <= 0),
    which flips true ONLY when Path A or reconcile_players_for_appearances confirms same_team_shirt_checked >= 1 against
    a pre-existing un-overwritten PitchAPI core.lineup_players row BEFORE load_lineups writes.
    """
    out: set[str] = set()
    if _has_reep_links_table(conn):
        for (okey,) in conn.execute(
            """SELECT target_key
               FROM ops.reep_links
               WHERE entity_type = 'player' AND target_provider = 'opta'
                 AND status = 'active' AND NOT lineup_verified"""
        ):
            out.add(okey)
    for (okey,) in conn.execute(
        """SELECT pl.provider_key
           FROM ops.provider_links pl
           WHERE pl.entity_type = 'player' AND pl.provider = 'opta'
             AND pl.rule = %s AND pl.quarantined_at IS NULL
             AND coalesce(pl.evidence, 0) <= 0""",
        (RULE_REEP_BRIDGE,),
    ):
        out.add(okey)
    return out


def mark_reep_player_lineup_verified(
    conn,
    opta_pid: str,
    entity_id: int,
    verified_matches: int = 1,
) -> None:
    """Explicitly mark a Stage 0 Reep Opta player link as PitchAPI-lineup verified (R2-P0-3)."""
    if _has_reep_links_table(conn):
        conn.execute(
            """UPDATE ops.reep_links
               SET lineup_verified = true, updated_at = now()
               WHERE entity_type = 'player' AND target_provider = 'opta'
                 AND target_key = %s AND entity_id = %s AND status = 'active'""",
            (opta_pid, entity_id),
        )
    conn.execute(
        """UPDATE ops.provider_links
           SET evidence = GREATEST(coalesce(evidence, 0), %s)
           WHERE entity_type = 'player' AND provider = 'opta'
             AND provider_key = %s AND entity_id = %s
             AND rule = %s AND quarantined_at IS NULL""",
        (max(1, int(verified_matches)), opta_pid, entity_id, RULE_REEP_BRIDGE),
    )


@dataclass
class _EntityGuardState:
    blocked_entity_ids: set[int]
    quarantined_keys: set[tuple[str, str]]
    conflicted_keys: set[tuple[str, str]]
    pending_review_keys: set[tuple[str, str]]
    ignored_review_keys: set[tuple[str, str]]
    reep_created_keys: set[tuple[str, str]]


def _load_entity_guard_state(conn, entity_type: str) -> _EntityGuardState:
    """Load complete key-OR-entity quarantine, conflict, and pending/ignored review sets (PN-58)."""
    blocked_eids: set[int] = set()
    q_keys: set[tuple[str, str]] = set()
    c_keys: set[tuple[str, str]] = set()
    pend_keys: set[tuple[str, str]] = set()
    ign_keys: set[tuple[str, str]] = set()

    for prov, pkey, eid in conn.execute(
        """SELECT provider::text, provider_key, entity_id
           FROM ops.provider_links
           WHERE entity_type = %s AND quarantined_at IS NOT NULL""",
        (entity_type,),
    ):
        q_keys.add((prov, pkey))
        blocked_eids.add(eid)

    if _has_reep_links_table(conn):
        for prov, pkey, eid in conn.execute(
            """SELECT target_provider::text, target_key, entity_id
               FROM ops.reep_links
               WHERE entity_type = %s AND status = 'quarantined'""",
            (entity_type,),
        ):
            q_keys.add((prov, pkey))
            blocked_eids.add(eid)

    for prov, pkey, eid in conn.execute(
        """SELECT provider::text, provider_key, entity_id
           FROM ops.provider_link_conflicts
           WHERE entity_type = %s""",
        (entity_type,),
    ):
        c_keys.add((prov, pkey))
        blocked_eids.add(eid)

    for prov, pkey, status, cands, res_eid in conn.execute(
        """SELECT provider::text, provider_key, status, candidate_entity_ids, resolved_entity_id
           FROM ops.identity_review
           WHERE entity_type = %s AND status IN ('pending', 'ignored')""",
        (entity_type,),
    ):
        if status == "pending":
            pend_keys.add((prov, pkey))
            for cid in cands or ():
                blocked_eids.add(cid)
            if res_eid is not None:
                blocked_eids.add(res_eid)
        else:
            ign_keys.add((prov, pkey))

    # Propagate key-based quarantines/conflicts/pending reviews onto the owning entity_id (key OR entity rule!)
    bad_keys = q_keys | c_keys | pend_keys
    if bad_keys:
        for prov, pkey, eid in conn.execute(
            "SELECT provider::text, provider_key, entity_id FROM core.provider_ids WHERE entity_type = %s",
            (entity_type,),
        ):
            if (prov, pkey) in bad_keys:
                blocked_eids.add(eid)

    return _EntityGuardState(
        blocked_entity_ids=blocked_eids,
        quarantined_keys=q_keys,
        conflicted_keys=c_keys,
        pending_review_keys=pend_keys,
        ignored_review_keys=ign_keys,
        reep_created_keys=load_reep_created_keys(conn, entity_type),
    )


def _entity_has_live_block(conn, entity_type: str, entity_id: int, target_provider: str, target_key: str) -> bool:
    """Live locked check for any quarantine, conflict, or pending/ignored review by key OR entity (PN-58/PN-59)."""
    has_block = bool(
        conn.execute(
            """SELECT EXISTS (
                 SELECT 1 FROM ops.provider_links l
                 WHERE l.entity_type = %s AND l.quarantined_at IS NOT NULL
                   AND (
                     l.entity_id = %s
                     OR (l.provider = %s AND l.provider_key = %s)
                     OR EXISTS (
                       SELECT 1 FROM core.provider_ids i
                       WHERE i.entity_type = %s AND i.entity_id = %s
                         AND i.provider = l.provider AND i.provider_key = l.provider_key
                     )
                   )
               ) OR EXISTS (
                 SELECT 1 FROM ops.provider_link_conflicts c
                 WHERE c.entity_type = %s
                   AND (
                     c.entity_id = %s
                     OR (c.provider = %s AND c.provider_key = %s)
                     OR EXISTS (
                       SELECT 1 FROM core.provider_ids i
                       WHERE i.entity_type = %s AND i.entity_id = %s
                         AND i.provider = c.provider AND i.provider_key = c.provider_key
                     )
                   )
               ) OR EXISTS (
                 SELECT 1 FROM ops.identity_review r
                 WHERE r.entity_type = %s
                   AND (
                     (r.status = 'pending' AND (
                       %s = ANY(r.candidate_entity_ids)
                       OR r.resolved_entity_id = %s
                       OR (r.provider = %s AND r.provider_key = %s)
                       OR EXISTS (
                         SELECT 1 FROM core.provider_ids i
                         WHERE i.entity_type = %s AND i.entity_id = %s
                           AND i.provider = r.provider AND i.provider_key = r.provider_key
                       )
                     ))
                     OR (r.status = 'ignored' AND r.provider = %s AND r.provider_key = %s)
                   )
               )""",
            (
                entity_type, entity_id, target_provider, target_key, entity_type, entity_id,
                entity_type, entity_id, target_provider, target_key, entity_type, entity_id,
                entity_type, entity_id, entity_id, target_provider, target_key, entity_type, entity_id,
                target_provider, target_key,
            ),
        ).fetchone()[0]
    )
    if has_block:
        return True
    if _has_reep_links_table(conn):
        return bool(
            conn.execute(
                """SELECT EXISTS (
                     SELECT 1 FROM ops.reep_links rl
                     WHERE rl.entity_type = %s AND rl.status = 'quarantined'
                       AND (
                         rl.entity_id = %s
                         OR (rl.target_provider = %s AND rl.target_key = %s)
                         OR EXISTS (
                           SELECT 1 FROM core.provider_ids i
                           WHERE i.entity_type = %s AND i.entity_id = %s
                             AND i.provider = rl.target_provider AND i.provider_key = rl.target_key
                         )
                       )
                   )""",
                (entity_type, entity_id, target_provider, target_key, entity_type, entity_id),
            ).fetchone()[0]
        )
    return False


# ---------------------------------------------------------------------------
# Atomic Claim Protocol with RETURNING (PN-59)
# ---------------------------------------------------------------------------

def claim_reep_link(
    conn,
    *,
    entity_type: str,
    target_provider: str,
    target_key: str,
    entity_id: int,
    reep_id: str,
    release_stamp: str,
    release_sha256: str,
    direction: str,
    anchor_tier: str,
    anchor_provider: str,
    anchor_key: str,
    evidence: int = 1,
    entity_name: str | None = None,
    check_pn55_match: bool = False,
    check_pn55_team: bool = False,
    record_discrepancy_review: bool = True,
    lineup_verified: bool = False,
) -> ClaimResult:
    """Atomically claim core.provider_ids with RETURNING under entity/match lock (PN-59).

    Writes ops.provider_links(rule='reep_bridge') and ops.reep_links ONLY on confirmed RETURNING claim.
    Never reactivates retired (is_current=false) keys; emits REEP_KEY_OWNERSHIP_DISCREPANCY when held by another entity.
    """
    from .reconcile import record_review

    try:
        with conn.transaction():
            # 1. Lock target entity in Phase 2 lock order & re-verify active + PN-55 boundary
            if entity_type == "player":
                row = conn.execute(
                    "SELECT merged_into FROM core.players WHERE id = %s FOR UPDATE",
                    (entity_id,),
                ).fetchone()
                if not row or row[0] is not None:
                    return ClaimResult(claimed=False, reason="merged_or_missing")
            elif entity_type == "team":
                row = conn.execute(
                    "SELECT merged_into FROM core.teams WHERE id = %s FOR UPDATE",
                    (entity_id,),
                ).fetchone()
                if not row or row[0] is not None:
                    return ClaimResult(claimed=False, reason="merged_or_missing")
                if check_pn55_team and is_team_pn55_protected_live(conn, entity_id):
                    return ClaimResult(claimed=False, reason="archive_boundary_skip")
            elif entity_type == "match":
                ed_row = conn.execute(
                    "SELECT competition_season_id FROM core.matches WHERE id = %s",
                    (entity_id,),
                ).fetchone()
                if not ed_row:
                    return ClaimResult(claimed=False, reason="merged_or_missing")
                ed_id = ed_row[0]
                # Phase 2 lock order: fixture_ed:{ed_id} -> competition_seasons FOR SHARE -> matches FOR UPDATE
                if ed_id is not None:
                    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"fixture_ed:{ed_id}",))
                    cs_row = conn.execute(
                        "SELECT archive_key, cup_key FROM core.competition_seasons WHERE id = %s FOR SHARE",
                        (ed_id,),
                    ).fetchone()
                    if check_pn55_match and cs_row and (cs_row[0] is not None or cs_row[1] is not None):
                        return ClaimResult(claimed=False, reason="archive_boundary_skip")
                m_row = conn.execute(
                    "SELECT archive_key, source::text, competition_season_id FROM core.matches WHERE id = %s FOR UPDATE",
                    (entity_id,),
                ).fetchone()
                if not m_row:
                    return ClaimResult(claimed=False, reason="merged_or_missing")
                # R2-P2-1: If match moved editions concurrently before FOR UPDATE, NEVER acquire a second
                # edition advisory lock / competition_seasons FOR SHARE while holding core.matches FOR UPDATE!
                # Return cleanly so the savepoint releases core.matches FOR UPDATE without lock-order inversion.
                if m_row[2] != ed_id:
                    return ClaimResult(claimed=False, reason="edition_moved_retry")
                if check_pn55_match:
                    if (
                        m_row[0] is not None
                        or m_row[1] == "open_matchday"
                        or entity_id in _OMD_PROTECTED_IDS
                        or bool(conn.execute("SELECT 1 FROM core.archive_match_attestations WHERE match_id = %s LIMIT 1", (entity_id,)).fetchone())
                        or bool(conn.execute("SELECT 1 FROM core.team_side_corrections WHERE match_id = %s LIMIT 1", (entity_id,)).fetchone())
                    ):
                        return ClaimResult(claimed=False, reason="archive_boundary_skip")

            # 2. Re-verify zero live quarantine/conflict/pending-review rows under lock
            if _entity_has_live_block(conn, entity_type, entity_id, target_provider, target_key):
                return ClaimResult(claimed=False, reason="quarantined_or_conflicted_entity")

            # 3. Pre-check retired key (never reactivate is_current=false!)
            existing_key = conn.execute(
                """SELECT entity_id, is_current FROM core.provider_ids
                   WHERE entity_type = %s AND provider = %s AND provider_key = %s""",
                (entity_type, target_provider, target_key),
            ).fetchone()
            if existing_key is not None:
                ex_eid, ex_cur = existing_key
                if not ex_cur:
                    return ClaimResult(claimed=False, entity_id=ex_eid, reason="retired_key_conflict")
                if ex_eid == entity_id:
                    return ClaimResult(claimed=False, entity_id=entity_id, reason="already_claimed_same_entity")
                if record_discrepancy_review:
                    record_review(
                        conn, entity_type, target_provider, target_key, entity_name or target_key,
                        sorted({entity_id, ex_eid}), "REEP_KEY_OWNERSHIP_DISCREPANCY",
                        context=f"reep_id={reep_id};proposed={entity_id};holder={ex_eid};anchor={anchor_provider}:{anchor_key}",
                    )
                return ClaimResult(claimed=False, entity_id=ex_eid, reason="ownership_discrepancy")

            # 4. Atomic claim with RETURNING
            claimed_row = conn.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES (%s, %s, %s, %s, true)
                   ON CONFLICT DO NOTHING
                   RETURNING entity_id""",
                (entity_type, target_provider, target_key, entity_id),
            ).fetchone()

            if claimed_row is not None:
                claimed_eid = int(claimed_row[0])
                conn.execute(
                    """INSERT INTO ops.provider_links
                         (entity_type, provider, provider_key, entity_id, rule, evidence)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT (entity_type, provider, provider_key) DO NOTHING""",
                    (entity_type, target_provider, target_key, claimed_eid, RULE_REEP_BRIDGE, max(0, int(evidence))),
                )
                if _has_reep_links_table(conn):
                    conn.execute(
                        """INSERT INTO ops.reep_links
                             (entity_type, target_provider, target_key, entity_id, reep_id,
                              release_stamp, release_sha256, direction, anchor_tier,
                              anchor_provider, anchor_key, status, lineup_verified, updated_at)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'active', %s, now())
                           ON CONFLICT (entity_type, target_provider, target_key) DO UPDATE
                           SET entity_id = EXCLUDED.entity_id,
                               reep_id = EXCLUDED.reep_id,
                               release_stamp = EXCLUDED.release_stamp,
                               release_sha256 = EXCLUDED.release_sha256,
                               direction = EXCLUDED.direction,
                               anchor_tier = EXCLUDED.anchor_tier,
                               anchor_provider = EXCLUDED.anchor_provider,
                               anchor_key = EXCLUDED.anchor_key,
                               status = 'active',
                               status_reason = NULL,
                               lineup_verified = CASE
                                 WHEN ops.reep_links.entity_id = EXCLUDED.entity_id
                                  AND ops.reep_links.status = 'active'
                                   THEN ops.reep_links.lineup_verified OR EXCLUDED.lineup_verified
                                 ELSE EXCLUDED.lineup_verified
                               END,
                               updated_at = now()
                           WHERE ops.reep_links.status <> 'quarantined'""",
                        (
                            entity_type, target_provider, target_key, claimed_eid, reep_id,
                            release_stamp, release_sha256, direction, anchor_tier,
                            anchor_provider, anchor_key, bool(lineup_verified),
                        ),
                    )
                return ClaimResult(claimed=True, entity_id=claimed_eid, reason="claimed")

            # 5. Lost race -> inspect winner (NEVER write provenance or mutate caller maps!)
            post_key = conn.execute(
                """SELECT entity_id, is_current FROM core.provider_ids
                   WHERE entity_type = %s AND provider = %s AND provider_key = %s""",
                (entity_type, target_provider, target_key),
            ).fetchone()
            if post_key is not None:
                w_eid, w_cur = post_key
                if not w_cur:
                    return ClaimResult(claimed=False, entity_id=w_eid, reason="retired_key_conflict")
                if w_eid == entity_id:
                    return ClaimResult(claimed=False, entity_id=entity_id, reason="already_claimed_same_entity")
                if record_discrepancy_review:
                    record_review(
                        conn, entity_type, target_provider, target_key, entity_name or target_key,
                        sorted({entity_id, w_eid}), "REEP_KEY_OWNERSHIP_DISCREPANCY",
                        context=f"reep_id={reep_id};proposed={entity_id};holder={w_eid};anchor={anchor_provider}:{anchor_key}",
                    )
                return ClaimResult(claimed=False, entity_id=w_eid, reason="ownership_discrepancy")

            # Otherwise entity_id already acquired a different is_current=true key (008 provider_ids_current race)
            cur_ent = conn.execute(
                """SELECT provider_key FROM core.provider_ids
                   WHERE entity_type = %s AND provider = %s AND entity_id = %s AND is_current""",
                (entity_type, target_provider, entity_id),
            ).fetchone()
            if cur_ent is not None and record_discrepancy_review:
                record_review(
                    conn, entity_type, target_provider, target_key, entity_name or target_key,
                    [entity_id], "REEP_KEY_OWNERSHIP_DISCREPANCY",
                    context=f"reep_id={reep_id};entity={entity_id};existing_key={cur_ent[0]};anchor={anchor_provider}:{anchor_key}",
                )
            return ClaimResult(claimed=False, entity_id=entity_id, reason="entity_already_has_provider")
    except psycopg.Error as exc:
        # R2-P2-3: Never swallow a dead/broken DB connection as db_error!
        if getattr(conn, "closed", False) or getattr(conn, "broken", False):
            raise
        # Savepoint rolled back cleanly without aborting enclosing transaction (PN-60 / spec §3.4)
        return ClaimResult(claimed=False, reason=f"db_error:{type(exc).__name__}")


# ---------------------------------------------------------------------------
# Multi-Anchor Consensus Helper (Inverted Hugo Alvarez Dissent Fix, PN-58)
# ---------------------------------------------------------------------------

def _evaluate_entity_anchors(
    reep_index: ReepIndex,
    entity_type: str,
    anchors: list[tuple[str, str]],
    *,
    entity_blocked: bool,
    quarantined_keys: set[tuple[str, str]],
    reep_created_keys: set[tuple[str, str]],
    tier0a_providers: tuple[str, ...],
    tier0b_providers: tuple[str, ...] = ("wikidata",),
    target_provider: str = "opta",
) -> tuple[tuple[str, str, str, str, str] | None, str | None, list[str]]:
    """Evaluate ALL anchors on one Vega entity with quarantined anchors counted as dissent-only.

    Returns (winner_tuple, veto_reason, veto_target_keys) where:
      winner_tuple = (reep_id, target_key, anchor_tier, anchor_provider, anchor_key)
    """
    all_rids: set[str] = set()
    support_anchors: list[tuple[str, str, str, str]] = []  # (tier, prov, key, rid)
    any_cardinality_skip = False
    tier0a_cardinality_skip = False
    dissent_target_keys: set[str] = set()
    sl = reep_index.slices.get(entity_type)

    for prov, key in anchors:
        if prov not in tier0a_providers and prov not in tier0b_providers:
            continue
        is_reep_derived = (prov, key) in reep_created_keys
        is_quarantined = (prov, key) in quarantined_keys
        rid, err = reep_index.resolve_reep_id(entity_type, prov, key)
        if err == "cardinality_skip":
            any_cardinality_skip = True
            if not is_reep_derived:
                if prov in tier0a_providers:
                    tier0a_cardinality_skip = True
                # P1-2: Even when rid->ext is _MULTI (split anchor), inspect raw ext->rid so it STILL participates in dissent!
                if sl is not None:
                    raw_rid = sl.ext_to_rid.get(prov, {}).get(key)
                    if isinstance(raw_rid, str):
                        meta_raw = reep_index.entities.get(raw_rid)
                        if meta_raw is not None and meta_raw.entity_type == entity_type:
                            all_rids.add(raw_rid)
                            raw_tk = sl.rid_to_ext.get(target_provider, {}).get(raw_rid)
                            if isinstance(raw_tk, str):
                                dissent_target_keys.add(raw_tk)
            continue
        if rid is None:
            continue
        # Count EVERY non-Reep anchor (including quarantined anchors!) toward canonical reep_id consensus!
        if not is_reep_derived:
            all_rids.add(rid)
            _r, tkey, terr = reep_index.resolve_1to1_detailed(entity_type, prov, key, target_provider)
            if terr is None and tkey is not None:
                dissent_target_keys.add(tkey)
            if not is_quarantined and not entity_blocked:
                tier = "tier0a" if prov in tier0a_providers else "tier0b"
                support_anchors.append((tier, prov, key, rid))

    # Multi-anchor canonical reep_id disagreement -> HARD VETO ALL target keys involved!
    if len(all_rids) >= 2:
        return None, "anchor_disagreement", sorted(dissent_target_keys)

    if entity_blocked:
        return None, "quarantined_or_conflicted_entity", []

    if not support_anchors:
        return None, ("cardinality_skip" if any_cardinality_skip else "no_anchor"), []

    # P1-2: Never let Tier 0b (Wikidata) proceed when ANY Tier 0a anchor on the entity hit cardinality_skip!
    if tier0a_cardinality_skip and not any(t == "tier0a" for t, _p, _k, _r in support_anchors):
        return None, "cardinality_skip", []

    # All anchors agree on one canonical reep_id; prefer Tier 0a over Tier 0b
    tier_order = {p: i for i, p in enumerate((*tier0a_providers, *tier0b_providers))}
    support_anchors.sort(key=lambda x: (0 if x[0] == "tier0a" else 1, tier_order.get(x[1], 99), x[2]))
    best_tier, best_prov, best_key, consensus_rid = support_anchors[0]

    rid, dst_key, err = reep_index.resolve_1to1_detailed(entity_type, best_prov, best_key, target_provider)
    if err is not None or rid != consensus_rid or dst_key is None:
        return None, ("cardinality_skip" if err == "cardinality_skip" else "missing_target"), []

    return (consensus_rid, dst_key, best_tier, best_prov, best_key), None, []


# ---------------------------------------------------------------------------
# Shared Pure Read-Only Proposal Builders (Phase 1A Audit & Phase 1B Stage 0)
# ---------------------------------------------------------------------------

def propose_forward_teams(
    conn,
    reep_index: ReepIndex,
    unlinked_opta_tids: list[str],
    traits: dict[str, dict],
    vega_teams: dict[int, dict],
    pitch_bound: set[int],
    used_vega_ids: set[int],
    schedule_votes_fn,
    schedule_contradiction_fn,
    *,
    only_batch_keys: bool = True,
) -> ForwardTeamProposals:
    """Pure read-only Stage 0 team proposal builder (schedule-first, stub-safe, tri-state traits, PN-58/PN-59)."""
    from .reconcile import _names_compatible

    out = ForwardTeamProposals()
    unlinked_set = set(unlinked_opta_tids)
    guard = _load_entity_guard_state(conn, "team")
    _, pn55_teams = load_pn55_protected_matches_and_teams(conn)

    # Load all current anchors + all current provider sets per active Vega team
    anchors_by_tid: dict[int, list[tuple[str, str]]] = defaultdict(list)
    providers_by_tid: dict[int, set[str]] = defaultdict(set)
    existing_opta_keys: dict[str, tuple[int, bool]] = {}
    for prov, pkey, eid, is_cur in conn.execute(
        """SELECT provider::text, provider_key, entity_id, is_current
           FROM core.provider_ids
           WHERE entity_type = 'team'"""
    ):
        if prov == "opta":
            if pkey not in existing_opta_keys or is_cur:
                existing_opta_keys[pkey] = (eid, bool(is_cur))
        if is_cur and eid in vega_teams:
            providers_by_tid[eid].add(prov)
            if prov in ("transfermarkt", "uefa", "fifa", "wikidata"):
                anchors_by_tid[eid].append((prov, pkey))

    # Load Vega team competition names (from both team_seasons and matches) for tri-state gender inference & stub detection
    vega_team_comps: dict[int, set[str]] = defaultdict(set)
    vega_team_has_matches: set[int] = set()
    for tid, cname in conn.execute(
        """SELECT DISTINCT coalesce(t.merged_into, ts.team_id), c.name
           FROM core.team_seasons ts
           JOIN core.competition_seasons cs ON cs.id = ts.competition_season_id
           JOIN core.competitions c ON c.id = cs.competition_id
           LEFT JOIN core.teams t ON t.id = ts.team_id"""
    ):
        if tid and cname:
            vega_team_comps[tid].add(cname)
    for tid, cname in conn.execute(
        """SELECT DISTINCT tid, cname FROM (
             SELECT coalesce(t.merged_into, m.home_team_id) AS tid, c.name AS cname
             FROM core.matches m
             JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
             JOIN core.competitions c ON c.id = cs.competition_id
             LEFT JOIN core.teams t ON t.id = m.home_team_id
             UNION
             SELECT coalesce(t.merged_into, m.away_team_id) AS tid, c.name AS cname
             FROM core.matches m
             JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
             JOIN core.competitions c ON c.id = cs.competition_id
             LEFT JOIN core.teams t ON t.id = m.away_team_id
           ) x WHERE tid IS NOT NULL"""
    ):
        vega_team_has_matches.add(tid)
        if cname:
            vega_team_comps[tid].add(cname)

    # Funnel counters
    anchor_eligible_cnt = 0
    target_unclaimed_cnt = 0
    bijection_ok_cnt = 0
    vetoes_ok_cnt = 0

    # Map opta_tid -> list of valid Vega team proposals (to detect 2-to-1 collisions!)
    raw_by_opta: dict[str, list[tuple[int, str, str, str, str]]] = defaultdict(list)

    for vtid, info in sorted(vega_teams.items()):
        if vtid in used_vega_ids:
            continue
        t_anchors = anchors_by_tid.get(vtid)
        if not t_anchors:
            continue
        if vtid in pn55_teams:
            out.veto_counts["archive_boundary_skip"] += 1
            continue

        # Filter provider-specific scope rules on anchors before consensus (still keep all valid anchors for dissent!)
        is_nat = bool(info.get("is_national"))
        v_names = info.get("all_names") or {info.get("name")}
        v_band = team_age_band_from_names(v_names)
        v_gender = infer_gender_signal(v_names, vega_team_comps.get(vtid, set()))

        scoped_anchors: list[tuple[str, str]] = []
        for prov, pkey in t_anchors:
            if prov == "transfermarkt" and is_nat:
                continue
            if prov == "uefa" and (is_nat or v_gender == "women"):
                continue
            if prov == "fifa" and (not is_nat or v_gender == "women" or v_band != "senior"):
                continue
            scoped_anchors.append((prov, pkey))
        if not scoped_anchors:
            continue

        anchor_eligible_cnt += 1
        winner, veto_reason, veto_tks = _evaluate_entity_anchors(
            reep_index,
            "team",
            scoped_anchors,
            entity_blocked=(vtid in guard.blocked_entity_ids),
            quarantined_keys=guard.quarantined_keys,
            reep_created_keys=guard.reep_created_keys,
            tier0a_providers=("transfermarkt", "uefa", "fifa"),
            tier0b_providers=("wikidata",),
            target_provider="opta",
        )
        if veto_reason is not None:
            if veto_reason != "no_anchor" and veto_reason != "missing_target":
                out.veto_counts[veto_reason] += 1
            if veto_reason == "anchor_disagreement":
                for veto_tk in veto_tks:
                    if not only_batch_keys or veto_tk in unlinked_set:
                        out.vetoed_opta_tids[veto_tk] = (
                            "REEP_ANCHOR_DISAGREEMENT",
                            [vtid],
                            f"entity={vtid};anchors={','.join(f'{p}:{k}' for p, k in scoped_anchors)}",
                        )
            continue

        assert winner is not None
        rid, opta_tid, tier, aprob, akey = winner
        if only_batch_keys and opta_tid not in unlinked_set:
            continue
        if ("opta", opta_tid) in guard.ignored_review_keys or ("opta", opta_tid) in guard.pending_review_keys:
            out.veto_counts["quarantined_or_conflicted_entity"] += 1
            continue
        if opta_tid in existing_opta_keys:
            ex_eid, ex_cur = existing_opta_keys[opta_tid]
            out.veto_counts["retired_key_conflict" if not ex_cur else "ownership_discrepancy"] += 1
            continue

        target_unclaimed_cnt += 1
        bijection_ok_cnt += 1
        raw_by_opta[opta_tid].append((vtid, rid, tier, aprob, akey))

    # Apply schedule-first, stub-protection, and tri-state trait vetoes on unique opta_tid proposals
    for opta_tid, cand_list in sorted(raw_by_opta.items()):
        if len(cand_list) != 1:
            out.veto_counts["cardinality_skip"] += len(cand_list)
            continue
        vtid, rid, tier, aprob, akey = cand_list[0]
        tr = traits.get(opta_tid)
        info = vega_teams[vtid]
        meta = reep_index.entity_meta(rid)
        v_names = info.get("all_names") or {info.get("name")}
        v_band = team_age_band_from_names(v_names)
        v_gender = infer_gender_signal(v_names, vega_team_comps.get(vtid, set()))

        if tr is not None:
            o_name = tr["name"]
            o_comps = tr["comps"]
            o_country = tr["country"]
            o_is_nat = tr["is_nat"]
            o_band = extract_team_age_band(o_name)
            o_gender = infer_gender_signal([o_name], o_comps)

            # 1. is_national exact parity
            if o_is_nat is not None and bool(info["is_national"]) != bool(o_is_nat):
                out.veto_counts["gender_or_age_band_veto"] += 1
                continue

            # 2. Age-band / reserve exact parity (Opta vs Vega AND vs Reep canonical_name!)
            r_band = extract_team_age_band(meta.canonical_name) if meta and meta.canonical_name else o_band
            if o_band != v_band or (meta and meta.canonical_name and r_band != v_band):
                out.veto_counts["gender_or_age_band_veto"] += 1
                continue

            # 3. Domestic country_code exact parity when known (ISO2/ISO3 <-> FIFA canonicalized, P2-7)
            if not info["is_national"]:
                if not countries_compatible(o_country, info.get("country")):
                    out.veto_counts["gender_or_age_band_veto"] += 1
                    continue
                if meta and not countries_compatible(meta.country, o_country):
                    out.veto_counts["gender_or_age_band_veto"] += 1
                    continue
                if meta and not countries_compatible(meta.country, info.get("country")):
                    out.veto_counts["gender_or_age_band_veto"] += 1
                    continue

            # 4. Schedule-first votes AND explicit same-day opposing-club contradictions!
            votes = schedule_votes_fn(
                opta_tid, o_is_nat,
                is_youth=(o_band != "senior"),
                womens_only=(o_gender == "women"),
                non_euro_comp=tr.get("non_euro_comp", False),
                age_band=o_band,
            )
            has_contra = schedule_contradiction_fn(opta_tid, vtid)
            if has_contra:
                out.veto_counts["schedule_contradiction"] += 1
                out.vetoed_opta_tids[opta_tid] = (
                    "REEP_SCHEDULE_CONTRADICTION",
                    [vtid],
                    f"reep_id={rid};vega_tid={vtid};anchor={aprob}:{akey}",
                )
                continue

            sched_confirmed = False
            sched_cnt = 0
            if votes:
                top2 = votes.most_common(2)
                best_tid, best_cnt = top2[0]
                second_cnt = top2[1][1] if len(top2) > 1 else 0
                if best_tid == vtid and best_cnt > second_cnt:
                    sched_confirmed = True
                    sched_cnt = best_cnt
                else:
                    # Another Vega team has schedule votes (or tie) -> NEVER override schedule with Stage 0!
                    out.veto_counts["schedule_contradiction"] += 1
                    continue
            else:
                # Case 2: Zero schedule votes anywhere for opta_tid
                # UEFA/FIFA stub protection: NEVER hijack stub when an unlinked compatible PitchAPI team exists!
                v_provs = providers_by_tid.get(vtid, set())
                is_stub = (
                    vtid not in pitch_bound
                    and vtid not in vega_team_has_matches
                    and bool(v_provs)
                    and v_provs <= {"uefa", "fifa", "wikidata"}
                )
                if is_stub:
                    pitch_cands = []
                    stub_ref_names = [n for n in (o_name, *v_names) if n]
                    for ptid in pitch_bound:
                        if ptid == vtid or ptid in used_vega_ids or ptid not in vega_teams:
                            continue
                        pinfo = vega_teams[ptid]
                        if bool(pinfo["is_national"]) != bool(info["is_national"]):
                            continue
                        if not pinfo["is_national"] and not countries_compatible(o_country, pinfo.get("country")):
                            continue
                        pnames = pinfo.get("all_names") or {pinfo.get("name")}
                        if team_age_band_from_names(pnames) != o_band:
                            continue
                        # P2-3: Exclude women's PitchAPI teams when matching a men's UEFA/FIFA stub!
                        pgender = infer_gender_signal(pnames, vega_team_comps.get(ptid, set()))
                        if pgender == "women" and o_gender != "women":
                            continue
                        if any(_names_compatible(rn, pn) for rn in stub_ref_names for pn in pnames if pn):
                            pitch_cands.append(ptid)
                    if pitch_cands:
                        out.veto_counts["stub_merge_candidate"] += 1
                        out.stub_merge_candidates.append((
                            aprob, akey, info["name"], vtid, sorted(pitch_cands), opta_tid,
                        ))
                        continue

                # Case 2 requires name compatibility!
                if not any(_names_compatible(o_name, vn) for vn in v_names if vn):
                    out.veto_counts["name_conflict"] += 1
                    continue

            # 5. Tri-state gender veto
            corroborated = sched_confirmed or (bool(o_country and info.get("country") and countries_compatible(o_country, info.get("country"))) and any(_names_compatible(o_name, vn) for vn in v_names if vn))
            if not reep_gender_compatible(meta.gender if meta else None, o_gender, v_gender, corroborated=corroborated):
                out.veto_counts["gender_or_age_band_veto"] += 1
                continue

            vetoes_ok_cnt += 1
            out.proposals[opta_tid] = ReepTeamProposal(
                opta_tid=opta_tid,
                vega_tid=vtid,
                reep_id=rid,
                anchor_tier=tier,
                anchor_provider=aprob,
                anchor_key=akey,
                schedule_confirmed=sched_confirmed,
                schedule_votes=sched_cnt,
            )
        else:
            # Audit-only mode without fixture traits: enforce age-band, country, AND gender parity (P1-4)!
            r_band = extract_team_age_band(meta.canonical_name) if meta and meta.canonical_name else v_band
            if meta and meta.canonical_name and r_band != v_band:
                out.veto_counts["gender_or_age_band_veto"] += 1
                continue
            if meta and not info["is_national"] and not countries_compatible(meta.country, info.get("country")):
                out.veto_counts["gender_or_age_band_veto"] += 1
                continue
            if meta and ((meta.gender == "women" and v_gender == "men") or (meta.gender == "men" and v_gender == "women")):
                out.veto_counts["gender_or_age_band_veto"] += 1
                continue
            vetoes_ok_cnt += 1
            out.proposals[opta_tid] = ReepTeamProposal(
                opta_tid=opta_tid,
                vega_tid=vtid,
                reep_id=rid,
                anchor_tier=tier,
                anchor_provider=aprob,
                anchor_key=akey,
                schedule_confirmed=False,
                schedule_votes=0,
            )

    t_slice = reep_index.slices.get("team")
    upstream = t_slice.upstream_opta_union if t_slice else 0
    out.funnel = {
        "upstream_reep_intersection": upstream,
        "vega_anchor_eligible": anchor_eligible_cnt,
        "target_unclaimed": target_unclaimed_cnt,
        "passes_global_bijection": bijection_ok_cnt,
        "passes_all_vetoes": vetoes_ok_cnt,
        "ready_to_commit": len(out.proposals),
    }
    return out


def propose_forward_players(
    conn,
    reep_index: ReepIndex,
    opta_pids: list[str] | None,
    bio_map: dict[str, dict],
    vega_players: dict[int, tuple[str | None, date | None, str | None, int | None]],
    used_vega_ids: set[int],
    *,
    only_batch_keys: bool = True,
) -> ForwardPlayerProposals:
    """Pure read-only Stage 0 player proposal builder consumed by reconcile_players_for_appearances & audit (PN-58/PN-61)."""
    from .ownership import _names_match_strict

    out = ForwardPlayerProposals()
    batch_set = set(opta_pids) if opta_pids is not None else set()
    guard = _load_entity_guard_state(conn, "player")

    # Load anchors, TM provider_players bios, and entity_names
    anchors_by_pid: dict[int, list[tuple[str, str]]] = defaultdict(list)
    existing_opta_keys: dict[str, tuple[int, bool]] = {}
    tm_keys_needed: set[str] = set()
    for prov, pkey, eid, is_cur in conn.execute(
        "SELECT provider::text, provider_key, entity_id, is_current FROM core.provider_ids WHERE entity_type = 'player'"
    ):
        if prov == "opta":
            if pkey not in existing_opta_keys or is_cur:
                existing_opta_keys[pkey] = (eid, bool(is_cur))
        if is_cur and eid in vega_players and prov in ("transfermarkt", "wikidata"):
            anchors_by_pid[eid].append((prov, pkey))
            if prov == "transfermarkt":
                tm_keys_needed.add(pkey)

    tm_bio: dict[str, tuple[str | None, date | None]] = {}
    if tm_keys_needed:
        for pk, nm, bd in conn.execute(
            "SELECT provider_key, name, birth_date FROM core.provider_players WHERE provider = 'transfermarkt' AND provider_key = ANY(%s)",
            (sorted(tm_keys_needed),),
        ):
            tm_bio[pk] = (nm, bd)

    extra_names: dict[int, list[str]] = defaultdict(list)
    for eid, nm in conn.execute("SELECT entity_id, name FROM core.entity_names WHERE entity_type = 'player'"):
        if eid in anchors_by_pid and nm:
            extra_names[eid].append(nm)

    # Infer Vega player gender from competitions played (women's vs men's)
    vega_player_comps: dict[int, set[str]] = defaultdict(set)
    cand_pids = sorted(anchors_by_pid.keys())
    if cand_pids:
        for pid, cname in conn.execute(
            """SELECT DISTINCT lp.player_id, c.name
               FROM core.lineup_players lp
               JOIN core.matches m ON m.id = lp.match_id AND m.season_id = lp.season_id
               JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
               JOIN core.competitions c ON c.id = cs.competition_id
               WHERE lp.player_id = ANY(%s)""",
            (cand_pids,),
        ):
            if cname:
                vega_player_comps[pid].add(cname)

    anchor_eligible_cnt = 0
    target_unclaimed_cnt = 0
    bijection_ok_cnt = 0
    vetoes_ok_cnt = 0

    raw_by_opta: dict[str, list[tuple[int, str, str, str, str, date | None, date | None, list[str]]]] = defaultdict(list)

    for vpid in cand_pids:
        if vpid in used_vega_ids:
            continue
        p_anchors = anchors_by_pid[vpid]
        anchor_eligible_cnt += 1

        winner, veto_reason, veto_tks = _evaluate_entity_anchors(
            reep_index,
            "player",
            p_anchors,
            entity_blocked=(vpid in guard.blocked_entity_ids),
            quarantined_keys=guard.quarantined_keys,
            reep_created_keys=guard.reep_created_keys,
            tier0a_providers=("transfermarkt",),
            tier0b_providers=("wikidata",),
            target_provider="opta",
        )
        if veto_reason is not None:
            if veto_reason not in ("no_anchor", "missing_target"):
                out.veto_counts[veto_reason] += 1
            if veto_reason == "anchor_disagreement":
                for veto_tk in veto_tks:
                    if not only_batch_keys or veto_tk in batch_set:
                        out.vetoed_opta_pids[veto_tk] = (
                            "REEP_ANCHOR_DISAGREEMENT",
                            [vpid],
                            f"entity={vpid};anchors={','.join(f'{p}:{k}' for p, k in p_anchors)}",
                        )
            continue

        assert winner is not None
        rid, opta_pid, tier, aprob, akey = winner
        if only_batch_keys and opta_pid not in batch_set:
            continue
        if ("opta", opta_pid) in guard.ignored_review_keys or ("opta", opta_pid) in guard.pending_review_keys:
            out.veto_counts["quarantined_or_conflicted_entity"] += 1
            continue
        if opta_pid in existing_opta_keys:
            ex_eid, ex_cur = existing_opta_keys[opta_pid]
            if not ex_cur:
                out.veto_counts["retired_key_conflict"] += 1
            elif ex_eid != vpid:
                out.veto_counts["ownership_discrepancy"] += 1
                out.discrepancies.append({
                    "entity_type": "player",
                    "opta_key": opta_pid,
                    "proposed_entity_id": vpid,
                    "current_holder_id": ex_eid,
                    "reep_id": rid,
                    "anchor": f"{aprob}:{akey}",
                })
            continue

        target_unclaimed_cnt += 1
        bijection_ok_cnt += 1

        vp_name, core_dob, _cc, _h = vega_players[vpid]
        tm_name, tm_dob = tm_bio.get(akey, (None, None)) if aprob == "transfermarkt" else (None, None)
        v_names = [n for n in (vp_name, tm_name, *extra_names.get(vpid, ())) if n]
        raw_by_opta[opta_pid].append((vpid, rid, tier, aprob, akey, core_dob, tm_dob, v_names))

    for opta_pid, cand_list in sorted(raw_by_opta.items()):
        if len(cand_list) != 1:
            out.veto_counts["cardinality_skip"] += len(cand_list)
            out.vetoed_opta_pids[opta_pid] = (
                "REEP_ANCHOR_DISAGREEMENT",
                [c[0] for c in cand_list],
                f"multiple_vega_players_claim_same_opta_key={opta_pid}",
            )
            continue

        vpid, rid, tier, aprob, akey, core_dob, tm_dob, v_names = cand_list[0]
        bio = bio_map.get(opta_pid) or {}
        opta_dob: date | None = bio.get("dob")
        opta_full = bio.get("full_name") or bio.get("player_name")
        opta_disp = bio.get("player_name")
        meta = reep_index.entity_meta(rid)

        # 1. DOB veto (TM requires exact 0d diff; Wikidata-only requires <= 1d diff; NEVER trust opta nationality/height!)
        if aprob == "transfermarkt":
            if core_dob is not None and tm_dob is not None and core_dob != tm_dob:
                out.veto_counts["dob_conflict"] += 1
                continue
            if opta_dob is not None:
                if (core_dob is not None and opta_dob != core_dob) or (tm_dob is not None and opta_dob != tm_dob):
                    out.veto_counts["dob_conflict"] += 1
                    continue
        else:
            if opta_dob is not None and core_dob is not None and abs((opta_dob - core_dob).days) > 1:
                out.veto_counts["dob_conflict"] += 1
                continue

        # 2. Name veto: require _names_match_strict AND explicitly veto contradictory unabbreviated multi-token full names!
        opta_names = [n for n in (opta_full, opta_disp) if n]
        if opta_names and v_names:
            if any(_player_full_names_contradict(on, vn) for on in opta_names for vn in v_names):
                out.veto_counts["name_conflict"] += 1
                continue
            if not any(_names_match_strict(on, vn) for on in opta_names for vn in v_names):
                out.veto_counts["name_conflict"] += 1
                continue

        # 3. Gender veto (tri-state against Vega player competitions)
        v_gender = infer_gender_signal(v_names, vega_player_comps.get(vpid, set()))
        reep_g = meta.gender if meta else None
        if reep_g == "women" and v_gender == "men":
            out.veto_counts["gender_or_age_band_veto"] += 1
            continue
        if reep_g == "men" and v_gender == "women":
            out.veto_counts["gender_or_age_band_veto"] += 1
            continue

        vetoes_ok_cnt += 1
        out.proposals[opta_pid] = ReepPlayerProposal(
            opta_pid=opta_pid,
            vega_pid=vpid,
            reep_id=rid,
            anchor_tier=tier,
            anchor_provider=aprob,
            anchor_key=akey,
            core_dob=core_dob,
            tm_dob=tm_dob,
            vega_names=v_names,
            reep_gender=reep_g,
            vega_gender=v_gender,
        )

    p_slice = reep_index.slices.get("player")
    upstream = p_slice.upstream_opta_union if p_slice else 0
    out.funnel = {
        "upstream_reep_intersection": upstream,
        "vega_anchor_eligible": anchor_eligible_cnt,
        "target_unclaimed": target_unclaimed_cnt,
        "passes_global_bijection": bijection_ok_cnt,
        "passes_all_vetoes": vetoes_ok_cnt,
        "ready_to_commit": len(out.proposals),
    }
    return out


def validate_player_proposal_path_b(
    prop: ReepPlayerProposal,
    opta_full_name: str | None,
    opta_disp_name: str | None,
    opta_dob: date | None,
) -> tuple[bool, str | None]:
    """Path B (zero shared PitchAPI lineups): requires exact non-placeholder DOB + strong unabbreviated multi-token name (PN-61)."""
    if opta_dob is None:
        return False, "missing_dob_or_lineup"
    if is_placeholder_dob(opta_dob):
        return False, "placeholder_dob_without_lineup"

    dob_match = False
    if prop.anchor_provider == "transfermarkt":
        if prop.core_dob is not None and prop.core_dob == opta_dob:
            dob_match = True
        elif prop.tm_dob is not None and prop.tm_dob == opta_dob:
            dob_match = True
    else:
        if prop.core_dob is not None and abs((prop.core_dob - opta_dob).days) <= 1 and not is_placeholder_dob(prop.core_dob):
            dob_match = True
    if not dob_match:
        return False, "missing_dob_or_lineup"

    # Strong unabbreviated multi-token full name match required!
    o_candidates = [n for n in (opta_full_name, opta_disp_name) if n]
    if not any(_is_strong_full_player_name_pair(on, vn) for on in o_candidates for vn in prop.vega_names):
        return False, "name_conflict"
    return True, None


# ---------------------------------------------------------------------------
# Phase 1A Read-Only Precision & Funnel Auditor (--mode reep-audit, PN-59)
# ---------------------------------------------------------------------------

def _audit_existing_dual_linked_precision(conn, reep_index: ReepIndex) -> tuple[dict, list[dict]]:
    """Measure live Reep agreement vs disagreement on existing dual-linked teams & players (Domain 7)."""
    precision: dict[str, dict[str, dict]] = {
        "team": {
            "tier0a": {"checked": 0, "reep_agrees_count": 0, "reep_disagrees_count": 0, "reep_missing_count": 0, "reep_cardinality_skip_count": 0, "precision_pct": None},
            "tier0b": {"checked": 0, "reep_agrees_count": 0, "reep_disagrees_count": 0, "reep_missing_count": 0, "reep_cardinality_skip_count": 0, "precision_pct": None},
            "by_provider": {},
        },
        "player": {
            "tier0a": {"checked": 0, "reep_agrees_count": 0, "reep_disagrees_count": 0, "reep_missing_count": 0, "reep_cardinality_skip_count": 0, "precision_pct": None},
            "tier0b": {"checked": 0, "reep_agrees_count": 0, "reep_disagrees_count": 0, "reep_missing_count": 0, "reep_cardinality_skip_count": 0, "precision_pct": None},
            "by_provider": {},
        },
    }
    sample_disagreements: list[dict] = []

    for et, tbl, tier0a_provs in (
        ("team", "teams", ("transfermarkt", "uefa", "fifa")),
        ("player", "players", ("transfermarkt",)),
    ):
        guard = _load_entity_guard_state(conn, et)
        rows = conn.execute(
            sql.SQL(
                """SELECT e.id, e.name,
                          po.provider_key AS opta_key,
                          pa.provider::text AS anchor_provider,
                          pa.provider_key AS anchor_key
                   FROM core.{tbl} e
                   JOIN core.provider_ids po
                     ON po.entity_type = %s AND po.entity_id = e.id AND po.provider = 'opta' AND po.is_current
                   JOIN core.provider_ids pa
                     ON pa.entity_type = %s AND pa.entity_id = e.id
                    AND pa.provider = ANY(%s::core.provider[]) AND pa.is_current
                   WHERE e.merged_into IS NULL
                   ORDER BY e.id, pa.provider::text"""
            ).format(tbl=sql.Identifier(tbl)),
            (et, et, [*tier0a_provs, "wikidata"]),
        ).fetchall()

        for eid, ename, opta_key, aprob, akey in rows:
            is_q = (aprob, akey) in guard.quarantined_keys or eid in guard.blocked_entity_ids
            tier = "tier0a" if aprob in tier0a_provs else "tier0b"
            prov_bucket = precision[et]["by_provider"].setdefault(
                aprob,
                {"checked": 0, "reep_agrees_count": 0, "reep_disagrees_count": 0, "reep_missing_count": 0, "reep_cardinality_skip_count": 0, "precision_pct": None},
            )
            rid, reep_opta, err = reep_index.resolve_1to1_detailed(et, aprob, akey, "opta")
            # For headline live precision, count non-quarantined anchors; still surface disagreements on quarantined too!
            if is_q:
                if err is None and reep_opta is not None and reep_opta != opta_key and len(sample_disagreements) < 50:
                    sample_disagreements.append({
                        "entity_type": et,
                        "entity_id": eid,
                        "entity_name": ename,
                        "anchor_provider": aprob,
                        "anchor_key": akey,
                        "current_opta_key": opta_key,
                        "reep_opta_key": reep_opta,
                        "reep_id": rid,
                        "anchor_quarantined": True,
                    })
                continue

            tier_bucket = precision[et][tier]
            if err == "cardinality_skip":
                tier_bucket["reep_cardinality_skip_count"] += 1
                prov_bucket["reep_cardinality_skip_count"] += 1
                continue
            if err is not None or reep_opta is None:
                tier_bucket["reep_missing_count"] += 1
                prov_bucket["reep_missing_count"] += 1
                continue

            tier_bucket["checked"] += 1
            prov_bucket["checked"] += 1
            if reep_opta == opta_key:
                tier_bucket["reep_agrees_count"] += 1
                prov_bucket["reep_agrees_count"] += 1
            else:
                tier_bucket["reep_disagrees_count"] += 1
                prov_bucket["reep_disagrees_count"] += 1
                if len(sample_disagreements) < 50:
                    sample_disagreements.append({
                        "entity_type": et,
                        "entity_id": eid,
                        "entity_name": ename,
                        "anchor_provider": aprob,
                        "anchor_key": akey,
                        "current_opta_key": opta_key,
                        "reep_opta_key": reep_opta,
                        "reep_id": rid,
                        "anchor_quarantined": False,
                    })

        for bucket in (precision[et]["tier0a"], precision[et]["tier0b"], *precision[et]["by_provider"].values()):
            chk = bucket["checked"]
            bucket["precision_pct"] = round(100.0 * bucket["reep_agrees_count"] / chk, 3) if chk > 0 else None

    return precision, sample_disagreements


def run_reep_audit(
    conn,
    reep_index: ReepIndex,
    *,
    bio_map: dict[str, dict] | None = None,
) -> dict:
    """Phase 1A read-only live precision & incremental funnel audit strictly under SET TRANSACTION READ ONLY (PN-59).

    NEVER calls apply_resolved_reviews() and NEVER mutates any table.
    """
    t0 = time.monotonic()
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")

        precision, sample_disagreements = _audit_existing_dual_linked_precision(conn, reep_index)

        # Forward Teams proposal dry-run (all unclaimed active Vega teams)
        used_tids = {
            r[0]
            for r in conn.execute(
                """SELECT coalesce(t.merged_into, p.entity_id)
                   FROM core.provider_ids p
                   LEFT JOIN core.teams t ON t.id = p.entity_id
                   WHERE p.entity_type = 'team' AND p.provider = 'opta' AND p.is_current"""
            )
        }
        vega_teams: dict[int, dict] = {}
        for tid, tname, tcountry, tnat in conn.execute(
            "SELECT id, name, country_code, coalesce(is_national, false) FROM core.teams WHERE merged_into IS NULL"
        ):
            vega_teams[tid] = {"name": tname, "country": tcountry, "is_national": tnat, "all_names": {tname}}
        for tid, ename in conn.execute("SELECT entity_id, name FROM core.entity_names WHERE entity_type = 'team'"):
            if tid in vega_teams and ename:
                vega_teams[tid]["all_names"].add(ename)
        pitch_bound = {
            r[0]
            for r in conn.execute(
                """SELECT coalesce(t.merged_into, p.entity_id)
                   FROM core.provider_ids p
                   LEFT JOIN core.teams t ON t.id = p.entity_id
                   WHERE p.entity_type = 'team' AND p.provider = 'pitchapi' AND p.is_current"""
            )
        }
        team_props = propose_forward_teams(
            conn, reep_index, [], {}, vega_teams, pitch_bound, used_tids,
            lambda *a, **kw: Counter(), lambda *a, **kw: False,
            only_batch_keys=False,
        )

        # Forward Players proposal dry-run
        used_pids = {
            r[0]
            for r in conn.execute(
                """SELECT coalesce(p.merged_into, pi.entity_id)
                   FROM core.provider_ids pi
                   LEFT JOIN core.players p ON p.id = pi.entity_id
                   WHERE pi.entity_type = 'player' AND pi.provider = 'opta' AND pi.is_current"""
            )
        }
        vega_players: dict[int, tuple[str | None, date | None, str | None, int | None]] = {
            r[0]: (r[1], r[2], r[3], r[4])
            for r in conn.execute(
                "SELECT id, name, birth_date, country_code, height_cm FROM core.players WHERE merged_into IS NULL"
            )
        }
        player_props = propose_forward_players(
            conn, reep_index, None, bio_map or {}, vega_players, used_pids,
            only_batch_keys=False,
        )

        # Reverse TM & Stub-merge preview (read-only!)
        rev_preview = _preview_reverse_transfermarkt(conn, reep_index)
        stub_preview = _find_stub_merge_candidates(conn, reep_index)

    vetoes = Counter()
    vetoes.update(team_props.veto_counts)
    vetoes.update(player_props.veto_counts)
    vetoes.update(rev_preview["vetoes"])

    return {
        "mode": "reep-audit",
        "read_only": True,
        "release": {
            "stamp": reep_index.stamp,
            "sha256": reep_index.release_sha256,
            "verified_pin": reep_index.verified_pin,
            "latest_mode": reep_index.latest_mode,
            "redirects": reep_index.redirect_stats,
        },
        "precision": precision,
        "sample_disagreements": sample_disagreements,
        "funnel": {
            "team": {"forward": team_props.funnel, "reverse_tm": rev_preview["team_funnel"]},
            "player": {"forward": player_props.funnel, "reverse_tm": rev_preview["player_funnel"]},
        },
        "vetoes": dict(sorted(vetoes.items())),
        "discrepancies": player_props.discrepancies[:50],
        "reverse_tm": {
            "clubs_to_queue": len(rev_preview["clubs_to_queue"]),
            "players_to_queue": len(rev_preview["players_to_queue"]),
            "clubs_ready_to_promote": len(rev_preview["clubs_to_promote"]),
            "players_ready_to_promote": len(rev_preview["players_to_promote"]),
        },
        "stub_merge_candidates": len(stub_preview),
        "resource": {
            "peak_rss_mib": _rss_mib(),
            "elapsed_seconds": round(time.monotonic() - t0, 3),
        },
    }


# ---------------------------------------------------------------------------
# Phase 2 Staged Reverse Transfermarkt & UEFA/FIFA Stub Merge Reviews (PN-61)
# ---------------------------------------------------------------------------

def _preview_reverse_transfermarkt(conn, reep_index: ReepIndex) -> dict:
    """Pure read-only planner for Phase 2 staged reverse TM queueing & post-fetch promotion (PN-61).

    Strictly excludes national teams, PN-55 archive/cup teams, quarantined/conflicted entities,
    retired TM keys, and Reep-created Opta anchors (zero circular self-corroboration!).
    Reverse Wikidata is explicitly DROPPED.
    """
    from .ownership import _names_match_strict
    from .reconcile import _names_compatible

    vetoes: Counter = Counter()
    _, pn55_teams = load_pn55_protected_matches_and_teams(conn)
    team_guard = _load_entity_guard_state(conn, "team")
    player_guard = _load_entity_guard_state(conn, "player")

    existing_tm_team_keys = {
        r[0]: (r[1], bool(r[2]))
        for r in conn.execute(
            "SELECT provider_key, entity_id, is_current FROM core.provider_ids WHERE entity_type='team' AND provider='transfermarkt'"
        )
    }
    existing_tm_player_keys = {
        r[0]: (r[1], bool(r[2]))
        for r in conn.execute(
            "SELECT provider_key, entity_id, is_current FROM core.provider_ids WHERE entity_type='player' AND provider='transfermarkt'"
        )
    }
    fetched_clubs = {
        r[0]: (r[1], r[2], r[3])
        for r in conn.execute(
            "SELECT provider_key, name, country_key, is_national FROM core.provider_clubs WHERE provider = 'transfermarkt'"
        )
    }
    fetched_players = {
        r[0]: (r[1], r[2])
        for r in conn.execute(
            "SELECT provider_key, name, birth_date FROM core.provider_players WHERE provider = 'transfermarkt'"
        )
    }
    queued_clubs = {
        r[0]
        for r in conn.execute("SELECT provider_key FROM ops.transfermarkt_reads WHERE kind = 'club'")
    }
    queued_profiles = {
        r[0]
        for r in conn.execute("SELECT provider_key FROM ops.transfermarkt_reads WHERE kind = 'profile'")
    }

    # Team extra names, competition names (for gender parity), and known TM country_key -> ISO3 mapping
    team_names: dict[int, set[str]] = defaultdict(set)
    for eid, nm in conn.execute("SELECT entity_id, name FROM core.entity_names WHERE entity_type='team'"):
        if nm:
            team_names[eid].add(nm)
    team_comps: dict[int, set[str]] = defaultdict(set)
    for tid_c, cname in conn.execute(
        """SELECT DISTINCT coalesce(t.merged_into, ts.team_id), c.name
           FROM core.team_seasons ts
           JOIN core.competition_seasons cs ON cs.id = ts.competition_season_id
           JOIN core.competitions c ON c.id = cs.competition_id
           LEFT JOIN core.teams t ON t.id = ts.team_id
           UNION
           SELECT DISTINCT coalesce(t.merged_into, m.home_team_id), c.name
           FROM core.matches m
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
           JOIN core.competitions c ON c.id = cs.competition_id
           LEFT JOIN core.teams t ON t.id = m.home_team_id
           UNION
           SELECT DISTINCT coalesce(t.merged_into, m.away_team_id), c.name
           FROM core.matches m
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
           JOIN core.competitions c ON c.id = cs.competition_id
           LEFT JOIN core.teams t ON t.id = m.away_team_id"""
    ):
        if tid_c and cname:
            team_comps[tid_c].add(cname)

    tm_country_to_iso: dict[str, set[str]] = defaultdict(set)
    for ckey, iso3 in conn.execute(
        """SELECT pc.country_key, t.country_code
           FROM core.provider_clubs pc
           JOIN core.provider_ids pi
             ON pi.entity_type = 'team' AND pi.provider = 'transfermarkt' AND pi.provider_key = pc.provider_key AND pi.is_current
           JOIN core.teams t ON t.id = pi.entity_id AND t.merged_into IS NULL AND coalesce(t.is_national, false) = false
           WHERE pc.provider = 'transfermarkt' AND pc.country_key IS NOT NULL AND t.country_code IS NOT NULL"""
    ):
        if ckey and iso3:
            tm_country_to_iso[ckey].add(iso3)

    # --- Clubs (non-national, non-archive, Opta-native) ---
    club_rows = conn.execute(
        """SELECT t.id, t.name, t.country_code, coalesce(t.is_national, false), po.provider_key
           FROM core.teams t
           JOIN core.provider_ids po
             ON po.entity_type = 'team' AND po.entity_id = t.id AND po.provider = 'opta' AND po.is_current
           WHERE t.merged_into IS NULL
             AND NOT EXISTS (
               SELECT 1 FROM core.provider_ids pt
               WHERE pt.entity_type = 'team' AND pt.entity_id = t.id AND pt.provider = 'transfermarkt' AND pt.is_current
             )
           ORDER BY t.id"""
    ).fetchall()

    clubs_to_queue: list[tuple[str, int, str, str]] = []     # (tm_key, tid, opta_key, reep_id)
    clubs_to_promote: list[tuple[str, int, str, str, str]] = []  # (tm_key, tid, opta_key, reep_id, name)
    club_eligible = 0
    club_bijection = 0
    seen_tm_clubs: set[str] = set()

    for tid, tname, tcountry, is_nat, opta_key in club_rows:
        if is_nat:
            vetoes["gender_or_age_band_veto"] += 1
            continue
        if tid in pn55_teams:
            vetoes["archive_boundary_skip"] += 1
            continue
        if ("opta", opta_key) in team_guard.reep_created_keys:
            vetoes["circular_reep_anchor_skip"] += 1
            continue
        if tid in team_guard.blocked_entity_ids:
            vetoes["quarantined_or_conflicted_entity"] += 1
            continue
        club_eligible += 1
        rid, tm_key, err = reep_index.resolve_1to1_detailed("team", "opta", opta_key, "transfermarkt")
        if err is not None or rid is None or tm_key is None:
            if err == "cardinality_skip":
                vetoes["cardinality_skip"] += 1
            continue
        if tm_key in existing_tm_team_keys or tm_key in seen_tm_clubs:
            vetoes["ownership_discrepancy"] += 1
            continue
        if ("transfermarkt", tm_key) in team_guard.conflicted_keys or ("transfermarkt", tm_key) in team_guard.quarantined_keys:
            vetoes["quarantined_or_conflicted_entity"] += 1
            continue
        meta = reep_index.entity_meta(rid)
        v_all = team_names.get(tid, set()) | ({tname} if tname else set())
        v_gender = infer_gender_signal(v_all, team_comps.get(tid, set()))
        if meta is not None:
            if not countries_compatible(meta.country, tcountry):
                vetoes["gender_or_age_band_veto"] += 1
                continue
            if meta.gender == "women" and v_gender != "women":
                vetoes["gender_or_age_band_veto"] += 1
                continue
            if meta.gender == "men" and v_gender == "women":
                vetoes["gender_or_age_band_veto"] += 1
                continue
        club_bijection += 1
        seen_tm_clubs.add(tm_key)

        if tm_key in fetched_clubs:
            pc_name, pc_cc, pc_nat = fetched_clubs[tm_key]
            if pc_nat is True:
                vetoes["gender_or_age_band_veto"] += 1
                continue
            if pc_cc and tcountry:
                norm_pc_cc = normalize_country_code(pc_cc) if pc_cc.isalpha() else None
                if norm_pc_cc and not countries_compatible(norm_pc_cc, tcountry):
                    vetoes["gender_or_age_band_veto"] += 1
                    continue
                mapped_isos = tm_country_to_iso.get(pc_cc)
                if mapped_isos and len(mapped_isos) == 1 and not any(countries_compatible(m_cc, tcountry) for m_cc in mapped_isos):
                    vetoes["gender_or_age_band_veto"] += 1
                    continue
            if pc_name and v_all:
                if extract_team_age_band(pc_name) != team_age_band_from_names(v_all):
                    vetoes["gender_or_age_band_veto"] += 1
                    continue
                if not any(_names_compatible(pc_name, vn) for vn in v_all):
                    vetoes["name_conflict"] += 1
                    continue
            elif not pc_name:
                vetoes["name_conflict"] += 1
                continue
            clubs_to_promote.append((tm_key, tid, opta_key, rid, tname or pc_name or tm_key))
        elif tm_key not in queued_clubs:
            clubs_to_queue.append((tm_key, tid, opta_key, rid))

    # --- Players (Opta-native) ---
    player_rows = conn.execute(
        """SELECT p.id, p.name, p.birth_date, po.provider_key
           FROM core.players p
           JOIN core.provider_ids po
             ON po.entity_type = 'player' AND po.entity_id = p.id AND po.provider = 'opta' AND po.is_current
           WHERE p.merged_into IS NULL
             AND NOT EXISTS (
               SELECT 1 FROM core.provider_ids pt
               WHERE pt.entity_type = 'player' AND pt.entity_id = p.id AND pt.provider = 'transfermarkt' AND pt.is_current
             )
           ORDER BY p.id"""
    ).fetchall()

    player_extra_names: dict[int, list[str]] = defaultdict(list)
    player_comps: dict[int, set[str]] = defaultdict(set)
    cand_rev_pids = [r[0] for r in player_rows]
    if cand_rev_pids:
        for eid, nm in conn.execute(
            "SELECT entity_id, name FROM core.entity_names WHERE entity_type='player' AND entity_id = ANY(%s)",
            (cand_rev_pids,),
        ):
            if nm:
                player_extra_names[eid].append(nm)
        for pid_c, cname in conn.execute(
            """SELECT DISTINCT lp.player_id, c.name
               FROM core.lineup_players lp
               JOIN core.matches m ON m.id = lp.match_id AND m.season_id = lp.season_id
               JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
               JOIN core.competitions c ON c.id = cs.competition_id
               WHERE lp.player_id = ANY(%s)""",
            (cand_rev_pids,),
        ):
            if cname:
                player_comps[pid_c].add(cname)

    players_to_queue: list[tuple[str, int, str, str]] = []
    players_to_promote: list[tuple[str, int, str, str, str]] = []
    player_eligible = 0
    player_bijection = 0
    seen_tm_players: set[str] = set()

    for pid, pname, pdob, opta_key in player_rows:
        if ("opta", opta_key) in player_guard.reep_created_keys:
            vetoes["circular_reep_anchor_skip"] += 1
            continue
        if pid in player_guard.blocked_entity_ids:
            vetoes["quarantined_or_conflicted_entity"] += 1
            continue
        player_eligible += 1
        rid, tm_key, err = reep_index.resolve_1to1_detailed("player", "opta", opta_key, "transfermarkt")
        if err is not None or rid is None or tm_key is None:
            if err == "cardinality_skip":
                vetoes["cardinality_skip"] += 1
            continue
        if tm_key in existing_tm_player_keys or tm_key in seen_tm_players:
            vetoes["ownership_discrepancy"] += 1
            continue
        if ("transfermarkt", tm_key) in player_guard.conflicted_keys or ("transfermarkt", tm_key) in player_guard.quarantined_keys:
            vetoes["quarantined_or_conflicted_entity"] += 1
            continue
        meta_p = reep_index.entity_meta(rid)
        p_all_names = [n for n in (pname, *player_extra_names.get(pid, ())) if n]
        p_gender = infer_gender_signal(p_all_names, player_comps.get(pid, set()))
        if meta_p is not None:
            if meta_p.gender == "women" and p_gender == "men":
                vetoes["gender_or_age_band_veto"] += 1
                continue
            if meta_p.gender == "men" and p_gender == "women":
                vetoes["gender_or_age_band_veto"] += 1
                continue
        player_bijection += 1
        seen_tm_players.add(tm_key)

        if tm_key in fetched_players:
            pp_name, pp_dob = fetched_players[tm_key]
            # Strict post-fetch promotion: exact 0d DOB match + _names_match_strict + no full-name contradiction!
            if pdob is None or pp_dob is None or pdob != pp_dob:
                vetoes["dob_conflict"] += 1
                continue
            if not p_all_names or not pp_name:
                vetoes["name_conflict"] += 1
                continue
            if any(_player_full_names_contradict(pp_name, vn) for vn in p_all_names) or not any(_names_match_strict(pp_name, vn) for vn in p_all_names):
                vetoes["name_conflict"] += 1
                continue
            if is_placeholder_dob(pdob) and not any(_is_strong_full_player_name_pair(pp_name, vn) for vn in p_all_names):
                vetoes["dob_conflict"] += 1
                continue
            players_to_promote.append((tm_key, pid, opta_key, rid, pname or pp_name))
        elif tm_key not in queued_profiles:
            players_to_queue.append((tm_key, pid, opta_key, rid))

    return {
        "clubs_to_queue": clubs_to_queue,
        "clubs_to_promote": clubs_to_promote,
        "players_to_queue": players_to_queue,
        "players_to_promote": players_to_promote,
        "vetoes": vetoes,
        "team_funnel": {
            "vega_anchor_eligible": club_eligible,
            "passes_global_bijection": club_bijection,
            "ready_to_queue": len(clubs_to_queue),
            "ready_to_promote": len(clubs_to_promote),
        },
        "player_funnel": {
            "vega_anchor_eligible": player_eligible,
            "passes_global_bijection": player_bijection,
            "ready_to_queue": len(players_to_queue),
            "ready_to_promote": len(players_to_promote),
        },
    }


def stage_reverse_transfermarkt_reads(
    conn,
    reep_index: ReepIndex,
    *,
    max_players: int = 2000,
    max_clubs: int = 200,
    now: datetime | None = None,
) -> dict:
    """Queue daily-capped priority-9 'profile' and 'club' reads in ops.transfermarkt_reads (NEVER writes core.provider_ids!)."""
    ts = now or datetime.now(timezone.utc)
    plan = _preview_reverse_transfermarkt(conn, reep_index)

    # Enforce true per-day cap across repeated same-day invocations INCLUDING reads completed today (P1-5)
    already_clubs = int(
        conn.execute(
            """SELECT count(*) FROM ops.transfermarkt_reads
               WHERE kind = 'club' AND priority = 9
                 AND (
                   (read_at IS NULL AND next_due_at >= date_trunc('day', %s::timestamptz))
                   OR read_at >= date_trunc('day', %s::timestamptz)
                 )""",
            (ts, ts),
        ).fetchone()[0]
    )
    already_players = int(
        conn.execute(
            """SELECT count(*) FROM ops.transfermarkt_reads
               WHERE kind = 'profile' AND priority = 9
                 AND (
                   (read_at IS NULL AND next_due_at >= date_trunc('day', %s::timestamptz))
                   OR read_at >= date_trunc('day', %s::timestamptz)
                 )""",
            (ts, ts),
        ).fetchone()[0]
    )
    rem_clubs = max(0, int(max_clubs) - already_clubs)
    rem_players = max(0, int(max_players) - already_players)
    clubs_slice = plan["clubs_to_queue"][:rem_clubs]
    players_slice = plan["players_to_queue"][:rem_players]

    clubs_queued = 0
    players_queued = 0
    with conn.transaction():
        if clubs_slice:
            res = conn.execute(
                """INSERT INTO ops.transfermarkt_reads(kind, provider_key, priority, next_due_at)
                   SELECT 'club', k, 9::smallint, %s::timestamptz
                   FROM unnest(%s::text[]) AS k
                   ON CONFLICT (kind, provider_key) DO NOTHING""",
                (ts, [c[0] for c in clubs_slice]),
            )
            clubs_queued = int(res.rowcount or 0)
        if players_slice:
            res = conn.execute(
                """INSERT INTO ops.transfermarkt_reads(kind, provider_key, priority, next_due_at)
                   SELECT 'profile', k, 9::smallint, %s::timestamptz
                   FROM unnest(%s::text[]) AS k
                   ON CONFLICT (kind, provider_key) DO NOTHING""",
                (ts, [p[0] for p in players_slice]),
            )
            players_queued = int(res.rowcount or 0)

    return {
        "clubs_queued": clubs_queued,
        "players_queued": players_queued,
        "clubs_eligible": len(plan["clubs_to_queue"]),
        "players_eligible": len(plan["players_to_queue"]),
        "vetoes": dict(plan["vetoes"]),
    }


def promote_staged_reverse_transfermarkt(
    conn,
    reep_index: ReepIndex,
    *,
    dry_run: bool = False,
) -> dict:
    """Promote post-fetch verified Transfermarkt clubs & players into core.provider_ids atomically (PN-61)."""
    plan = _preview_reverse_transfermarkt(conn, reep_index)
    if dry_run:
        return {
            "dry_run": True,
            "clubs_promoted": 0,
            "players_promoted": 0,
            "clubs_ready": len(plan["clubs_to_promote"]),
            "players_ready": len(plan["players_to_promote"]),
            "vetoes": dict(plan["vetoes"]),
        }

    clubs_promoted = 0
    players_promoted = 0
    skipped = 0
    for tm_key, tid, opta_key, rid, tname in plan["clubs_to_promote"]:
        res = claim_reep_link(
            conn,
            entity_type="team",
            target_provider="transfermarkt",
            target_key=tm_key,
            entity_id=tid,
            reep_id=rid,
            release_stamp=reep_index.stamp,
            release_sha256=reep_index.release_sha256,
            direction="reverse",
            anchor_tier="tier0a",
            anchor_provider="opta",
            anchor_key=opta_key,
            entity_name=tname,
            check_pn55_team=True,
        )
        if res.claimed:
            clubs_promoted += 1
        else:
            skipped += 1

    for tm_key, pid, opta_key, rid, pname in plan["players_to_promote"]:
        res = claim_reep_link(
            conn,
            entity_type="player",
            target_provider="transfermarkt",
            target_key=tm_key,
            entity_id=pid,
            reep_id=rid,
            release_stamp=reep_index.stamp,
            release_sha256=reep_index.release_sha256,
            direction="reverse",
            anchor_tier="tier0a",
            anchor_provider="opta",
            anchor_key=opta_key,
            entity_name=pname,
        )
        if res.claimed:
            players_promoted += 1
        else:
            skipped += 1

    return {
        "dry_run": False,
        "clubs_promoted": clubs_promoted,
        "players_promoted": players_promoted,
        "skipped": skipped,
        "vetoes": dict(plan["vetoes"]),
    }


def _find_stub_merge_candidates(conn, reep_index: ReepIndex) -> list[tuple[str, str, str, int, int, str]]:
    """Find UEFA/FIFA-only stubs whose Reep ID maps to an active PitchAPI/Opta team (never inserts uefa/fifa onto Opta team!)."""
    _, pn55_teams = load_pn55_protected_matches_and_teams(conn)
    team_guard = _load_entity_guard_state(conn, "team")

    team_comps: dict[int, set[str]] = defaultdict(set)
    for tid_c, cname in conn.execute(
        """SELECT DISTINCT coalesce(t.merged_into, ts.team_id), c.name
           FROM core.team_seasons ts
           JOIN core.competition_seasons cs ON cs.id = ts.competition_season_id
           JOIN core.competitions c ON c.id = cs.competition_id
           LEFT JOIN core.teams t ON t.id = ts.team_id"""
    ):
        if tid_c and cname:
            team_comps[tid_c].add(cname)

    # Active Opta teams: opta_key -> (tid, is_national, name)
    opta_teams: dict[str, tuple[int, bool, str]] = {}
    for pk, tid, is_nat, tname in conn.execute(
        """SELECT pi.provider_key, t.id, coalesce(t.is_national, false), t.name
           FROM core.provider_ids pi
           JOIN core.teams t ON t.id = pi.entity_id AND t.merged_into IS NULL
           WHERE pi.entity_type = 'team' AND pi.provider = 'opta' AND pi.is_current"""
    ):
        opta_teams[pk] = (tid, bool(is_nat), tname or "")

    # UEFA/FIFA-only stubs (no pitchapi, no opta)
    stub_rows = conn.execute(
        """SELECT pi.provider::text, pi.provider_key, t.id, t.name, coalesce(t.is_national, false)
           FROM core.provider_ids pi
           JOIN core.teams t ON t.id = pi.entity_id AND t.merged_into IS NULL
           WHERE pi.entity_type = 'team' AND pi.provider IN ('uefa', 'fifa') AND pi.is_current
             AND NOT EXISTS (
               SELECT 1 FROM core.provider_ids o
               WHERE o.entity_type = 'team' AND o.entity_id = t.id
                 AND o.provider IN ('pitchapi', 'opta') AND o.is_current
             )
           ORDER BY t.id"""
    ).fetchall()

    out: list[tuple[str, str, str, int, int, str]] = []
    for prov, pkey, stub_tid, stub_name, stub_nat in stub_rows:
        if stub_tid in pn55_teams or stub_tid in team_guard.blocked_entity_ids:
            continue
        if prov == "uefa" and stub_nat:
            continue
        if prov == "fifa" and not stub_nat:
            continue
        s_band = extract_team_age_band(stub_name)
        s_gender = infer_gender_signal([stub_name], team_comps.get(stub_tid, set()))
        if s_gender == "women":
            continue
        if prov == "fifa" and s_band != "senior":
            continue
        rid, opta_key, err = reep_index.resolve_1to1_detailed("team", prov, pkey, "opta")
        if err is not None or rid is None or opta_key is None:
            continue
        target = opta_teams.get(opta_key)
        if not target:
            continue
        target_tid, target_nat, target_name = target
        if target_tid == stub_tid or target_tid in pn55_teams or target_tid in team_guard.blocked_entity_ids or target_nat != stub_nat:
            continue
        if extract_team_age_band(target_name) != s_band:
            continue
        if infer_gender_signal([target_name], team_comps.get(target_tid, set())) == "women":
            continue
        # Ensure target does not already hold this provider
        has_prov = conn.execute(
            "SELECT 1 FROM core.provider_ids WHERE entity_type='team' AND provider=%s AND entity_id=%s AND is_current",
            (prov, target_tid),
        ).fetchone()
        if has_prov:
            continue
        out.append((prov, pkey, stub_name or pkey, stub_tid, target_tid, rid))
    return out


def generate_stub_merge_reviews(conn, reep_index: ReepIndex, *, dry_run: bool = False) -> dict:
    """Emit REEP_STUB_MERGE_CANDIDATE reviews for UEFA/FIFA stubs matching active PitchAPI/Opta teams (PN-61)."""
    from .reconcile import record_review

    cands = _find_stub_merge_candidates(conn, reep_index)
    if dry_run:
        return {"dry_run": True, "candidates_found": len(cands), "reviews_recorded": 0}
    recorded = 0
    with conn.transaction():
        for prov, pkey, stub_name, stub_tid, target_tid, rid in cands:
            record_review(
                conn,
                "team",
                prov,
                pkey,
                stub_name,
                sorted([stub_tid, target_tid]),
                "REEP_STUB_MERGE_CANDIDATE",
                context=f"reep_id={rid};stub_team_id={stub_tid};target_team_id={target_tid}",
            )
            recorded += 1
    return {"dry_run": False, "candidates_found": len(cands), "reviews_recorded": recorded}


def run_reep_bridge(
    conn,
    reep_index: ReepIndex,
    *,
    release_files: ReepReleaseFiles | None = None,
    dry_run: bool = False,
    reverse_tm: bool = True,
    max_tm_players: int = 2000,
    max_tm_clubs: int = 200,
) -> dict:
    """Standalone --mode reep-bridge entry point sharing the vega_v2_panna_sync advisory lock (PN-59/PN-60)."""
    if dry_run:
        audit = run_reep_audit(conn, reep_index)
        audit["mode"] = "reep-bridge"
        audit["dry_run"] = True
        audit["status"] = "ok"
        return audit

    got_lock = bool(
        conn.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0]
    )
    if not got_lock:
        return {"status": "locked", "mode": "reep-bridge", "dry_run": False}

    try:
        if release_files is not None:
            record_reep_attribution(conn, release_files)
        staged = (
            stage_reverse_transfermarkt_reads(conn, reep_index, max_players=max_tm_players, max_clubs=max_tm_clubs)
            if reverse_tm
            else {"clubs_queued": 0, "players_queued": 0}
        )
        promoted = (
            promote_staged_reverse_transfermarkt(conn, reep_index, dry_run=False)
            if reverse_tm
            else {"clubs_promoted": 0, "players_promoted": 0}
        )
        stubs = generate_stub_merge_reviews(conn, reep_index, dry_run=False)
        return {
            "status": "ok",
            "mode": "reep-bridge",
            "dry_run": False,
            "release": {"stamp": reep_index.stamp, "sha256": reep_index.release_sha256},
            "reverse_tm_staged": staged,
            "reverse_tm_promoted": promoted,
            "stub_merge_reviews": stubs,
            "peak_rss_mib": _rss_mib(),
        }
    finally:
        if not conn.closed:
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")
            except Exception:
                pass
