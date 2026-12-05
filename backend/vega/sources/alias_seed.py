"""Read-only loader for legacy club & national-team alias seed data (`data/team_aliases_seed.json`).

At runtime, PostgreSQL `core.entity_names` (including `kind='historical'` and `kind='alias'`)
and `ops.identity_review` are the authoritative source of truth. Do NOT add new clubs to Python
source files or to this seed JSON — manage them directly in PostgreSQL via
`python3 -m vega.panna --mode entity-alias` or `--mode resolve-item`.
"""

from functools import lru_cache
import json
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

SEED_PATH = Path(__file__).resolve().parent / "data" / "team_aliases_seed.json"


@lru_cache(maxsize=1)
def _load_seed() -> dict:
    return json.loads(SEED_PATH.read_text(encoding="utf-8"))


def mapping(section: str) -> Mapping[str, str]:
    """Return an immutable mapping for a dictionary section of `team_aliases_seed.json`."""
    data = _load_seed()[section]
    if not isinstance(data, dict):
        raise TypeError(f"Seed section {section!r} is not a mapping")
    return MappingProxyType(dict(data))


def pairs(section: str) -> tuple[tuple[str, str], ...]:
    """Return an immutable tuple of `(src, dst)` pairs for a pair-list seed section."""
    data = _load_seed()[section]
    if not isinstance(data, list):
        raise TypeError(f"Seed section {section!r} is not a list")
    return tuple((str(a), str(b)) for a, b in data)
