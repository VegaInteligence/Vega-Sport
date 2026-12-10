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
import threading
import time
from urllib.parse import urljoin, urlparse
import urllib.request

import psycopg
from psycopg import sql
import pyarrow.parquet as pq

from ..open_matchday_restore import IDS as _OMD_PROTECTED_IDS
from ..sources import normalize
from .catalog import normalize_country_code

# ---------------------------------------------------------------------------
# Pinned Supply Chain & Attribution Constants (PN-60, PN-62, F16, F18)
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
PARQUET_LATEST_BATCH_SIZE = 4_096

# Strict redirect destination & release-key validation (F18)
REEP_ALLOWED_REDIRECT_HOSTS: frozenset[str] = frozenset({
    "data.reep.football",
    "reep.football",
})
REEP_MAX_REDIRECTS = 5
_RE_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_RE_SAFE_REL_KEY = re.compile(r"^[A-Za-z0-9._/-]{1,512}$")
_RE_STATUS_REASON = re.compile(r"^[a-z_]{1,40}$")

# Hard compressed download ceilings (<= 1 GiB scratch budget on ARM64 Fargate, F18)
REEP_MAX_FILE_BYTES: dict[str, int] = {
    "redirects.parquet": 64 * 1024 * 1024,
    "overlay_links.parquet": 128 * 1024 * 1024,
    "entities.parquet": 512 * 1024 * 1024,
    "bridges.parquet": 768 * 1024 * 1024,
}
REEP_MAX_TOTAL_DOWNLOAD_BYTES = 1024 * 1024 * 1024  # 1 GiB total across all 4 files

# Hard decoded Arrow memory & row ceilings (Parquet bomb protection, especially --latest, F18)
REEP_MAX_BATCH_DECODED_BYTES = 128 * 1024 * 1024  # 128 MiB per Arrow batch
REEP_MAX_DECODED_BYTES: dict[str, int] = {
    "redirects.parquet": 256 * 1024 * 1024,
    "overlay_links.parquet": 512 * 1024 * 1024,
    "entities.parquet": 2 * 1024 * 1024 * 1024,
    "bridges.parquet": 4 * 1024 * 1024 * 1024,
}
REEP_LATEST_MAX_DECODED_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB aggregate ceiling on unpinned --latest
REEP_MAX_PARQUET_ROWS: dict[str, int] = {
    "redirects.parquet": 5_000_000,
    "overlay_links.parquet": 10_000_000,
    "entities.parquet": 25_000_000,
    "bridges.parquet": 100_000_000,
}

# Process-local load status & single-entry index cache (P1-9, F16)
_REEP_LOAD_LOCK = threading.Lock()
_LAST_REEP_LOAD_STATE: dict[str, object] = {"status": "idle", "stamp": None, "error": None}

_REEP_INDEX_CACHE_LOCK = threading.Lock()
_REEP_INDEX_CACHE: dict[str, object] | None = None
_REEP_INDEX_CACHE_STATS: dict[str, int] = {"hits": 0, "delta_hits": 0, "misses": 0}


def reset_last_reep_load_state() -> None:
    """Reset the last Reep load-status tracker before a CLI sync invocation (F16)."""
    with _REEP_LOAD_LOCK:
        _LAST_REEP_LOAD_STATE.update(status="idle", stamp=None, error=None)


def _record_reep_load_state(status: str, *, stamp: str | None = None, error: str | None = None) -> None:
    with _REEP_LOAD_LOCK:
        _LAST_REEP_LOAD_STATE.update(status=status, stamp=stamp, error=error)


def get_last_reep_load_state() -> dict[str, object]:
    """Return a copy of the latest Reep load/build status ('idle' | 'ok' | 'degraded') (F16)."""
    with _REEP_LOAD_LOCK:
        return dict(_LAST_REEP_LOAD_STATE)


def clear_reep_index_cache() -> None:
    """Evict the single-entry cached ReepIndex (frees memory & resets cache stats, P1-9)."""
    global _REEP_INDEX_CACHE
    with _REEP_INDEX_CACHE_LOCK:
        _REEP_INDEX_CACHE = None
        _REEP_INDEX_CACHE_STATS.update(hits=0, delta_hits=0, misses=0)


def get_reep_index_cache_stats() -> dict[str, int]:
    """Return single-entry ReepIndex cache hit/delta/miss counters (P1-9)."""
    with _REEP_INDEX_CACHE_LOCK:
        return dict(_REEP_INDEX_CACHE_STATS)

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

