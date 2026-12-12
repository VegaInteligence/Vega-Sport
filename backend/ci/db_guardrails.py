"""Static PostgreSQL 18 / RDS anti-slop guardrails (ci.yml, <0.2s, zero DB required).

Enforces the rules documented in `backend/AGENTS.md`:
  Migrations (M1..M5) — on new numbered SQL files above baseline:
    M1  DDL migrations must declare a positive bounded `SET [LOCAL] lock_timeout` (1ms..10s) before the first DDL.
    M2  `-- vega:online` migrations must not run blocking DDL on pre-existing tables/indexes/triggers.
    M3  `SECURITY DEFINER` functions must pin a safe `SET search_path` (`pg_catalog` / `pg_catalog, pg_temp` / `''`),
        revoke `PUBLIC`, and grant `EXECUTE` to an application role (triggers exempt; live PG 18 catalog also checked).
    M4  `CREATE [OR REPLACE] VIEW api.*` must not contain `AS MATERIALIZED` (blocks partition pruning).
    M5  Migrations must never GRANT direct table/schema access on `core.*` to `vega_read`.

  Worker / Calculator / Models / Store SQL (W1..W6):
    W1  `calculator.py` / `preview_insights.py` must not join unscoped cross-season `agg.*` views
        (`agg.team_match_stats_enriched`, `agg.match_zonal_ppda`) or query `agg.match_scoring`/`agg.match_xpts`
        without both `season_id` and `match_id` predicates.
    W2  Every `INSERT INTO agg.* ... ON CONFLICT ... DO UPDATE SET` must guard updates with
        `WHERE ... IS DISTINCT FROM` (or `_distinct_guard(...)`) to avoid no-op MVCC churn.
    W3  Every query reading a partitioned `core.*` table must constrain `season_id` in its own CTE/UNION scope.
    W4  `probable._refresh_watermarks()` must not use `GROUP BY` (streaming scalar aggregates only).
    W5  `models.refresh_player_index()` must stay tie-only on `agg.player_percentiles`, `process_cohorts()` must skip
        `team` cohorts, and `core.opta_lineup_details` probes must gate on `match_source = 'opta'`.
    W6  `Store._save_matches_once()` must gate `self._dirty(...)` on `moved` / `linked_opta_match` / `finished` / `awarded`.

  Read API SQL (A1..A3) — `backend/api/src/**/*.mjs`:
    A1  No bare `EXISTS(SELECT 1 FROM api.match_shots|api.match_actions)` — use `LEFT JOIN LATERAL (... LIMIT 1)`.
    A2  Read API must query `api.*` only, never `core.*` or `agg.*` directly.
    A3  `home.mjs` `homeVersion()` must keep `peekEditions`, `returnMeta`, and `$1::smallint` partition pruning.
"""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Numbered migrations enforced by M1..M5 (older deployed files are immutable history).
MIGRATION_BASELINES: tuple[tuple[str, int], ...] = (
    ("backend/sql", 225),
    ("backend/account/sql", 5),
    ("backend/panna/sql", 6),
)

ONLINE_MARKER_RE = re.compile(r"^\s*--\s*vega:online\b", re.M)
DDL_RE = re.compile(r"\b(?:CREATE|ALTER|DROP|TRUNCATE|REINDEX)\b", re.I)
LOCK_TIMEOUT_STMT_RE = re.compile(
    r"\bSET\s+(?:LOCAL\s+|SESSION\s+)?lock_timeout\s*(?:=|\bTO\b)\s*(?:'([^']*)'|([0-9]+[a-z]*|DEFAULT)\b)",
    re.I,
)
MAX_LOCK_TIMEOUT_MS = 10_000

UNSCOPED_AGG_VIEWS = (
    "agg.team_match_stats_enriched",
    "agg.match_zonal_ppda",
)

SCOPED_AGG_VIEWS_RE = re.compile(
    r"\b(?:FROM|JOIN)\s+agg\.(match_scoring|match_xpts)\b(?:\s+(?:AS\s+)?([a-z_][a-z0-9_]*))?",
    re.I,
)

PARTITIONED_CORE_RE = re.compile(
    r"\b(?:FROM|JOIN)\s+core\.(match_actions|match_events|match_momentum|shots|lineups|lineup_players|"
    r"opta_lineup_details|opta_player_xmetrics|opta_player_match_extra|opta_shot_aggregates|"
    r"team_heatmaps|team_match_stats|team_match_advanced|player_heatmaps|player_match_stats|"
    r"player_match_advanced|player_match_half_stats|player_physical_match|"
    r"pass_network_edges|pass_network_nodes|pass_network_teams)\b(?:\s+(?:AS\s+)?([a-z_][a-z0-9_]*))?",
    re.I,
)

SQL_CLAUSE_KEYWORDS = frozenset({
    "where", "join", "left", "right", "inner", "outer", "full", "cross",
    "on", "using", "group", "order", "having", "limit", "offset", "union",
    "intersect", "except", "set", "returning", "fetch", "for", "window",
})

PG_IDENT = r'(?:"(?:[^"]|"")+"|[a-z_][a-z0-9_]*)'
PG_QUAL_NAME = rf"(?:{PG_IDENT}\s*\.\s*)?{PG_IDENT}"
_PG_IDENT_RE = re.compile(PG_IDENT, re.I)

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


@dataclass(frozen=True)
class Violation:
    rule: str
    path: str
    message: str

    def format(self) -> str:
        return f"[{self.rule}] {self.path}: {self.message}"


# ---------------------------------------------------------------------------
# Lightweight SQL / JS / Python helpers
# ---------------------------------------------------------------------------


