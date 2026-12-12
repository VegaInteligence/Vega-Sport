"""Lossless score-grid codec, derived market settlements, common support, and Gate C checks.

Implements the exact distribution storage and verification contract for `ml_shadow.forecast_issues`
(GPT-6.3 Astra §12.3, §12.8, §25 Gate C):
- IEEE-754 float64 little-endian row-major `(home, away)` binary encoding:
  - 17x17 challenger grid: exactly 2,312 bytes
  - 11x11 incumbent grid:  exactly 968 bytes
- Common-support `0..10+` collapse for paired `ScoreLL` comparison (never zero-padding incumbent).
- Gate C conditional-tilt (1X2-preserving) and shared-goal-tilt (margin & handicap-preserving)
  transformations and proper scoring rules.
"""

from __future__ import annotations

import hashlib
import math
import struct
from typing import Any, Sequence

SUPPORTED_GRID_SIZES = frozenset({11, 17})
GRID_FORMAT = "float64_le"
AXIS_ORDER = "row_major_home_away"
TAIL_POLICIES = frozenset({"truncate_and_renormalize", "tail_bin_lumped"})
MASS_TOLERANCE = 1e-9
DEFAULT_ASIAN_HANDICAP_LINES = (-1.5, -1.0, -0.5, 0.0, 0.5, 1.0, 1.5)


class GridValidationError(ValueError):
    """Raised when a score-grid distribution violates structural, mass, or checksum invariants."""


def validate_score_grid(
    grid: Sequence[Sequence[float]],
    *,
    expected_size: int | None = None,
    mass_tolerance: float = MASS_TOLERANCE,
) -> tuple[tuple[float, ...], ...]:
    """Validate an NxN score grid (N in {11, 17}) with finite nonnegative cells summing to 1."""
    if not isinstance(grid, Sequence) or isinstance(grid, (str, bytes, bytearray)):
        raise GridValidationError("grid must be a 2D sequence of floats")
    n = len(grid)
    if n not in SUPPORTED_GRID_SIZES:
        raise GridValidationError(f"Unsupported grid size {n}x{n}; expected one of {sorted(SUPPORTED_GRID_SIZES)}")
    if expected_size is not None and n != expected_size:
        raise GridValidationError(f"Expected {expected_size}x{expected_size} grid, got {n}x{n}")

    rows: list[tuple[float, ...]] = []
    total = 0.0
    for i, row in enumerate(grid):
        if not isinstance(row, Sequence) or isinstance(row, (str, bytes, bytearray)) or len(row) != n:
            raise GridValidationError(f"Row {i} length mismatch; expected {n}")
        parsed_row: list[float] = []
        for j, val in enumerate(row):
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise GridValidationError(f"Non-numeric probability at ({i}, {j}): {val!r}")
            fval = float(val)
            if not math.isfinite(fval):
                raise GridValidationError(f"Non-finite probability at ({i}, {j}): {fval!r}")
            if fval < 0.0:
                raise GridValidationError(f"Negative probability at ({i}, {j}): {fval!r}")
            parsed_row.append(fval)
            total += fval
        rows.append(tuple(parsed_row))

    if abs(total - 1.0) > mass_tolerance:
        raise GridValidationError(
            f"Grid probability mass {total:.15f} deviates from 1.0 by {abs(total - 1.0):.3e} (> {mass_tolerance:.1e})"
        )
    return tuple(rows)


def encode_score_grid(
    grid: Sequence[Sequence[float]],
    *,
    expected_size: int | None = None,
    mass_tolerance: float = MASS_TOLERANCE,
) -> tuple[bytes, bytes, int]:
    """Serialize a validated score grid to little-endian float64 bytes plus its SHA-256 digest."""
    norm = validate_score_grid(grid, expected_size=expected_size, mass_tolerance=mass_tolerance)
    n = len(norm)
    flat = [cell for row in norm for cell in row]
    payload = struct.pack(f"<{n * n}d", *flat)
    return payload, hashlib.sha256(payload).digest(), n


