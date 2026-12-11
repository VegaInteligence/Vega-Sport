#!/usr/bin/env python3
"""Static, structural, and timing audit of Vega-Sport test suites to identify low-value tests.

Usage:
    python3 backend/ci/test_value_audit.py [--json out.json] [--top 60] [--suite site|api|account|python|panna|deploy|e2e|all]

Scores every test file (and Python/JS test case counts) across concrete low-signal indicators:
  - SRC_GREP        : reads production source files as text and asserts regex/substring patterns
  - PURE_SRC_GREP   : reads source text with zero production code imports/execution
  - CSS_STYLE_LOCK  : reads .css files or asserts exact CSS rules/tokens/pixel values
  - DOC_COPY_LOCK   : reads .md docs or asserts prose wording / UI copy snapshots
  - PR_ARCHAEOLOGY  : ticket/PR/audit/lot/phase/codex/hotfix/round-numbered file or test names
  - RETIRED_CUTOVER : guards already-completed migrations/cutovers/removals (v10, retired, removal)
  - HEAVY_RUNTIME   : high CI runtime in backend/ci/durations.json
  - UNWIRED_E2E     : script under tests/e2e/ not executed by CI
  - PROTECTED       : explicitly referenced by CI workflow, AGENTS.md guardrails, seed.py, or core security/math
"""

from __future__ import annotations

import argparse
import ast
import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DURATIONS_PATH = ROOT / "backend/ci/durations.json"

DEPLOY_MODULES = frozenset({"test_deploy_flow", "test_account_deploy", "test_deploy_grants", "test_panna_deploy"})
PANNA_NON_E2E = frozenset({"test_panna_deploy", "test_panna_infra", "test_panna_fargate_infra"})

# Files explicitly required by .github/workflows/ci.yml, AGENTS.md, or backend/api/test/seed.py
PROTECTED_FILES = frozenset({
    "backend/tests/test_ci_zones.py",
    "backend/tests/test_db_guardrails.py",
    "backend/tests/test_deploy_state.py",
    "backend/tests/test_deploy_grants.py",
    "backend/tests/test_open_matchday.py",
    "backend/api/test/route-neutrality.test.mjs",
    "backend/api/test/gh374-home-scale.test.mjs",
    "backend/api/test/public-cold-reads.test.mjs",
    "backend/api/test/smoke-public-reads.test.mjs",
    "backend/account/test/schema.test.mjs",
    "tests/security-headers.test.mjs",
    "tests/proxy_redirect.test.mjs",
    "tests/api-edge-key.test.mjs",
})

# Regexes
JS_TEST_RE = re.compile(r"""^\s*(?:await\s+)?(?:test|it)\s*\(\s*(['"`])(.+?)\1""", re.M)
JS_IMPORT_RE = re.compile(r"""(?:import|export)\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]|import\(\s*['"]([^'"]+)['"]\s*\)""")
JS_READ_RE = re.compile(r"""\b(?:readFileSync|readFile|readdirSync|readdir)\s*\(""")
JS_SRC_ASSERT_RE = re.compile(
    r"""assert\.(?:match|doesNotMatch)\s*\(|"""
    r"""\.includes\s*\(|"""
    r"""\.indexOf\s*\(|"""
    r"""(?:src|source|code|css|html|text|content|body|script|file|route|view|component)\s*\.\s*(?:match|includes|search|test)\s*\(""",
    re.I,
)
PY_READ_RE = re.compile(r"""\.read_text\s*\(|\bopen\s*\(""")
PY_SRC_ASSERT_RE = re.compile(r"""assert(?:In|NotIn|Regex|NotRegex)\s*\(""")

TICKET_NAME_RE = re.compile(
    r"""(?:^|[/_.-])(?:gh\d+|vi[-_]?\d+|pn\d+|p0|p1|codex|audit|lot\d+|lots[-_]|phase\d+[a-z]?|wave\d+|v10|vague\d+|hotfix|residuals?|tricky[-_]closure|r\d+[-_](?:final|p\d)|followup)""",
    re.I,
)
RETIRED_RE = re.compile(
    r"""(?:v10[-_]cutover|retired|cutover|provider[-_]profile[-_]removal)""",
    re.I,
)
CSS_RE = re.compile(r"""\.css\b|styles\.css|globals\.css|var\(--|@media|grid-template|font-size|padding:|margin:""")
DOC_RE = re.compile(r"""\.md\b|README\.md|WORKLOG\.md""")
JS_COMMENT_RE = re.compile(r"""/\*.*?\*/|(?<![:\\"'])//[^\n]*""", re.S)
BROWSER_EXEC_RE = re.compile(r"""playwright|chromium\.launch|\bpage\.goto\b|\bnewContext\b""")
RENDER_RE = re.compile(r"""renderToStaticMarkup|renderToString|createElement|jsx|react-dom/server""")
DB_RE = re.compile(r"""psycopg|VEGA_V2_[A-Z0-9_]+_DSN|startApi|createApiContext|seed\.py|openDb|withDb|context\.mjs""")
MOCK_RE = re.compile(r"""\b(?:mock|stub|fake|spy|monkeypatch|patch\(|MagicMock|SimpleNamespace)\b""", re.I)
CFN_POLICY_RE = re.compile(r"""yaml\.safe_load|infra/aws/[a-z0-9_-]+\.ya?ml""", re.I)
PURE_VM_SVC_RE = re.compile(r"""(?:transformSync|@babel/core|render-component\.mjs|vm\.runInNewContext|vm\.createContext)""")
JSON_FIXTURE_ONLY_RE = re.compile(r"""JSON\.parse\s*\(\s*(?:fs\.)?readFileSync""")