def _parse_pg_duration_ms(raw: str) -> int | None:
    s = raw.strip().lower()
    m = re.fullmatch(r"(\d+)\s*(us|ms|s|min|h|d)?", s)
    if not m:
        return None
    num = int(m.group(1))
    unit = m.group(2) or "ms"
    if unit == "us":
        return num // 1000
    return num * {"ms": 1, "s": 1000, "min": 60_000, "h": 3_600_000, "d": 86_400_000}[unit]


def is_safe_search_path(raw_value: str) -> bool:
    """True only for PostgreSQL-safe SECURITY DEFINER search_path values: pg_catalog, (pg_catalog, pg_temp), or ''."""
    cleaned = raw_value.strip()
    if cleaned in ("''", '""'):
        return True
    parts = [p.strip().strip("'\"").lower() for p in cleaned.split(",")]
    return parts in (["pg_catalog"], ["pg_catalog", "pg_temp"], [""])


def _norm_ident(token: str) -> str:
    tok = token.strip()
    if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"':
        return tok[1:-1].replace('""', '"')
    return tok.lower()


def _norm_name(raw: str) -> str:
    parts = _PG_IDENT_RE.findall(raw)
    return ".".join(_norm_ident(p) for p in parts).lower() if parts else raw.strip().lower()


def _extract_paren_group(text: str, open_idx: int) -> tuple[str, int] | None:
    if open_idx >= len(text) or text[open_idx] != "(":
        return None
    depth, i, n = 0, open_idx, len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"'):
            q = ch
            i += 1
            while i < n:
                if text[i] == q:
                    if i + 1 < n and text[i + 1] == q:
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
    depth, i, n = 0, 0, len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"'):
            q = ch
            j = i + 1
            while j < n:
                if text[j] == q:
                    if j + 1 < n and text[j + 1] == q:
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
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf))
    return parts


def _normalize_func_arg_types(raw_params: str) -> tuple[str, ...]:
    """Normalize PostgreSQL function parameter list to canonical input argument types."""
    multi_word = (
        "double precision", "character varying", "timestamp with time zone",
        "timestamp without time zone", "time with time zone", "time without time zone",
        "bit varying",
    )
    out: list[str] = []
    for raw in _split_top_level_commas(raw_params):
        item = raw.strip()
        if not item:
            continue
        item = re.split(r"\bDEFAULT\b|=", item, maxsplit=1, flags=re.I)[0].strip()
        mode_m = re.match(r"^(IN|OUT|INOUT|VARIADIC)\s+", item, re.I)
        if mode_m:
            if mode_m.group(1).upper() == "OUT":
                continue
            item = item[mode_m.end() :].strip()
        low = re.sub(r"\s+", " ", item.lower())
        matched = next(
            (m.group(1) for mwt in multi_word if (m := re.search(rf"\b({re.escape(mwt)}(?:\s*\([^)]*\))?(?:\[\])*)\s*$", low))),
            None,
        )
        t = matched if matched is not None else (" ".join(item.split()[1:]) if len(item.split()) >= 2 else item.split()[0])
        t = re.sub(r"\s+", " ", t.strip().lower())
        arr = ""
        while t.endswith("[]"):
            arr += "[]"
            t = t[:-2].strip()
        t = re.sub(r"\([^)]*\)$", "", t).strip()
        out.append(PG_TYPE_ALIASES.get(t, t) + arr)
    return tuple(out)


def strip_sql_comments(sql: str) -> str:
    """Strip SQL -- and /* */ comments while preserving string literals and dollar-quoted blocks."""
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"'):
            q = ch
            j = i + 1
            while j < n:
                if sql[j] == q:
                    if j + 1 < n and sql[j + 1] == q:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(sql[i:j])
            i = j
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
        elif ch == "-" and i + 1 < n and sql[i + 1] == "-":
            j = sql.find("\n", i)
            if j == -1:
                break
            out.append("\n")
            i = j + 1
        elif ch == "/" and i + 1 < n and sql[i + 1] == "*":
            depth, j = 1, i + 2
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
        if ch in ("'", '"'):
            q = ch
            j = i + 1
            while j < n:
                if sql[j] == q:
                    if j + 1 < n and sql[j + 1] == q:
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


def strip_js_and_sql_comments(source: str) -> str:
    """Strip JS // and /* */ comments plus inline/trailing SQL -- comments inside JS template literals."""
    out: list[str] = []
    i, n = 0, len(source)
    while i < n:
        ch = source[i]
        if ch in ("'", '"'):
            q, j = ch, i + 1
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
        elif ch == "`":
            j, brace_depth = i + 1, 0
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
                    if c == "{":
                        brace_depth += 1
                    elif c == "}":
                        brace_depth -= 1
                j += 1
            out.append("`" + strip_sql_comments(source[i + 1 : j]) + ("`" if j < n else ""))
            i = j + 1
        elif ch == "/" and i + 1 < n and source[i + 1] == "/":
            j = source.find("\n", i)
            if j == -1:
                break
            out.append("\n")
            i = j + 1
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
    """Collect string constants and f-string templates (JoinedStr) without losing interpolated fragments."""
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
    return next((n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == func_name), None)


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


def _find_top_level_keyword(sql_text: str, keyword: str) -> int | None:
    kw, kw_len = keyword.upper(), len(keyword)
    depth, i, n = 0, 0, len(sql_text)
    while i < n:
        ch = sql_text[i]
        if ch in ("'", '"'):
            q = ch
            i += 1
            while i < n:
                if sql_text[i] == q:
                    if i + 1 < n and sql_text[i + 1] == q:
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


# ---------------------------------------------------------------------------
# Layer 1: New SQL migrations (M1..M5)
# ---------------------------------------------------------------------------


