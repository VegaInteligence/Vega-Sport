"""Static PostgreSQL 18 / RDS anti-slop guardrails (ci.yml, job « Static lint and repo hygiene »).

Catches the exact classes of SQL, migration, worker, and Read API regressions that cause
cache churn, EBS burst depletion, lock stalls, temp-file disk spills, or 42501 role errors
on RDS db.t4g.medium (4 GB RAM, ~2 GB OS page cache) BEFORE tests or deploys run.

Usage:
  python3 backend/ci/db_guardrails.py          # exits 0 on pass, 1 with diagnostics on failure
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]

# Historical migrations up to these numbers are immutable (checksum-locked in ops.schema_migrations
# / *.applied). New migrations above each baseline are strictly checked by M1..M5.
MIGRATION_BASELINES = (
    ("backend/sql", 225),
    ("backend/account/sql", 5),
    ("backend/panna/sql", 6),
)

ONLINE_MARKER_RE = re.compile(r"^-- vega:online[ \t]*$", re.M)
DDL_RE = re.compile(r"\b(CREATE|ALTER|DROP|TRUNCATE|REINDEX)\b", re.I)
LOCK_TIMEOUT_STMT_RE = re.compile(
    r"\bSET\s+(?:LOCAL\s+)?lock_timeout\s*(?:=|\bTO\b)\s*(?:'([^']*)'|([A-Za-z0-9_]+))",
    re.I,
)
MAX_LOCK_TIMEOUT_MS = 10_000


def _parse_pg_duration_ms(raw: str) -> int | None:
    """Parse a PostgreSQL duration literal (e.g. '3s', '3000ms', '3000', '0') into milliseconds, or None if invalid/DEFAULT."""
    val = raw.strip().lower()
    if not val or val == "default":
        return None
    m = re.fullmatch(r"(\d+)\s*(us|ms|s|min|h|d)?", val)
    if not m:
        return None
    num = int(m.group(1))
    unit = m.group(2) or "ms"
    if unit == "us":
        return num // 1000
    mult = {"ms": 1, "s": 1000, "min": 60_000, "h": 3_600_000, "d": 86_400_000}[unit]
    return num * mult

UNSCOPED_AGG_VIEWS = (
    "agg.team_match_stats_enriched",
    "agg.match_zonal_ppda",
)

SCOPED_AGG_VIEWS_RE = re.compile(
    r"\b(?:FROM|JOIN)\s+agg\.(match_scoring|match_xpts)\b(?:\s+(?:AS\s+)?([a-z_][a-z0-9_]*))?",
    re.I,
)


def is_safe_search_path(raw_value: str) -> bool:
    """True only for PostgreSQL-safe SECURITY DEFINER search_path values: pg_catalog, (pg_catalog, pg_temp), or ''."""
    cleaned = raw_value.strip()
    if cleaned in ("''", '""'):
        return True
    parts = [p.strip().strip("'\"").lower() for p in cleaned.split(",")]
    return parts in (["pg_catalog"], ["pg_catalog", "pg_temp"], [""])

PG_IDENT = r'(?:"(?:[^"]|"")+"|[a-z_][a-z0-9_]*)'
PG_QUAL_NAME = rf"(?:{PG_IDENT}\s*\.\s*)?{PG_IDENT}"
_PG_IDENT_RE = re.compile(PG_IDENT, re.I)


def _normalize_pg_ident(token: str) -> str:
    tok = token.strip()
    if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"':
        return tok[1:-1].replace('""', '"')
    return tok.lower()


def _normalize_pg_name(raw: str) -> str:
    parts = _PG_IDENT_RE.findall(raw)
    return ".".join(_normalize_pg_ident(p) for p in parts) if parts else raw.strip().lower()


def _parse_pg_roles(grantees_raw: str) -> set[str]:
    cleaned = re.sub(r"\s+(?:WITH\s+GRANT\s+OPTION|CASCADE|RESTRICT)\s*$", "", grantees_raw, flags=re.I).strip()
    roles: set[str] = set()
    for item in _split_top_level_commas(cleaned):
        part = re.sub(r"^\s*GROUP\s+", "", item, flags=re.I).strip()
        if not part:
            continue
        norm = _normalize_pg_ident(part).lower()
        if norm:
            roles.add(norm)
    return roles


SQL_CLAUSE_KEYWORDS = frozenset({
    "where", "join", "left", "right", "inner", "outer", "full", "cross",
    "on", "using", "group", "order", "having", "limit", "offset", "union",
    "intersect", "except", "set", "returning", "fetch", "for", "window",
})

PG_TYPE_ALIASES = {
    "int": "integer",
    "int4": "integer",
    "int2": "smallint",
    "int8": "bigint",
    "bool": "boolean",
    "float4": "real",
    "float8": "double precision",
    "varchar": "character varying",
    "timestamptz": "timestamp with time zone",
    "timetz": "time with time zone",
}


def _extract_paren_group(text: str, open_idx: int) -> tuple[str, int] | None:
    """Return (inside, close_idx) for balanced parentheses starting at open_idx."""
    if open_idx >= len(text) or text[open_idx] != "(":
        return None
    depth = 0
    i, n = open_idx, len(text)
    while i < n:
        ch = text[i]
        if ch == "'":
            i += 1
            while i < n:
                if text[i] == "'":
                    if i + 1 < n and text[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : i], i
        i += 1
    return None


def _split_top_level_commas(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "'":
            j = i + 1
            while j < n:
                if text[j] == "'":
                    if j + 1 < n and text[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            buf.append(text[i:j])
            i = j
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _normalize_pg_type(raw_type: str) -> str:
    t = re.sub(r"\s+", " ", raw_type.strip().lower())
    # Strip array brackets temporarily, normalize base type, re-attach brackets.
    arr = ""
    while t.endswith("[]"):
        arr += "[]"
        t = t[:-2].strip()
    t = re.sub(r"\s+array$", "", t)
    if t != raw_type.strip().lower() and re.search(r"\barray\s*$", raw_type, re.I):
        arr += "[]"
    t = PG_TYPE_ALIASES.get(t, t)
    return t + arr


def _normalize_func_arg_types(raw_params: str) -> tuple[str, ...]:
    """Extract canonical input argument type tuple from CREATE FUNCTION / REVOKE ON FUNCTION parameter lists."""
    out: list[str] = []
    for item in _split_top_level_commas(raw_params):
        # Drop DEFAULT ... / = ...
        item = re.split(r"\bDEFAULT\b|=", item, maxsplit=1, flags=re.I)[0].strip()
        if not item:
            continue
        # Handle parameter modes: OUT params are excluded from PostgreSQL function identity signature.
        mode_m = re.match(r"^(OUT|INOUT|IN|VARIADIC)\b\s+(.*)$", item, re.I)
        if mode_m:
            if mode_m.group(1).upper() == "OUT":
                continue
            item = mode_m.group(2).strip()
        # Normalize trailing SQL `ARRAY` keyword to `[]` before separating optional param name from type.
        item = re.sub(r"\s+array\s*$", "[]", item, flags=re.I)
        # Distinguish "param_name type_name" vs bare "type_name" (incl. multi-word PG types).
        multi_word_types = (
            "double precision",
            "character varying",
            "timestamp with time zone",
            "timestamp without time zone",
            "time with time zone",
            "time without time zone",
            "bit varying",
        )
        low = re.sub(r"\s+", " ", item.lower())
        matched_multi = None
        for mwt in multi_word_types:
            if low == mwt or low.startswith(mwt + "[") or low.startswith(mwt + "("):
                matched_multi = low
                break
            m_tail = re.search(rf"\b({re.escape(mwt)}(?:\s*\([^)]*\))?(?:\[\])*)\s*$", low)
            if m_tail:
                matched_multi = m_tail.group(1)
                break
        if matched_multi is not None:
            out.append(_normalize_pg_type(matched_multi))
        else:
            tokens = item.split()
            # If 2+ tokens (e.g. "p_match_id integer" or "season_key smallint"), drop leading param name.
            type_str = " ".join(tokens[1:]) if len(tokens) >= 2 else tokens[0]
            out.append(_normalize_pg_type(type_str))
    return tuple(out)


@dataclass(frozen=True)
class Violation:
    rule: str
    path: str
    message: str

    def format(self) -> str:
        return f"[{self.rule}] {self.path}: {self.message}"


# ---------------------------------------------------------------------------
# Comment stripping & SQL splitting helpers
# ---------------------------------------------------------------------------


def strip_sql_comments(sql: str) -> str:
    """Strip -- line comments and /* ... */ block comments while preserving quoted literals and dollar-quotes."""
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        # Single-quoted string
        if ch == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(sql[i:j])
            i = j
        # Double-quoted identifier
        elif ch == '"':
            j = i + 1
            while j < n:
                if sql[j] == '"':
                    if j + 1 < n and sql[j + 1] == '"':
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(sql[i:j])
            i = j
        # Dollar-quoted body ($tag$...$tag$) — strip comments INSIDE body too only when caller wants,
        # here preserve quotes verbatim so string contents stay intact while stripping outer SQL comments.
        elif ch == "$":
            m = re.match(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$", sql[i:])
            if m:
                tag = m.group(0)
                end = sql.find(tag, i + len(tag))
                if end != -1:
                    out.append(sql[i : end + len(tag)])
                    i = end + len(tag)
                    continue
            out.append(ch)
            i += 1
        # Line comment
        elif ch == "-" and i + 1 < n and sql[i + 1] == "-":
            j = sql.find("\n", i)
            if j == -1:
                break
            out.append("\n")
            i = j + 1
        # Block comment (supports PG nesting)
        elif ch == "/" and i + 1 < n and sql[i + 1] == "*":
            depth = 1
            j = i + 2
            while j < n and depth > 0:
                if sql[j : j + 2] == "/*":
                    depth += 1
                    j += 2
                elif sql[j : j + 2] == "*/":
                    depth -= 1
                    j += 2
                else:
                    j += 1
            out.append(" ")
            i = j
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def split_sql_statements(sql: str) -> list[str]:
    """Split SQL text on top-level semicolons outside quotes and dollar-quoted blocks."""
    stmts: list[str] = []
    buf: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            buf.append(sql[i:j])
            i = j
        elif ch == '"':
            j = i + 1
            while j < n:
                if sql[j] == '"':
                    if j + 1 < n and sql[j + 1] == '"':
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            buf.append(sql[i:j])
            i = j
        elif ch == "$":
            m = re.match(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$", sql[i:])
            if m:
                tag = m.group(0)
                end = sql.find(tag, i + len(tag))
                if end != -1:
                    buf.append(sql[i : end + len(tag)])
                    i = end + len(tag)
                    continue
            buf.append(ch)
            i += 1
        elif ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                stmts.append(stmt)
            buf = []
            i += 1
        else:
            buf.append(ch)
            i += 1
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def _strip_sql_comments_in_template(tpl: str) -> str:
    """Strip SQL -- and /* */ comments inside a JS template literal while preserving SQL quotes and ${...}."""
    out: list[str] = []
    i, n = 0, len(tpl)
    while i < n:
        ch = tpl[i]
        # Preserved SQL single-quoted string literal
        if ch == "'":
            j = i + 1
            while j < n:
                if tpl[j] == "'":
                    if j + 1 < n and tpl[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(tpl[i:j])
            i = j
        # Preserved JS template interpolation ${ ... }
        elif ch == "$" and i + 1 < n and tpl[i + 1] == "{":
            depth = 1
            j = i + 2
            while j < n and depth > 0:
                c = tpl[j]
                if c in ("'", '"'):
                    q = c
                    j += 1
                    while j < n:
                        if tpl[j] == "\\":
                            j += 2
                            continue
                        if tpl[j] == q:
                            j += 1
                            break
                        j += 1
                    continue
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                j += 1
            out.append(tpl[i:j])
            i = j
        # Trailing or full-line SQL -- comment
        elif ch == "-" and i + 1 < n and tpl[i + 1] == "-":
            j = tpl.find("\n", i)
            if j == -1:
                break
            out.append("\n")
            i = j + 1
        # SQL block comment /* ... */
        elif ch == "/" and i + 1 < n and tpl[i + 1] == "*":
            j = tpl.find("*/", i + 2)
            if j == -1:
                break
            out.append(" ")
            i = j + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def strip_js_and_sql_comments(source: str) -> str:
    """Strip JS // and /* */ comments plus inline/trailing SQL -- comments inside JS template literals."""
    out: list[str] = []
    i, n = 0, len(source)
    while i < n:
        ch = source[i]
        # JS single or double quoted string
        if ch in ("'", '"'):
            q = ch
            j = i + 1
            while j < n:
                if source[j] == "\\":
                    j += 2
                    continue
                if source[j] == q:
                    j += 1
                    break
                j += 1
            out.append(source[i:j])
            i = j
        # JS template literal `...` — strip SQL comments inside it (tracking nested ${...} braces)
        elif ch == "`":
            j = i + 1
            brace_depth = 0
            while j < n:
                c = source[j]
                if c == "\\":
                    j += 2
                    continue
                if brace_depth == 0 and c == "`":
                    break
                if c == "$" and j + 1 < n and source[j + 1] == "{":
                    brace_depth += 1
                    j += 2
                    continue
                if brace_depth > 0:
                    if c in ("'", '"'):
                        q = c
                        j += 1
                        while j < n:
                            if source[j] == "\\":
                                j += 2
                                continue
                            if source[j] == q:
                                j += 1
                                break
                            j += 1
                        continue
                    if c == "{":
                        brace_depth += 1
                    elif c == "}":
                        brace_depth -= 1
                j += 1
            inner = source[i + 1 : j]
            out.append("`" + _strip_sql_comments_in_template(inner) + ("`" if j < n else ""))
            i = j + 1
        # JS line comment // ...
        elif ch == "/" and i + 1 < n and source[i + 1] == "/":
            j = source.find("\n", i)
            if j == -1:
                break
            out.append("\n")
            i = j + 1
        # JS block comment /* ... */
        elif ch == "/" and i + 1 < n and source[i + 1] == "*":
            j = source.find("*/", i + 2)
            if j == -1:
                break
            out.append(" ")
            i = j + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _extract_python_sql_literals(node: ast.AST) -> list[str]:
    """Collect string constants and JoinedStr (f-string) templates without re-emitting f-string literal fragments."""
    found: list[str] = []

    def _visit(cur: ast.AST) -> None:
        if isinstance(cur, ast.JoinedStr):
            parts: list[str] = []
            for v in cur.values:
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    parts.append(v.value)
                elif isinstance(v, ast.FormattedValue):
                    parts.append("{" + ast.unparse(v) + "}")
                    _visit(v.value)
                else:
                    parts.append("{" + ast.unparse(v) + "}")
            found.append("".join(parts))
            return
        if isinstance(cur, ast.Constant) and isinstance(cur.value, str):
            found.append(cur.value)
            return
        for child in ast.iter_child_nodes(cur):
            _visit(child)

    _visit(node)
    return found