def decode_score_grid(
    payload: bytes | bytearray | memoryview,
    *,
    rows: int,
    cols: int,
    expected_sha256: bytes | bytearray | memoryview | None = None,
    mass_tolerance: float = MASS_TOLERANCE,
) -> tuple[tuple[float, ...], ...]:
    """Decode and validate a little-endian float64 grid payload."""
    if rows != cols or rows not in SUPPORTED_GRID_SIZES:
        raise GridValidationError(f"Unsupported grid dimensions {rows}x{cols}")
    raw = bytes(payload)
    expected_bytes = rows * cols * 8
    if len(raw) != expected_bytes:
        raise GridValidationError(
            f"Grid payload length {len(raw)} does not match {rows}x{cols}x8 ({expected_bytes} bytes)"
        )
    if expected_sha256 is not None:
        actual_sha = hashlib.sha256(raw).digest()
        if actual_sha != bytes(expected_sha256):
            raise GridValidationError(
                f"Grid SHA-256 mismatch: expected {bytes(expected_sha256).hex()}, got {actual_sha.hex()}"
            )
    flat = struct.unpack(f"<{rows * cols}d", raw)
    matrix = tuple(tuple(flat[i * cols : (i + 1) * cols]) for i in range(rows))
    return validate_score_grid(matrix, expected_size=rows, mass_tolerance=mass_tolerance)


def collapse_grid_to_support(
    grid: Sequence[Sequence[float]],
    *,
    max_goals: int = 10,
    mass_tolerance: float = MASS_TOLERANCE,
) -> tuple[tuple[float, ...], ...]:
    """Collapse a validated grid onto common `0..max_goals+` support (never zero-pads smaller grids)."""
    norm = validate_score_grid(grid, mass_tolerance=mass_tolerance)
    n = len(norm)
    target = max_goals + 1
    if target not in SUPPORTED_GRID_SIZES:
        raise GridValidationError(f"Unsupported target support size {target}x{target}")
    if n < target:
        raise GridValidationError(
            f"Refusing to zero-pad {n}x{n} grid up to {target}x{target} (Astra §12.8)"
        )
    if n == target:
        return norm
    acc = [[0.0] * target for _ in range(target)]
    for i in range(n):
        ti = i if i < max_goals else max_goals
        for j in range(n):
            tj = j if j < max_goals else max_goals
            acc[ti][tj] += norm[i][j]
    return validate_score_grid(acc, expected_size=target, mass_tolerance=mass_tolerance)


def asian_handicap_settlement(
    grid: Sequence[Sequence[float]],
    line: float,
) -> dict[str, float]:
    """Compute exact home Asian handicap settlement probabilities for half- or whole-goal lines.

    For home handicap `line` (e.g. -0.5, 0.0, +0.5, -1.0, -1.5):
    - adjusted margin = (home_goals - away_goals) + line
    - > 0 -> home win, == 0 -> push, < 0 -> away win.
    """
    norm = validate_score_grid(grid)
    n = len(norm)
    scaled_line = round(line * 2)
    if abs(line * 2 - scaled_line) > 1e-9:
        raise ValueError(f"Fixed Asian handicap line must be a half- or integer-goal line (got {line!r})")
    p_win = 0.0
    p_push = 0.0
    p_lose = 0.0
    for i in range(n):
        for j in range(n):
            adj2 = 2 * (i - j) + scaled_line
            p = norm[i][j]
            if adj2 > 0:
                p_win += p
            elif adj2 == 0:
                p_push += p
            else:
                p_lose += p
    return {"line": float(line), "home_win": p_win, "push": p_push, "away_win": p_lose}


def derive_grid_markets(
    grid: Sequence[Sequence[float]],
    *,
    asian_handicap_lines: Sequence[float] = DEFAULT_ASIAN_HANDICAP_LINES,
) -> dict[str, Any]:
    """Independently derive 1X2, OU2.5, BTTS, expected goals, signed margins, and fixed AH settlements."""
    norm = validate_score_grid(grid)
    n = len(norm)
    p_home = 0.0
    p_draw = 0.0
    p_away = 0.0
    p_over_25 = 0.0
    p_btts = 0.0
    exp_h = 0.0
    exp_a = 0.0
    best_p = -1.0
    best_score = (0, 0)
    margins: dict[int, float] = {}

    for i in range(n):
        for j in range(n):
            p = norm[i][j]
            if i > j:
                p_home += p
            elif i == j:
                p_draw += p
            else:
                p_away += p
            if i + j >= 3:
                p_over_25 += p
            if i >= 1 and j >= 1:
                p_btts += p
            exp_h += i * p
            exp_a += j * p
            d = i - j
            margins[d] = margins.get(d, 0.0) + p
            if p > best_p:
                best_p = p
                best_score = (i, j)

    return {
        "p_home": p_home,
        "p_draw": p_draw,
        "p_away": p_away,
        "p_over_25": p_over_25,
        "p_btts": p_btts,
        "expected_home_goals": exp_h,
        "expected_away_goals": exp_a,
        "likely_score": best_score,
        "margin_probs": margins,
        "asian_handicaps": {
            float(line): asian_handicap_settlement(norm, float(line))
            for line in asian_handicap_lines
        },
    }