def check_migration_text(path_label: str, raw_sql: str) -> list[Violation]:
    violations: list[Violation] = []
    clean = strip_sql_comments(raw_sql)
    stmts = split_sql_statements(clean)

    # M1: Positive bounded lock_timeout (1ms..10s, non-zero) before the first DDL statement.
    ddl_match = DDL_RE.search(clean)
    if ddl_match:
        prior = list(LOCK_TIMEOUT_STMT_RE.finditer(clean[: ddl_match.start()]))
        effective_ms = (
            _parse_pg_duration_ms(prior[-1].group(1) if prior[-1].group(1) is not None else prior[-1].group(2))
            if prior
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

    # M2: Strict `-- vega:online` contract (zero blocking locks on pre-existing tables/indexes).
    if ONLINE_MARKER_RE.search(raw_sql):
        created_tables: set[str] = set()
        created_indexes: set[str] = set()
        for stmt in stmts:
            # Deferred function/procedure bodies do not execute during migration.
            if re.match(r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:FUNCTION|PROCEDURE)\b", stmt, re.I):
                continue

            create_m = re.match(
                rf"^\s*CREATE\s+(?:(?:TEMP|TEMPORARY|UNLOGGED)\s+)?TABLE\s+(?!IF\s+NOT\s+EXISTS\b)({PG_QUAL_NAME})(?![a-z0-9_\"])",
                stmt,
                re.I,
            )
            new_tbl = _norm_name(create_m.group(1)) if create_m else None

            for pattern, desc in (
                (rf"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?({PG_QUAL_NAME})(?![a-z0-9_\"])", "ALTER TABLE"),
                (rf"\bCREATE\s+(?:UNIQUE\s+)?INDEX\s+(?!CONCURRENTLY\b)(?:IF\s+NOT\s+EXISTS\s+)?(?:{PG_IDENT}\s+)?ON\s+(?:ONLY\s+)?({PG_QUAL_NAME})(?![a-z0-9_\"])", "blocking CREATE INDEX"),
                (rf"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?TRIGGER\b.+?\bON\s+({PG_QUAL_NAME})(?![a-z0-9_\"])", "CREATE TRIGGER"),
                (rf"\bDROP\s+TRIGGER\s+(?:IF\s+EXISTS\s+)?{PG_IDENT}\s+ON\s+({PG_QUAL_NAME})(?![a-z0-9_\"])", "DROP TRIGGER"),
            ):
                for m in re.finditer(pattern, stmt, re.I | re.S):
                    target = _norm_name(m.group(1))
                    if target not in created_tables:
                        violations.append(
                            Violation(
                                "M2",
                                path_label,
                                f"`-- vega:online` migration runs {desc} on pre-existing table `{target}`. Omit `-- vega:online` so deploy.sh stops the worker first.",
                            )
                        )

            idx_m = re.match(
                rf"^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?({PG_IDENT})\s+ON\s+(?:ONLY\s+)?({PG_QUAL_NAME})(?![a-z0-9_\"])",
                stmt,
                re.I,
            )
            if idx_m and _norm_name(idx_m.group(2)) in created_tables:
                iname = _norm_ident(idx_m.group(1)).lower()
                owner = _norm_name(idx_m.group(2))
                created_indexes.add(iname)
                if "." in owner:
                    created_indexes.add(f"{owner.split('.', 1)[0]}.{iname}")

            drop_idx_m = re.match(
                r"^\s*DROP\s+INDEX\s+(?!CONCURRENTLY\b)(?:IF\s+EXISTS\s+)?(.+?)(?:\s+(?:CASCADE|RESTRICT)\s*)?$",
                stmt,
                re.I | re.S,
            )
            if drop_idx_m:
                for raw_t in _split_top_level_commas(drop_idx_m.group(1)):
                    im = re.match(rf"^\s*({PG_QUAL_NAME})(?![a-z0-9_\"])", raw_t, re.I)
                    if im and _norm_name(im.group(1)) not in created_indexes:
                        violations.append(
                            Violation(
                                "M2",
                                path_label,
                                f"`-- vega:online` migration runs blocking `DROP INDEX` on pre-existing index `{_norm_name(im.group(1))}`. Omit `-- vega:online`.",
                            )
                        )

            for pattern, desc in (
                (r"^\s*DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(.+?)(?:\s+(?:CASCADE|RESTRICT)\s*)?$", "DROP TABLE"),
                (r"^\s*TRUNCATE\s+(?:TABLE\s+)?(.+?)(?:\s+(?:RESTART\s+IDENTITY|CONTINUE\s+IDENTITY|CASCADE|RESTRICT).*?)?$", "TRUNCATE"),
            ):
                mm = re.match(pattern, stmt, re.I | re.S)
                if mm:
                    for raw_t in _split_top_level_commas(mm.group(1)):
                        tm = re.match(rf"^\s*(?:ONLY\s+)?({PG_QUAL_NAME})(?![a-z0-9_\"])", raw_t, re.I)
                        if tm:
                            tgt = _norm_name(tm.group(1))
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

            if re.match(r"^\s*(?:CREATE\s+(?:(?:TEMP|TEMPORARY|UNLOGGED)\s+)?TABLE|ALTER\s+TABLE)\b", stmt, re.I):
                for m in re.finditer(rf"\b(?:PARTITION\s+OF|(?:ATTACH|DETACH)\s+PARTITION)\s+({PG_QUAL_NAME})(?![a-z0-9_\"])", stmt, re.I):
                    pt = _norm_name(m.group(1))
                    if pt not in created_tables:
                        violations.append(
                            Violation(
                                "M2",
                                path_label,
                                f"`-- vega:online` migration attaches/partitions pre-existing table `{pt}` (acquires ACCESS EXCLUSIVE lock). Omit `-- vega:online`.",
                            )
                        )
                allowed_refs = created_tables | ({new_tbl} if new_tbl else set())
                for m in re.finditer(rf"\bREFERENCES\s+({PG_QUAL_NAME})(?![a-z0-9_\"])", stmt, re.I):
                    rt = _norm_name(m.group(1))
                    if rt not in allowed_refs:
                        violations.append(
                            Violation(
                                "M2",
                                path_label,
                                f"`-- vega:online` migration adds FK `REFERENCES {rt}` onto pre-existing table `{rt}` (acquires SHARE ROW EXCLUSIVE lock). Use triggers or omit `-- vega:online`.",
                            )
                        )

            if new_tbl is not None:
                created_tables.add(new_tbl)

    # M3: SECURITY DEFINER hygiene (safe SET search_path + REVOKE FROM PUBLIC + explicit GRANT EXECUTE).
    # Note: final effective privileges & search_path are also verified live against PG 18 in test_db_guardrails.py.
    revoked_exact: set[tuple[str, tuple[str, ...]]] = set()
    revoked_bare: set[str] = set()
    granted_exact: dict[tuple[str, tuple[str, ...]], set[str]] = {}
    granted_bare: dict[str, set[str]] = {}
    granted_schemas: dict[str, set[str]] = {}

    def _parse_roles(raw: str) -> set[str]:
        cleaned = re.sub(r"\s+(?:WITH\s+GRANT\s+OPTION|CASCADE|RESTRICT)\s*$", "", raw, flags=re.I).strip()
        return {
            _norm_ident(re.sub(r"^\s*GROUP\s+", "", g, flags=re.I)).lower()
            for g in _split_top_level_commas(cleaned)
            if g.strip()
        }

    for stmt in stmts:
        rev_m = re.match(
            r"^\s*REVOKE\s+(?:ALL(?:\s+PRIVILEGES)?|EXECUTE)\s+ON\s+FUNCTION\s+(.+?)\s+FROM\s+(.+)$",
            stmt,
            re.I | re.S,
        )
        if rev_m and "public" in _parse_roles(rev_m.group(2)):
            for entry in _split_top_level_commas(rev_m.group(1)):
                nm = re.match(rf"^\s*({PG_QUAL_NAME})\s*(\(.*\))?\s*$", entry.strip(), re.I | re.S)
                if not nm:
                    continue
                rname = _norm_name(nm.group(1))
                if nm.group(2) is not None:
                    revoked_exact.add((rname, _normalize_func_arg_types(nm.group(2)[1:-1])))
                else:
                    revoked_bare.add(rname)
            continue

        gr_all = re.match(
            r"^\s*GRANT\s+(?:ALL(?:\s+PRIVILEGES)?|EXECUTE)\s+ON\s+ALL\s+(?:FUNCTIONS|ROUTINES)\s+IN\s+SCHEMA\s+(.+?)\s+TO\s+(.+)$",
            stmt,
            re.I | re.S,
        )
        if gr_all:
            roles = _parse_roles(gr_all.group(2))
            for s in _split_top_level_commas(gr_all.group(1)):
                if s.strip():
                    granted_schemas.setdefault(_norm_ident(s).lower(), set()).update(roles)
            continue

        gr_m = re.match(
            r"^\s*GRANT\s+(?:ALL(?:\s+PRIVILEGES)?|EXECUTE)\s+ON\s+FUNCTION\s+(.+?)\s+TO\s+(.+)$",
            stmt,
            re.I | re.S,
        )
        if gr_m:
            roles = _parse_roles(gr_m.group(2))
            for entry in _split_top_level_commas(gr_m.group(1)):
                nm = re.match(rf"^\s*({PG_QUAL_NAME})\s*(\(.*\))?\s*$", entry.strip(), re.I | re.S)
                if not nm:
                    continue
                gname = _norm_name(nm.group(1))
                if nm.group(2) is not None:
                    granted_exact.setdefault((gname, _normalize_func_arg_types(nm.group(2)[1:-1])), set()).update(roles)
                else:
                    granted_bare.setdefault(gname, set()).update(roles)

    overloads: dict[str, int] = {}
    for stmt in stmts:
        fm = re.match(rf"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+({PG_QUAL_NAME})\s*\(", stmt, re.I)
        if fm:
            k = _norm_name(fm.group(1))
            overloads[k] = overloads.get(k, 0) + 1

    for stmt in stmts:
        fn_m = re.match(rf"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+({PG_QUAL_NAME})\s*\(", stmt, re.I)
        if not fn_m:
            continue
        stmt_outer = re.sub(r"\$([A-Za-z_][A-Za-z0-9_]*|)\$.*?\$\1\$", " ", stmt, flags=re.S)
        stmt_outer = re.sub(r"\bAS\s+'(?:[^']|'')*'(?:\s*,\s*'(?:[^']|'')*')*", " AS ", stmt_outer, flags=re.I | re.S)
        if not re.search(r"\bSECURITY\s+DEFINER\b", stmt_outer, re.I):
            continue
        fn_name = _norm_name(fn_m.group(1))
        fn_schema = fn_name.split(".", 1)[0] if "." in fn_name else ""
        sp_matches = list(
            re.finditer(
                r"\bSET\s+search_path\s*(?:=|\bTO\b)\s*(.+?)(?=\s+(?:AS|SET|RESET|BEGIN|LANGUAGE|IMMUTABLE|STABLE|VOLATILE|STRICT|CALLED|RETURNS|SECURITY|PARALLEL|COST|ROWS|SUPPORT|LEAKPROOF|NOT|WINDOW|EXTERNAL)\b|$)",
                stmt_outer,
                re.I | re.S,
            )
        )
        if not sp_matches or not is_safe_search_path(sp_matches[-1].group(1)):
            violations.append(
                Violation(
                    "M3",
                    path_label,
                    f"SECURITY DEFINER function `{fn_name}` must declare a safe `SET search_path = pg_catalog` (or `pg_catalog, pg_temp` / `''`).",
                )
            )
        paren = _extract_paren_group(stmt_outer, fn_m.end() - 1)
        arg_sig = _normalize_func_arg_types(paren[0]) if paren else ()
        sig_str = ", ".join(arg_sig)
        has_revoke = (fn_name, arg_sig) in revoked_exact or (fn_name in revoked_bare and overloads.get(fn_name, 0) == 1)
        if not has_revoke:
            violations.append(
                Violation(
                    "M3",
                    path_label,
                    f"SECURITY DEFINER function `{fn_name}({sig_str})` must include `REVOKE ALL ON FUNCTION {fn_name}({sig_str}) FROM PUBLIC;`.",
                )
            )
        roles = set(granted_exact.get((fn_name, arg_sig), ())) | set(granted_schemas.get(fn_schema, ()))
        if overloads.get(fn_name, 0) == 1:
            roles |= granted_bare.get(fn_name, set())
        if "public" in roles:
            violations.append(Violation("M3", path_label, f"SECURITY DEFINER function `{fn_name}({sig_str})` must not GRANT EXECUTE to `PUBLIC`."))
        is_trigger = bool(re.search(r"\bRETURNS\s+(?:EVENT_)?TRIGGER\b", stmt_outer, re.I))
        if not is_trigger:
            app_roles = roles - {"public"}
            if not app_roles:
                violations.append(
                    Violation(
                        "M3",
                        path_label,
                        f"SECURITY DEFINER function `{fn_name}({sig_str})` must include `GRANT EXECUTE ON FUNCTION {fn_name}({sig_str}) TO <role>;`.",
                    )
                )
            elif fn_schema == "api" and "vega_read" not in app_roles:
                violations.append(Violation("M3", path_label, f"SECURITY DEFINER API function `{fn_name}({sig_str})` must grant `EXECUTE` to `vega_read`."))

    # M4: No WITH ... AS MATERIALIZED fence inside api.* views (breaks season_id partition pruning).
    for stmt in stmts:
        view_m = re.match(rf"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+({PG_QUAL_NAME})(?![a-z0-9_\"])", stmt, re.I)
        if view_m and _norm_name(view_m.group(1)).startswith("api.") and re.search(r"\bAS\s+MATERIALIZED\b", stmt, re.I):
            violations.append(
                Violation(
                    "M4",
                    path_label,
                    f"View `{_norm_name(view_m.group(1))}` uses `AS MATERIALIZED`, blocking caller `season_id` partition pruning.",
                )
            )

    # M5: Never grant direct SELECT/table/schema access on core.* or ml_shadow.* to vega_read,
    # and enforce ZERO-ODDS / evaluation-table isolation on vega_ml_inference and vega_ml_writer.
    forbidden_ml_tables = frozenset({
        "core.match_odds",
        "core.footballdata_matches",
        "ml_shadow.match_outcomes",
        "ml_shadow.forecast_benchmark_odds",
        "ml_shadow.forecast_benchmark_predictions",
        "ml_shadow.forecast_evaluations",
    })
    revoked_tables_by_role: dict[str, set[str]] = {}
    for stmt in stmts:
        rev_tbl = re.match(r"^\s*REVOKE\s+.+?\s+ON\s+(?:TABLE\s+)?(.+?)\s+FROM\s+(.+)$", stmt, re.I | re.S)
        if not rev_tbl:
            continue
        tgt = rev_tbl.group(1).strip()
        if re.match(r"^(?:FUNCTION|FUNCTIONS|PROCEDURE|PROCEDURES|ROUTINE|ROUTINES|SCHEMA|ALL|TYPE|DOMAIN|SEQUENCE)\b", tgt, re.I):
            continue
        roles = _parse_roles(rev_tbl.group(2))
        names = {_norm_name(t) for t in _split_top_level_commas(tgt) if t.strip()}
        for r in roles:
            revoked_tables_by_role.setdefault(r, set()).update(names)

    for stmt in stmts:
        grant_m = re.match(r"^\s*GRANT\s+(.+?)\s+ON\s+(.+?)\s+TO\s+(.+)$", stmt, re.I | re.S)
        if not grant_m:
            continue
        roles = _parse_roles(grant_m.group(3))
        targets = grant_m.group(2).strip()
        if re.match(r"^(?:FUNCTION|FUNCTIONS|PROCEDURE|PROCEDURES|ROUTINE|ROUTINES|TYPE|DOMAIN)\b", targets, re.I):
            continue
        m_sch = re.match(r"^(?:ALL\s+(?:TABLES|SEQUENCES)\s+IN\s+)?SCHEMA\s+(.+)$", targets, re.I | re.S)
        if "vega_read" in roles:
            if m_sch:
                schemas = {_norm_ident(s).lower() for s in _split_top_level_commas(m_sch.group(1)) if s.strip()}
                bad_schemas = sorted(schemas & {"core", "ml_shadow"})
            else:
                tbls = re.sub(r"^(?:TABLE|SEQUENCE)\s+", "", targets, flags=re.I)
                bad_schemas = sorted({
                    _norm_name(t).split(".", 1)[0]
                    for t in _split_top_level_commas(tbls)
                    if _norm_name(t).startswith(("core.", "ml_shadow."))
                })
            if bad_schemas:
                violations.append(
                    Violation(
                        "M5",
                        path_label,
                        f"Direct GRANT on `{'/'.join(bad_schemas)}.*` to `vega_read` violates split-role isolation; expose an `api.*` view or `SECURITY DEFINER` function instead.",
                    )
                )
        for ml_role in sorted(roles & {"vega_ml_inference", "vega_ml_writer"}):
            revoked = revoked_tables_by_role.get(ml_role, set())
            if m_sch:
                is_all_tables = bool(re.match(r"^ALL\s+TABLES\s+IN\s+SCHEMA\b", targets, re.I))
                schemas = {_norm_ident(s).lower() for s in _split_top_level_commas(m_sch.group(1)) if s.strip()}
                if is_all_tables and "core" in schemas and not {"core.match_odds", "core.footballdata_matches"} <= revoked:
                    violations.append(
                        Violation(
                            "M5",
                            path_label,
                            f"Bulk GRANT on `core` tables to `{ml_role}` must revoke `core.match_odds` and `core.footballdata_matches` (ZERO-ODDS).",
                        )
                    )
                if is_all_tables and "ml_shadow" in schemas:
                    violations.append(
                        Violation(
                            "M5",
                            path_label,
                            f"Bulk GRANT on ALL TABLES IN SCHEMA `ml_shadow` to `{ml_role}` risks exposing evaluation/benchmark tables; grant explicitly per table.",
                        )
                    )
            else:
                tbls = re.sub(r"^(?:TABLE|SEQUENCE)\s+", "", targets, flags=re.I)
                bad_tbls = sorted({
                    _norm_name(t)
                    for t in _split_top_level_commas(tbls)
                    if _norm_name(t) in forbidden_ml_tables and _norm_name(t) not in revoked
                })
                if bad_tbls:
                    violations.append(
                        Violation(
                            "M5",
                            path_label,
                            f"Direct GRANT on forbidden odds/evaluation table(s) `{', '.join(bad_tbls)}` to `{ml_role}` violates ZERO-ODDS / evaluator isolation.",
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
            if m and int(m.group(1)) >= min_num:
                violations.extend(check_migration_text(f"{rel_dir}/{path.name}", path.read_text()))
    return violations


# ---------------------------------------------------------------------------
# Layer 2: Worker / Calculator / Models / Store hot paths (W1..W6)
# ---------------------------------------------------------------------------


def _has_conflict_update_distinct_guard(scope: str) -> bool:
    """True iff an ON CONFLICT ... DO UPDATE SET scope has a top-level WHERE with IS DISTINCT FROM."""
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
    return bool(re.search(r"\bIS\s+DISTINCT\s+FROM\b|_distinct_guard\s*\(", tail[where_idx + 5 :], re.I))


def _has_col_predicate(tail: str, col: str, alias: str | None) -> bool:
    if re.search(rf"\bUSING\s*\([^)]*\b{col}\b", tail, re.I):
        return True
    if alias:
        ref = rf"{re.escape(alias)}\.{col}"
        return bool(
            re.search(
                rf"(?:\b{ref}\s*(?:=|>=|<=|>|<|\bIN\b|\bBETWEEN\b|\bIS\s+NOT\s+DISTINCT\s+FROM\b)"
                rf"|(?:=|>=|<=|>|<|\bIS\s+NOT\s+DISTINCT\s+FROM\b)\s*{ref}\b)",
                tail,
                re.I,
            )
        )
    clause_m = re.search(r"\b(?:WHERE|ON)\b(.*)$", tail, re.I | re.S)
    if not clause_m:
        return False
    return bool(
        re.search(
            rf"(?:\b(?:[a-z_][a-z0-9_]*\.)?{col}\s*(?:=|>=|<=|>|<|\bIN\b|\bBETWEEN\b|\bIS\s+NOT\s+DISTINCT\s+FROM\b)"
            rf"|(?:=|>=|<=|>|<|\bIS\s+NOT\s+DISTINCT\s+FROM\b)\s*(?:[a-z_][a-z0-9_]*\.)?{col}\b)",
            clause_m.group(1),
            re.I,
        )
    )


def check_calc_sql_text(path_label: str, source: str) -> list[Violation]:
    violations: list[Violation] = []
    tree = ast.parse(source)
    for lit in _extract_python_sql_literals(tree):
        clean = strip_sql_comments(lit)
        # W1: No unscoped cross-season agg.* view joins inside calculator / preview_insights.
        for bad_view in UNSCOPED_AGG_VIEWS:
            if re.search(rf"\b(?:FROM|JOIN)\s+{re.escape(bad_view)}\b", clean, re.I):
                violations.append(
                    Violation(
                        "W1",
                        path_label,
                        f"Query joins unscoped cross-season view `{bad_view}`. Scope to `picked_matches` instead.",
                    )
                )

        scopes = [sc for s in split_sql_statements(clean) for sc in _split_sql_scopes(s)]
        for scope in scopes:
            # W2: Every INSERT INTO agg.* or ml_shadow.* ... ON CONFLICT ... DO UPDATE SET must guard in its WHERE clause.
            if re.search(r"\bINSERT\s+INTO\s+(?:agg|ml_shadow)\.[a-z_][a-z0-9_]*\b", scope, re.I) and re.search(
                r"\bON\s+CONFLICT\b.*\bDO\s+UPDATE\s+SET\b", scope, re.I | re.S
            ):
                if not _has_conflict_update_distinct_guard(scope):
                    violations.append(
                        Violation(
                            "W2",
                            path_label,
                            "Upsert `INSERT INTO agg.*|ml_shadow.* ... ON CONFLICT DO UPDATE SET` is missing a `WHERE ... IS DISTINCT FROM` no-op guard.",
                        )
                    )
            # W5: core.opta_lineup_details probes must gate on `match_source = 'opta'` (or `source = 'opta'`).
            if re.search(r"\b(?:FROM|JOIN)\s+core\.opta_lineup_details\b", scope, re.I):
                if not re.search(
                    r"(?:\b(?:[a-z_][a-z0-9_]*\.)?(?:match_source|source)\s*=\s*'opta'|'opta'\s*=\s*(?:[a-z_][a-z0-9_]*\.)?(?:match_source|source)\b)",
                    scope,
                    re.I,
                ):
                    violations.append(
                        Violation(
                            "W5",
                            path_label,
                            "Query probes `core.opta_lineup_details` without a `match_source = 'opta'` provider gate.",
                        )
                    )
            # W3 & scoped W1: inspect each UNION/INTERSECT/EXCEPT branch independently for partition pruning.
            for branch in re.split(r"\b(?:UNION|INTERSECT|EXCEPT)(?:\s+(?:ALL|DISTINCT))?\b", scope, flags=re.I):
                for m_part in PARTITIONED_CORE_RE.finditer(branch):
                    tbl = m_part.group(1)
                    raw_alias = m_part.group(2)
                    alias = raw_alias if raw_alias and raw_alias.lower() not in SQL_CLAUSE_KEYWORDS else None
                    tail = branch[m_part.end() if alias else m_part.end(1) :]
                    if not _has_col_predicate(tail, "season_id", alias):
                        violations.append(
                            Violation(
                                "W3",
                                path_label,
                                f"Query reads partitioned table `core.{tbl}` without a constraining `season_id` predicate.",
                            )
                        )
                for m_agg in SCOPED_AGG_VIEWS_RE.finditer(branch):
                    vname = m_agg.group(1)
                    raw_alias = m_agg.group(2)
                    alias = raw_alias if raw_alias and raw_alias.lower() not in SQL_CLAUSE_KEYWORDS else None
                    tail = branch[m_agg.end() if alias else m_agg.end(1) :]
                    for col in ("season_id", "match_id"):
                        if not _has_col_predicate(tail, col, alias):
                            violations.append(
                                Violation(
                                    "W1",
                                    path_label,
                                    f"Query reads `agg.{vname}` without a constraining `{col}` predicate.",
                                )
                            )
    return violations


def check_probable_source(path_label: str, source: str) -> list[Violation]:
    violations: list[Violation] = []
    fn = _find_function_node(ast.parse(source), "_refresh_watermarks")
    if fn is None:
        return violations
    for lit in _extract_python_sql_literals(fn):
        if re.search(r"\bGROUP\s+BY\b", strip_sql_comments(lit), re.I):
            violations.append(
                Violation(
                    "W4",
                    path_label,
                    "`_refresh_watermarks()` must not use `GROUP BY` (spills temp blocks on 180k+ groups); use streaming scalar aggregates.",
                )
            )
    return violations


def check_models_source(path_label: str, source: str) -> list[Violation]:
    violations: list[Violation] = []
    tree = ast.parse(source)
    fn_idx = _find_function_node(tree, "refresh_player_index")
    if fn_idx is not None:
        lits = [strip_sql_comments(lit) for lit in _extract_python_sql_literals(fn_idx)]
        if re.search(r"\bFROM\s+agg\.player_percentiles\b[^;]*\bGROUP\s+BY\b", "\n".join(lits), re.I | re.S):
            violations.append(
                Violation(
                    "W5",
                    path_label,
                    "`refresh_player_index()` must not run a full-season `GROUP BY` scan over `agg.player_percentiles`.",
                )
            )
        for clean in lits:
            for sc in (sc for s in split_sql_statements(clean) for sc in _split_sql_scopes(s)):
                if re.search(r"\bON\s+CONFLICT\b.*\bDO\s+UPDATE\s+SET\b", sc, re.I | re.S) and not _has_conflict_update_distinct_guard(sc):
                    violations.append(
                        Violation(
                            "W2",
                            path_label,
                            "`refresh_player_index()` upsert must include a `WHERE ... IS DISTINCT FROM` no-op guard.",
                        )
                    )
    fn_proc = _find_function_node(tree, "process_cohorts")
    if fn_proc is not None:
        proc_src = ast.unparse(fn_proc)
        if "refresh_player_index" in proc_src and not re.search(r"""!=\s*['"]team['"]|==\s*['"]player['"]""", proc_src):
            violations.append(
                Violation(
                    "W5",
                    path_label,
                    "`process_cohorts()` must exclude `team` cohorts (e.g. `c.get('entity') != 'team'`) before calling `refresh_player_index()`.",
                )
            )
    return violations


def check_store_source(path_label: str, source: str) -> list[Violation]:
    violations: list[Violation] = []
    fn = _find_function_node(ast.parse(source), "_save_matches_once")
    if fn is None:
        return violations

    safe_statuses = frozenset({"finished", "awarded"})
    safe_flags = frozenset({"moved", "linked_opta_match"})

    def _is_safe_guard(expr: ast.expr) -> bool:
        if isinstance(expr, ast.Name):
            return expr.id in safe_flags
        if isinstance(expr, ast.BoolOp):
            if isinstance(expr.op, ast.Or):
                return bool(expr.values) and all(_is_safe_guard(v) for v in expr.values)
            if isinstance(expr.op, ast.And):
                return any(_is_safe_guard(v) for v in expr.values)
        if isinstance(expr, ast.Compare) and len(expr.ops) == 1 and len(expr.comparators) == 1:
            op, left, right = expr.ops[0], expr.left, expr.comparators[0]
            if isinstance(op, ast.In) and isinstance(right, (ast.Tuple, ast.List, ast.Set)):
                vals = [e.value for e in right.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                return bool(vals) and len(vals) == len(right.elts) and set(vals).issubset(safe_statuses)
            if isinstance(op, ast.Eq):
                return (isinstance(right, ast.Constant) and right.value in safe_statuses) or (
                    isinstance(left, ast.Constant) and left.value in safe_statuses
                )
        return False

    def _walk(node: ast.AST, guards: tuple[ast.expr, ...] = ()) -> None:
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_dirty"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "self"
        ):
            if not any(_is_safe_guard(g) for g in guards):
                desc = " and ".join(ast.unparse(g) for g in guards) if guards else "<none>"
                violations.append(
                    Violation(
                        "W6",
                        path_label,
                        f"`Store._save_matches_once()` calls `self._dirty(...)` under weak guard `{desc}`; gate on moved/linked_opta_match/finished/awarded.",
                    )
                )
            return
        if isinstance(node, ast.If):
            for child in node.body:
                _walk(child, (*guards, node.test))
            for child in node.orelse:
                _walk(child, guards)
            return
        for child in ast.iter_child_nodes(node):
            _walk(child, guards)

    _walk(fn)
    return violations


# Frozen pre-existing per-file/per-rule legacy debt on main (never add new modules or W1 here).
LEGACY_WORKER_SQL_ALLOWLIST: dict[str, frozenset[str]] = {
    "backend/vega/actions.py": frozenset({"W2"}),
    "backend/vega/api_schema.py": frozenset({"W3"}),
    "backend/vega/archive_attestations.py": frozenset({"W3"}),
    "backend/vega/archives.py": frozenset({"W3"}),
    "backend/vega/arrival_grades.py": frozenset({"W2", "W5"}),
    "backend/vega/breakout.py": frozenset({"W2"}),
    "backend/vega/forecast.py": frozenset({"W2"}),
    "backend/vega/inplay.py": frozenset({"W3"}),
    "backend/vega/lineup.py": frozenset({"W2"}),
    "backend/vega/models.py": frozenset({"W2"}),
    "backend/vega/panna/identity_cli.py": frozenset({"W3"}),
    "backend/vega/panna/ingest.py": frozenset({"W3", "W5"}),
    "backend/vega/panna/ownership.py": frozenset({"W3", "W5"}),
    "backend/vega/panna/reconcile.py": frozenset({"W3", "W5"}),
    "backend/vega/panna/reep.py": frozenset({"W3", "W5"}),
    "backend/vega/panna/repair_outfield_and_uefa.py": frozenset({"W3", "W5"}),
    "backend/vega/power.py": frozenset({"W2", "W5"}),
    "backend/vega/probable.py": frozenset({"W5"}),
    "backend/vega/scope.py": frozenset({"W3"}),
    "backend/vega/sources/international_goals.py": frozenset({"W3"}),
    "backend/vega/sources/wikidata.py": frozenset({"W3"}),
    "backend/vega/transfermarkt.py": frozenset({"W3"}),
    "backend/vega/worker.py": frozenset({"W3"}),
    "backend/vega/xg.py": frozenset({"W3"}),
}


def check_worker_files(root: Path = ROOT) -> list[Violation]:
    violations: list[Violation] = []
    vega_dir = root / "backend/vega"
    if vega_dir.is_dir():
        for p in sorted(vega_dir.rglob("*.py")):
            rel = p.relative_to(root).as_posix()
            exempt = LEGACY_WORKER_SQL_ALLOWLIST.get(rel, frozenset())
            for v in check_calc_sql_text(rel, p.read_text()):
                if v.rule not in exempt:
                    violations.append(v)
    for rel, checker in (
        ("backend/vega/probable.py", check_probable_source),
        ("backend/vega/models.py", check_models_source),
        ("backend/vega/store.py", check_store_source),
    ):
        p = root / rel
        if p.is_file():
            violations.extend(checker(rel, p.read_text()))
    return violations


# ---------------------------------------------------------------------------
# Layer 3: Read API hot paths (A1..A3)
# ---------------------------------------------------------------------------


def _extract_js_function_body(clean_js: str, fn_name: str) -> str | None:
    m = re.search(rf"\bfunction\s+{re.escape(fn_name)}\s*\(", clean_js)
    if not m:
        return None
    paren = _extract_paren_group(clean_js, m.end() - 1)
    if paren is None:
        return None
    brace_start = clean_js.find("{", paren[1] + 1)
    if brace_start == -1:
        return None
    depth, i, n = 0, brace_start, len(clean_js)
    while i < n:
        ch = clean_js[i]
        if ch in ("'", '"', "`"):
            q = ch
            i += 1
            while i < n:
                if clean_js[i] == "\\":
                    i += 2
                    continue
                if clean_js[i] == q:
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
    m_ex = re.search(r"\bEXISTS\s*\(\s*SELECT\s+1\s+FROM\s+api\.(match_shots|match_actions)\b", clean, re.I)
    if m_ex:
        violations.append(
            Violation(
                "A1",
                path_label,
                f"Bare `EXISTS(SELECT 1 FROM api.{m_ex.group(1)} ...)` can decorrelate into a full-partition scan; use `LEFT JOIN LATERAL (... LIMIT 1) ... ON true`.",
            )
        )

    # A2: Strict split-role boundary — Read API must only query api.*, never core.*, agg.*, or ml_shadow.* directly.
    m_raw = re.search(r"\b(?:FROM|JOIN)\s+(core|agg|ml_shadow)\.[a-z_][a-z0-9_]*\b", clean, re.I)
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
                            f"`homeVersion()` is missing `{token}` (required for partition pruning and zero redundant `resolveEditions` calls).",
                        )
                    )
    return violations


def check_api_files(root: Path = ROOT) -> list[Violation]:
    violations: list[Violation] = []
    api_src = root / "backend/api/src"
    if not api_src.is_dir():
        return violations
    for path in sorted(api_src.rglob("*.mjs")):
        violations.extend(check_api_route_source(path.relative_to(root).as_posix(), path.read_text()))
    return violations


def run_all(root: Path = ROOT) -> list[Violation]:
    return [*check_migrations(root), *check_worker_files(root), *check_api_files(root)]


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