def strip_comments(text: str, is_python: bool) -> str:
    """Return executable code with comments (and Python docstrings) stripped."""
    if not is_python:
        return JS_COMMENT_RE.sub("", text)
    lines = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        lines.append(line.split(" #", 1)[0])
    code = "\n".join(lines)
    try:
        tree = ast.parse(text)
        doc_lines: set[int] = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                start = getattr(node.body[0], "lineno", 0)
                end = getattr(node.body[0], "end_lineno", start)
                doc_lines.update(range(start, end + 1))
        if doc_lines:
            code = "\n".join(
                line for idx, line in enumerate(text.splitlines(), 1)
                if idx not in doc_lines and not line.lstrip().startswith("#")
            )
    except SyntaxError:
        pass
    return code


@dataclass
class FileAudit:
    path: str
    suite: str
    lines: int
    test_count: int
    ci_seconds: float
    imports_prod: bool
    uses_db: bool
    uses_render: bool
    read_calls: int
    src_assert_hits: int
    mock_hits: int
    ticket_test_count: int
    tags: list[str] = field(default_factory=list)
    low_value_score: int = 0
    sample_tests: list[str] = field(default_factory=list)
    imported_modules: list[str] = field(default_factory=list)


def load_durations() -> tuple[dict[str, float], dict[str, float]]:
    raw = json.loads(DURATIONS_PATH.read_text()) if DURATIONS_PATH.exists() else {}
    by_mod: dict[str, float] = defaultdict(float)
    for k, v in raw.items():
        if k.startswith("api/"):
            by_mod[f"backend/api/test/{k[4:]}"] += float(v)
        else:
            mod = k.split(".", 1)[0]
            by_mod[f"backend/tests/{mod}.py"] += float(v)
    return raw, by_mod


def classify_python_suite(stem: str) -> str:
    if stem in DEPLOY_MODULES:
        return "deploy"
    if stem not in PANNA_NON_E2E and stem.startswith(("test_panna", "test_reep")):
        return "panna"
    return "python"