# Complete ISO-3166-1 alpha-2 / alpha-3 <-> FIFA / Vega country code canonicalization (P1-6, P2-7 / R2-P2-2)
_ISO2_TO_FIFA: dict[str, str] = {
    "AD": "AND", "AE": "UAE", "AF": "AFG", "AG": "ATG", "AI": "AIA", "AL": "ALB",
    "AM": "ARM", "AO": "ANG", "AQ": "ATA", "AR": "ARG", "AS": "ASA", "AT": "AUT",
    "AU": "AUS", "AW": "ARU", "AX": "ALA", "AZ": "AZE", "BA": "BIH", "BB": "BRB",
    "BD": "BAN", "BE": "BEL", "BF": "BFA", "BG": "BUL", "BH": "BHR", "BI": "BDI",
    "BJ": "BEN", "BL": "BLM", "BM": "BER", "BN": "BRU", "BO": "BOL", "BQ": "BES",
    "BR": "BRA", "BS": "BAH", "BT": "BHU", "BV": "BVT", "BW": "BOT", "BY": "BLR",
    "BZ": "BLZ", "CA": "CAN", "CC": "CCK", "CD": "COD", "CF": "CTA", "CG": "CGO",
    "CH": "SUI", "CI": "CIV", "CK": "COK", "CL": "CHI", "CM": "CMR", "CN": "CHN",
    "CO": "COL", "CR": "CRC", "CU": "CUB", "CV": "CPV", "CW": "CUW", "CX": "CXR",
    "CY": "CYP", "CZ": "CZE", "DE": "GER", "DJ": "DJI", "DK": "DEN", "DM": "DMA",
    "DO": "DOM", "DZ": "ALG", "EC": "ECU", "EE": "EST", "EG": "EGY", "EH": "ESH",
    "ER": "ERI", "ES": "ESP", "ET": "ETH", "FI": "FIN", "FJ": "FIJ", "FK": "FLK",
    "FM": "FSM", "FO": "FRO", "FR": "FRA", "GA": "GAB", "GB": "GBR", "GD": "GRN",
    "GE": "GEO", "GF": "GUF", "GG": "GGY", "GH": "GHA", "GI": "GIB", "GL": "GRL",
    "GM": "GAM", "GN": "GUI", "GP": "GLP", "GQ": "EQG", "GR": "GRE", "GS": "SGS",
    "GT": "GUA", "GU": "GUM", "GW": "GNB", "GY": "GUY", "HK": "HKG", "HM": "HMD",
    "HN": "HON", "HR": "CRO", "HT": "HAI", "HU": "HUN", "ID": "IDN", "IE": "IRL",
    "IL": "ISR", "IM": "IMN", "IN": "IND", "IO": "IOT", "IQ": "IRQ", "IR": "IRN",
    "IS": "ISL", "IT": "ITA", "JE": "JEY", "JM": "JAM", "JO": "JOR", "JP": "JPN",
    "KE": "KEN", "KG": "KGZ", "KH": "CAM", "KI": "KIR", "KM": "COM", "KN": "SKN",
    "KP": "PRK", "KR": "KOR", "KW": "KUW", "KY": "CAY", "KZ": "KAZ", "LA": "LAO",
    "LB": "LBN", "LC": "LCA", "LI": "LIE", "LK": "SRI", "LR": "LBR", "LS": "LES",
    "LT": "LTU", "LU": "LUX", "LV": "LVA", "LY": "LBY", "MA": "MAR", "MC": "MCO",
    "MD": "MDA", "ME": "MNE", "MF": "MAF", "MG": "MAD", "MH": "MHL", "MK": "MKD",
    "ML": "MLI", "MM": "MYA", "MN": "MNG", "MO": "MAC", "MP": "MNP", "MQ": "MTQ",
    "MR": "MTN", "MS": "MSR", "MT": "MLT", "MU": "MRI", "MV": "MDV", "MW": "MWI",
    "MX": "MEX", "MY": "MAS", "MZ": "MOZ", "NA": "NAM", "NC": "NCL", "NE": "NIG",
    "NF": "NFK", "NG": "NGA", "NI": "NCA", "NL": "NED", "NO": "NOR", "NP": "NEP",
    "NR": "NRU", "NU": "NIU", "NZ": "NZL", "OM": "OMA", "PA": "PAN", "PE": "PER",
    "PF": "TAH", "PG": "PNG", "PH": "PHI", "PK": "PAK", "PL": "POL", "PM": "SPM",
    "PN": "PCN", "PR": "PUR", "PS": "PLE", "PT": "POR", "PW": "PLW", "PY": "PAR",
    "QA": "QAT", "RE": "REU", "RO": "ROU", "RS": "SRB", "RU": "RUS", "RW": "RWA",
    "SA": "KSA", "SB": "SOL", "SC": "SEY", "SD": "SDN", "SE": "SWE", "SG": "SIN",
    "SH": "SHN", "SI": "SLO", "SJ": "SJM", "SK": "SVK", "SL": "SLE", "SM": "SMR",
    "SN": "SEN", "SO": "SOM", "SR": "SUR", "SS": "SSD", "ST": "STP", "SV": "SLV",
    "SX": "SXM", "SY": "SYR", "SZ": "SWZ", "TC": "TCA", "TD": "CHA", "TF": "ATF",
    "TG": "TOG", "TH": "THA", "TJ": "TJK", "TK": "TKL", "TL": "TLS", "TM": "TKM",
    "TN": "TUN", "TO": "TGA", "TR": "TUR", "TT": "TRI", "TV": "TUV", "TW": "TPE",
    "TZ": "TAN", "UA": "UKR", "UG": "UGA", "UM": "UMI", "US": "USA", "UY": "URU",
    "UZ": "UZB", "VA": "VAT", "VC": "VIN", "VE": "VEN", "VG": "VGB", "VI": "VIR",
    "VN": "VIE", "VU": "VAN", "WF": "WLF", "WS": "SAM", "XK": "KOS", "YE": "YEM",
    "YT": "MYT", "ZA": "RSA", "ZM": "ZAM", "ZW": "ZIM",
}
_ISO_TO_FIFA: dict[str, str] = {
    "ABW": "ARU", "AGO": "ANG", "ARE": "UAE", "ASM": "ASA", "ATG": "ATG", "BAR": "BRB", "BFA": "BFA",
    "BGD": "BAN", "BGR": "BUL", "BHS": "BAH", "BMU": "BER", "BRB": "BRB", "BRN": "BRU", "BUR": "BFA",
    "BTN": "BHU", "BWA": "BOT", "CAF": "CTA", "CHE": "SUI", "CHL": "CHI", "COD": "COD",
    "COG": "CGO", "CRI": "CRC", "CYM": "CAY", "DEU": "GER", "DNK": "DEN", "DZA": "ALG", "ESA": "SLV",
    "FJI": "FIJ", "GIN": "GUI", "GMB": "GAM", "GNB": "GNB", "GNQ": "EQG", "GRC": "GRE",
    "GRD": "GRN", "GTM": "GUA", "HND": "HON", "HRV": "CRO", "HTI": "HAI", "IDN": "IDN", "INA": "IDN",
    "IRI": "IRN", "IRN": "IRN", "KHM": "CAM", "KNA": "SKN", "KVX": "KOS", "KWT": "KUW", "LAT": "LVA", "LBA": "LBY",
    "LBN": "LBN", "LBY": "LBY", "LIB": "LBN", "LKA": "SRI", "LSO": "LES", "LVA": "LVA", "MAW": "MWI",
    "MDG": "MAD", "MMR": "MYA", "MNG": "MNG", "MRT": "MTN", "MUS": "MRI", "MWI": "MWI", "MYS": "MAS",
    "NER": "NIG", "NGA": "NGA", "NGR": "NGA", "NIC": "NCA", "NLD": "NED", "NPL": "NEP", "OMN": "OMA",
    "PHL": "PHI", "PRI": "PUR", "PRT": "POR", "PRY": "PAR", "PSE": "PLE", "PYF": "TAH", "ROM": "ROU", "ROU": "ROU",
    "SAU": "KSA", "SDN": "SDN", "SGP": "SIN", "SLB": "SOL", "SLV": "SLV", "SUD": "SDN", "SVN": "SLO",
    "SWZ": "SWZ", "SYC": "SEY", "TCD": "CHA", "TGO": "TOG", "TON": "TGA", "TTO": "TRI", "TWN": "TPE",
    "TZA": "TAN", "URY": "URU", "VCT": "VIN", "VNM": "VIE", "VUT": "VAN", "WSM": "SAM", "XKX": "KOS",
    "ZAF": "RSA", "ZMB": "ZAM", "ZWE": "ZIM",
}
_UK_HOME_NATIONS = frozenset({"GBR", "ENG", "SCO", "WAL", "NIR"})
_UK_SUBDIV_TO_FIFA: dict[str, str] = {
    "GB-ENG": "ENG",
    "GB-SCT": "SCO",
    "GB-WLS": "WAL",
    "GB-NIR": "NIR",
}
_KNOWN_COUNTRY_CODES = frozenset(
    set(_ISO2_TO_FIFA.keys())
    | set(_ISO2_TO_FIFA.values())
    | set(_ISO_TO_FIFA.keys())
    | set(_ISO_TO_FIFA.values())
    | set(_UK_SUBDIV_TO_FIFA.keys())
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
    if raw in _UK_SUBDIV_TO_FIFA:
        return _UK_SUBDIV_TO_FIFA[raw]
    if len(raw) == 2:
        return _ISO2_TO_FIFA.get(raw)
    norm = normalize_country_code(raw)
    if not norm or norm not in _KNOWN_COUNTRY_CODES:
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
# Off-Transaction Supply-Chain Verification & Bounded Downloads (PN-60, F18)
# ---------------------------------------------------------------------------

def _validate_safe_rel_key(raw_key: str, *, field_name: str) -> str:
    """Validate a release.json / latest.json relative object key against URL injection & path traversal (F18)."""
    key = str(raw_key or "").strip()
    if (
        not key
        or "://" in key
        or "\\" in key
        or key.startswith("//")
        or "@" in key
        or "?" in key
        or "#" in key
        or not _RE_SAFE_REL_KEY.fullmatch(key)
    ):
        raise ReepIntegrityError(f"Unsafe Reep object key in {field_name}: {raw_key!r}")
    stripped = key.lstrip("/")
    if not stripped:
        raise ReepIntegrityError(f"Empty Reep object key in {field_name}")
    parts = stripped.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ReepIntegrityError(f"Path traversal or empty segment in {field_name}: {raw_key!r}")
    return stripped


class _ReepSafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Fail-closed HTTPS redirect handler restricted to same-host / allowlisted CDN hosts (F18)."""

    def __init__(self, *, allowed_hosts: set[str] | frozenset[str], max_redirects: int = REEP_MAX_REDIRECTS):
        super().__init__()
        self.allowed_hosts = frozenset(h.lower() for h in allowed_hosts if h)
        self.max_redirects = max(0, int(max_redirects))

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        count = int(getattr(req, "_reep_redirect_count", 0)) + 1
        if count > self.max_redirects:
            raise ReepIntegrityError(f"Too many Reep HTTP redirects ({count} > {self.max_redirects})")
        orig = urlparse(req.full_url)
        resolved = urljoin(req.full_url, str(newurl or ""))
        dest = urlparse(resolved)
        if dest.scheme.lower() != "https":
            raise ReepIntegrityError(f"Disallowed Reep redirect scheme: {dest.scheme!r} ({resolved})")
        dest_host = (dest.hostname or "").lower()
        if not dest_host or dest_host not in self.allowed_hosts:
            raise ReepIntegrityError(f"Disallowed Reep redirect host: {dest_host!r} ({resolved})")
        orig_port = orig.port or 443
        dest_port = dest.port or 443
        if dest_port != 443 and dest_port != orig_port:
            raise ReepIntegrityError(f"Disallowed Reep redirect port: {dest_port} ({resolved})")
        next_req = super().redirect_request(req, fp, code, msg, headers, resolved)
        if next_req is not None:
            next_req._reep_redirect_count = count  # type: ignore[attr-defined]
        return next_req


def _default_fetcher(url: str, timeout: float):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or not host:
        raise ReepIntegrityError(f"Refusing non-HTTPS Reep download URL: {url!r}")
    allowed = set(REEP_ALLOWED_REDIRECT_HOSTS) | {host}
    opener = urllib.request.build_opener(_ReepSafeRedirectHandler(allowed_hosts=allowed))
    req = urllib.request.Request(url, headers={"User-Agent": REEP_USER_AGENT})
    return opener.open(req, timeout=max(1.0, float(timeout)))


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
    """Verify pinned release.json BEFORE trusting per-file SHA-256 checksums and byte ceilings (PN-60, F18).

    Runs strictly outside any DB transaction. Never downloads when `reep_dir` is provided.
    """
    try:
        res = _verify_and_prepare_reep_dir_impl(
            reep_dir=reep_dir,
            scratch_dir=scratch_dir,
            expected_stamp=expected_stamp,
            expected_release_sha256=expected_release_sha256,
            latest=latest,
            base_url=base_url,
            min_free_bytes=min_free_bytes,
            deadline_seconds=deadline_seconds,
            fetcher=fetcher,
            max_retries=max_retries,
        )
        _record_reep_load_state("ok", stamp=res.stamp, error=None)
        return res
    except Exception as exc:
        _record_reep_load_state("degraded", stamp=None, error=f"{type(exc).__name__}: {str(exc)[:300]}")
        raise


def _verify_and_prepare_reep_dir_impl(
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
        total_declared = 0
        for fname in REEP_REQUIRED_FILES:
            entry = files_meta.get(fname)
            if not isinstance(entry, dict) or "sha256" not in entry or "bytes" not in entry:
                raise ReepSchemaError(f"release.json missing entry for {fname}")
            exp_bytes = int(entry["bytes"])
            exp_sha = str(entry["sha256"])
            if exp_bytes <= 0 or exp_bytes > REEP_MAX_FILE_BYTES[fname]:
                raise ReepIntegrityError(
                    f"{fname} declared byte size out of bounds ({exp_bytes} > {REEP_MAX_FILE_BYTES[fname]})"
                )
            if not _RE_SHA256_HEX.fullmatch(exp_sha):
                raise ReepIntegrityError(f"{fname} invalid declared sha256: {exp_sha!r}")
            total_declared += exp_bytes
            if total_declared > REEP_MAX_TOTAL_DOWNLOAD_BYTES:
                raise ReepIntegrityError(
                    f"Total declared Reep release bytes exceeded ceiling ({total_declared} > {REEP_MAX_TOTAL_DOWNLOAD_BYTES})"
                )
            fpath = rdir / fname
            if not fpath.is_file():
                raise ReepIntegrityError(f"Missing required Reep file: {fpath}")
            f_sha, f_len = _sha256_file(fpath)
            if f_len != exp_bytes:
                raise ReepIntegrityError(
                    f"{fname} byte size mismatch (got {f_len}, expected {exp_bytes})"
                )
            if f_sha != exp_sha:
                raise ReepIntegrityError(
                    f"{fname} SHA-256 mismatch (got {f_sha}, expected {exp_sha})"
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
            rel_key_raw = str(rel_ref.get("key") or "")
            rel_expected_sha = str(rel_ref.get("sha256") or "")
            rel_expected_bytes = int(rel_ref.get("bytes") or 0)
            if not rel_key_raw or not _RE_SHA256_HEX.fullmatch(rel_expected_sha) or rel_expected_bytes <= 0 or rel_expected_bytes > REEP_RELEASE_JSON_MAX_BYTES:
                raise ReepSchemaError("Malformed release pointer in latest.json")
            rel_key = _validate_safe_rel_key(rel_key_raw, field_name="latest.release.key")
            rel_raw = _read_bounded_bytes(
                f"{base}/{rel_key}",
                max_bytes=min(rel_expected_bytes, REEP_RELEASE_JSON_MAX_BYTES),
                deadline=deadline,
                fetcher=fetch_fn,
                max_retries=max_retries,
            )
            actual_rel_sha = hashlib.sha256(rel_raw).hexdigest()
            if len(rel_raw) != rel_expected_bytes or actual_rel_sha != rel_expected_sha:
                raise ReepIntegrityError("latest.json -> release.json hash/size mismatch")
        else:
            rel_key = _validate_safe_rel_key(f"releases/{expected_stamp}/release.json", field_name="pinned.release.key")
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

        # Validate ALL declared file entries & ceilings BEFORE downloading any bytes (F18)
        validated_entries: list[tuple[str, str, str, int]] = []
        total_declared = 0
        for fname in REEP_REQUIRED_FILES:
            entry = files_meta.get(fname)
            if not isinstance(entry, dict) or not entry.get("key") or not entry.get("sha256") or entry.get("bytes") is None:
                raise ReepSchemaError(f"release.json missing metadata for {fname}")
            safe_key = _validate_safe_rel_key(str(entry["key"]), field_name=f"files.{fname}.key")
            exp_sha = str(entry["sha256"])
            exp_bytes = int(entry["bytes"])
            if not _RE_SHA256_HEX.fullmatch(exp_sha):
                raise ReepIntegrityError(f"{fname} invalid declared sha256: {exp_sha!r}")
            if exp_bytes <= 0 or exp_bytes > REEP_MAX_FILE_BYTES[fname]:
                raise ReepIntegrityError(
                    f"{fname} declared byte size out of bounds ({exp_bytes} > {REEP_MAX_FILE_BYTES[fname]})"
                )
            total_declared += exp_bytes
            if total_declared > REEP_MAX_TOTAL_DOWNLOAD_BYTES:
                raise ReepIntegrityError(
                    f"Total declared Reep download bytes exceeded ceiling ({total_declared} > {REEP_MAX_TOTAL_DOWNLOAD_BYTES})"
                )
            validated_entries.append((fname, safe_key, exp_sha, exp_bytes))

        # Persist verified release.json atomically
        rel_part = target_dir / "release.json.part"
        try:
            rel_part.write_bytes(rel_raw)
            os.replace(rel_part, target_dir / "release.json")
        finally:
            rel_part.unlink(missing_ok=True)

        resolved = {}
        for fname, safe_key, exp_sha, exp_bytes in validated_entries:
            dest = target_dir / fname
            # Reuse already-verified file in scratch if present
            if dest.is_file():
                cur_sha, cur_len = _sha256_file(dest)
                if cur_len == exp_bytes and cur_sha == exp_sha:
                    resolved[fname] = dest
                    continue
            file_url = f"{base}/{safe_key}"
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


def _record_one_way(mapping: dict[str, object], key: str, value: str) -> None:
    prev = mapping.get(key)
    if prev is None:
        mapping[key] = value
    elif prev is not _MULTI and prev != value:
        mapping[key] = _MULTI


def _record_bijection(ext_to_rid: dict[str, object], rid_to_ext: dict[str, object], ext: str, rid: str) -> None:
    _record_one_way(ext_to_rid, ext, rid)
    _record_one_way(rid_to_ext, rid, ext)


def _iter_bounded_parquet_batches(
    pf: pq.ParquetFile,
    fname: str,
    *,
    columns: list[str],
    row_groups: list[int] | None = None,
    budget: dict[str, object] | None = None,
):
    """Stream Arrow RecordBatches with pre-decode footer checks + hard row, per-batch, per-file, and aggregate decoded ceilings (F18).

    NEVER calls read_row_group() (which materializes an entire row group at once).
    Uses a smaller batch size under bounded/latest budgets to cap dictionary-expansion spikes before batch.nbytes checks.
    """
    if row_groups is not None and len(row_groups) == 0:
        return
    num_rows = int(pf.metadata.num_rows) if pf.metadata is not None else 0
    max_rows = REEP_MAX_PARQUET_ROWS[fname]
    if num_rows > max_rows:
        raise ReepIntegrityError(f"{fname} row count exceeded ceiling ({num_rows} > {max_rows})")

    max_file_bytes = REEP_MAX_DECODED_BYTES[fname]

    # Pre-decode footer check: sum total_uncompressed_size for selected columns & row_groups BEFORE allocating batches!
    if pf.metadata is not None:
        selected_rgs = row_groups if row_groups is not None else list(range(pf.num_row_groups))
        col_indices = [idx for c in columns if (idx := _col_index_by_name(pf, c)) is not None]
        est_uncompressed = 0
        for rg_idx in selected_rgs:
            rg_meta = pf.metadata.row_group(rg_idx)
            for col_idx in col_indices:
                est_uncompressed += int(rg_meta.column(col_idx).total_uncompressed_size or 0)
        if est_uncompressed > max_file_bytes:
            raise ReepIntegrityError(
                f"{fname} footer uncompressed bytes exceeded ceiling ({est_uncompressed} > {max_file_bytes})"
            )
        if budget is not None:
            per_file_pre: dict[str, int] = budget["per_file_max"]  # type: ignore[assignment]
            agg_limit_pre = int(budget["limit_bytes"])  # type: ignore[arg-type]
            other_bytes = sum(v for k, v in per_file_pre.items() if k != fname)
            projected_agg = other_bytes + max(per_file_pre.get(fname, 0), est_uncompressed)
            if projected_agg > agg_limit_pre:
                raise ReepIntegrityError(
                    f"Aggregate Parquet footer uncompressed bytes exceeded ceiling ({projected_agg} > {agg_limit_pre})"
                )

    batch_size = PARQUET_LATEST_BATCH_SIZE if budget is not None else PARQUET_BATCH_SIZE
    max_batch_bytes = (
        min(REEP_MAX_BATCH_DECODED_BYTES, int(budget["limit_bytes"]))  # type: ignore[arg-type]
        if budget is not None
        else REEP_MAX_BATCH_DECODED_BYTES
    )

    file_decoded = 0
    iter_kw: dict[str, object] = {"batch_size": batch_size, "columns": columns}
    if row_groups is not None:
        iter_kw["row_groups"] = row_groups

    for batch in pf.iter_batches(**iter_kw):
        b_bytes = int(batch.nbytes)
        if b_bytes > max_batch_bytes:
            raise ReepIntegrityError(
                f"{fname} single batch decoded bytes exceeded ceiling ({b_bytes} > {max_batch_bytes})"
            )
        file_decoded += b_bytes
        if file_decoded > max_file_bytes:
            raise ReepIntegrityError(
                f"{fname} decoded bytes exceeded ceiling ({file_decoded} > {max_file_bytes})"
            )
        if budget is not None:
            per_file: dict[str, int] = budget["per_file_max"]  # type: ignore[assignment]
            if file_decoded > per_file.get(fname, 0):
                per_file[fname] = file_decoded
            agg_limit = int(budget["limit_bytes"])  # type: ignore[arg-type]
            agg_total = sum(per_file.values())
            if agg_total > agg_limit:
                raise ReepIntegrityError(
                    f"Aggregate decoded Parquet bytes exceeded ceiling ({agg_total} > {agg_limit})"
                )
        yield batch


def _matching_row_groups(
    pf: pq.ParquetFile,
    *,
    et_col: int | None,
    wanted_ets: set[str],
    pr_col: int | None = None,
    wanted_provs: set[str] | None = None,
) -> list[int]:
    rgs: list[int] = []
    for rg_idx in range(pf.num_row_groups):
        rg_meta = pf.metadata.row_group(rg_idx)
        if not _rg_may_contain(rg_meta, et_col, wanted_ets):
            continue
        if pr_col is not None and wanted_provs is not None and not _rg_may_contain(rg_meta, pr_col, wanted_provs):
            continue
        rgs.append(rg_idx)
    return rgs


def _load_and_validate_redirects(
    redirects_path: Path,
    entities_path: Path,
    *,
    budget: dict[str, object] | None = None,
) -> tuple[dict[str, tuple[str, str]], set[str], dict[str, int]]:
    """Resolve redirects.parquet against entities.parquet, rejecting cycles, dangling targets & cross-type redirects (PN-57)."""
    pf_r = pq.ParquetFile(redirects_path)
    _validate_parquet_schema(pf_r, "redirects.parquet")
    raw_map: dict[str, str] = {}
    invalid_sources: set[str] = set()
    conflict_cnt = 0
    for batch in _iter_bounded_parquet_batches(pf_r, "redirects.parquet", columns=["from_id", "to_id"], budget=budget):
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
        for batch in _iter_bounded_parquet_batches(
            pf_e, "entities.parquet", columns=["reep_id", "entity_type"], budget=budget,
        ):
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


def _compute_overlap_counts(rid_to_ext: dict[str, dict[str, object]]) -> tuple[dict[str, int], int]:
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
    return overlap_counts, len(anchor_union_rids)


def _iter_normalized_bridge_edges(
    pf_b: pq.ParquetFile,
    pf_o: pq.ParquetFile,
    *,
    wanted_ets: set[str],
    b_rgs: list[int],
    o_rgs: list[int],
    valid_redirects: dict[str, tuple[str, str]],
    invalid_redirect_sources: set[str],
    budget: dict[str, object] | None,
):
    """Yield normalized (et, canon_prov, ext_s, rid_s, is_bad_redir) tuples via bounded Arrow streaming."""
    for batch in _iter_bounded_parquet_batches(
        pf_b,
        "bridges.parquet",
        columns=["reep_id", "provider", "namespace", "external_id", "entity_type"],
        row_groups=b_rgs,
        budget=budget,
    ):
        cols = batch.to_pydict()
        rids = cols["reep_id"]
        provs = cols["provider"]
        nss = cols["namespace"]
        exts = cols["external_id"]
        ets = cols["entity_type"]
        for i in range(len(rids)):
            et = ets[i]
            if et not in wanted_ets:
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
                yield et, canon_prov, ext_s, rid_s, True
                continue
            redir = valid_redirects.get(rid_s)
            if redir is not None:
                target_rid, target_et = redir
                if target_et != et:
                    yield et, canon_prov, ext_s, rid_s, True
                    continue
                rid_s = target_rid
            yield et, canon_prov, ext_s, rid_s, False
        del cols

    overlay_ets = wanted_ets & {"team", "player"}
    if overlay_ets:
        for batch in _iter_bounded_parquet_batches(
            pf_o,
            "overlay_links.parquet",
            columns=["reep_id", "qid", "entity_type"],
            row_groups=o_rgs,
            budget=budget,
        ):
            cols = batch.to_pydict()
            rids = cols["reep_id"]
            qids = cols["qid"]
            ets = cols["entity_type"]
            for i in range(len(rids)):
                et = ets[i]
                if et not in overlay_ets:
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
                    yield et, "wikidata", qid_s, rid_s, True
                    continue
                redir = valid_redirects.get(rid_s)
                if redir is not None:
                    target_rid, target_et = redir
                    if target_et != et:
                        yield et, "wikidata", qid_s, rid_s, True
                        continue
                    rid_s = target_rid
                yield et, "wikidata", qid_s, rid_s, False
            del cols


def _build_projected_slices(
    pf_b: pq.ParquetFile,
    pf_o: pq.ParquetFile,
    *,
    cands_by_et: dict[str, dict[str, set[str]]],
    valid_redirects: dict[str, tuple[str, str]],
    invalid_redirect_sources: set[str],
    budget: dict[str, object] | None,
) -> dict[str, ReepEntitySlice]:
    """O(|candidate_keys|) 3-pass streaming global bijection projection (zero full-world dict materialization, P1-9)."""
    proj_ets = set(cands_by_et.keys())
    if not proj_ets:
        return {}

    b_et_col = _col_index_by_name(pf_b, "entity_type")
    b_pr_col = _col_index_by_name(pf_b, "provider")
    o_et_col = _col_index_by_name(pf_o, "entity_type")

    raw_provs: set[str] = set()
    for et in proj_ets:
        raw_provs.update(_RAW_PROVIDERS_BY_ENTITY.get(et, ()))
    b_rgs = _matching_row_groups(pf_b, et_col=b_et_col, wanted_ets=proj_ets, pr_col=b_pr_col, wanted_provs=raw_provs)
    o_rgs = _matching_row_groups(pf_o, et_col=o_et_col, wanted_ets=proj_ets & {"team", "player"})

    proj_e2r: dict[str, dict[str, dict[str, object]]] = {
        et: {p: {} for p in _CANON_PROVIDERS_BY_ENTITY[et]} for et in proj_ets
    }
    proj_r2e: dict[str, dict[str, dict[str, object]]] = {
        et: {p: {} for p in _CANON_PROVIDERS_BY_ENTITY[et]} for et in proj_ets
    }

    # Pass A: Compute exact global ext_to_rid strictly for requested candidate_keys
    any_cand_keys = any(bool(kset) for pm in cands_by_et.values() for kset in pm.values())
    if any_cand_keys:
        for et, canon_prov, ext_s, rid_s, is_bad in _iter_normalized_bridge_edges(
            pf_b, pf_o,
            wanted_ets=proj_ets, b_rgs=b_rgs, o_rgs=o_rgs,
            valid_redirects=valid_redirects,
            invalid_redirect_sources=invalid_redirect_sources,
            budget=budget,
        ):
            et_provs = cands_by_et[et]
            wanted_ks = et_provs.get(canon_prov)
            if not wanted_ks or ext_s not in wanted_ks:
                continue
            if is_bad:
                proj_e2r[et][canon_prov][ext_s] = _MULTI
            else:
                _record_one_way(proj_e2r[et][canon_prov], ext_s, rid_s)

    # Pass B: Compute exact global rid_to_ext across ALL providers strictly for touched_rids
    touched_rids: dict[str, set[str]] = {
        et: {v for emap in proj_e2r[et].values() for v in emap.values() if isinstance(v, str)}
        for et in proj_ets
    }
    ets_with_rids = {et for et, rset in touched_rids.items() if rset}
    if ets_with_rids:
        raw_provs_b: set[str] = set()
        for et in ets_with_rids:
            raw_provs_b.update(_RAW_PROVIDERS_BY_ENTITY.get(et, ()))
        b_rgs_b = _matching_row_groups(pf_b, et_col=b_et_col, wanted_ets=ets_with_rids, pr_col=b_pr_col, wanted_provs=raw_provs_b)
        o_rgs_b = _matching_row_groups(pf_o, et_col=o_et_col, wanted_ets=ets_with_rids & {"team", "player"})
        for et, canon_prov, ext_s, rid_s, is_bad in _iter_normalized_bridge_edges(
            pf_b, pf_o,
            wanted_ets=ets_with_rids, b_rgs=b_rgs_b, o_rgs=o_rgs_b,
            valid_redirects=valid_redirects,
            invalid_redirect_sources=invalid_redirect_sources,
            budget=budget,
        ):
            if is_bad:
                continue
            if rid_s in touched_rids[et]:
                _record_one_way(proj_r2e[et][canon_prov], rid_s, ext_s)

    # Pass C: Verify exact global reverse cardinality (ext_to_rid) for newly discovered target external keys
    verify_exts: dict[str, dict[str, set[str]]] = {}
    for et in ets_with_rids:
        et_verify: dict[str, set[str]] = {}
        already_checked = cands_by_et[et]
        for prov, rmap in proj_r2e[et].items():
            checked_p = already_checked.get(prov) or set()
            need = {ev for ev in rmap.values() if isinstance(ev, str) and ev not in checked_p}
            if need:
                et_verify[prov] = need
        if et_verify:
            verify_exts[et] = et_verify

    if verify_exts:
        ets_c = set(verify_exts.keys())
        raw_provs_c: set[str] = set()
        for et in ets_c:
            raw_provs_c.update(_RAW_PROVIDERS_BY_ENTITY.get(et, ()))
        b_rgs_c = _matching_row_groups(pf_b, et_col=b_et_col, wanted_ets=ets_c, pr_col=b_pr_col, wanted_provs=raw_provs_c)
        o_rgs_c = _matching_row_groups(pf_o, et_col=o_et_col, wanted_ets=ets_c & {"team", "player"})
        for et, canon_prov, ext_s, rid_s, is_bad in _iter_normalized_bridge_edges(
            pf_b, pf_o,
            wanted_ets=ets_c, b_rgs=b_rgs_c, o_rgs=o_rgs_c,
            valid_redirects=valid_redirects,
            invalid_redirect_sources=invalid_redirect_sources,
            budget=budget,
        ):
            need_ks = verify_exts[et].get(canon_prov)
            if not need_ks or ext_s not in need_ks:
                continue
            if is_bad:
                proj_e2r[et][canon_prov][ext_s] = _MULTI
            else:
                _record_one_way(proj_e2r[et][canon_prov], ext_s, rid_s)

    out: dict[str, ReepEntitySlice] = {}
    for et in proj_ets:
        overlap_counts, union_cnt = _compute_overlap_counts(proj_r2e[et])
        out[et] = ReepEntitySlice(
            entity_type=et,
            ext_to_rid=proj_e2r[et],
            rid_to_ext=proj_r2e[et],
            upstream_opta_overlap=overlap_counts,
            upstream_opta_union=union_cnt,
        )
    return out


def _build_full_slices(
    pf_b: pq.ParquetFile,
    pf_o: pq.ParquetFile,
    *,
    full_ets: set[str],
    valid_redirects: dict[str, tuple[str, str]],
    invalid_redirect_sources: set[str],
    budget: dict[str, object] | None,
) -> dict[str, ReepEntitySlice]:
    """Single-pass streaming builder for unprojected entity types (1 scan instead of N scans, P1-9)."""
    if not full_ets:
        return {}
    b_et_col = _col_index_by_name(pf_b, "entity_type")
    b_pr_col = _col_index_by_name(pf_b, "provider")
    o_et_col = _col_index_by_name(pf_o, "entity_type")
    raw_provs: set[str] = set()
    for et in full_ets:
        raw_provs.update(_RAW_PROVIDERS_BY_ENTITY.get(et, ()))
    b_rgs = _matching_row_groups(pf_b, et_col=b_et_col, wanted_ets=full_ets, pr_col=b_pr_col, wanted_provs=raw_provs)
    o_rgs = _matching_row_groups(pf_o, et_col=o_et_col, wanted_ets=full_ets & {"team", "player"})

    ext_to_rid: dict[str, dict[str, dict[str, object]]] = {
        et: {p: {} for p in _CANON_PROVIDERS_BY_ENTITY[et]} for et in full_ets
    }
    rid_to_ext: dict[str, dict[str, dict[str, object]]] = {
        et: {p: {} for p in _CANON_PROVIDERS_BY_ENTITY[et]} for et in full_ets
    }

    for et, canon_prov, ext_s, rid_s, is_bad in _iter_normalized_bridge_edges(
        pf_b, pf_o,
        wanted_ets=full_ets, b_rgs=b_rgs, o_rgs=o_rgs,
        valid_redirects=valid_redirects,
        invalid_redirect_sources=invalid_redirect_sources,
        budget=budget,
    ):
        if is_bad:
            ext_to_rid[et][canon_prov][ext_s] = _MULTI
        else:
            _record_bijection(ext_to_rid[et][canon_prov], rid_to_ext[et][canon_prov], ext_s, rid_s)

    out: dict[str, ReepEntitySlice] = {}
    for et in full_ets:
        overlap_counts, union_cnt = _compute_overlap_counts(rid_to_ext[et])
        out[et] = ReepEntitySlice(
            entity_type=et,
            ext_to_rid=ext_to_rid[et],
            rid_to_ext=rid_to_ext[et],
            upstream_opta_overlap=overlap_counts,
            upstream_opta_union=union_cnt,
        )
    return out


def _load_entities_meta(
    pf_e: pq.ParquetFile,
    surviving_rids: set[str],
    *,
    budget: dict[str, object] | None,
) -> dict[str, ReepEntityMeta]:
    """Stream entities.parquet for surviving_rids with ISO-2/ISO-3/UK canonical country codes (P1-6, F18)."""
    entities: dict[str, ReepEntityMeta] = {}
    if not surviving_rids:
        return entities
    for batch in _iter_bounded_parquet_batches(
        pf_e,
        "entities.parquet",
        columns=["reep_id", "entity_type", "canonical_name", "gender", "country"],
        budget=budget,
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
                    country=_canonical_country_code(countries[i]) if countries[i] else None,
                )
        del cols
    return entities


def _release_file_signature(release_files: ReepReleaseFiles) -> tuple:
    sig = []
    for fname in REEP_REQUIRED_FILES:
        p = release_files.files[fname]
        st = p.stat()
        sig.append((fname, st.st_size, st.st_mtime_ns))
    return tuple(sig)


def _project_from_full_index(
    full_index: ReepIndex,
    candidate_keys: dict[str, dict[str, set[str]]],
    entity_types: tuple[str, ...],
) -> ReepIndex:
    slices: dict[str, ReepEntitySlice] = {}
    for et in entity_types:
        sl = full_index.slices.get(et)
        if sl is None:
            continue
        if et not in candidate_keys:
            slices[et] = sl
            continue
        et_cands = candidate_keys[et]
        proj_e2r: dict[str, dict[str, object]] = {p: {} for p in _CANON_PROVIDERS_BY_ENTITY[et]}
        proj_r2e: dict[str, dict[str, object]] = {p: {} for p in _CANON_PROVIDERS_BY_ENTITY[et]}
        touched_rids: set[str] = set()
        for prov, keys in et_cands.items():
            g_e2r = sl.ext_to_rid.get(prov)
            if not g_e2r:
                continue
            for k in keys:
                if k in g_e2r:
                    val = g_e2r[k]
                    proj_e2r[prov][k] = val
                    if isinstance(val, str):
                        touched_rids.add(val)
        for prov in _CANON_PROVIDERS_BY_ENTITY[et]:
            g_r2e = sl.rid_to_ext[prov]
            g_e2r = sl.ext_to_rid[prov]
            for rid in touched_rids:
                if rid in g_r2e:
                    ev = g_r2e[rid]
                    proj_r2e[prov][rid] = ev
                    if isinstance(ev, str) and ev in g_e2r:
                        proj_e2r[prov][ev] = g_e2r[ev]
        overlap_counts, union_cnt = _compute_overlap_counts(proj_r2e)
        slices[et] = ReepEntitySlice(
            entity_type=et,
            ext_to_rid=proj_e2r,
            rid_to_ext=proj_r2e,
            upstream_opta_overlap=overlap_counts,
            upstream_opta_union=union_cnt,
        )
    surviving_rids: set[str] = set()
    for sl in slices.values():
        for rmap in sl.rid_to_ext.values():
            surviving_rids.update(rmap.keys())
        for emap in sl.ext_to_rid.values():
            for v in emap.values():
                if isinstance(v, str):
                    surviving_rids.add(v)
    entities = {rid: full_index.entities[rid] for rid in surviving_rids if rid in full_index.entities}
    return ReepIndex(
        stamp=full_index.stamp,
        release_sha256=full_index.release_sha256,
        verified_pin=full_index.verified_pin,
        latest_mode=full_index.latest_mode,
        slices=slices,
        entities=entities,
        redirect_stats=dict(full_index.redirect_stats),
    )


def build_reep_index(
    release_files: ReepReleaseFiles,
    *,
    candidate_keys: dict[str, dict[str, set[str]]] | None = None,
    entity_types: tuple[str, ...] = ("team", "player", "match"),
    max_decoded_bytes: int | None = None,
) -> ReepIndex:
    """Build memory-bounded full-release global bijection slices + entities metadata slice (PN-57, PN-60, P1-6, P1-9, F18).

    - Uses targeted O(|candidate_keys|) 3-pass streaming projection when candidate_keys is provided (zero global dict bloat).
    - Caches the latest loaded index by (release_dir, sha256, file_sig, entity_types) with O(|delta|) incremental updates
      so multi-phase sync never re-materializes global dicts 3x per run.
    - Streams Arrow RecordBatches with hard decoded memory ceilings (especially on unpinned --latest).
    """
    try:
        idx = _build_reep_index_impl(
            release_files,
            candidate_keys=candidate_keys,
            entity_types=entity_types,
            max_decoded_bytes=max_decoded_bytes,
        )
        _record_reep_load_state("ok", stamp=idx.stamp, error=None)
        return idx
    except Exception as exc:
        _record_reep_load_state("degraded", stamp=None, error=f"{type(exc).__name__}: {str(exc)[:300]}")
        raise


def _build_reep_index_impl(
    release_files: ReepReleaseFiles,
    *,
    candidate_keys: dict[str, dict[str, set[str]]] | None = None,
    entity_types: tuple[str, ...] = ("team", "player", "match"),
    max_decoded_bytes: int | None = None,
) -> ReepIndex:
    global _REEP_INDEX_CACHE

    bridges_path = release_files.files["bridges.parquet"]
    overlay_path = release_files.files["overlay_links.parquet"]
    entities_path = release_files.files["entities.parquet"]
    redirects_path = release_files.files["redirects.parquet"]

    agg_limit = max_decoded_bytes if max_decoded_bytes is not None else (
        REEP_LATEST_MAX_DECODED_BYTES if release_files.latest_mode else None
    )
    budget: dict[str, object] | None = (
        {"per_file_max": {}, "limit_bytes": int(agg_limit)} if agg_limit is not None else None
    )

    valid_ets = tuple(et for et in entity_types if et in _RAW_PROVIDERS_BY_ENTITY)
    cache_key = (
        str(release_files.directory.resolve()),
        release_files.release_sha256,
        _release_file_signature(release_files),
        valid_ets,
        bool(release_files.latest_mode),
        agg_limit,
    )

    with _REEP_INDEX_CACHE_LOCK:
        cached = _REEP_INDEX_CACHE if (_REEP_INDEX_CACHE and _REEP_INDEX_CACHE["key"] == cache_key) else None

    if cached is not None:
        with _REEP_INDEX_CACHE_LOCK:
            cached_idx: ReepIndex = cached["index"]  # type: ignore[assignment]
            # Per-entity-type coverage map: None => FULL slice cached; dict[prov, set[key]] => projected keys cached
            cached_cands: dict[str, dict[str, set[str]] | None] = cached["cands"]  # type: ignore[assignment]
            all_full_cached = all(cached_cands.get(et) is None for et in valid_ets)
            if all_full_cached:
                _REEP_INDEX_CACHE_STATS["hits"] += 1
                if candidate_keys is None:
                    return cached_idx
                return _project_from_full_index(cached_idx, candidate_keys, valid_ets)

            delta_by_et: dict[str, dict[str, set[str]]] = {}
            missing_full_ets: set[str] = set()
            subset_hit = False
            if candidate_keys is not None:
                for et in valid_ets:
                    c_et_cands = cached_cands.get(et)
                    if c_et_cands is None:
                        if et in candidate_keys:
                            subset_hit = True
                        continue
                    if et not in candidate_keys:
                        missing_full_ets.add(et)
                        continue
                    et_delta: dict[str, set[str]] = {}
                    req_provs = candidate_keys[et]
                    for prov, keys in req_provs.items():
                        known = c_et_cands.get(prov)
                        kset = set(keys)
                        diff = kset - known if known else kset
                        if diff:
                            et_delta[prov] = diff
                        if known and not (known <= kset):
                            subset_hit = True
                    for prov, known in c_et_cands.items():
                        if known and not req_provs.get(prov):
                            subset_hit = True
                    if et_delta:
                        delta_by_et[et] = et_delta

                if not delta_by_et and not missing_full_ets:
                    _REEP_INDEX_CACHE_STATS["hits"] += 1
                    if subset_hit:
                        return _project_from_full_index(cached_idx, candidate_keys, valid_ets)
                    return cached_idx

                known_entity_rids = set(cached_idx.entities.keys())
                cached_redirects = cached["redirects"]
            else:
                missing_full_ets = set(valid_ets)
                known_entity_rids = set()
                cached_redirects = None

        if candidate_keys is not None and not missing_full_ets:
            # Incremental O(|delta|) refresh: read Parquet & entities metadata BEFORE mutating cache state (atomic under lock)!
            pf_b = pq.ParquetFile(bridges_path)
            _validate_parquet_schema(pf_b, "bridges.parquet")
            pf_o = pq.ParquetFile(overlay_path)
            _validate_parquet_schema(pf_o, "overlay_links.parquet")
            pf_e = pq.ParquetFile(entities_path)
            _validate_parquet_schema(pf_e, "entities.parquet")

            valid_redirects, invalid_redirect_sources, _redirect_stats = cached_redirects  # type: ignore[misc]
            delta_slices = _build_projected_slices(
                pf_b, pf_o,
                cands_by_et=delta_by_et,
                valid_redirects=valid_redirects,
                invalid_redirect_sources=invalid_redirect_sources,
                budget=budget,
            )

            new_rids: set[str] = set()
            for et, d_sl in delta_slices.items():
                for prov in _CANON_PROVIDERS_BY_ENTITY[et]:
                    for rid in d_sl.rid_to_ext[prov]:
                        if rid not in known_entity_rids:
                            new_rids.add(rid)
                    for v in d_sl.ext_to_rid[prov].values():
                        if isinstance(v, str) and v not in known_entity_rids:
                            new_rids.add(v)

            new_entities = _load_entities_meta(pf_e, new_rids, budget=budget) if new_rids else {}

            with _REEP_INDEX_CACHE_LOCK:
                if _REEP_INDEX_CACHE is cached:
                    # PN-101: Copy-on-write delta merge so previously returned ReepIndex snapshots stay immutable!
                    new_slices = dict(cached_idx.slices)
                    new_cands = dict(cached_cands)
                    for et, d_sl in delta_slices.items():
                        base_sl = cached_idx.slices[et]
                        merged_ext: dict[str, dict[str, object]] = {}
                        merged_rid: dict[str, dict[str, object]] = {}
                        for prov in _CANON_PROVIDERS_BY_ENTITY[et]:
                            ext_copy = dict(base_sl.ext_to_rid[prov])
                            ext_copy.update(d_sl.ext_to_rid[prov])
                            rid_copy = dict(base_sl.rid_to_ext[prov])
                            rid_copy.update(d_sl.rid_to_ext[prov])
                            merged_ext[prov] = ext_copy
                            merged_rid[prov] = rid_copy
                        overlap_counts, union_cnt = _compute_overlap_counts(merged_rid)
                        new_slices[et] = ReepEntitySlice(
                            entity_type=et,
                            ext_to_rid=merged_ext,
                            rid_to_ext=merged_rid,
                            upstream_opta_overlap=overlap_counts,
                            upstream_opta_union=union_cnt,
                        )
                        et_store = cached_cands[et]
                        assert et_store is not None
                        new_et_store = {p: set(ks) for p, ks in et_store.items()}
                        for prov, ks in delta_by_et[et].items():
                            new_et_store.setdefault(prov, set()).update(ks)
                        new_cands[et] = new_et_store
                    merged_entities = {**cached_idx.entities, **new_entities} if new_entities else cached_idx.entities
                    new_idx = ReepIndex(
                        stamp=cached_idx.stamp,
                        release_sha256=cached_idx.release_sha256,
                        verified_pin=cached_idx.verified_pin,
                        latest_mode=cached_idx.latest_mode,
                        slices=new_slices,
                        entities=merged_entities,
                        redirect_stats=cached_idx.redirect_stats,
                    )
                    _REEP_INDEX_CACHE = {
                        **cached,
                        "index": new_idx,
                        "cands": new_cands,
                    }
                    _REEP_INDEX_CACHE_STATS["delta_hits"] += 1
                    if subset_hit:
                        return _project_from_full_index(new_idx, candidate_keys, valid_ets)
                    return new_idx

    # Cold build (cache miss)
    pf_b = pq.ParquetFile(bridges_path)
    _validate_parquet_schema(pf_b, "bridges.parquet")
    pf_o = pq.ParquetFile(overlay_path)
    _validate_parquet_schema(pf_o, "overlay_links.parquet")
    pf_e = pq.ParquetFile(entities_path)
    _validate_parquet_schema(pf_e, "entities.parquet")

    valid_redirects, invalid_redirect_sources, redirect_stats = _load_and_validate_redirects(
        redirects_path, entities_path, budget=budget,
    )

    proj_cands: dict[str, dict[str, set[str]]] = {}
    full_ets: set[str] = set()
    for et in valid_ets:
        if candidate_keys is not None and et in candidate_keys:
            proj_cands[et] = {prov: set(keys) for prov, keys in candidate_keys[et].items()}
        else:
            full_ets.add(et)

    slices: dict[str, ReepEntitySlice] = {}
    if proj_cands:
        slices.update(
            _build_projected_slices(
                pf_b, pf_o,
                cands_by_et=proj_cands,
                valid_redirects=valid_redirects,
                invalid_redirect_sources=invalid_redirect_sources,
                budget=budget,
            )
        )
    if full_ets:
        slices.update(
            _build_full_slices(
                pf_b, pf_o,
                full_ets=full_ets,
                valid_redirects=valid_redirects,
                invalid_redirect_sources=invalid_redirect_sources,
                budget=budget,
            )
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

    entities = _load_entities_meta(pf_e, surviving_rids, budget=budget)

    idx = ReepIndex(
        stamp=release_files.stamp,
        release_sha256=release_files.release_sha256,
        verified_pin=release_files.verified_pin,
        latest_mode=release_files.latest_mode,
        slices=slices,
        entities=entities,
        redirect_stats=redirect_stats,
    )

    cached_cands_store: dict[str, dict[str, set[str]] | None] = {
        et: (
            {prov: set(keys) for prov, keys in proj_cands[et].items()}
            if et in proj_cands
            else None
        )
        for et in valid_ets
    }

    with _REEP_INDEX_CACHE_LOCK:
        _REEP_INDEX_CACHE = {
            "key": cache_key,
            "index": idx,
            "cands": cached_cands_store,
            "redirects": (valid_redirects, invalid_redirect_sources, redirect_stats),
        }
        _REEP_INDEX_CACHE_STATS["misses"] += 1

    gc.collect()
    return idx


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
    try:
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
    except Exception as exc:
        _record_reep_load_state("degraded", stamp=None, error=f"{type(exc).__name__}: {str(exc)[:300]}")
        raise


# ---------------------------------------------------------------------------
# DB Guard Queries (PN-55, PN-57, PN-58, PN-59)
# ---------------------------------------------------------------------------

def _has_reep_links_table(conn) -> bool:
    return bool(conn.execute("SELECT to_regclass('ops.reep_links') IS NOT NULL").fetchone()[0])


def record_reep_attribution(conn, release_files: ReepReleaseFiles) -> None:
    """Record CC0-1.0 Reep attribution in core.source_revisions (PN-62, P1-7 / F07).

    Fails closed when migration 198 (ops.reep_links) is absent so non-dry-run sync clears reep_index
    and degrades cleanly instead of letting ingest write Reep-linked rows without the ledger.
    """
    try:
        if not _has_reep_links_table(conn):
            raise ReepSchemaError("missing_reep_links_ledger")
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
    except Exception as exc:
        _record_reep_load_state("degraded", stamp=None, error=f"{type(exc).__name__}: {str(exc)[:300]}")
        raise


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
    has_reep = _has_reep_links_table(conn)
    if has_reep:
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
                 AND coalesce(pl.evidence, 0) <= 0
                 AND NOT EXISTS (
                   SELECT 1 FROM ops.reep_links rl
                   WHERE rl.entity_type = 'player'
                     AND rl.target_provider = 'opta'
                     AND rl.target_key = pl.provider_key
                 )""",
            (RULE_REEP_BRIDGE,),
        ):
            out.add(okey)
    else:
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
# Atomic Claim Protocol with RETURNING & Merge/Delete Continuity (PN-59, P1-7 / F07)
# ---------------------------------------------------------------------------