def _find_function_node(tree: ast.AST, func_name: str) -> ast.FunctionDef | None:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            return node
    return None


# ---------------------------------------------------------------------------
# Layer 1: New SQL migrations (M1..M5)
# ---------------------------------------------------------------------------


def _extract_do_body(stmt: str) -> str | None:
    """Extract the executable body from a PostgreSQL DO $$ ... $$ or DO '...' statement."""
    m_dq = re.search(r"\$([A-Za-z_][A-Za-z0-9_]*|)\$(.*)\$\1\$", stmt, re.S)
    if m_dq:
        return m_dq.group(2)
    m_sq = re.search(r"'((?:[^']|'')*)'", stmt, re.S)
    if m_sq:
        return m_sq.group(1).replace("''", "'")
    return None


def _strip_plpgsql_control_prefix(inner: str) -> str:
    """Strip leading PL/pgSQL block/control prefixes so inner executable DDL statements are start-anchored."""
    cur = inner.strip()
    while True:
        nxt = re.sub(r"^<<[^>]+>>\s*", "", cur)
        nxt = re.sub(r"^DECLARE\b.*?\bBEGIN\b\s*", "", nxt, flags=re.I | re.S)
        nxt = re.sub(r"^(?:BEGIN|LOOP|ELSE|EXCEPTION)\b\s*", "", nxt, flags=re.I)
        nxt = re.sub(r"^(?:IF|ELSIF|WHEN)\b.*?\bTHEN\b\s*", "", nxt, flags=re.I | re.S)
        nxt = re.sub(r"^(?:WHILE|FOR|FOREACH)\b.*?\bLOOP\b\s*", "", nxt, flags=re.I | re.S)
        if nxt == cur:
            break
        cur = nxt.strip()
    return cur


def _expand_online_m2_statements(stmts: list[str]) -> list[tuple[str, bool]]:
    """Expand DO blocks into their immediately executed inner statements; mark each with allow_create_exempt."""
    expanded: list[tuple[str, bool]] = []
    for stmt in stmts:
        if re.match(r"^\s*DO\b", stmt, re.I):
            body = _extract_do_body(stmt)
            if body is None:
                expanded.append((stmt, False))
                continue
            for inner in split_sql_statements(strip_sql_comments(body)):
                cleaned = _strip_plpgsql_control_prefix(inner)
                if cleaned:
                    expanded.append((cleaned, False))
        else:
            expanded.append((stmt, True))
    return expanded