def analyze_python(path: Path, rel: str, ci_seconds: float) -> FileAudit:
    text = path.read_text(errors="ignore")
    lines = text.count("\n") + 1
    suite = classify_python_suite(path.stem)
    test_names: list[str] = []
    prod_imports: list[str] = []
    try:
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                test_names.append(node.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith(("vega", "panna", "infra", "changed_suites", "db_guardrails", "main_base", "python_suites", "api_suites", "test_databases", "durations")):
                        prod_imports.append(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith(("vega", "panna", "infra", "changed_suites", "db_guardrails", "main_base", "python_suites", "api_suites", "test_databases", "durations")):
                    prod_imports.append(node.module)
    except SyntaxError:
        test_names = re.findall(r"^\s*def (test_\w+)", text, re.M)

    read_calls = len(PY_READ_RE.findall(text))
    src_assert_hits = len(PY_SRC_ASSERT_RE.findall(text)) if read_calls > 0 else 0
    uses_db = bool(DB_RE.search(text))
    mock_hits = len(MOCK_RE.findall(text))
    ticket_test_count = sum(1 for t in test_names if TICKET_NAME_RE.search(t))
    imports_prod = bool(prod_imports) or "subprocess" in text

    tags, score = score_file(
        rel=rel,
        suite=suite,
        text=text,
        lines=lines,
        test_count=len(test_names),
        ci_seconds=ci_seconds,
        imports_prod=imports_prod,
        uses_db=uses_db,
        uses_render=False,
        read_calls=read_calls,
        src_assert_hits=src_assert_hits,
        mock_hits=mock_hits,
        ticket_test_count=ticket_test_count,
    )
    return FileAudit(
        path=rel,
        suite=suite,
        lines=lines,
        test_count=len(test_names),
        ci_seconds=round(ci_seconds, 1),
        imports_prod=imports_prod,
        uses_db=uses_db,
        uses_render=False,
        read_calls=read_calls,
        src_assert_hits=src_assert_hits,
        mock_hits=mock_hits,
        ticket_test_count=ticket_test_count,
        tags=tags,
        low_value_score=score,
        sample_tests=test_names[:5],
        imported_modules=sorted(set(prod_imports))[:10],
    )


def analyze_js(path: Path, rel: str, suite: str, ci_seconds: float) -> FileAudit:
    text = path.read_text(errors="ignore")
    lines = text.count("\n") + 1
    test_names = [m.group(2) for m in JS_TEST_RE.finditer(text)]
    imports = [m.group(1) or m.group(2) for m in JS_IMPORT_RE.finditer(text)]
    prod_imports = [
        i for i in imports
        if not i.startswith("node:")
        and not i.startswith("./support")
        and not i.startswith("../support")
        and i not in ("react", "react-dom/server", "react/jsx-runtime", "playwright", "pg")
        and not i.endswith("/context.mjs")
        and i != "./context.mjs"
        and i != "./helpers.mjs"
    ]
    read_calls = len(JS_READ_RE.findall(text))
    src_assert_hits = len(JS_SRC_ASSERT_RE.findall(text)) if read_calls > 0 else 0
    uses_db = bool(DB_RE.search(text))
    uses_render = bool(RENDER_RE.search(text))
    mock_hits = len(MOCK_RE.findall(text))
    ticket_test_count = sum(1 for t in test_names if TICKET_NAME_RE.search(t))
    imports_prod = bool(prod_imports) or uses_db

    tags, score = score_file(
        rel=rel,
        suite=suite,
        text=text,
        lines=lines,
        test_count=len(test_names),
        ci_seconds=ci_seconds,
        imports_prod=imports_prod,
        uses_db=uses_db,
        uses_render=uses_render,
        read_calls=read_calls,
        src_assert_hits=src_assert_hits,
        mock_hits=mock_hits,
        ticket_test_count=ticket_test_count,
    )
    return FileAudit(
        path=rel,
        suite=suite,
        lines=lines,
        test_count=len(test_names),
        ci_seconds=round(ci_seconds, 1),
        imports_prod=imports_prod,
        uses_db=uses_db,
        uses_render=uses_render,
        read_calls=read_calls,
        src_assert_hits=src_assert_hits,
        mock_hits=mock_hits,
        ticket_test_count=ticket_test_count,
        tags=tags,
        low_value_score=score,
        sample_tests=test_names[:5],
        imported_modules=sorted(set(prod_imports))[:10],
    )


def score_file(
    *,
    rel: str,
    suite: str,
    text: str,
    lines: int,
    test_count: int,
    ci_seconds: float,
    imports_prod: bool,
    uses_db: bool,
    uses_render: bool,
    read_calls: int,
    src_assert_hits: int,
    mock_hits: int,
    ticket_test_count: int,
) -> tuple[list[str], int]:
    tags: list[str] = []
    score = 0
    name = Path(rel).name

    if rel in PROTECTED_FILES:
        tags.append("PROTECTED")
        return tags, -100

    is_python = rel.endswith(".py")
    code_only = strip_comments(text, is_python)

    if suite == "e2e":
        tags.append("UNWIRED_E2E")
        score += 35

    is_cfn_policy = bool(CFN_POLICY_RE.search(code_only)) and suite == "python"
    is_json_fixture_only = read_calls > 0 and read_calls == len(JSON_FIXTURE_ONLY_RE.findall(code_only))
    executes_vm_or_render = bool(PURE_VM_SVC_RE.search(code_only)) or uses_render
    executes_browser = suite == "e2e" or bool(BROWSER_EXEC_RE.search(code_only))

    if is_cfn_policy:
        tags.append("CFN_INFRA_POLICY")
    elif (
        read_calls > 0
        and src_assert_hits > 0
        and not imports_prod
        and not uses_db
        and not is_json_fixture_only
        and not executes_vm_or_render
        and not executes_browser
    ):
        tags.append("PURE_SRC_GREP")
        score += 55
    elif read_calls > 0 and src_assert_hits >= 3 and not is_json_fixture_only and not executes_browser:
        tags.append("SRC_GREP")
        score += 25

    if CSS_RE.search(code_only) and read_calls > 0 and not executes_browser:
        tags.append("CSS_STYLE_LOCK")
        score += 25

    if DOC_RE.search(code_only) and read_calls > 0 and not executes_browser:
        tags.append("DOC_COPY_LOCK")
        score += 20

    if TICKET_NAME_RE.search(name):
        tags.append("PR_ARCHAEOLOGY_FILE")
        score += 30
    elif test_count > 0 and ticket_test_count / max(test_count, 1) >= 0.5:
        tags.append("PR_ARCHAEOLOGY_TESTS")
        score += 20

    if RETIRED_RE.search(name):
        tags.append("RETIRED_CUTOVER")
        score += 35

    if ci_seconds >= 20.0:
        tags.append("HEAVY_RUNTIME")
        score += 15
    elif ci_seconds >= 8.0:
        tags.append("SLOW_RUNTIME")
        score += 5

    if re.search(r"render\.test\.mjs$", name):
        tags.append("RENDER_SNAPSHOT_STYLE")
        score += 10

    if re.search(r"(?:perf-|speed|optimis|wave2|lot\d)", name, re.I) and not uses_db:
        tags.append("STATIC_PERF_CHECK")
        score += 20

    if mock_hits >= 10 and not uses_db and read_calls == 0:
        tags.append("HEAVY_MOCKING")
        score += 10

    return tags, score


def collect_all() -> list[FileAudit]:
    _, by_mod = load_durations()
    audits: list[FileAudit] = []

    for p in sorted((ROOT / "tests").glob("*.test.mjs")):
        rel = p.relative_to(ROOT).as_posix()
        audits.append(analyze_js(p, rel, "site", 0.0))

    if (ROOT / "tests/e2e").exists():
        # Discover standalone browser workflow entrypoints (*.e2e.mjs) separately from support/stand-in helpers.
        for p in sorted((ROOT / "tests/e2e").rglob("*.e2e.mjs")):
            rel = p.relative_to(ROOT).as_posix()
            audits.append(analyze_js(p, rel, "e2e", 0.0))

    for p in sorted((ROOT / "backend/api/test").glob("*.test.mjs")):
        rel = p.relative_to(ROOT).as_posix()
        audits.append(analyze_js(p, rel, "api", by_mod.get(rel, 0.0)))

    for p in sorted((ROOT / "backend/account/test").glob("*.test.mjs")):
        rel = p.relative_to(ROOT).as_posix()
        audits.append(analyze_js(p, rel, "account", 0.0))

    for p in sorted((ROOT / "backend/tests").glob("test_*.py")):
        rel = p.relative_to(ROOT).as_posix()
        audits.append(analyze_python(p, rel, by_mod.get(rel, 0.0)))

    return audits


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit Vega-Sport test suites for low-value tests.")
    parser.add_argument("--suite", default="all", choices=["all", "site", "api", "account", "python", "panna", "deploy", "e2e"])
    parser.add_argument("--top", type=int, default=40, help="Show top N highest low-value-score files")
    parser.add_argument("--json", dest="json_out", help="Write full audit JSON to path")
    args = parser.parse_args()

    audits = collect_all()
    if args.suite != "all":
        audits = [a for a in audits if a.suite == args.suite]

    if args.json_out:
        Path(args.json_out).write_text(json.dumps([asdict(a) for a in audits], indent=2))

    # Summary by suite
    by_suite = defaultdict(list)
    tag_counts = Counter()
    for a in audits:
        by_suite[a.suite].append(a)
        for t in a.tags:
            tag_counts[t] += 1

    print("=== Suite Summary ===")
    print(f"{'Suite':10s} {'Files':>6s} {'Tests':>6s} {'Lines':>8s} {'CI_sec':>8s} {'Score>=40':>10s} {'Score>=25':>10s}")
    for s in ("site", "api", "account", "python", "panna", "deploy", "e2e"):
        items = by_suite.get(s, [])
        if not items:
            continue
        hi = sum(1 for a in items if a.low_value_score >= 40)
        med = sum(1 for a in items if a.low_value_score >= 25)
        tests_col = f"{len(items):>5d}w" if s == "e2e" else f"{sum(a.test_count for a in items):6d}"
        print(
            f"{s:10s} {len(items):6d} {tests_col} "
            f"{sum(a.lines for a in items):8d} {sum(a.ci_seconds for a in items):8.1f} "
            f"{hi:10d} {med:10d}"
        )

    print("\n=== Indicator Tag Counts ===")
    for tag, cnt in tag_counts.most_common():
        print(f"  {tag:24s}: {cnt:4d}")

    print(f"\n=== Top {args.top} Highest Low-Value Score Files ===")
    ranked = sorted(audits, key=lambda a: (-a.low_value_score, -a.ci_seconds, -a.lines))
    for a in ranked[: args.top]:
        t_label = " e2e" if a.suite == "e2e" else f"{a.test_count:3d}t"
        print(
            f"  score={a.low_value_score:3d} | {a.suite:7s} | {a.ci_seconds:6.1f}s | "
            f"{t_label} {a.lines:4d}L | {a.path} | {','.join(a.tags)}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