def apply_conditional_score_tilt(
    grid: Sequence[Sequence[float]],
    *,
    beta_total: float,
) -> tuple[tuple[float, ...], ...]:
    """Tilt total goals within each 1X2 branch separately, strictly preserving 1X2 probabilities (Gate C)."""
    norm = validate_score_grid(grid)
    n = len(norm)
    out = [[0.0] * n for _ in range(n)]
    for branch in ("H", "D", "A"):
        orig_mass = 0.0
        tilted_mass = 0.0
        cells = []
        for i in range(n):
            for j in range(n):
                if (branch == "H" and i > j) or (branch == "D" and i == j) or (branch == "A" and i < j):
                    p = norm[i][j]
                    orig_mass += p
                    w = p * math.exp(beta_total * (i + j))
                    tilted_mass += w
                    cells.append((i, j, w))
        if tilted_mass > 0.0:
            scale = orig_mass / tilted_mass
            for i, j, w in cells:
                out[i][j] = w * scale
    return validate_score_grid(out, expected_size=n)


def apply_shared_goal_tilt(
    grid: Sequence[Sequence[float]],
    *,
    gamma: float,
) -> tuple[tuple[float, ...], ...]:
    """Tilt shared goals `min(i, j)` within each signed margin `d = i - j`, preserving every margin & AH (Gate C)."""
    norm = validate_score_grid(grid)
    n = len(norm)
    out = [[0.0] * n for _ in range(n)]
    for d in range(-(n - 1), n):
        orig_mass = 0.0
        tilted_mass = 0.0
        cells = []
        for i in range(n):
            j = i - d
            if 0 <= j < n:
                p = norm[i][j]
                orig_mass += p
                w = p * math.exp(gamma * min(i, j))
                tilted_mass += w
                cells.append((i, j, w))
        if tilted_mass > 0.0:
            scale = orig_mass / tilted_mass
            for i, j, w in cells:
                out[i][j] = w * scale
    return validate_score_grid(out, expected_size=n)


def score_log_loss(
    grid: Sequence[Sequence[float]],
    home_goals: int,
    away_goals: int,
    *,
    eps: float = 1e-15,
) -> float:
    """Negative log-likelihood of realized regulation score `(home_goals, away_goals)` (clamped to tail bin)."""
    norm = validate_score_grid(grid)
    n = len(norm)
    if home_goals < 0 or away_goals < 0:
        raise ValueError("Goals must be nonnegative integers")
    hi = min(int(home_goals), n - 1)
    aj = min(int(away_goals), n - 1)
    return -math.log(max(norm[hi][aj], eps))


def outcome_1x2_log_loss(
    p_home: float,
    p_draw: float,
    p_away: float,
    home_goals: int,
    away_goals: int,
    *,
    eps: float = 1e-15,
) -> float:
    if home_goals > away_goals:
        p = p_home
    elif home_goals == away_goals:
        p = p_draw
    else:
        p = p_away
    return -math.log(max(float(p), eps))


def binary_log_loss(p_yes: float, actual: bool, *, eps: float = 1e-15) -> float:
    p = float(p_yes) if actual else 1.0 - float(p_yes)
    return -math.log(max(p, eps))


def brier_1x2(
    p_home: float,
    p_draw: float,
    p_away: float,
    home_goals: int,
    away_goals: int,
) -> float:
    y_h = 1.0 if home_goals > away_goals else 0.0
    y_d = 1.0 if home_goals == away_goals else 0.0
    y_a = 1.0 if home_goals < away_goals else 0.0
    return (p_home - y_h) ** 2 + (p_draw - y_d) ** 2 + (p_away - y_a) ** 2