class _AbortClaim(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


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
    """Atomically claim core.provider_ids with RETURNING under entity/match lock (PN-59, P1-7 / F07).

    Refuses write claims fail-closed when migration 198 (ops.reep_links) is absent.
    Writes ops.provider_links(rule='reep_bridge') and ops.reep_links ONLY on confirmed RETURNING claim.
    Never reactivates retired (is_current=false) keys; emits REEP_KEY_OWNERSHIP_DISCREPANCY when held by another entity.
    """
    from .reconcile import record_review

    if not _has_reep_links_table(conn):
        return ClaimResult(claimed=False, reason="missing_reep_links_ledger")

    try:
        with conn.transaction():
            # 1. Lock target entity in Phase 2 lock order & re-verify active + PN-55 boundary
            if entity_type == "player":
                row = conn.execute(
                    "SELECT merged_into FROM core.players WHERE id = %s FOR NO KEY UPDATE",
                    (entity_id,),
                ).fetchone()
                if not row or row[0] is not None:
                    return ClaimResult(claimed=False, reason="merged_or_missing")
            elif entity_type == "team":
                row = conn.execute(
                    "SELECT merged_into FROM core.teams WHERE id = %s FOR NO KEY UPDATE",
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

            # 4. Atomic claim with RETURNING (fail-closed: rollback savepoint if ledger upsert doesn't confirm!)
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
                ledger_row = conn.execute(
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
                       WHERE ops.reep_links.status <> 'quarantined'
                       RETURNING target_key""",
                    (
                        entity_type, target_provider, target_key, claimed_eid, reep_id,
                        release_stamp, release_sha256, direction, anchor_tier,
                        anchor_provider, anchor_key, bool(lineup_verified),
                    ),
                ).fetchone()
                if ledger_row is None:
                    raise _AbortClaim("quarantined_or_conflicted_entity")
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
    except _AbortClaim as abort:
        return ClaimResult(claimed=False, reason=abort.reason)
    except psycopg.Error as exc:
        # R2-P2-3: Never swallow a dead/broken DB connection as db_error!
        if getattr(conn, "closed", False) or getattr(conn, "broken", False):
            raise
        # Savepoint rolled back cleanly without aborting enclosing transaction (PN-60 / spec §3.4)
        return ClaimResult(claimed=False, reason=f"db_error:{type(exc).__name__}")


def rebind_reep_links_on_merge(
    conn,
    entity_type: str,
    loser_id: int,
    survivor_id: int,
    *,
    reason: str = "entity_merged",
) -> dict[str, int]:
    """Atomically rebind or supersede ops.reep_links (and reep_bridge ops.provider_links) on entity merge (P1-7 / F07).

    Safe to call either BEFORE or AFTER _rebind_provider_ids(), with either a psycopg Connection or Cursor:
    - Active loser rows whose target_provider does NOT conflict with survivor's active Reep link or current
      core.provider_ids key (and which are not retired is_current=false) are rebound active to survivor_id,
      preserving lineup_verified so Path B verification continues seamlessly.
    - Active loser rows that conflict on target_provider (or were demoted to is_current=false) are repointed
      to survivor_id and marked status='superseded' with status_reason=reason (preserving full audit lineage
      with zero dangling loser_id references).
    - Quarantined and already-superseded rows are repointed to survivor_id while preserving their status and reason.
    """
    if not _RE_STATUS_REASON.fullmatch(reason):
        raise ValueError(f"Invalid ops.reep_links status_reason: {reason!r}")
    stats = {"rebound": 0, "superseded": 0, "quarantined_rebound": 0, "provider_links_rebound": 0}
    if int(loser_id) == int(survivor_id):
        return stats
    if not _has_reep_links_table(conn):
        return stats

    tx_owner = conn if hasattr(conn, "transaction") else conn.connection
    with tx_owner.transaction():
        # Universal lock order: ops.provider_links BEFORE ops.reep_links (matches claim_reep_link & Reader.quarantine!)
        conn.execute(
            """SELECT provider::text, provider_key
               FROM ops.provider_links
               WHERE entity_type = %s AND entity_id = %s AND rule = %s
               ORDER BY provider::text, provider_key
               FOR UPDATE""",
            (entity_type, loser_id, RULE_REEP_BRIDGE),
        )
        pl_res = conn.execute(
            """UPDATE ops.provider_links
               SET entity_id = %s
               WHERE entity_type = %s AND entity_id = %s AND rule = %s""",
            (survivor_id, entity_type, loser_id, RULE_REEP_BRIDGE),
        )
        stats["provider_links_rebound"] = int(pl_res.rowcount or 0)

        # Lock BOTH loser & survivor rows in ONE deterministic ascending order (prevents AB-BA deadlocks!)
        locked_rows = conn.execute(
            """SELECT entity_id, target_provider::text, target_key, status, lineup_verified
               FROM ops.reep_links
               WHERE entity_type = %s AND entity_id IN (%s, %s)
               ORDER BY entity_id, target_provider::text, target_key
               FOR UPDATE""",
            (entity_type, loser_id, survivor_id),
        ).fetchall()
        loser_rows = [
            (tprov, tkey, st, lver)
            for eid, tprov, tkey, st, lver in locked_rows
            if int(eid) == int(loser_id)
        ]
        surv_active_rows = [
            (tprov, tkey)
            for eid, tprov, tkey, st, _lver in locked_rows
            if int(eid) == int(survivor_id) and st == "active"
        ]

        if loser_rows or surv_active_rows:
            surv_current_keys: dict[str, set[str]] = defaultdict(set)
            for prov, pkey in conn.execute(
                """SELECT provider::text, provider_key
                   FROM core.provider_ids
                   WHERE entity_type = %s AND entity_id = %s AND is_current""",
                (entity_type, survivor_id),
            ):
                surv_current_keys[prov].add(pkey)

            pid_state: dict[tuple[str, str], tuple[int, bool]] = {}
            tkeys_by_prov: dict[str, list[str]] = defaultdict(list)
            for tprov, tkey, _st, _lv in loser_rows:
                tkeys_by_prov[tprov].append(tkey)
            for tprov, tkey in surv_active_rows:
                tkeys_by_prov[tprov].append(tkey)
            for tprov, tkeys in tkeys_by_prov.items():
                for pk, eid, is_cur in conn.execute(
                    """SELECT provider_key, entity_id, is_current
                       FROM core.provider_ids
                       WHERE entity_type = %s AND provider = %s AND provider_key = ANY(%s)""",
                    (entity_type, tprov, sorted(set(tkeys))),
                ):
                    pid_state[(tprov, pk)] = (int(eid), bool(is_cur))

            # PN-100: Inspect survivor's active Reep rows FIRST! If survivor's own key was demoted
            # (is_current=false) or replaced by another current key (e.g. reclaim_opta / promote_opta_alias),
            # supersede the stale survivor row BEFORE evaluating loser_rows so the newly-current loser key stays active!
            surv_active_provs: set[str] = set()
            for tprov, tkey in surv_active_rows:
                ps = pid_state.get((tprov, tkey))
                demoted_or_moved = ps is not None and (not ps[1] or ps[0] != int(survivor_id))
                surv_holds_other = any(k != tkey for k in surv_current_keys.get(tprov, ()))
                if demoted_or_moved or surv_holds_other:
                    conn.execute(
                        """UPDATE ops.reep_links
                           SET status = 'superseded',
                               status_reason = %s,
                               updated_at = now()
                           WHERE entity_type = %s AND target_provider = %s AND target_key = %s
                             AND status = 'active'""",
                        (reason, entity_type, tprov, tkey),
                    )
                    stats["superseded"] += 1
                else:
                    surv_active_provs.add(tprov)

            active_by_prov: dict[str, list[tuple[str, bool]]] = defaultdict(list)
            for tprov, tkey, st, lver in loser_rows:
                if st == "active":
                    active_by_prov[tprov].append((tkey, bool(lver)))
                elif st == "quarantined":
                    conn.execute(
                        """UPDATE ops.reep_links
                           SET entity_id = %s, updated_at = now()
                           WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                        (survivor_id, entity_type, tprov, tkey),
                    )
                    stats["quarantined_rebound"] += 1
                else:
                    # Already superseded: repoint entity_id to survivor while preserving status & status_reason
                    conn.execute(
                        """UPDATE ops.reep_links
                           SET entity_id = %s, updated_at = now()
                           WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                        (survivor_id, entity_type, tprov, tkey),
                    )

            for tprov, items in sorted(active_by_prov.items()):
                # Deterministic preference: key current on survivor > current on loser > unrecorded > demoted/3rd-entity
                def _rank(item: tuple[str, bool]) -> tuple[int, int, str]:
                    tk, lv = item
                    ps = pid_state.get((tprov, tk))
                    if ps == (int(survivor_id), True):
                        r0 = 0
                    elif ps == (int(loser_id), True):
                        r0 = 1
                    elif ps is None:
                        r0 = 2
                    elif not ps[1]:
                        r0 = 3
                    else:
                        r0 = 4  # held by a 3rd entity
                    return (r0, 0 if lv else 1, tk)

                for tkey, _lver in sorted(items, key=_rank):
                    ps = pid_state.get((tprov, tkey))
                    demoted_or_retired = ps is not None and not ps[1]
                    held_by_other_entity = ps is not None and ps[0] not in (int(loser_id), int(survivor_id))
                    survivor_holds_other = any(k != tkey for k in surv_current_keys.get(tprov, ()))
                    if (tprov in surv_active_provs) or survivor_holds_other or demoted_or_retired or held_by_other_entity:
                        conn.execute(
                            """UPDATE ops.reep_links
                               SET entity_id = %s,
                                   status = 'superseded',
                                   status_reason = %s,
                                   updated_at = now()
                               WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                            (survivor_id, reason, entity_type, tprov, tkey),
                        )
                        stats["superseded"] += 1
                    else:
                        conn.execute(
                            """UPDATE ops.reep_links
                               SET entity_id = %s, updated_at = now()
                               WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                            (survivor_id, entity_type, tprov, tkey),
                        )
                        surv_active_provs.add(tprov)
                        stats["rebound"] += 1

    return stats


def supersede_reep_links_on_delete(
    conn,
    entity_type: str,
    entity_id: int,
    *,
    reason: str = "entity_deleted",
) -> dict[str, int]:
    """Atomically supersede active ops.reep_links rows when an entity is deleted without a survivor (P1-7 / F07).

    Never un-quarantines 'quarantined' rows and never mutates entity_type/entity_id (safe with archive triggers).
    """
    if not _RE_STATUS_REASON.fullmatch(reason):
        raise ValueError(f"Invalid ops.reep_links status_reason: {reason!r}")
    if not _has_reep_links_table(conn):
        return {"superseded": 0}
    tx_owner = conn if hasattr(conn, "transaction") else conn.connection
    with tx_owner.transaction():
        res = conn.execute(
            """UPDATE ops.reep_links
               SET status = 'superseded',
                   status_reason = %s,
                   updated_at = now()
               WHERE entity_type = %s
                 AND entity_id = %s
                 AND status = 'active'""",
            (reason, entity_type, entity_id),
        )
    return {"superseded": int(res.rowcount or 0)}


def rebind_reep_link_key(
    conn,
    entity_type: str,
    provider: str,
    provider_key: str,
    new_entity_id: int | None,
    *,
    is_current: bool = True,
    reason: str = "key_rebound",
) -> dict[str, int]:
    """Update ops.reep_links and ops.provider_links(rule='reep_bridge') when a single key moves/detaches/deletes (PN-100).

    Never un-quarantines 'quarantined' rows. If `new_entity_id is None` (deleted key) or `not is_current`
    (detached/demoted key), marks active rows 'superseded'. Supersedes stale retired active rows on
    `new_entity_id` first so newly-current keys are never inverted to 'superseded'.
    """
    if not _RE_STATUS_REASON.fullmatch(reason):
        raise ValueError(f"Invalid ops.reep_links status_reason: {reason!r}")
    stats = {"rebound": 0, "superseded": 0, "provider_links_rebound": 0}
    if not _has_reep_links_table(conn):
        return stats
    tx_owner = conn if hasattr(conn, "transaction") else conn.connection
    with tx_owner.transaction():
        if new_entity_id is not None:
            # Universal lock order: ops.provider_links BEFORE ops.reep_links!
            pl_r = conn.execute(
                """UPDATE ops.provider_links
                   SET entity_id = %s
                   WHERE entity_type = %s AND provider = %s AND provider_key = %s
                     AND rule = %s AND quarantined_at IS NULL""",
                (new_entity_id, entity_type, provider, provider_key, RULE_REEP_BRIDGE),
            )
            stats["provider_links_rebound"] = int(pl_r.rowcount or 0)

        row = conn.execute(
            """SELECT entity_id, status FROM ops.reep_links
               WHERE entity_type = %s AND target_provider = %s AND target_key = %s
               FOR UPDATE""",
            (entity_type, provider, provider_key),
        ).fetchone()
        if new_entity_id is None:
            if row is not None and row[1] == "active":
                conn.execute(
                    """UPDATE ops.reep_links
                       SET status = 'superseded', status_reason = %s, updated_at = now()
                       WHERE entity_type = %s AND target_provider = %s AND target_key = %s
                         AND status = 'active'""",
                    (reason, entity_type, provider, provider_key),
                )
                stats["superseded"] += 1
            return stats

        if row is not None:
            _old_eid, st = row
            if st == "active":
                has_other_active = False
                if is_current:
                    other_actives = [
                        str(r[0])
                        for r in conn.execute(
                            """SELECT target_key FROM ops.reep_links
                               WHERE entity_type = %s AND target_provider = %s AND entity_id = %s
                                 AND status = 'active' AND target_key <> %s
                               ORDER BY target_key
                               FOR UPDATE""",
                            (entity_type, provider, new_entity_id, provider_key),
                        ).fetchall()
                    ]
                    if other_actives:
                        target_is_current = bool(
                            conn.execute(
                                """SELECT EXISTS (
                                     SELECT 1 FROM core.provider_ids
                                     WHERE entity_type = %s AND provider = %s AND provider_key = %s
                                       AND entity_id = %s AND is_current
                                   )""",
                                (entity_type, provider, provider_key, new_entity_id),
                            ).fetchone()[0]
                        )
                        cur_state = {
                            str(r[0]): (int(r[1]), bool(r[2]))
                            for r in conn.execute(
                                """SELECT provider_key, entity_id, is_current
                                   FROM core.provider_ids
                                   WHERE entity_type = %s AND provider = %s AND provider_key = ANY(%s)""",
                                (entity_type, provider, other_actives),
                            ).fetchall()
                        }
                        for ok_key in other_actives:
                            ps = cur_state.get(ok_key)
                            retired_or_ghost = (
                                (ps is not None and (ps[0] != int(new_entity_id) or not ps[1]))
                                or (ps is None and target_is_current)
                            )
                            if retired_or_ghost:
                                conn.execute(
                                    """UPDATE ops.reep_links
                                       SET status = 'superseded', status_reason = %s, updated_at = now()
                                       WHERE entity_type = %s AND target_provider = %s AND target_key = %s
                                         AND status = 'active'""",
                                    (reason, entity_type, provider, ok_key),
                                )
                                stats["superseded"] += 1
                            else:
                                has_other_active = True
                if not is_current or has_other_active:
                    conn.execute(
                        """UPDATE ops.reep_links
                           SET entity_id = %s, status = 'superseded', status_reason = %s, updated_at = now()
                           WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                        (new_entity_id, reason, entity_type, provider, provider_key),
                    )
                    stats["superseded"] += 1
                else:
                    conn.execute(
                        """UPDATE ops.reep_links
                           SET entity_id = %s, updated_at = now()
                           WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                        (new_entity_id, entity_type, provider, provider_key),
                    )
                    stats["rebound"] += 1
            else:
                conn.execute(
                    """UPDATE ops.reep_links
                       SET entity_id = %s, updated_at = now()
                       WHERE entity_type = %s AND target_provider = %s AND target_key = %s""",
                    (new_entity_id, entity_type, provider, provider_key),
                )
    return stats


def record_reep_derived_link(
    conn,
    *,
    entity_type: str,
    target_provider: str,
    target_key: str,
    entity_id: int,
    reep_id: str,
    release_stamp: str,
    release_sha256: str,
    direction: str = "forward",
    anchor_tier: str = "tier0a",
    anchor_provider: str = "transfermarkt",
    anchor_key: str = "",
    evidence: int = 1,
    lineup_verified: bool = False,
) -> bool:
    """Atomically record a Reep-derived binding in ops.reep_links & ops.provider_links (PN-99 / F08).

    Fail-closed and rolls back its savepoint completely (zero orphan writes) if ops.reep_links is
    absent, or if either ops.reep_links or ops.provider_links is quarantined. Also updates any
    pre-existing non-quarantined ops.provider_links.entity_id to the new owner and supersedes stale
    retired active ops.reep_links rows on entity_id.
    """
    if not _has_reep_links_table(conn):
        return False

    class _AbortDerivedLink(Exception):
        pass

    tx_owner = conn if hasattr(conn, "transaction") else conn.connection
    try:
        with tx_owner.transaction():
            # 1. Universal lock order: upsert ops.provider_links FIRST (abort savepoint if quarantined!)
            pl_row = conn.execute(
                """INSERT INTO ops.provider_links
                     (entity_type, provider, provider_key, entity_id, rule, evidence, linked_at)
                   VALUES (%s, %s, %s, %s, %s, %s, now())
                   ON CONFLICT (entity_type, provider, provider_key) DO UPDATE
                   SET entity_id = EXCLUDED.entity_id,
                       rule = EXCLUDED.rule,
                       evidence = EXCLUDED.evidence,
                       linked_at = now()
                   WHERE ops.provider_links.quarantined_at IS NULL
                   RETURNING entity_id""",
                (entity_type, target_provider, target_key, entity_id, RULE_REEP_BRIDGE, max(0, int(evidence))),
            ).fetchone()
            if pl_row is None:
                raise _AbortDerivedLink()

            # 2. Supersede any stale retired or deleted-ghost active ops.reep_links rows on entity_id
            other_actives = [
                str(r[0])
                for r in conn.execute(
                    """SELECT target_key FROM ops.reep_links
                       WHERE entity_type = %s AND target_provider = %s AND entity_id = %s
                         AND status = 'active' AND target_key <> %s
                       ORDER BY target_key
                       FOR UPDATE""",
                    (entity_type, target_provider, entity_id, target_key),
                ).fetchall()
            ]
            if other_actives:
                target_is_current = bool(
                    conn.execute(
                        """SELECT EXISTS (
                             SELECT 1 FROM core.provider_ids
                             WHERE entity_type = %s AND provider = %s AND provider_key = %s
                               AND entity_id = %s AND is_current
                           )""",
                        (entity_type, target_provider, target_key, entity_id),
                    ).fetchone()[0]
                )
                cur_state = {
                    str(r[0]): (int(r[1]), bool(r[2]))
                    for r in conn.execute(
                        """SELECT provider_key, entity_id, is_current
                           FROM core.provider_ids
                           WHERE entity_type = %s AND provider = %s AND provider_key = ANY(%s)""",
                        (entity_type, target_provider, other_actives),
                    ).fetchall()
                }
                for ok_key in other_actives:
                    ps = cur_state.get(ok_key)
                    retired_or_ghost = (
                        (ps is not None and (ps[0] != int(entity_id) or not ps[1]))
                        or (ps is None and target_is_current)
                    )
                    if retired_or_ghost:
                        conn.execute(
                            """UPDATE ops.reep_links
                               SET status = 'superseded', status_reason = 'reep_derived_replaced', updated_at = now()
                               WHERE entity_type = %s AND target_provider = %s AND target_key = %s
                                 AND status = 'active'""",
                            (entity_type, target_provider, ok_key),
                        )

            # 3. Upsert ops.reep_links SECOND (abort savepoint if quarantined — rolls back step 1 & 2 atomically!)
            row = conn.execute(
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
                   WHERE ops.reep_links.status <> 'quarantined'
                   RETURNING target_key""",
                (
                    entity_type, target_provider, target_key, entity_id, reep_id,
                    release_stamp, release_sha256, direction, anchor_tier,
                    anchor_provider, anchor_key, bool(lineup_verified),
                ),
            ).fetchone()
            if row is None:
                raise _AbortDerivedLink()
            return True
    except _AbortDerivedLink:
        return False


def _player_gender_signal_from_db(conn, player_id: int) -> str | None:
    """Infer tri-state player gender ('men' | 'women' | None) from competitions & teams played in DB."""
    rows = conn.execute(
        """SELECT DISTINCT c.name, t.name
           FROM (
             SELECT season_id, match_id, team_id FROM core.lineup_players WHERE player_id = %s
             UNION
             SELECT season_id, match_id, team_id FROM core.player_match_stats WHERE player_id = %s
           ) u
           JOIN core.matches m ON m.id = u.match_id AND m.season_id = u.season_id
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
           JOIN core.competitions c ON c.id = cs.competition_id
           LEFT JOIN core.teams t ON t.id = u.team_id
           LIMIT 50""",
        (player_id, player_id),
    ).fetchall()
    if not rows:
        return None
    comps = {str(r[0]) for r in rows if r[0]}
    tnames = [str(r[1]) for r in rows if r[1]]
    return infer_gender_signal(tnames, comps)


def _match_ids_gender_signal_from_db(conn, match_ids) -> str | None:
    """Infer tri-state gender ('men' | 'women' | None) from competitions & teams of attested match IDs."""
    mids = [int(m) for m in (match_ids or ()) if m is not None][:50]
    if not mids:
        return None
    rows = conn.execute(
        """SELECT DISTINCT c.name, th.name, ta.name
           FROM core.matches m
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
           JOIN core.competitions c ON c.id = cs.competition_id
           LEFT JOIN core.teams th ON th.id = m.home_team_id
           LEFT JOIN core.teams ta ON ta.id = m.away_team_id
           WHERE m.id = ANY(%s)""",
        (mids,),
    ).fetchall()
    if not rows:
        return None
    comps = {str(r[0]) for r in rows if r[0]}
    tnames = [str(n) for r in rows for n in (r[1], r[2]) if n]
    return infer_gender_signal(tnames, comps)


def verify_reep_player_pair_guards(
    conn,
    reep_index,
    *,
    opta_key: str,
    entity_id: int,
    tm_key: str,
    opta_entity_id: int | None = None,
    opta_match_ids=None,
    corroborated: bool = False,
    require_ledger: bool = True,
) -> tuple[bool, str | None, str | None]:
    """Enforce full Reep v1 guards (ledger, entity quarantine, PN-57 non-circularity, multi-anchor dissent on both entities, gender)
    for stub-merges, Pass 1 Reep adoptions, and Pass 3 Reep helper (PN-99 / P1-10).

    Returns (ok, reep_id, block_reason).
    """
    if reep_index is None or not opta_key or not tm_key:
        return False, None, "missing_input"
    if require_ledger and not _has_reep_links_table(conn):
        return False, None, "missing_reep_links_ledger"

    reep_id, resolved_tm, err = reep_index.resolve_1to1_detailed("player", "opta", opta_key, "transfermarkt")
    if err is not None or not reep_id or str(resolved_tm) != str(tm_key):
        return False, None, err or "reep_mismatch"

    # 1. Entity-level AND key-level quarantine / conflict / pending-review check on BOTH players!
    if _entity_has_live_block(conn, "player", entity_id, "opta", opta_key):
        return False, None, "entity_or_key_blocked"
    if _entity_has_live_block(conn, "player", entity_id, "transfermarkt", tm_key):
        return False, None, "entity_or_key_blocked"
    if opta_entity_id is not None and opta_entity_id != entity_id:
        if _entity_has_live_block(conn, "player", opta_entity_id, "opta", opta_key):
            return False, None, "opta_entity_blocked"

    # 2. PN-57 non-circularity: TM anchor on entity_id (and Opta key on opta_entity_id) MUST NOT be Reep-created!
    reep_created = load_reep_created_keys(conn, "player")
    if ("transfermarkt", tm_key) in reep_created:
        return False, None, "pn57_circular_anchor"
    if opta_entity_id is not None and ("opta", opta_key) in reep_created:
        return False, None, "pn57_circular_opta"

    # 3. Full multi-anchor dissent evaluation on all non-Opta anchors of entity_id AND opta_entity_id
    if hasattr(reep_index, "resolve_reep_id") and hasattr(reep_index, "slices"):
        anchors = [
            (str(r[0]), str(r[1]))
            for r in conn.execute(
                """SELECT provider::text, provider_key
                   FROM core.provider_ids
                   WHERE entity_type = 'player' AND entity_id = %s AND is_current
                     AND provider IN ('transfermarkt', 'wikidata')""",
                (entity_id,),
            ).fetchall()
        ]
        guard_q: set[tuple[str, str]] = set()
        for p_, k_ in conn.execute(
            """SELECT provider::text, provider_key FROM ops.provider_links
               WHERE entity_type = 'player' AND entity_id = %s AND quarantined_at IS NOT NULL""",
            (entity_id,),
        ).fetchall():
            guard_q.add((str(p_), str(k_)))
        if _has_reep_links_table(conn):
            for p_, k_ in conn.execute(
                """SELECT target_provider::text, target_key FROM ops.reep_links
                   WHERE entity_type = 'player' AND entity_id = %s AND status = 'quarantined'""",
                (entity_id,),
            ).fetchall():
                guard_q.add((str(p_), str(k_)))
        winner, veto_reason, _dissent_keys = _evaluate_entity_anchors(
            reep_index,
            "player",
            anchors,
            entity_blocked=False,
            quarantined_keys=guard_q,
            reep_created_keys=reep_created,
            tier0a_providers=("transfermarkt",),
            tier0b_providers=("wikidata",),
            target_provider="opta",
        )
        if veto_reason is not None or winner is None:
            return False, None, veto_reason or "anchor_veto"
        w_rid, w_okey, _w_tier, _w_aprov, _w_akey = winner
        if w_rid != reep_id or w_okey != opta_key:
            return False, None, "anchor_target_mismatch"

        # P2-1(a): Check dissenting Transfermarkt/Wikidata anchors on opta_entity_id too!
        if opta_entity_id is not None and opta_entity_id != entity_id:
            o_anchors = [
                (str(r[0]), str(r[1]))
                for r in conn.execute(
                    """SELECT provider::text, provider_key
                       FROM core.provider_ids
                       WHERE entity_type = 'player' AND entity_id = %s AND is_current
                         AND provider IN ('transfermarkt', 'wikidata')""",
                    (opta_entity_id,),
                ).fetchall()
            ]
            for o_prov, o_key in o_anchors:
                o_rid, o_err = reep_index.resolve_reep_id("player", o_prov, o_key)
                if o_err == "cardinality_skip" or (o_rid is not None and o_rid != reep_id):
                    return False, None, "opta_anchor_dissent"

    # 4. Tri-state gender guard (compares Reep entity gender against DB competition/team signals & opta_match_ids)
    reep_gender = None
    entities_map = getattr(reep_index, "entities", None)
    if isinstance(entities_map, dict):
        meta = entities_map.get(reep_id)
        if meta is not None:
            reep_gender = getattr(meta, "gender", None)
    opta_gender = _player_gender_signal_from_db(conn, opta_entity_id) if opta_entity_id is not None else None
    if opta_gender is None and opta_match_ids:
        opta_gender = _match_ids_gender_signal_from_db(conn, opta_match_ids)
    vega_gender = _player_gender_signal_from_db(conn, entity_id)
    eff_corroborated = bool(corroborated) or (opta_gender is not None and opta_gender == vega_gender)
    if reep_gender is not None or (opta_gender is not None and vega_gender is not None):
        g_ok, _is_hard = reep_player_gender_compatible(
            reep_gender, opta_gender, vega_gender, corroborated=eff_corroborated,
        )
        if not g_ok:
            return False, None, "gender_mismatch"

    return True, str(reep_id), None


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


def _load_player_competitions(conn, player_ids: list[int], *, chunk_size: int = 500) -> dict[int, set[str]]:
    """Load distinct competition names per player with partition pruning on core.lineup_players(season_id) (F16)."""
    out: dict[int, set[str]] = defaultdict(set)
    if not player_ids:
        return out
    active_seasons = sorted({
        int(r[0])
        for r in conn.execute(
            """WITH distinct_seasons AS (
                 SELECT DISTINCT cs.season_id
                 FROM core.competition_seasons cs
                 WHERE cs.season_id IS NOT NULL
               )
               SELECT ds.season_id
               FROM distinct_seasons ds
               WHERE EXISTS (
                 SELECT 1 FROM core.lineup_players lp
                 WHERE lp.season_id = ds.season_id
               )"""
        )
        if r[0] is not None
    })
    if not active_seasons:
        return out
    unique_pids = sorted(set(player_ids))
    for start in range(0, len(unique_pids), chunk_size):
        batch = unique_pids[start:start + chunk_size]
        for pid, cname in conn.execute(
            """SELECT DISTINCT lp.player_id, c.name
               FROM core.lineup_players lp
               JOIN core.matches m ON m.id = lp.match_id AND m.season_id = lp.season_id
               JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
               JOIN core.competitions c ON c.id = cs.competition_id
               WHERE lp.season_id = ANY(%s)
                 AND lp.player_id = ANY(%s)""",
            (active_seasons, batch),
        ):
            if cname:
                out[pid].add(cname)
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

    cand_pids = sorted(anchors_by_pid.keys())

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

    # Defer pruned core.lineup_players scan strictly to surviving unique candidates (F16)
    surviving_pids = sorted({
        cand_list[0][0] for cand_list in raw_by_opta.values() if len(cand_list) == 1
    })
    vega_player_comps = _load_player_competitions(conn, surviving_pids) if surviving_pids else {}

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

def _new_precision_bucket() -> dict:
    return {
        "checked": 0,
        "reep_agrees_count": 0,
        "reep_disagrees_count": 0,
        "reep_missing_count": 0,
        "reep_cardinality_skip_count": 0,
        "ambiguity_count": 0,
        "unresolved_count": 0,
        "independent_cohort_total": 0,
        "excluded_reep_created_count": 0,
        "excluded_quarantined_count": 0,
        "precision_pct": None,
        "coverage_pct": None,
        "ambiguity_rate_pct": None,
        "missing_rate_pct": None,
        "precision_gate_passed": False,
    }


def _audit_existing_dual_linked_precision(conn, reep_index: ReepIndex) -> tuple[dict, list[dict]]:
    """Measure live Reep agreement vs disagreement strictly on independently-linked teams & players (P1-8 / F08).

    Excludes Reep-created pairs (ops.reep_links / ops.provider_links(rule='reep_bridge')) from the ground-truth
    precision denominator so Reep never self-agrees, and reports coverage + missing/non-bijective ambiguities.
    """
    precision: dict[str, dict[str, dict]] = {
        "team": {
            "tier0a": _new_precision_bucket(),
            "tier0b": _new_precision_bucket(),
            "by_provider": {},
        },
        "player": {
            "tier0a": _new_precision_bucket(),
            "tier0b": _new_precision_bucket(),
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
            tier = "tier0a" if aprob in tier0a_provs else "tier0b"
            tier_bucket = precision[et][tier]
            prov_bucket = precision[et]["by_provider"].setdefault(aprob, _new_precision_bucket())

            # F08: NEVER include Reep-created pairs (forward Opta OR reverse anchor) in precision ground truth!
            if (("opta", opta_key) in guard.reep_created_keys) or ((aprob, akey) in guard.reep_created_keys):
                tier_bucket["excluded_reep_created_count"] += 1
                prov_bucket["excluded_reep_created_count"] += 1
                continue

            is_q = (aprob, akey) in guard.quarantined_keys or eid in guard.blocked_entity_ids
            rid, reep_opta, err = reep_index.resolve_1to1_detailed(et, aprob, akey, "opta")
            # For headline live precision, count non-quarantined anchors; still surface disagreements on quarantined too!
            if is_q:
                tier_bucket["excluded_quarantined_count"] += 1
                prov_bucket["excluded_quarantined_count"] += 1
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
            miss = bucket["reep_missing_count"]
            amb = bucket["reep_cardinality_skip_count"]
            indep_total = chk + miss + amb
            bucket["ambiguity_count"] = amb
            bucket["unresolved_count"] = miss + amb
            bucket["independent_cohort_total"] = indep_total
            bucket["precision_pct"] = round(100.0 * bucket["reep_agrees_count"] / chk, 3) if chk > 0 else None
            bucket["coverage_pct"] = round(100.0 * chk / indep_total, 3) if indep_total > 0 else None
            bucket["ambiguity_rate_pct"] = round(100.0 * amb / indep_total, 3) if indep_total > 0 else None
            bucket["missing_rate_pct"] = round(100.0 * miss / indep_total, 3) if indep_total > 0 else None
            bucket["precision_gate_passed"] = bool(
                chk > 0 and bucket["reep_agrees_count"] * 1000 >= chk * 995
            )

    return precision, sample_disagreements


def run_reep_audit(
    conn,
    reep_index: ReepIndex | None,
    *,
    bio_map: dict[str, dict] | None = None,
    started_monotonic: float | None = None,
    prepare_seconds: float | None = None,
    build_index_seconds: float | None = None,
) -> dict:
    """Phase 1A read-only live precision & incremental funnel audit strictly under SET TRANSACTION READ ONLY (PN-59, F16).

    NEVER calls apply_resolved_reviews() and NEVER mutates any table.
    """
    t0 = time.monotonic()
    if reep_index is None:
        return {
            "mode": "reep-audit",
            "status": "degraded",
            "reep_status": "degraded",
            "read_only": True,
            "error": "reep_index_unavailable",
            "resource": {
                "peak_rss_mib": _rss_mib(),
                "elapsed_seconds": round(time.monotonic() - (started_monotonic if started_monotonic is not None else t0), 3),
            },
        }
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

    now_m = time.monotonic()
    db_elapsed = round(now_m - t0, 3)
    total_elapsed = round(now_m - (started_monotonic if started_monotonic is not None else t0), 3)
    res_block: dict[str, object] = {
        "peak_rss_mib": _rss_mib(),
        "elapsed_seconds": total_elapsed,
        "db_audit_seconds": db_elapsed,
    }
    if prepare_seconds is not None:
        res_block["prepare_seconds"] = round(float(prepare_seconds), 3)
    if build_index_seconds is not None:
        res_block["build_index_seconds"] = round(float(build_index_seconds), 3)

    return {
        "mode": "reep-audit",
        "status": "ok",
        "reep_status": "ok",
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
        "resource": res_block,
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
                norm_pc_cc = _canonical_country_code(pc_cc) if any(ch.isalpha() for ch in pc_cc) else None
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

    players_to_queue: list[tuple[str, int, str, str]] = []
    players_to_promote: list[tuple[str, int, str, str, str]] = []
    player_eligible = 0
    player_bijection = 0
    seen_tm_players: set[str] = set()

    # Stage 1: Filter strictly by anchor/bijection/unclaimed/quarantine BEFORE querying entity_names & core.lineup_players (F16)
    rev_player_cands: list[tuple[int, str | None, date | None, str, str, str, ReepEntityMeta | None]] = []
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
        rev_player_cands.append((pid, pname, pdob, opta_key, rid, tm_key, meta_p))

    player_extra_names: dict[int, list[str]] = defaultdict(list)
    player_comps: dict[int, set[str]] = {}
    if rev_player_cands:
        cand_rev_pids = sorted({c[0] for c in rev_player_cands})
        for eid, nm in conn.execute(
            "SELECT entity_id, name FROM core.entity_names WHERE entity_type='player' AND entity_id = ANY(%s)",
            (cand_rev_pids,),
        ):
            if nm:
                player_extra_names[eid].append(nm)
        gender_check_pids = sorted({
            c[0] for c in rev_player_cands if c[6] is not None and c[6].gender in ("men", "women")
        })
        if gender_check_pids:
            player_comps = _load_player_competitions(conn, gender_check_pids)

    for pid, pname, pdob, opta_key, rid, tm_key, meta_p in rev_player_cands:
        if tm_key in seen_tm_players:
            vetoes["ownership_discrepancy"] += 1
            continue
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
    try:
        return _stage_reverse_transfermarkt_reads_impl(
            conn, reep_index, max_players=max_players, max_clubs=max_clubs, now=now,
        )
    except Exception as exc:
        _record_reep_load_state("degraded", stamp=None, error=f"{type(exc).__name__}: {str(exc)[:300]}")
        raise


def _stage_reverse_transfermarkt_reads_impl(
    conn,
    reep_index: ReepIndex,
    *,
    max_players: int = 2000,
    max_clubs: int = 200,
    now: datetime | None = None,
) -> dict:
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
    try:
        return _promote_staged_reverse_transfermarkt_impl(conn, reep_index, dry_run=dry_run)
    except Exception as exc:
        _record_reep_load_state("degraded", stamp=None, error=f"{type(exc).__name__}: {str(exc)[:300]}")
        raise


def _promote_staged_reverse_transfermarkt_impl(
    conn,
    reep_index: ReepIndex,
    *,
    dry_run: bool = False,
) -> dict:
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
    try:
        return _generate_stub_merge_reviews_impl(conn, reep_index, dry_run=dry_run)
    except Exception as exc:
        _record_reep_load_state("degraded", stamp=None, error=f"{type(exc).__name__}: {str(exc)[:300]}")
        raise


def _generate_stub_merge_reviews_impl(conn, reep_index: ReepIndex, *, dry_run: bool = False) -> dict:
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
    reep_index: ReepIndex | None,
    *,
    release_files: ReepReleaseFiles | None = None,
    dry_run: bool = False,
    reverse_tm: bool = True,
    max_tm_players: int = 2000,
    max_tm_clubs: int = 200,
    started_monotonic: float | None = None,
    prepare_seconds: float | None = None,
    build_index_seconds: float | None = None,
) -> dict:
    """Standalone --mode reep-bridge entry point sharing the vega_v2_panna_sync advisory lock (PN-59/PN-60, P1-7, F16)."""
    if reep_index is None:
        return {
            "status": "degraded",
            "reep_status": "degraded",
            "mode": "reep-bridge",
            "dry_run": bool(dry_run),
            "error": "reep_index_unavailable",
        }
    if dry_run:
        audit = run_reep_audit(
            conn,
            reep_index,
            started_monotonic=started_monotonic,
            prepare_seconds=prepare_seconds,
            build_index_seconds=build_index_seconds,
        )
        audit["mode"] = "reep-bridge"
        audit["dry_run"] = True
        return audit

    if not _has_reep_links_table(conn):
        return {
            "status": "error",
            "reep_status": "degraded",
            "mode": "reep-bridge",
            "dry_run": False,
            "error": "missing_reep_links_ledger",
        }

    got_lock = bool(
        conn.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0]
    )
    if not got_lock:
        return {"status": "locked", "reep_status": "ok", "mode": "reep-bridge", "dry_run": False}

    try:
        t0 = time.monotonic()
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
        now_m = time.monotonic()
        res_block: dict[str, object] = {
            "peak_rss_mib": _rss_mib(),
            "elapsed_seconds": round(now_m - (started_monotonic if started_monotonic is not None else t0), 3),
            "db_bridge_seconds": round(now_m - t0, 3),
        }
        if prepare_seconds is not None:
            res_block["prepare_seconds"] = round(float(prepare_seconds), 3)
        if build_index_seconds is not None:
            res_block["build_index_seconds"] = round(float(build_index_seconds), 3)
        return {
            "status": "ok",
            "reep_status": "ok",
            "mode": "reep-bridge",
            "dry_run": False,
            "release": {"stamp": reep_index.stamp, "sha256": reep_index.release_sha256},
            "reverse_tm_staged": staged,
            "reverse_tm_promoted": promoted,
            "stub_merge_reviews": stubs,
            "peak_rss_mib": res_block["peak_rss_mib"],
            "resource": res_block,
        }
    finally:
        if not conn.closed:
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")
            except Exception:
                pass
