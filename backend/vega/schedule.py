"""Regional night-window scheduling for heavy worker batch work.

Heavy batch calculations (daily Elo/player/club models, round closures, Monte Carlo
season projections) saturate db.t4g.medium when triggered during peak European daytime.
When enabled (`VEGA_SCHEDULE_WINDOWS=1` or `--schedule-windows`), this module restricts:

1. Global heavy passes (`due_seasons`, Elo, Score Vega rankings, xG, embeddings,
   complementary sources, `DAILY_ONCE_STEPS`, `award`) to the global night window
   `01:00-05:00 UTC` (`02:00-06:00` CET / `03:00-07:00` CEST).
2. Per-edition regional batch work (`rounds.refresh`, `forecast.refresh` for closed or
   amended rounds) to five non-overlapping regional night windows centered on ~03:00
   local time, leaving European daytime (`11:00-17:00 UTC`) and European match prime
   time (`20:00-22:00 UTC`) completely free of scheduled heavy batch runs.

Real-time score/detail collection, incremental match grades & rollups (`calc_loop`),
live lineup forecasts, and lightweight `probable_lineups` are never gated by this module.
"""

from datetime import datetime, timezone
import os

DEFAULT_REGION = "europe_africa"

# Global heavy daily pass: 01:00-05:00 UTC (02:00-06:00 CET / 03:00-07:00 CEST).
GLOBAL_NIGHT_WINDOW_UTC = (1, 5)

# Five pairwise-disjoint UTC [start_hour, end_hour) windows targeting ~03:00 local time.
# Midnight-wrapping windows have start_hour > end_hour (e.g. 22:00-01:00 UTC).
# Quiet UTC hours (zero scheduled heavy batches): 11:00-17:00 UTC and 20:00-22:00 UTC.
REGION_WINDOWS_UTC = {
    "europe_africa": (1, 5),   # 02h-06h CET / 03h-07h CEST · 01h-05h London · 03h-07h Cairo/Johannesburg
    "americas_east": (5, 8),   # 02h-05h Sao Paulo/Buenos Aires · 00h-03h New York/Bogota/Lima
    "americas_west": (8, 11),  # 02h-05h Mexico City · 00h-03h Los Angeles
    "asia_oceania": (17, 20),  # 02h-05h Tokyo/Seoul · 03h-06h/04h-07h Sydney · 01h-04h Beijing
    "middle_east": (22, 1),    # 01h-04h Riyadh/Doha · 02h-05h Dubai · 03h-06h Astana/Tashkent
}

# Both FIFA 3-letter codes (used by core.competitions.country_code) and ISO-3166 alpha-3 aliases.
_REGION_COUNTRIES = {
    "europe_africa": (
        # International & European/African confederations
        "UEFA", "CAF", "EUR", "INT", "INT-2", "FIFA", "WORLD",
        # Europe
        "ALB", "AND", "AUT", "BEL", "BIH", "BLR", "BUL", "BGR", "CRO", "HRV",
        "CYP", "CZE", "DEN", "DNK", "ENG", "GBR", "ESP", "EST", "FIN", "FRA",
        "FRO", "GER", "DEU", "GIB", "GRE", "GRC", "HUN", "IRE", "IRL", "ISL",
        "ISR", "ITA", "KOS", "LIE", "LTU", "LUX", "LVA", "LAT", "MDA", "MKD",
        "MLT", "MNE", "NED", "NLD", "NIR", "NOR", "POL", "POR", "PRT", "ROU",
        "ROM", "RUS", "SCO", "SMR", "SRB", "SUI", "CHE", "SVK", "SVN", "SLO",
        "SWE", "TUR", "UKR", "WAL",
        # Africa
        "ALG", "DZA", "ANG", "AGO", "BEN", "BFA", "BWA", "CMR", "CPV", "CIV",
        "COD", "COG", "EGY", "ETH", "GAB", "GHA", "GIN", "KEN", "LBY", "MAR",
        "MLI", "MOZ", "NAM", "NGA", "RSA", "ZAF", "SEN", "SDN", "TAN", "TZA",
        "TGO", "TUN", "UGA", "ZAM", "ZMB", "ZIM", "ZWE",
    ),
    "americas_east": (
        "CONMEBOL",
        "ARG", "BOL", "BRA", "CAN", "CHI", "CHL", "COL", "ECU", "GUY",
        "PAR", "PRY", "PER", "SUR", "URU", "URY", "USA", "VEN",
    ),
    "americas_west": (
        "CONCACAF",
        "MEX", "BLZ", "CRC", "CRI", "CUB", "DOM", "ESA", "SLV", "GUA",
        "GTM", "HAI", "HTI", "HON", "HND", "JAM", "NCA", "NIC", "PAN", "PUR",
        "PRI", "TRI", "TTO",
    ),
    "asia_oceania": (
        "AFC", "OFC",
        "AUS", "BAN", "BGD", "CHN", "FIJ", "FJI", "HKG", "IDN", "IND",
        "JPN", "KHM", "KOR", "LAO", "MAC", "MAS", "MYS", "MMR", "MNG", "NPL",
        "NZL", "PAK", "PHI", "PHL", "PRK", "SIN", "SGP", "SRI", "LKA", "THA",
        "TPE", "TWN", "VIE", "VNM",
    ),
    "middle_east": (
        "KSA", "SAU", "QAT", "UAE", "ARE", "ARM", "AZE", "BHR", "GEO", "IRN",
        "IRI", "IRQ", "JOR", "KAZ", "KGZ", "KUW", "KWT", "LBN", "LIB", "OMA",
        "OMN", "PLE", "PSE", "SYR", "TJK", "TKM", "UZB", "YEM",
    ),
}