def check_migration_text(path_label: str, raw_sql: str) -> list[Violation]:
    violations: list[Violation] = []
    clean = strip_sql_comments(raw_sql)
    stmts = split_sql_statements(clean)

    # M1: Positive bounded lock_timeout before first DDL statement (rejects 0 / 0s / DEFAULT).
    ddl_match = DDL_RE.search(clean)
    if ddl_match:
        prior_timeouts = list(LOCK_TIMEOUT_STMT_RE.finditer(clean[: ddl_match.start()]))
        effective_ms = (
            _parse_pg_duration_ms(prior_timeouts[-1].group(1) if prior_timeouts[-1].group(1) is not None else prior_timeouts[-1].group(2))
            if prior_timeouts
            else None
        )
        if effective_ms is None or effective_ms <= 0 or effective_ms > MAX_LOCK_TIMEOUT_MS:
            violations.append(
                Violation(
                    "M1",
                    path_label,
                    "DDL migration must declare a positive bounded `SET LOCAL lock_timeout = '3s';` (1ms..10s, non-zero) before the first DDL statement.",
                )
            )

    # M2: Strict -- vega:online contract (zero blocking locks on pre-existing tables).
    if ONLINE_MARKER_RE.search(raw_sql):
        # Track unconditional CREATE TABLE statements and indexes created on them strictly in
        # statement order (normalizing quoted and unqualified targets against active search_path)
        # so neither a later CREATE, search_path tricks, nor quoted identifiers can bypass M2.
        created_tables: set[str] = set()
        created_temp_tables: set[str] = set()
        created_indexes: dict[str, str] = {}
        # Effective user-schema search_path (excluding pg_catalog & pg_temp) and whether pg_temp
        # is implicitly searched first (PostgreSQL searches pg_temp first unless explicitly placed after a user schema).
        user_search_path: list[str] = ["public"]
        pg_temp_first = True

        def _qualify_table(raw_name: str) -> str:
            norm = _normalize_pg_name(raw_name)
            if "." in norm:
                return norm
            if pg_temp_first and norm in created_temp_tables:
                return f"pg_temp.{norm}"
            if user_search_path:
                return f"{user_search_path[0]}.{norm}"
            return f"<no_user_schema>.{norm}"

        def _qualify_index(raw_name: str) -> str:
            norm = _normalize_pg_name(raw_name)
            if "." in norm:
                return norm
            if pg_temp_first and f"pg_temp.{norm}" in created_indexes:
                return f"pg_temp.{norm}"
            if user_search_path:
                return f"{user_search_path[0]}.{norm}"
            return f"<no_user_schema>.{norm}"

        for stmt, allow_create_exempt in _expand_online_m2_statements(stmts):
            if not allow_create_exempt and re.match(r"^\s*(?:DO|EXECUTE)\b", stmt, re.I):
                violations.append(
                    Violation(
                        "M2",
                        path_label,
                        "`-- vega:online` migration runs dynamic `EXECUTE` or unparseable `DO` block whose locking behavior cannot be verified statically. Omit `-- vega:online`.",
                    )
                )
                continue

            if re.match(r"^\s*RESET\s+search_path\b", stmt, re.I):
                user_search_path = ["public"]
                pg_temp_first = True
                continue

            sp_stmt_m = re.match(
                r"^\s*SET\s+(?:LOCAL\s+|SESSION\s+)?search_path\s*(?:=|\bTO\b)\s*(.+)$",
                stmt,
                re.I | re.S,
            )
            if sp_stmt_m:
                sp_rhs = sp_stmt_m.group(1).strip()
                if len(sp_rhs) >= 2 and sp_rhs[0] == "'" and sp_rhs[-1] == "'" and sp_rhs.count("'") == 2:
                    sp_rhs = sp_rhs[1:-1]
                raw_parts = [
                    _normalize_pg_ident(p.strip().strip("'"))
                    for p in _split_top_level_commas(sp_rhs)
                    if p.strip()
                ]
                if len(raw_parts) == 1 and raw_parts[0].lower() == "default":
                    user_search_path = ["public"]
                    pg_temp_first = True
                else:
                    lowered = [s.lower() for s in raw_parts if s]
                    user_search_path = [
                        s for s in raw_parts if s and s.lower() not in ("pg_catalog", "pg_temp")
                    ]
                    if "pg_temp" in lowered:
                        first_user_idx = next(
                            (i for i, s in enumerate(lowered) if s not in ("pg_catalog", "pg_temp")),
                            None,
                        )
                        pg_temp_first = first_user_idx is None or lowered.index("pg_temp") < first_user_idx
                    else:
                        pg_temp_first = True
                continue

            # Creating/replacing a FUNCTION or PROCEDURE does not execute its body during migration
            # (unlike DO $$ ... $$ anonymous blocks, which execute immediately and remain inspected).
            if re.match(r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:FUNCTION|PROCEDURE)\b", stmt, re.I):
                continue

            create_m = re.match(
                rf"^\s*CREATE\s+(?:(?:(?:GLOBAL|LOCAL)\s+)?(TEMP|TEMPORARY)\s+|UNLOGGED\s+)?TABLE\s+(?!IF\s+NOT\s+EXISTS\b)({PG_QUAL_NAME})(?![a-z0-9_\"])",
                stmt,
                re.I,
            )
            is_temp_create = bool(create_m and create_m.group(1))
            if create_m:
                raw_new = _normalize_pg_name(create_m.group(2))
                new_tbl = f"pg_temp.{raw_new.split('.', 1)[-1]}" if is_temp_create else _qualify_table(create_m.group(2))
            else:
                new_tbl = None

            for pattern, desc in (
                (
                    rf"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?({PG_QUAL_NAME})(?![a-z0-9_\"])",
                    "ALTER TABLE",
                ),
                (
                    rf"\bCREATE\s+(?:UNIQUE\s+)?INDEX\s+(?!CONCURRENTLY\b)(?:IF\s+NOT\s+EXISTS\s+)?(?:{PG_IDENT}\s+)?ON\s+(?:ONLY\s+)?({PG_QUAL_NAME})(?![a-z0-9_\"])",
                    "blocking CREATE INDEX",
                ),
                (
                    rf"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?TRIGGER\b.+?\bON\s+({PG_QUAL_NAME})(?![a-z0-9_\"])",
                    "CREATE TRIGGER",
                ),
                (
                    rf"\bDROP\s+TRIGGER\s+(?:IF\s+EXISTS\s+)?{PG_IDENT}\s+ON\s+({PG_QUAL_NAME})(?![a-z0-9_\"])",
                    "DROP TRIGGER",
                ),
                (
                    rf"\bCREATE\s+(?:OR\s+REPLACE\s+)?RULE\s+{PG_IDENT}\s+AS\s+ON\s+\w+\s+TO\s+({PG_QUAL_NAME})(?![a-z0-9_\"])",
                    "CREATE RULE",
                ),
                (
                    rf"\bDROP\s+RULE\s+(?:IF\s+EXISTS\s+)?{PG_IDENT}\s+ON\s+({PG_QUAL_NAME})(?![a-z0-9_\"])",
                    "DROP RULE",
                ),
                (
                    rf"\b(?:CREATE|DROP)\s+POLICY\s+(?:IF\s+EXISTS\s+)?{PG_IDENT}\s+ON\s+({PG_QUAL_NAME})(?![a-z0-9_\"])",
                    "CREATE/DROP POLICY",
                ),
            ):
                for m in re.finditer(pattern, stmt, re.I | re.S):
                    target = _qualify_table(m.group(1))
                    if target not in created_tables:
                        violations.append(
                            Violation(
                                "M2",
                                path_label,
                                f"`-- vega:online` migration runs {desc} on pre-existing table `{target}`. Omit `-- vega:online` so deploy.sh stops the worker first.",
                            )
                        )

            # Record schema-qualified indexes created on newly created tables so DROP INDEX on them stays allowed.
            idx_m = re.match(
                rf"^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?({PG_IDENT})\s+ON\s+(?:ONLY\s+)?({PG_QUAL_NAME})(?![a-z0-9_\"])",
                stmt,
                re.I,
            )
            if idx_m:
                idx_name = _normalize_pg_ident(idx_m.group(1))
                owner_tbl = _qualify_table(idx_m.group(2))
                if owner_tbl in created_tables:
                    owner_schema = owner_tbl.split(".", 1)[0]
                    created_indexes[f"{owner_schema}.{idx_name}"] = owner_tbl

            # Non-concurrent DROP INDEX acquires ACCESS EXCLUSIVE on the owning table.
            drop_idx_m = re.match(
                r"^\s*DROP\s+INDEX\s+(?!CONCURRENTLY\b)(?:IF\s+EXISTS\s+)?(.+?)(?:\s+(?:CASCADE|RESTRICT)\s*)?$",
                stmt,
                re.I | re.S,
            )
            if drop_idx_m:
                for raw_target in _split_top_level_commas(drop_idx_m.group(1)):
                    im = re.match(rf"^\s*({PG_QUAL_NAME})(?![a-z0-9_\"])", raw_target, re.I)
                    if im:
                        itgt = _qualify_index(im.group(1))
                        if itgt not in created_indexes:
                            violations.append(
                                Violation(
                                    "M2",
                                    path_label,
                                    f"`-- vega:online` migration runs blocking `DROP INDEX` on pre-existing index `{itgt}` (acquires ACCESS EXCLUSIVE lock). Omit `-- vega:online` so deploy.sh stops the worker first.",
                                )
                            )
                        else:
                            created_indexes.pop(itgt, None)

            # Non-concurrent REINDEX / CLUSTER / VACUUM FULL / LOCK TABLE block live queries.
            reindex_m = re.match(
                rf"^\s*REINDEX\s+(?:\([^)]*\)\s+)?(INDEX|TABLE|SCHEMA|DATABASE|SYSTEM)\s+(?!CONCURRENTLY\b)({PG_QUAL_NAME})(?![a-z0-9_\"])",
                stmt,
                re.I,
            )
            if reindex_m:
                rkind = reindex_m.group(1).upper()
                rtgt = _normalize_pg_name(reindex_m.group(2))
                is_new = (rkind == "TABLE" and _qualify_table(rtgt) in created_tables) or (
                    rkind == "INDEX" and _qualify_index(rtgt) in created_indexes
                )
                if not is_new:
                    violations.append(
                        Violation(
                            "M2",
                            path_label,
                            f"`-- vega:online` migration runs blocking `REINDEX {rkind} {rtgt}`. Omit `-- vega:online` so deploy.sh stops the worker first.",
                        )
                    )
            if re.match(r"^\s*(?:CLUSTER\b|VACUUM\s+(?:\([^)]*\bFULL\b[^)]*\)|FULL\b)|LOCK\s+(?:TABLE\s+)?)", stmt, re.I):
                cl_m = re.match(rf"^\s*CLUSTER\s+(?:VERBOSE\s+)?({PG_QUAL_NAME})(?![a-z0-9_\"])", stmt, re.I)
                if not (cl_m and _qualify_table(cl_m.group(1)) in created_tables):
                    violations.append(
                        Violation(
                            "M2",
                            path_label,
                            "`-- vega:online` migration runs blocking table-maintenance/lock DDL (`CLUSTER`/`VACUUM FULL`/`LOCK`). Omit `-- vega:online`.",
                        )
                    )

            # Multi-target DROP TABLE / TRUNCATE: check every target in the comma-separated list.
            for pattern, desc in (
                (r"^\s*DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(.+?)(?:\s+(?:CASCADE|RESTRICT)\s*)?$", "DROP TABLE"),
                (
                    r"^\s*TRUNCATE\s+(?:TABLE\s+)?(.+?)(?:\s+(?:RESTART\s+IDENTITY|CONTINUE\s+IDENTITY|CASCADE|RESTRICT).*?)?$",
                    "TRUNCATE",
                ),
            ):
                mm = re.match(pattern, stmt, re.I | re.S)
                if mm:
                    for raw_target in _split_top_level_commas(mm.group(1)):
                        cleaned_target = re.sub(r"^\s*ONLY\s+", "", raw_target, flags=re.I)
                        tm = re.match(rf"^\s*({PG_QUAL_NAME})(?![a-z0-9_\"])", cleaned_target, re.I)
                        if tm:
                            tgt = _qualify_table(tm.group(1))
                            if tgt not in created_tables:
                                violations.append(
                                    Violation(
                                        "M2",
                                        path_label,
                                        f"`-- vega:online` migration runs {desc} on pre-existing table `{tgt}`. Omit `-- vega:online` so deploy.sh stops the worker first.",
                                    )
                                )
                            elif desc == "DROP TABLE":
                                created_tables.discard(tgt)
                                if tgt.startswith("pg_temp."):
                                    created_temp_tables.discard(tgt.split(".", 1)[1])
                                for k in [k for k, v in created_indexes.items() if v == tgt]:
                                    del created_indexes[k]
            if re.match(r"^\s*ALTER\s+TABLE\b", stmt, re.I):
                for m in re.finditer(
                    rf"\b(?:ATTACH|DETACH)\s+PARTITION\s+({PG_QUAL_NAME})(?![a-z0-9_\"])",
                    stmt,
                    re.I,
                ):
                    child_target = _qualify_table(m.group(1))
                    if child_target not in created_tables:
                        violations.append(
                            Violation(
                                "M2",
                                path_label,
                                f"`-- vega:online` migration attaches/detaches pre-existing partition `{child_target}` (acquires ACCESS EXCLUSIVE lock). Omit `-- vega:online`.",
                            )
                        )
            if re.match(r"^\s*CREATE\s+(?:(?:(?:GLOBAL|LOCAL)\s+)?(?:TEMP|TEMPORARY)\s+|UNLOGGED\s+)?TABLE\b", stmt, re.I):
                for m in re.finditer(rf"\bPARTITION\s+OF\s+({PG_QUAL_NAME})(?![a-z0-9_\"])", stmt, re.I):
                    parent_target = _qualify_table(m.group(1))
                    if parent_target not in created_tables:
                        violations.append(
                            Violation(
                                "M2",
                                path_label,
                                f"`-- vega:online` migration creates a partition `PARTITION OF {parent_target}` on pre-existing parent table `{parent_target}` (acquires ACCESS EXCLUSIVE lock). Omit `-- vega:online` or use `core.ensure_season_partitions()`.",
                            )
                        )
                for m in re.finditer(r"\bINHERITS\s*\(([^)]+)\)", stmt, re.I):
                    for raw_parent in _split_top_level_commas(m.group(1)):
                        pm = re.match(rf"^\s*({PG_QUAL_NAME})(?![a-z0-9_\"])", raw_parent, re.I)
                        if pm:
                            inh_parent = _qualify_table(pm.group(1))
                            if inh_parent not in created_tables:
                                violations.append(
                                    Violation(
                                        "M2",
                                        path_label,
                                        f"`-- vega:online` migration uses `INHERITS ({inh_parent})` on pre-existing table `{inh_parent}`. Omit `-- vega:online`.",
                                    )
                                )
            if re.match(r"^\s*(?:CREATE\s+(?:(?:(?:GLOBAL|LOCAL)\s+)?(?:TEMP|TEMPORARY)\s+|UNLOGGED\s+)?TABLE|ALTER\s+TABLE)\b", stmt, re.I):
                allowed_refs = created_tables | ({new_tbl} if new_tbl else set())
                for m in re.finditer(rf"\bREFERENCES\s+({PG_QUAL_NAME})(?![a-z0-9_\"])", stmt, re.I):
                    ref_target = _qualify_table(m.group(1))
                    if ref_target not in allowed_refs:
                        violations.append(
                            Violation(
                                "M2",
                                path_label,
                                f"`-- vega:online` migration adds a foreign key `REFERENCES {ref_target}` onto pre-existing table `{ref_target}` (acquires SHARE ROW EXCLUSIVE lock). Use triggers or omit `-- vega:online`.",
                            )
                        )
            if new_tbl is not None and allow_create_exempt:
                created_tables.add(new_tbl)
                if is_temp_create:
                    created_temp_tables.add(new_tbl.split(".", 1)[1])

    # M3: SECURITY DEFINER hygiene (safe SET search_path + statement-order effective ACL & ALTER FUNCTION validation).
    defined_overloads: dict[str, int] = {}
    for stmt in stmts:
        fm = re.match(
            rf"^\s*(?:CREATE\s+(?:OR\s+REPLACE\s+)?|ALTER\s+)FUNCTION\s+({PG_QUAL_NAME})\s*\(",
            stmt,
            re.I,
        )
        if fm:
            key = _normalize_pg_name(fm.group(1)).lower()
            defined_overloads[key] = defined_overloads.get(key, 0) + 1

    # Map (fn_key, arg_sig) -> live definition & privilege state updated strictly in statement order.
    func_state: dict[tuple[str, tuple[str, ...]], dict[str, object]] = {}

    def _matching_func_keys(targets_raw: str) -> list[tuple[str, tuple[str, ...]]]:
        matched: list[tuple[str, tuple[str, ...]]] = []
        for entry in _split_top_level_commas(targets_raw):
            nm = re.match(rf"^\s*({PG_QUAL_NAME})\s*(\(.*\))?\s*$", entry.strip(), re.I | re.S)
            if not nm:
                continue
            name = _normalize_pg_name(nm.group(1)).lower()
            if nm.group(2) is not None:
                sig = _normalize_func_arg_types(nm.group(2)[1:-1])
                if (name, sig) in func_state:
                    matched.append((name, sig))
            elif defined_overloads.get(name, 0) == 1:
                for k in func_state:
                    if k[0] == name:
                        matched.append(k)
        return matched

    _SP_CLAUSE_RE = re.compile(
        r"\b(?:SET\s+search_path\s*(?:=|\bTO\b)\s*(.+?)|RESET\s+(search_path|ALL)\b)"
        r"(?=\s+(?:AS|SET|RESET|BEGIN|LANGUAGE|IMMUTABLE|STABLE|VOLATILE|STRICT|CALLED|RETURNS|SECURITY|PARALLEL|COST|ROWS|SUPPORT|LEAKPROOF|NOT|WINDOW|EXTERNAL)\b|$)",
        re.I | re.S,
    )

    def _eval_search_path_ops(header_sql: str, current: bool) -> bool:
        safe = current
        for sp_m in _SP_CLAUSE_RE.finditer(header_sql):
            if sp_m.group(2) is not None:
                safe = False
            else:
                safe = is_safe_search_path(sp_m.group(1))
        return safe

    for stmt in stmts:
        drop_fn_m = re.match(
            r"^\s*DROP\s+FUNCTION\s+(?:IF\s+EXISTS\s+)?(.+?)(?:\s+(?:CASCADE|RESTRICT)\s*)?$",
            stmt,
            re.I | re.S,
        )
        if drop_fn_m:
            for key in _matching_func_keys(drop_fn_m.group(1)):
                func_state.pop(key, None)
            continue

        fn_m = re.match(
            rf"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+({PG_QUAL_NAME})\s*\(",
            stmt,
            re.I,
        )
        if fn_m:
            # Strip all supported function body forms (dollar-quoted, single-quoted AS '...', and
            # SQL-standard BEGIN ATOMIC ... END) so body text never spoofs header attributes.
            stmt_outer = re.sub(r"\$([A-Za-z_][A-Za-z0-9_]*|)\$.*?\$\1\$", " ", stmt, flags=re.S)
            stmt_outer = re.sub(r"\bAS\s+'(?:[^']|'')*'(?:\s*,\s*'(?:[^']|'')*')*", " AS ", stmt_outer, flags=re.I | re.S)
            stmt_outer = re.sub(r"\bBEGIN\s+ATOMIC\b.*$", " ", stmt_outer, flags=re.I | re.S)
            fn_name = _normalize_pg_name(fn_m.group(1))
            fn_key = fn_name.lower()
            fn_schema = fn_key.split(".", 1)[0] if "." in fn_key else ""
            paren = _extract_paren_group(stmt_outer, fn_m.end() - 1)
            arg_sig = _normalize_func_arg_types(paren[0]) if paren else ()
            is_secdef = bool(re.search(r"\bSECURITY\s+DEFINER\b", stmt_outer, re.I))
            is_trigger = bool(re.search(r"\bRETURNS\s+(?:EVENT_)?TRIGGER\b", stmt_outer, re.I))
            sp_safe = _eval_search_path_ops(stmt_outer, False)
            existing = func_state.get((fn_key, arg_sig))
            if existing is not None:
                # PostgreSQL preserves ACLs on CREATE OR REPLACE FUNCTION for the same overload,
                # while replacing SECURITY DEFINER / search_path attributes with the new header.
                existing["name"] = fn_name
                existing["schema"] = fn_schema
                existing["is_trigger"] = is_trigger
                existing["secdef"] = is_secdef
                existing["sp_safe"] = sp_safe
            else:
                func_state[(fn_key, arg_sig)] = {
                    "name": fn_name,
                    "schema": fn_schema,
                    "is_trigger": is_trigger,
                    "secdef": is_secdef,
                    "sp_safe": sp_safe,
                    "roles": {"public"},
                    "revoked_public": False,
                }
            continue

        alt_fn_m = re.match(
            rf"^\s*ALTER\s+FUNCTION\s+({PG_QUAL_NAME})\s*(\([^)]*\))?(.*)$",
            stmt,
            re.I | re.S,
        )
        if alt_fn_m:
            fn_name = _normalize_pg_name(alt_fn_m.group(1))
            fn_key = fn_name.lower()
            fn_schema = fn_key.split(".", 1)[0] if "." in fn_key else ""
            alt_tail = alt_fn_m.group(3)
            if alt_fn_m.group(2) is not None:
                arg_sig = _normalize_func_arg_types(alt_fn_m.group(2)[1:-1])
                targets = [(fn_key, arg_sig)]
            else:
                targets = [k for k in func_state if k[0] == fn_key] or [(fn_key, ())]
            for key in targets:
                entry = func_state.get(key)
                if entry is None:
                    # Altering a pre-existing function to SECURITY DEFINER or altering search_path must still satisfy M3.
                    if not re.search(r"\bSECURITY\s+DEFINER\b", alt_tail, re.I):
                        continue
                    entry = {
                        "name": fn_name,
                        "schema": fn_schema,
                        "is_trigger": False,
                        "secdef": False,
                        "sp_safe": False,
                        "roles": {"public"},
                        "revoked_public": False,
                    }
                    func_state[key] = entry
                if re.search(r"\bSECURITY\s+DEFINER\b", alt_tail, re.I):
                    entry["secdef"] = True
                elif re.search(r"\bSECURITY\s+INVOKER\b", alt_tail, re.I):
                    entry["secdef"] = False
                entry["sp_safe"] = _eval_search_path_ops(alt_tail, bool(entry["sp_safe"]))
            continue

        rev_all_m = re.match(
            r"^\s*REVOKE\s+(?:ALL(?:\s+PRIVILEGES)?|EXECUTE)\s+ON\s+ALL\s+(?:FUNCTIONS|ROUTINES)\s+IN\s+SCHEMA\s+(.+?)\s+FROM\s+(.+)$",
            stmt,
            re.I | re.S,
        )
        if rev_all_m:
            schemas = {_normalize_pg_ident(s).lower() for s in _split_top_level_commas(rev_all_m.group(1)) if s.strip()}
            grantees = _parse_pg_roles(rev_all_m.group(2))
            for info in func_state.values():
                if info["schema"] in schemas:
                    info["roles"] -= grantees
                    if "public" in grantees:
                        info["revoked_public"] = True
            continue

        rev_m = re.match(
            r"^\s*REVOKE\s+(?:ALL(?:\s+PRIVILEGES)?|EXECUTE)\s+ON\s+FUNCTION\s+(.+?)\s+FROM\s+(.+)$",
            stmt,
            re.I | re.S,
        )
        if rev_m:
            grantees = _parse_pg_roles(rev_m.group(2))
            for key in _matching_func_keys(rev_m.group(1)):
                func_state[key]["roles"] -= grantees
                if "public" in grantees:
                    func_state[key]["revoked_public"] = True
            continue

        gr_all_m = re.match(
            r"^\s*GRANT\s+(?:ALL(?:\s+PRIVILEGES)?|EXECUTE)\s+ON\s+ALL\s+(?:FUNCTIONS|ROUTINES)\s+IN\s+SCHEMA\s+(.+?)\s+TO\s+(.+)$",
            stmt,
            re.I | re.S,
        )
        if gr_all_m:
            schemas = {_normalize_pg_ident(s).lower() for s in _split_top_level_commas(gr_all_m.group(1)) if s.strip()}
            grantees = _parse_pg_roles(gr_all_m.group(2))
            for info in func_state.values():
                if info["schema"] in schemas:
                    info["roles"] |= grantees
            continue

        gr_m = re.match(
            r"^\s*GRANT\s+(?:ALL(?:\s+PRIVILEGES)?|EXECUTE)\s+ON\s+FUNCTION\s+(.+?)\s+TO\s+(.+)$",
            stmt,
            re.I | re.S,
        )
        if gr_m:
            grantees = _parse_pg_roles(gr_m.group(2))
            for key in _matching_func_keys(gr_m.group(1)):
                func_state[key]["roles"] |= grantees

    for (fn_key, arg_sig), info in func_state.items():
        if not info["secdef"]:
            continue
        fn_name = str(info["name"])
        sig_str = ", ".join(arg_sig)
        roles = info["roles"]
        if not info["sp_safe"]:
            violations.append(
                Violation(
                    "M3",
                    path_label,
                    f"SECURITY DEFINER function `{fn_name}({sig_str})` must keep a safe `SET search_path = pg_catalog` (or `pg_catalog, pg_temp` / `''`).",
                )
            )
        if not info["revoked_public"]:
            violations.append(
                Violation(
                    "M3",
                    path_label,
                    f"SECURITY DEFINER function `{fn_name}({sig_str})` must include `REVOKE ALL ON FUNCTION {fn_name}({sig_str}) FROM PUBLIC;`.",
                )
            )
        elif "public" in roles:
            violations.append(
                Violation(
                    "M3",
                    path_label,
                    f"SECURITY DEFINER function `{fn_name}({sig_str})` must not leave `EXECUTE` granted to `PUBLIC`.",
                )
            )
        if not info["is_trigger"]:
            app_roles = roles - {"public"}
            if not app_roles:
                violations.append(
                    Violation(
                        "M3",
                        path_label,
                        f"SECURITY DEFINER function `{fn_name}({sig_str})` must end with an effective `GRANT EXECUTE ON FUNCTION {fn_name}({sig_str}) TO <role>;`.",
                    )
                )
            elif info["schema"] == "api" and "vega_read" not in app_roles:
                violations.append(
                    Violation(
                        "M3",
                        path_label,
                        f"SECURITY DEFINER API function `{fn_name}({sig_str})` must leave `EXECUTE` granted to `vega_read`.",
                    )
                )

    # M4: No WITH ... AS MATERIALIZED fence inside api.* views (breaks season_id partition pruning).
    for stmt in stmts:
        view_m = re.match(
            rf"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+({PG_QUAL_NAME})(?![a-z0-9_\"])",
            stmt,
            re.I,
        )
        if view_m and _normalize_pg_name(view_m.group(1)).lower().startswith("api.") and re.search(
            r"\bAS\s+MATERIALIZED\b", stmt, re.I
        ):
            violations.append(
                Violation(
                    "M4",
                    path_label,
                    f"View `{_normalize_pg_name(view_m.group(1))}` uses `AS MATERIALIZED`, blocking caller `season_id` partition pruning (use an inline CTE or SECURITY DEFINER function taking season_id).",
                )
            )

    # M5: Never grant direct SELECT/table/schema access on core.* to vega_read (incl. multi-target lists,
    # multi-schema ALL TABLES IN SCHEMA / SCHEMA lists, quoted identifiers, and global or schema-scoped ALTER DEFAULT PRIVILEGES).
    for stmt in stmts:
        def_priv_m = re.match(
            r"^\s*ALTER\s+DEFAULT\s+PRIVILEGES\b(?:\s+FOR\s+(?:ROLE|USER)\s+.+?)?(?:\s+IN\s+SCHEMA\s+(.+?))?\s+GRANT\s+.+?\s+ON\s+(?:TABLES|SEQUENCES|ALL\s+TABLES)\s+TO\s+(.+)$",
            stmt,
            re.I | re.S,
        )
        if def_priv_m and "vega_read" in _parse_pg_roles(def_priv_m.group(2)):
            schemas_raw = def_priv_m.group(1)
            applies_to_core = schemas_raw is None or (
                "core" in {_normalize_pg_ident(s).lower() for s in _split_top_level_commas(schemas_raw) if s.strip()}
            )
            if applies_to_core:
                violations.append(
                    Violation(
                        "M5",
                        path_label,
                        "Direct `ALTER DEFAULT PRIVILEGES` granting table/sequence access covering `core` to `vega_read` violates split-role isolation.",
                    )
                )
            continue

        grant_m = re.match(
            r"^\s*GRANT\s+(.+?)\s+ON\s+(.+?)\s+TO\s+(.+)$",
            stmt,
            re.I | re.S,
        )
        if not grant_m:
            continue
        targets = grant_m.group(2).strip()
        grantees = _parse_pg_roles(grant_m.group(3))
        if "vega_read" not in grantees:
            continue
        if re.match(r"^(?:FUNCTION|FUNCTIONS|PROCEDURE|PROCEDURES|ROUTINE|ROUTINES|TYPE|DOMAIN)\b", targets, re.I):
            continue
        bad_core_grant = False
        m_all_in = re.match(r"^ALL\s+(?:TABLES|SEQUENCES)\s+IN\s+SCHEMA\s+(.+)$", targets, re.I | re.S)
        m_sch = re.match(r"^SCHEMA\s+(.+)$", targets, re.I | re.S)
        if m_all_in:
            schemas = {_normalize_pg_ident(s).lower() for s in _split_top_level_commas(m_all_in.group(1)) if s.strip()}
            bad_core_grant = "core" in schemas
        elif m_sch:
            schemas = {_normalize_pg_ident(s).lower() for s in _split_top_level_commas(m_sch.group(1)) if s.strip()}
            bad_core_grant = "core" in schemas
        else:
            tbl_list = re.sub(r"^(?:TABLE|SEQUENCE)\s+", "", targets, flags=re.I)
            for item in _split_top_level_commas(tbl_list):
                if _normalize_pg_name(item).lower().startswith("core."):
                    bad_core_grant = True
                    break
        if bad_core_grant:
            violations.append(
                Violation(
                    "M5",
                    path_label,
                    "Direct GRANT on `core.*` (table list or schema-wide) to `vega_read` violates split-role isolation; expose an `api.*` view or `SECURITY DEFINER` function instead.",
                )
            )

    return violations