COUNTRY_TO_REGION = {
    code: region
    for region, codes in _REGION_COUNTRIES.items()
    for code in codes
}

_TRUTHY = frozenset(("1", "true", "yes", "on"))


def _hours_in_window(start_hour, end_hour):
    if not (0 <= start_hour < 24 and 0 <= end_hour <= 24) or start_hour == end_hour:
        raise ValueError(f"invalid UTC window ({start_hour!r}, {end_hour!r})")
    if start_hour < end_hour:
        return set(range(start_hour, end_hour))
    return set(range(start_hour, 24)) | set(range(0, end_hour))


def _validate_windows():
    seen = {}
    for region, (start_h, end_h) in REGION_WINDOWS_UTC.items():
        for h in _hours_in_window(start_h, end_h):
            if h in seen:
                raise ValueError(f"overlapping regional windows at UTC hour {h}: {seen[h]} vs {region}")
            seen[h] = region
    _hours_in_window(*GLOBAL_NIGHT_WINDOW_UTC)


_validate_windows()


def enabled_from_env(environ=None):
    """Return True when VEGA_SCHEDULE_WINDOWS is enabled in the environment."""
    env = os.environ if environ is None else environ
    raw = (env.get("VEGA_SCHEDULE_WINDOWS") or "").strip().lower()
    return raw in _TRUTHY


def _utc_hour(now):
    if not isinstance(now, datetime):
        raise TypeError("now must be a datetime")
    utc_now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    return utc_now.hour


def in_utc_window(now, start_hour, end_hour):
    """True when `now` (converted to UTC) falls inside `[start_hour, end_hour)` (supports midnight wrap)."""
    hour = _utc_hour(now)
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    return hour >= start_hour or hour < end_hour


def region_of(country_code):
    """Map a competition `country_code` (FIFA/ISO-3/confederation) to its schedule region."""
    if not country_code:
        return DEFAULT_REGION
    return COUNTRY_TO_REGION.get(str(country_code).strip().upper(), DEFAULT_REGION)


def active_regions(now):
    """Frozenset of regions currently in their ~03:00 local night window at `now`."""
    return frozenset(
        region
        for region, (start_h, end_h) in REGION_WINDOWS_UTC.items()
        if in_utc_window(now, start_h, end_h)
    )


def in_global_night_window(now):
    """True when `now` is inside the global heavy daily pass night window (01:00-05:00 UTC)."""
    return in_utc_window(now, *GLOBAL_NIGHT_WINDOW_UTC)


def is_country_in_night_window(country_code, now):
    """True when `country_code`'s region is currently in its night window at `now`."""
    return region_of(country_code) in active_regions(now)


def window_signature(now):
    """Compact token of the active schedule state at `now` (changes whenever a window opens/closes)."""
    return (in_global_night_window(now), tuple(sorted(active_regions(now))))