def check_migrations(root: Path = ROOT) -> list[Violation]:
    violations: list[Violation] = []
    for rel_dir, min_num in MIGRATION_BASELINES:
        folder = root / rel_dir
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.sql")):
            m = re.match(r"^(\d{3})_", path.name)
            if not m or int(m.group(1)) < min_num:
                continue
            violations.extend(check_migration_text(f"{rel_dir}/{path.name}", path.read_text()))
    return violations


# ---------------------------------------------------------------------------
# Layer 2: Worker / Calculator / Models / Store hot paths (W1..W6)
# ---------------------------------------------------------------------------


def _find_top_level_keyword(sql_text: str, keyword: str, start: int = 0) -> int | None:
    """Return the index of the first top-level (depth 0, outside quotes) SQL keyword, or None."""
    kw = keyword.upper()
    kw_len = len(kw)
    depth = 0
    i, n = start, len(sql_text)
    while i < n:
        ch = sql_text[i]
        if ch == "'":
            i += 1
            while i < n:
                if sql_text[i] == "'":
                    if i + 1 < n and sql_text[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == '"':
            i += 1
            while i < n:
                if sql_text[i] == '"':
                    if i + 1 < n and sql_text[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and sql_text[i : i + kw_len].upper() == kw:
            before_ok = i == 0 or not (sql_text[i - 1].isalnum() or sql_text[i - 1] == "_")
            after_pos = i + kw_len
            after_ok = after_pos >= n or not (sql_text[after_pos].isalnum() or sql_text[after_pos] == "_")
            if before_ok and after_ok:
                return i
        i += 1
    return None


def _has_conflict_update_distinct_guard(scope: str) -> bool:
    """True iff an ON CONFLICT ... DO UPDATE SET scope has a top-level WHERE clause with IS DISTINCT FROM."""
    m_upd = re.search(r"\bDO\s+UPDATE\s+SET\b", scope, re.I)
    if not m_upd:
        return True
    tail = scope[m_upd.end() :]
    ret_idx = _find_top_level_keyword(tail, "RETURNING")
    if ret_idx is not None:
        tail = tail[:ret_idx]
    where_idx = _find_top_level_keyword(tail, "WHERE")
    if where_idx is None:
        return False
    where_clause = tail[where_idx + len("WHERE") :]
    return bool(re.search(r"\bIS\s+DISTINCT\s+FROM\b|_distinct_guard\s*\(", where_clause, re.I))


def _split_top_level_set_ops(sql_block: str) -> list[str]:
    """Split a SQL query block on top-level UNION / INTERSECT / EXCEPT set operations."""
    parts: list[str] = []
    depth = 0
    seg_start = 0
    i, n = 0, len(sql_block)
    set_op_re = re.compile(r"\b(?:UNION|INTERSECT|EXCEPT)(?:\s+(?:ALL|DISTINCT))?\b", re.I)
    while i < n:
        ch = sql_block[i]
        if ch == "'":
            i += 1
            while i < n:
                if sql_block[i] == "'":
                    if i + 1 < n and sql_block[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == '"':
            i += 1
            while i < n:
                if sql_block[i] == '"':
                    if i + 1 < n and sql_block[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            i += 1
            continue
        if depth == 0 and ch in "uUiIeE":
            before_ok = i == 0 or not (sql_block[i - 1].isalnum() or sql_block[i - 1] == "_")
            if before_ok:
                m = set_op_re.match(sql_block, i)
                if m:
                    seg = sql_block[seg_start:i].strip()
                    if seg:
                        parts.append(seg)
                    seg_start = m.end()
                    i = m.end()
                    continue
        i += 1
    tail = sql_block[seg_start:].strip()
    if tail:
        parts.append(tail)
    return parts if parts else [sql_block]


def _isolate_query_blocks(sql_block: str) -> list[str]:
    """Split a scope into independent query blocks across set operations and nested SELECT/WITH subqueries."""
    out: list[str] = []
    for branch in _split_top_level_set_ops(sql_block):
        # Extract parenthesized subqueries starting with SELECT or WITH so their internal predicates
        # cannot leak into the enclosing block, while recursively inspecting each subquery block.
        masked: list[str] = []
        subqueries: list[str] = []
        i, n = 0, len(branch)
        while i < n:
            ch = branch[i]
            if ch == "'":
                j = i + 1
                while j < n:
                    if branch[j] == "'":
                        if j + 1 < n and branch[j + 1] == "'":
                            j += 2
                            continue
                        j += 1
                        break
                    j += 1
                masked.append(branch[i:j])
                i = j
            elif ch == '"':
                j = i + 1
                while j < n:
                    if branch[j] == '"':
                        if j + 1 < n and branch[j + 1] == '"':
                            j += 2
                            continue
                        j += 1
                        break
                    j += 1
                masked.append(branch[i:j])
                i = j
            elif ch == "(":
                paren = _extract_paren_group(branch, i)
                if paren is not None and re.match(r"^\s*(?:SELECT|WITH)\b", paren[0], re.I):
                    inner, end_idx = paren
                    subqueries.append(inner)
                    masked.append("(__subq__)")
                    i = end_idx + 1
                    continue
                masked.append(ch)
                i += 1
            else:
                masked.append(ch)
                i += 1
        outer_masked = "".join(masked).strip()
        if outer_masked:
            out.append(outer_masked)
        for sub in subqueries:
            for sc in _split_sql_scopes(sub):
                out.extend(_isolate_query_blocks(sc))
    return out


def _split_sql_scopes(clean_sql: str) -> list[str]:
    """Split a SQL query into isolated CTE bodies plus its outer statement using balanced parens."""
    with_m = re.match(r"^\s*WITH(?:\s+RECURSIVE)?\s+", clean_sql, re.I)
    if not with_m:
        return [clean_sql]
    scopes: list[str] = []
    pos = with_m.end()
    cte_head_re = re.compile(
        r"\s*[a-z_][a-z0-9_]*\s*(?:\([^)]*\)\s*)?AS\s+(?:(?:NOT\s+)?MATERIALIZED\s+)?\(",
        re.I | re.S,
    )
    while pos < len(clean_sql):
        m = cte_head_re.match(clean_sql, pos)
        if not m:
            break
        paren = _extract_paren_group(clean_sql, m.end() - 1)
        if paren is None:
            break
        body, end_idx = paren
        scopes.extend(_split_sql_scopes(body))
        pos = end_idx + 1
        comma_m = re.match(r"\s*,", clean_sql[pos:])
        if comma_m:
            pos += comma_m.end()
        else:
            break
    outer = clean_sql[pos:].strip()
    if outer:
        scopes.append(outer)
    return scopes if scopes else [clean_sql]


def _has_constraining_col_predicate(tail: str, col: str, alias: str | None) -> bool:
    """True iff `tail` constrains `col` (for `alias` when given) with a non-tautological predicate."""
    if re.search(rf"\bUSING\s*\([^)]*\b{col}\b", tail, re.I):
        return True
    operand_pat = r"(?:%\([^)]+\)s|%s|\$\d+|[a-z_][a-z0-9_.]*|\d+|'[^']*')"
    if alias:
        ref = rf"{re.escape(alias)}\.{col}"
        self_norm = f"{alias}.{col}".lower()
        # Reject self-comparisons like `ps.season_id = ps.season_id` or `ps.season_id = (ps.season_id)`.
        lhs_re = re.compile(
            rf"\b{ref}\s*(?:=|>=|<=|>|<|\bIN\b|\bBETWEEN\b|\bIS\s+NOT\s+DISTINCT\s+FROM\b)\s*\(?\s*({operand_pat}|\()",
            re.I,
        )
        for m in lhs_re.finditer(tail):
            if m.group(1).lower() != self_norm:
                return True
        rev_re = re.compile(
            rf"({operand_pat}|\))\s*(?:=|>=|<=|>|<|\bIS\s+NOT\s+DISTINCT\s+FROM\b)\s*\(?\s*{ref}\b",
            re.I,
        )
        for m in rev_re.finditer(tail):
            if m.group(1).lower() != self_norm:
                return True
        return False

    # Unaliased table: inspect predicates after WHERE / ON.
    clause_m = re.search(r"\b(?:WHERE|ON)\b(.*)$", tail, re.I | re.S)
    if not clause_m:
        return False
    pred_zone = clause_m.group(1)
    lhs_re = re.compile(
        rf"\b((?:[a-z_][a-z0-9_]*\.)?{col})\s*(?:=|>=|<=|>|<|\bIN\b|\bBETWEEN\b|\bIS\s+NOT\s+DISTINCT\s+FROM\b)\s*\(?\s*({operand_pat}|\()",
        re.I,
    )
    for m in lhs_re.finditer(pred_zone):
        if m.group(1).lower() != m.group(2).lower():
            return True
    rev_re = re.compile(
        rf"({operand_pat}|\))\s*(?:=|>=|<=|>|<|\bIS\s+NOT\s+DISTINCT\s+FROM\b)\s*\(?\s*((?:[a-z_][a-z0-9_]*\.)?{col})\b",
        re.I,
    )
    for m in rev_re.finditer(pred_zone):
        if m.group(1).lower() != m.group(2).lower():
            return True
    return False


def check_calc_sql_text(path_label: str, source: str) -> list[Violation]:
    violations: list[Violation] = []
    tree = ast.parse(source)
    literals = _extract_python_sql_literals(tree)
    for lit in literals:
        clean = strip_sql_comments(lit)
        # W1: No unscoped cross-season agg.* view joins inside calculator / preview_insights.
        for bad_view in UNSCOPED_AGG_VIEWS:
            if re.search(rf"\b(?:FROM|JOIN)\s+{re.escape(bad_view)}\b", clean, re.I):
                violations.append(
                    Violation(
                        "W1",
                        path_label,
                        f"Query joins unscoped cross-season view `{bad_view}`. Scope to `picked_matches` with `season_id` + `match_id = ANY(...)` instead.",
                    )
                )
        # Isolate every SQL statement and CTE body so each upsert & read is checked independently.
        scopes = [sc for sql_stmt in split_sql_statements(clean) for sc in _split_sql_scopes(sql_stmt)]
        # W2: Every INSERT INTO agg.* ... ON CONFLICT ... DO UPDATE SET must guard in its top-level WHERE clause.
        # W5: Provider-specific core.opta_lineup_details probes must gate on `match_source = 'opta'` (or `source = 'opta'`),
        # and PL/pgSQL tactical slot functions must be evaluated over deduplicated inputs (`SELECT DISTINCT` / `GROUP BY`).
        for scope in scopes:
            if re.search(r"\bINSERT\s+INTO\s+agg\.[a-z_][a-z0-9_]*\b", scope, re.I) and re.search(
                r"\bON\s+CONFLICT\b.*\bDO\s+UPDATE\s+SET\b", scope, re.I | re.S
            ):
                if not _has_conflict_update_distinct_guard(scope):
                    violations.append(
                        Violation(
                            "W2",
                            path_label,
                            "Upsert `INSERT INTO agg.* ... ON CONFLICT DO UPDATE SET` is missing a `WHERE ... IS DISTINCT FROM` no-op guard.",
                        )
                    )
            if re.search(r"\b(?:FROM|JOIN)\s+core\.opta_lineup_details\b", scope, re.I):
                has_opta_gate = bool(
                    re.search(
                        r"(?:\b(?:[a-z_][a-z0-9_]*\.)?(?:match_source|source)\s*(?:=\s*'opta'|\bIN\s*\(\s*'opta'\s*\))"
                        r"|'opta'\s*=\s*(?:[a-z_][a-z0-9_]*\.)?(?:match_source|source)\b)",
                        scope,
                        re.I,
                    )
                )
                if not has_opta_gate:
                    violations.append(
                        Violation(
                            "W5",
                            path_label,
                            "Query probes `core.opta_lineup_details` without a positive `match_source = 'opta'` provider gate (causes wasted probes on PitchAPI-only editions).",
                        )
                    )
            if re.search(r"\bSELECT\b", scope, re.I) and re.search(
                r"\bcore\.(?:tactical_slot|opta_position_id)\s*\(", scope, re.I
            ):
                # Deduplication must happen BEFORE evaluating core.tactical_slot/opta_position_id
                # (either via a FROM (SELECT DISTINCT ...) / FROM (... GROUP BY ...) input subquery
                # or a top-level GROUP BY clause, never an outer SELECT DISTINCT evaluated afterward).
                from_idx = _find_top_level_keyword(scope, "FROM")
                from_tail = scope[from_idx:] if from_idx is not None else ""
                deduped_before_eval = bool(
                    re.search(r"\(\s*SELECT\s+DISTINCT\b|\bGROUP\s+BY\b", from_tail, re.I)
                )
                if not deduped_before_eval:
                    violations.append(
                        Violation(
                            "W5",
                            path_label,
                            "Query evaluates `core.tactical_slot` / `core.opta_position_id` before deduplicating inputs (`FROM (SELECT DISTINCT ...)` or `GROUP BY` required prior to function evaluation).",
                        )
                    )
        # W3: Every partitioned core.* fact table read must constrain season_id in its own query block
        # (isolated across CTEs, UNION/INTERSECT/EXCEPT set operations, and nested subqueries).
        part_re = re.compile(
            r"\b(?:FROM|JOIN)\s+core\.(match_actions|match_events|match_momentum|shots|lineups|lineup_players|"
            r"opta_lineup_details|opta_player_xmetrics|opta_player_match_extra|opta_shot_aggregates|"
            r"team_heatmaps|team_match_stats|team_match_advanced|player_heatmaps|player_match_stats|"
            r"player_match_advanced|player_match_half_stats|player_physical_match|"
            r"pass_network_edges|pass_network_nodes|pass_network_teams)\b(?:\s+(?:AS\s+)?([a-z_][a-z0-9_]*))?",
            re.I,
        )
        query_blocks = [blk for sc in scopes for blk in _isolate_query_blocks(sc)]
        for chunk in query_blocks:
            for m_part in part_re.finditer(chunk):
                tbl = m_part.group(1)
                raw_alias = m_part.group(2)
                alias = raw_alias if raw_alias and raw_alias.lower() not in SQL_CLAUSE_KEYWORDS else None
                # When optional alias matched a SQL clause keyword (e.g. WHERE), keep that keyword in tail!
                tail = chunk[m_part.end() if alias else m_part.end(1) :]
                for col in ("season_id", "match_id"):
                    if not _has_constraining_col_predicate(tail, col, alias):
                        violations.append(
                            Violation(
                                "W3",
                                path_label,
                                f"Query reads partitioned table `core.{tbl}` without a constraining `{col}` predicate.",
                            )
                        )
            # W1/W3: Scoped agg.match_scoring / agg.match_xpts views must constrain BOTH season_id AND match_id.
            for m_agg in SCOPED_AGG_VIEWS_RE.finditer(chunk):
                vname = m_agg.group(1)
                raw_alias = m_agg.group(2)
                alias = raw_alias if raw_alias and raw_alias.lower() not in SQL_CLAUSE_KEYWORDS else None
                tail = chunk[m_agg.end() if alias else m_agg.end(1) :]
                for col in ("season_id", "match_id"):
                    if not _has_constraining_col_predicate(tail, col, alias):
                        violations.append(
                            Violation(
                                "W1",
                                path_label,
                                f"Query reads `agg.{vname}` without a constraining `{col}` predicate (risks full-history view evaluation).",
                            )
                        )
    return violations


def check_probable_source(path_label: str, source: str) -> list[Violation]:
    violations: list[Violation] = []
    tree = ast.parse(source)
    fn = _find_function_node(tree, "_refresh_watermarks")
    if fn is None:
        return violations
    for lit in _extract_python_sql_literals(fn):
        clean = strip_sql_comments(lit)
        if re.search(r"\bGROUP\s+BY\b", clean, re.I):
            violations.append(
                Violation(
                    "W4",
                    path_label,
                    "`_refresh_watermarks()` must not use `GROUP BY` (spills temp blocks to disk on 180k+ lineup groups); use streaming scalar aggregates (`count(*)`, `bit_xor(hashtext(...))`).",
                )
            )
    return violations


def check_models_source(path_label: str, source: str) -> list[Violation]:
    violations: list[Violation] = []
    tree = ast.parse(source)
    fn_idx = _find_function_node(tree, "refresh_player_index")
    if fn_idx is not None:
        lits = [strip_sql_comments(lit) for lit in _extract_python_sql_literals(fn_idx)]
        sql_blob = "\n".join(lits)
        if re.search(r"\bFROM\s+agg\.player_percentiles\b[^;]*\bGROUP\s+BY\b", sql_blob, re.I | re.S):
            violations.append(
                Violation(
                    "W5",
                    path_label,
                    "`refresh_player_index()` must not run a full-season `GROUP BY` scan over `agg.player_percentiles`; keep tie-only lookup via `tied_pairs` / `tied_minutes`.",
                )
            )
        for clean in lits:
            for sql_stmt in split_sql_statements(clean):
                for scope in _split_sql_scopes(sql_stmt):
                    if re.search(r"\bON\s+CONFLICT\b.*\bDO\s+UPDATE\s+SET\b", scope, re.I | re.S):
                        if not _has_conflict_update_distinct_guard(scope):
                            violations.append(
                                Violation(
                                    "W2",
                                    path_label,
                                    "`refresh_player_index()` upsert must include a `WHERE ... IS DISTINCT FROM` no-op guard.",
                                )
                            )
    fn_proc = _find_function_node(tree, "process_cohorts")
    if fn_proc is not None:
        def _excludes_team_cohort(expr: ast.expr) -> bool:
            if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
                inner = expr.operand
                if isinstance(inner, ast.Compare) and len(inner.ops) == 1 and isinstance(inner.ops[0], ast.Eq):
                    l, r = inner.left, inner.comparators[0]
                    return (
                        (isinstance(r, ast.Constant) and r.value == "team")
                        or (isinstance(l, ast.Constant) and l.value == "team")
                    )
                return False
            if isinstance(expr, ast.BoolOp):
                if isinstance(expr.op, ast.And):
                    return any(_excludes_team_cohort(v) for v in expr.values)
                if isinstance(expr.op, ast.Or):
                    return bool(expr.values) and all(_excludes_team_cohort(v) for v in expr.values)
                return False
            if isinstance(expr, ast.Compare) and len(expr.ops) == 1 and len(expr.comparators) == 1:
                op = expr.ops[0]
                l, r = expr.left, expr.comparators[0]
                if isinstance(op, ast.NotEq):
                    return (
                        (isinstance(r, ast.Constant) and r.value == "team")
                        or (isinstance(l, ast.Constant) and l.value == "team")
                    )
                if isinstance(op, ast.Eq):
                    return (
                        (isinstance(r, ast.Constant) and r.value == "player")
                        or (isinstance(l, ast.Constant) and l.value == "player")
                    )
                if isinstance(op, ast.NotIn) and isinstance(r, (ast.Tuple, ast.List, ast.Set)):
                    return any(isinstance(e, ast.Constant) and e.value == "team" for e in r.elts)
                if isinstance(op, ast.In) and isinstance(r, (ast.Tuple, ast.List, ast.Set)):
                    vals = [e.value for e in r.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                    return bool(vals) and len(vals) == len(r.elts) and "team" not in vals
            return False

        refresh_calls: list[tuple[tuple[ast.expr, ...], set[str]]] = []
        collection_writes: dict[str, list[tuple[ast.expr, ...]]] = {}

        def _walk_proc(node: ast.AST, guards: tuple[ast.expr, ...] = (), loop_sources: set[str] | None = None) -> None:
            loop_sources = loop_sources or set()
            if isinstance(node, ast.Call):
                is_rpi = (isinstance(node.func, ast.Name) and node.func.id == "refresh_player_index") or (
                    isinstance(node.func, ast.Attribute) and node.func.attr == "refresh_player_index"
                )
                if is_rpi:
                    refresh_calls.append((guards, set(loop_sources)))
                elif (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("add", "update", "append", "extend")
                    and isinstance(node.func.value, ast.Name)
                ):
                    collection_writes.setdefault(node.func.value.id, []).append(guards)
            if isinstance(node, ast.If):
                for child in node.body:
                    _walk_proc(child, (*guards, node.test), loop_sources)
                else_guards = (*guards, ast.UnaryOp(op=ast.Not(), operand=node.test))
                for child in node.orelse:
                    _walk_proc(child, else_guards, loop_sources)
                return
            if isinstance(node, ast.For):
                src_names = {n.id for n in ast.walk(node.iter) if isinstance(n, ast.Name)}
                for child in node.body:
                    _walk_proc(child, guards, loop_sources | src_names)
                for child in node.orelse:
                    _walk_proc(child, guards, loop_sources)
                return
            for child in ast.iter_child_nodes(node):
                _walk_proc(child, guards, loop_sources)

        _walk_proc(fn_proc)
        for call_guards, src_vars in refresh_calls:
            directly_guarded = any(_excludes_team_cohort(g) for g in call_guards)
            if directly_guarded:
                continue
            matching_writes = [w for v in src_vars for w in collection_writes.get(v, ())]
            indirectly_guarded = bool(matching_writes) and all(
                any(_excludes_team_cohort(g) for g in w_guards) for w_guards in matching_writes
            )
            if not indirectly_guarded:
                violations.append(
                    Violation(
                        "W5",
                        path_label,
                        "`process_cohorts()` must positively exclude `team` cohorts (e.g. `if c.get('entity') != 'team':`) before queuing or calling `refresh_player_index()`.",
                    )
                )
    return violations


def check_store_source(path_label: str, source: str) -> list[Violation]:
    violations: list[Violation] = []
    tree = ast.parse(source)
    fn = _find_function_node(tree, "_save_matches_once")
    if fn is None:
        return violations

    def _is_dirty_call(node: ast.AST) -> bool:
        return (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_dirty"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "self"
        )

    SAFE_STATUS_VALUES = frozenset({"finished", "awarded"})
    SAFE_FLAG_NAMES = frozenset({"moved", "linked_opta_match"})

    def _const_str_collection(expr: ast.expr) -> set[str] | None:
        if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
            vals: set[str] = set()
            for elt in expr.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    vals.add(elt.value)
                else:
                    return None
            return vals
        if (
            isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Name)
            and expr.func.id in ("frozenset", "set", "tuple")
            and len(expr.args) == 1
        ):
            return _const_str_collection(expr.args[0])
        return None

    def _is_safe_dirty_guard_expr(expr: ast.expr) -> bool:
        """True iff AST predicate strictly admits moved/linked_opta_match or positive finished/awarded checks."""
        if isinstance(expr, ast.Name):
            return expr.id in SAFE_FLAG_NAMES
        if isinstance(expr, ast.BoolOp):
            if isinstance(expr.op, ast.Or):
                return bool(expr.values) and all(_is_safe_dirty_guard_expr(v) for v in expr.values)
            if isinstance(expr.op, ast.And):
                return any(_is_safe_dirty_guard_expr(v) for v in expr.values)
            return False
        if isinstance(expr, ast.Compare) and len(expr.ops) == 1 and len(expr.comparators) == 1:
            op = expr.ops[0]
            left, right = expr.left, expr.comparators[0]
            if isinstance(op, ast.In):
                vals = _const_str_collection(right)
                return bool(vals) and vals.issubset(SAFE_STATUS_VALUES)
            if isinstance(op, ast.Eq):
                if isinstance(right, ast.Constant) and right.value in SAFE_STATUS_VALUES:
                    return True
                if isinstance(left, ast.Constant) and left.value in SAFE_STATUS_VALUES:
                    return True
            return False
        return False

    def _walk(node: ast.AST, guards: tuple[ast.expr, ...] = ()) -> None:
        if _is_dirty_call(node):
            is_guarded = any(_is_safe_dirty_guard_expr(g) for g in guards)
            if not is_guarded:
                guard_desc = " and ".join(ast.unparse(g) for g in guards) if guards else "<none>"
                violations.append(
                    Violation(
                        "W6",
                        path_label,
                        f"`Store._save_matches_once()` calls `self._dirty(...)` under weak or inverted guard `{guard_desc}`; must positively gate on moved/linked_opta_match/finished/awarded so reschedules and live `in_play` updates do not flood `ops.dirty_scopes`.",
                    )
                )
            return
        if isinstance(node, ast.If):
            inner_guards = (*guards, node.test)
            for child in node.body:
                _walk(child, inner_guards)
            else_guards = (*guards, ast.UnaryOp(op=ast.Not(), operand=node.test))
            for child in node.orelse:
                _walk(child, else_guards)
            return
        for child in ast.iter_child_nodes(node):
            _walk(child, guards)

    _walk(fn)
    return violations


def check_worker_files(root: Path = ROOT) -> list[Violation]:
    violations: list[Violation] = []
    for rel in ("backend/vega/calculator.py", "backend/vega/preview_insights.py"):
        p = root / rel
        if p.is_file():
            violations.extend(check_calc_sql_text(rel, p.read_text()))
    p_prob = root / "backend/vega/probable.py"
    if p_prob.is_file():
        violations.extend(check_probable_source("backend/vega/probable.py", p_prob.read_text()))
    p_mod = root / "backend/vega/models.py"
    if p_mod.is_file():
        violations.extend(check_models_source("backend/vega/models.py", p_mod.read_text()))
    p_store = root / "backend/vega/store.py"
    if p_store.is_file():
        violations.extend(check_store_source("backend/vega/store.py", p_store.read_text()))
    return violations


# ---------------------------------------------------------------------------
# Layer 3: Read API hot paths (A1..A3)
# ---------------------------------------------------------------------------


def _extract_js_function_body(clean_js: str, fn_name: str) -> str | None:
    """Extract the full brace-delimited body of `function <fn_name>(...) { ... }` from comment-stripped JS."""
    m = re.search(rf"\bfunction\s+{re.escape(fn_name)}\s*\(", clean_js)
    if not m:
        return None
    paren = _extract_paren_group(clean_js, m.end() - 1)
    if paren is None:
        return None
    brace_start = clean_js.find("{", paren[1] + 1)
    if brace_start == -1:
        return None
    depth = 0
    i, n = brace_start, len(clean_js)
    while i < n:
        ch = clean_js[i]
        if ch in ("'", '"', "`"):
            q = ch
            i += 1
            tpl_depth = 0
            while i < n:
                c = clean_js[i]
                if c == "\\":
                    i += 2
                    continue
                if q == "`":
                    if tpl_depth == 0 and c == "`":
                        i += 1
                        break
                    if c == "$" and i + 1 < n and clean_js[i + 1] == "{":
                        tpl_depth += 1
                        i += 2
                        continue
                    if tpl_depth > 0:
                        if c in ("'", '"'):
                            iq = c
                            i += 1
                            while i < n:
                                if clean_js[i] == "\\":
                                    i += 2
                                    continue
                                if clean_js[i] == iq:
                                    i += 1
                                    break
                                i += 1
                            continue
                        if c == "{":
                            tpl_depth += 1
                        elif c == "}":
                            tpl_depth -= 1
                elif c == q:
                    i += 1
                    break
                i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return clean_js[m.start() : i + 1]
        i += 1
    return clean_js[m.start() :]


def check_api_route_source(path_label: str, source: str) -> list[Violation]:
    violations: list[Violation] = []
    clean = strip_js_and_sql_comments(source)

    # A1: No bare EXISTS(SELECT 1 FROM api.match_shots|api.match_actions) — use JOIN LATERAL (... LIMIT 1).
    m_ex = re.search(
        r"\bEXISTS\s*\(\s*SELECT\s+1\s+FROM\s+api\.(match_shots|match_actions)\b",
        clean,
        re.I,
    )
    if m_ex:
        violations.append(
            Violation(
                "A1",
                path_label,
                f"Bare `EXISTS(SELECT 1 FROM api.{m_ex.group(1)} ...)` can decorrelate into a full-partition scan; use `LEFT JOIN LATERAL (... LIMIT 1) ... ON true` instead.",
            )
        )

    # A2: Strict split-role boundary — Read API must only query api.*, never core.* or agg.* directly.
    m_raw = re.search(r"\b(?:FROM|JOIN)\s+(core|agg)\.[a-z_][a-z0-9_]*\b", clean, re.I)
    if m_raw:
        violations.append(
            Violation(
                "A2",
                path_label,
                f"Read API queries `{m_raw.group(0).strip()}` directly; use `api.*` views/functions to respect `vega_read` isolation.",
            )
        )

    # A3: home.mjs must keep bound season pruning & returnMeta in homeVersion.
    if path_label.endswith("/routes/home.mjs") or path_label == "backend/api/src/routes/home.mjs":
        hv_body = _extract_js_function_body(clean, "homeVersion")
        if hv_body is not None:
            for token in ("peekEditions", "returnMeta", "$1::smallint"):
                if token not in hv_body:
                    violations.append(
                        Violation(
                            "A3",
                            path_label,
                            f"`homeVersion()` is missing `{token}` (required to avoid redundant `resolveEditions` round-trips and keep plan-time partition pruning).",
                        )
                    )
    return violations


def check_api_files(root: Path = ROOT) -> list[Violation]:
    violations: list[Violation] = []
    api_src = root / "backend/api/src"
    if not api_src.is_dir():
        return violations
    for path in sorted(api_src.rglob("*.mjs")):
        rel = path.relative_to(root).as_posix()
        violations.extend(check_api_route_source(rel, path.read_text()))
    return violations


def run_all(root: Path = ROOT) -> list[Violation]:
    return [
        *check_migrations(root),
        *check_worker_files(root),
        *check_api_files(root),
    ]


def main(argv: list[str] | None = None) -> int:
    root = Path(argv[1]) if argv and len(argv) > 1 else ROOT
    violations = run_all(root)
    if violations:
        print(f"DB guardrails FAILED ({len(violations)} violation(s)):", file=sys.stderr)
        for v in violations:
            print("  " + v.format(), file=sys.stderr)
        return 1
    print("DB guardrails passed (migrations, worker SQL, Read API SQL).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
