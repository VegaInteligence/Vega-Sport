"""Which CI jobs a change needs: the zones its files touch (ci.yml, job « Changed zones »).

Reads the changed paths on stdin (one per line, or NUL-separated with -z: `git diff --name-only --no-renames -z`)
and prints GitHub outputs (KEY=value lines) for $GITHUB_OUTPUT:

  suites=["python","panna","deploy","api"]  the suites the change needs, [] when none
  parts=["python-1",...]                    the matrix of the « Suites » job (PARTS), [] when none
  site=true|false                           the site's tests and build
  infra=true|false                          the stacks' templates and the Deploy state CLI
  image=true|false                          the worker image
  package=true|false                        the read API package

  git diff --name-only --no-renames -z origin/main HEAD | python backend/ci/changed_suites.py -z
  python backend/ci/changed_suites.py --full     # everything (manual run, force-push, unknown change)

Pull requests, branch pushes, and non-forced pushes to main (diffed against the newest verified-green main ancestor
via backend/ci/main_base.py) run only what their changed files can break; workflow_dispatch, forced pushes, and any
missing/unverified base run everything. A path's zones are, together:
- the zones of its folder (ZONES);
- for dashboard/ files, exact backend consumer zones derived dynamically from backend/Dockerfile.dockerignore and
  direct/transitive JS/JSON imports from backend/ and infra/aws/ (shared_dashboard_zones());
- the zones whose tests name it (named_by(), with bare filenames scoped so they never leak across docs/ or opposite
  frontend/backend trees).
Notes (*.md, docs/) need only the zones whose tests name them. Any other path no rule knows, the CI code itself
(ci.yml, backend/ci/*.py) or an empty list runs everything.
"""

import ast
from functools import lru_cache
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]

# The Deploy's end-to-end and template suites (test_deploy_flow.py plays the real deploy.sh with BuildKit and the
# real migrations). They run in their own matrix entries, beside the other suites.
DEPLOY_MODULES = ("test_deploy_flow", "test_account_deploy", "test_deploy_grants", "test_panna_deploy")

# Fast non-E2E modules whose name begins with test_panna* stay in deploy/python rather than the heavy panna suite.
PANNA_NON_E2E_MODULES = frozenset({"test_panna_deploy", "test_panna_infra", "test_panna_fargate_infra"})


def is_panna_module(module):
    """True for PannaData/REEP data & E2E test modules run in the dedicated panna suite."""
    return module not in PANNA_NON_E2E_MODULES and module.startswith(("test_panna", "test_reep"))


# Changes to the CI workflow or its Python scripts run everything; timing refreshes (durations.json) run suites only.
EVERYTHING = (r"\.github/workflows/ci\.yml$", r"backend/ci/(?!durations\.json$)")

# Curated dashboard/shared/ inputs read by vega.sources.curated / template_base (consumed by panna tests as well).
PANNA_SHARED_DASHBOARD = frozenset({
    "dashboard/shared/competition-scope.js",
    "dashboard/shared/cup-logos.json",
    "dashboard/shared/league-rules.json",
    "dashboard/shared/player-aliases.js",
})

# Zone -> paths (regular expressions anchored at the start of the path) whose change needs it.
ZONES = {
    # Site tests import backend/sources/ and specific backend files (nations.mjs, live.mjs, 2 fixtures) discovered
    # automatically via named_by() over tests/*.test.mjs and tests/support/*.mjs.
    "site": (r"dashboard/", r"tests/", r"backend/sources/"),
    # Non-Panna, non-Deploy Python suites read through the real read API (read_http.mjs), apply SQL and check
    # templates/scripts: any backend file except Node test suites, pure PannaData/REEP E2E tests, plus infra/aws/.
    "python": (
        r"backend/(?!api/test/|account/test/|tests/(?:test_panna(?!_deploy\.py$|_infra\.py$|_fargate_infra\.py$)|test_reep))",
        r"infra/aws/",
    ),
    # Dedicated PannaData/REEP suite (~67% of Python test time): runs only when Panna/REEP, SQL schema, core store/
    # worker/model modules imported by Panna, or Panna test/requirement files change.
    "panna": (
        r"backend/panna/",
        r"backend/vega/panna/",
        r"backend/sql/",
        r"backend/requirements\.txt$",
        r"backend/vega/__init__\.py$",
        r"backend/vega/(?:calculator|forecast|jobs|level|migrate|models|normalize|open_matchday_restore|power|rounds|scope|seasons|store|transfermarkt|worker|xg)\.py$",
        r"backend/vega/sources/",
        r"backend/tests/(?:test_panna(?!_deploy\.py$|_infra\.py$|_fargate_infra\.py$)|test_reep)",
        r"backend/tests/(?:template_base|test_deploy_migrations|panna_harness|prerequisites)\.py$",
        r"backend/ci/durations\.json$",
    ),
    # What deploy.sh runs or ships (infra/aws/*.py, the migrations, the API bundles, the image) and its tests.
    "deploy": (
        r"infra/aws/", r"backend/sql/", r"backend/panna/sql/", r"backend/api/(?!test/)", r"backend/account/(?!test/)",
        r"backend/Dockerfile", r"backend/requirements\.txt$", r"backend/vega/migrate\.py$",
        r"\.github/workflows/deploy\.yml$",
        r"backend/tests/(" + "|".join(DEPLOY_MODULES) + r"|deploy_fakes|deploy_repo|prerequisites)\.py$",
        r"backend/tests/fixtures/",
        r"backend/ci/durations\.json$",
    ),
    # The read API's and the account API's Node suites, the SQL they read, the Lambda entry points and transport they
    # import (infra/aws/*.mjs), the templates they check and the fixtures they share with the Python suites (read by
    # built paths too: match-families.test.mjs reads match_m_08LEIz/${name}), and the modules of the Python suites their
    # seed imports (backend/api/test/seed.py: the template base, the archive and cup samples).
    "api": (
        r"backend/api/", r"backend/account/", r"backend/sql/", r"infra/aws/[^/]+\.mjs$",
        r"infra/aws/(api|live|account|edge-logs)\.yaml$", r"backend/tests/fixtures/",
        r"backend/tests/(template_base|archive_fixtures|cup_samples|test_open_matchday)\.py$",
        r"backend/ci/durations\.json$",
    ),
    "infra": (r"infra/aws/", r"backend/tests/test_deploy_state\.py$"),
    # Matches backend/Dockerfile.dockerignore: only inputs actually copied into the worker image rebuild it.
    "image": (
        r"backend/Dockerfile", r"backend/requirements\.txt$", r"backend/vega/", r"backend/sql/",
        r"backend/account/sql/", r"backend/panna/sql/", r"backend/archives/", r"backend/sources/", r"backend/certs/",
    ),
    "package": (r"backend/api/(?!test/)", r"backend/account/(?!test/)", r"infra/aws/package_api\.py$", r"infra/aws/[^/]+\.mjs$"),
}
SUITES = ("python", "panna", "deploy", "api")
# Each suite's entries in the « Suites » matrix, side by side on their own runner and PostgreSQL:
# - python-1..3: non-Panna, non-Deploy Python suites (~549s total -> ~3 min/shard)
# - panna-1..4: PannaData/REEP suites with large E2E files split by method (~1,118s total -> ~4.7 min/shard)
# - deploy-1..4: Deploy end-to-end and grant suites (~908s total -> ~3.8 min/shard)
# - api-1..2: Read API + Account API Node suites (~232s total -> ~2 min/shard)
PARTS = {"python": 3, "panna": 4, "deploy": 4, "api": 2}
FLAGS = ("site", "infra", "image", "package")

# Zone -> the tests CI actually runs whose sources name the files they read (globs from the repository's root).
# Note: Site tests in ci.yml run `node --test tests/*.test.mjs` (never tests/e2e/).
TESTS = {
    "site": ("tests/*.test.mjs", "tests/support/*.mjs"),
    "python": ("backend/tests/*.py",),
    "panna": ("backend/tests/test_panna*.py", "backend/tests/test_reep*.py"),
    "deploy": tuple(f"backend/tests/{m}.py" for m in DEPLOY_MODULES) + ("backend/tests/deploy_*.py",),
    "api": ("backend/api/test/**/*.mjs", "backend/account/test/**/*.mjs"),
    "infra": ("backend/tests/test_deploy_state.py",),
}
EXTENSIONS = r"(?:py|mjs|js|jsx|json|sql|csv|zip|md|ya?ml|sh|txt|toml|lock)"
NAMED = re.compile(r"(?:\.\.?/)*[\w\-\[\]][\w.\-/\[\]]*\." + EXTENSIONS)
# A JavaScript string literal that is a whole path or file name, once comments are removed.
JS_NAMED = re.compile(r"[\"'`]((?:\.\.?/)*[\w\-\[\]][\w.\-/\[\]]*\." + EXTENSIONS + r")[\"'`]")
JS_COMMENT = re.compile(r"/\*.*?\*/|(?<![:\\\"'])//[^\n]*", re.S)
SELF = "test_ci_zones"


def literals(test):
    """The string literals of a test's source that are a whole path or file name (not a sentence, not a comment)."""
    text = test.read_text(errors="ignore")
    if test.suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return []
        docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                      if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                      and node.body and isinstance(node.body[0], ast.Expr)
                      and isinstance(node.body[0].value, ast.Constant)}
        found = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                 and id(n) not in docstrings]
    else:
        return JS_NAMED.findall(JS_COMMENT.sub("", text))
    matches = [s for s in found if len(s) < 300 and NAMED.fullmatch(s)]
    for s in found:
        if "import" in s:
            for m in JS_IMPORT.finditer(s):
                spec = m.group(1) or m.group(2)
                if spec and NAMED.fullmatch(spec):
                    matches.append(spec)
    return matches


@lru_cache(maxsize=None)
def named(root=ROOT):
    """Zone -> the paths and file names its tests' sources name (leading ../ and ./ removed)."""
    out = {}
    for zone, globs in TESTS.items():
        names = set()
        for pattern in globs:
            for test in Path(root).glob(pattern):
                if test.stem == SELF:
                    continue
                if zone == "python" and (test.stem in DEPLOY_MODULES or is_panna_module(test.stem)):
                    continue
                if zone == "panna" and not is_panna_module(test.stem):
                    continue
                names.update(re.sub(r"^(\.\.?/)+", "", token) for token in literals(test))
        out[zone] = frozenset(names)
    return out


def _bare_allowed(zone, path):
    """Bare filename tokens (no '/') match root files or same-domain files, never crossing docs/ or frontend<->backend."""
    if "/" not in path:
        return True
    if path.startswith("docs/"):
        return False
    if zone == "site":
        return not path.startswith(("backend/", "infra/", ".github/"))
    return not path.startswith("dashboard/frontend/")


def named_by(path, root=ROOT):
    """The zones whose tests name this path, whole or by suffix (`vega/planner.py`, `infra/aws/README.md`)."""
    out = set()
    for zone, names in named(root).items():
        for n in names:
            if "/" in n:
                if path == n or path.endswith("/" + n):
                    out.add(zone)
                    break
            elif _bare_allowed(zone, path) and (path == n or path.endswith("/" + n)):
                out.add(zone)
                break
    return out


def note(path):
    return path.endswith(".md") or path.startswith("docs/")


JS_IMPORT = re.compile(r"""(?:import|export)\s+(?:[^'"]*?\s+from\s+)?["']([^"']+)["']|import\(\s*["']([^"']+)["']\s*\)""")


def _resolve_dashboard_closure(base, seeds):
    """Expand seed dashboard/ paths transitively across relative JS/ESM/JSON imports within dashboard/."""
    found = set()
    queue = []

    def add(rel):
        rel = rel.lstrip("./")
        if rel.startswith("dashboard/") and rel not in found:
            found.add(rel)
            p = base / rel
            if p.is_file() and p.suffix in (".js", ".mjs", ".jsx"):
                queue.append(p)

    for rel in seeds:
        add(rel)

    while queue:
        fp = queue.pop()
        text = JS_COMMENT.sub("", fp.read_text(errors="ignore"))
        for m in JS_IMPORT.finditer(text):
            spec = m.group(1) or m.group(2)
            if not spec or not spec.startswith("."):
                continue
            target = (fp.parent / spec).resolve()
            if not target.exists():
                for ext in (".js", ".mjs", ".json"):
                    if target.with_suffix(ext).is_file():
                        target = target.with_suffix(ext)
                        break
            try:
                rel = target.relative_to(base).as_posix()
            except ValueError:
                continue
            if rel.startswith("dashboard/"):
                add(rel)

    return found


def _scan_js_imports_into_dashboard(base, scan_roots):
    """Direct relative JS/ESM imports from `scan_roots` that land inside dashboard/."""
    seeds = set()
    for scan in scan_roots:
        if not scan.exists():
            continue
        for fp in scan.rglob("*"):
            if not fp.is_file() or fp.suffix not in (".js", ".mjs"):
                continue
            text = JS_COMMENT.sub("", fp.read_text(errors="ignore"))
            for m in JS_IMPORT.finditer(text):
                spec = m.group(1) or m.group(2)
                if not spec or not spec.startswith("."):
                    continue
                target = (fp.parent / spec).resolve()
                if not target.exists():
                    for ext in (".js", ".mjs", ".json"):
                        if target.with_suffix(ext).is_file():
                            target = target.with_suffix(ext)
                            break
                try:
                    rel = target.relative_to(base).as_posix()
                except ValueError:
                    continue
                if rel.startswith("dashboard/"):
                    seeds.add(rel)
    return _resolve_dashboard_closure(base, seeds)


@lru_cache(maxsize=None)
def shared_dashboard_zones(root=ROOT):
    """Exact dashboard/ file -> frozenset of backend zones that copy or import it (transitively)."""
    base = Path(root).resolve()
    mapping = {}

    def mark(paths, zones_to_add):
        for rel in paths:
            mapping.setdefault(rel, set()).update(zones_to_add)

    # 1. Worker image inputs from backend/Dockerfile.dockerignore (!dashboard/...)
    docker_seeds = set()
    ignore = base / "backend/Dockerfile.dockerignore"
    if ignore.is_file():
        for line in ignore.read_text(errors="ignore").splitlines():
            line = line.strip()
            if line.startswith("!dashboard/"):
                entry = line[1:].rstrip("/")
                if entry.endswith("/**"):
                    folder = base / entry[:-3]
                    if folder.is_dir():
                        for child in folder.rglob("*"):
                            if child.is_file():
                                docker_seeds.add(child.relative_to(base).as_posix())
                else:
                    docker_seeds.add(entry)
    worker_files = _resolve_dashboard_closure(base, docker_seeds)
    mark(worker_files, {"image", "python", "deploy"})
    mark(worker_files & PANNA_SHARED_DASHBOARD, {"panna"})

    # 2. Worker Node bridges (backend/sources, backend/archives) -> python + image
    bridge_files = _scan_js_imports_into_dashboard(base, [base / "backend/sources", base / "backend/archives"])
    mark(bridge_files, {"python", "image"})

    # 3. Read API / Account API / Lambda runtime imports -> api + package + python + deploy
    api_runtime_files = _scan_js_imports_into_dashboard(
        base, [base / "backend/api/src", base / "backend/account/src", base / "infra/aws"]
    )
    mark(api_runtime_files, {"api", "package", "python", "deploy"})

    # 4. Read API / Account API test-only imports (e.g. app/api/rapport/route.js, season_data.js) -> api only
    api_test_files = _scan_js_imports_into_dashboard(
        base, [base / "backend/api/test", base / "backend/account/test"]
    )
    mark(api_test_files, {"api"})

    return {rel: frozenset(z) for rel, z in mapping.items()}


@lru_cache(maxsize=None)
def shared_dashboard_files(root=ROOT):
    """Backwards-compatible view of every dashboard/ file consumed by any backend zone."""
    return frozenset(shared_dashboard_zones(root))


def zones(paths, full=False, root=ROOT):
    """The set of zones the changed paths need."""
    paths = [p.strip() for p in paths if p.strip()]
    if full or not paths or any(re.match(rule, p) for p in paths for rule in EVERYTHING):
        return set(ZONES)
    shared_dash = shared_dashboard_zones(root)
    needed = set()
    for path in paths:
        found = named_by(path, root)
        if not note(path):
            found |= {zone for zone, rules in ZONES.items() if any(re.match(rule, path) for rule in rules)}
            if path in shared_dash:
                found |= shared_dash[path]
            if not found:
                return set(ZONES)
        needed |= found
    return needed


def outputs(needed):
    suites = [s for s in SUITES if s in needed]
    parts = [s if PARTS[s] == 1 else f"{s}-{i}" for s in suites for i in range(1, PARTS[s] + 1)]
    lines = ["suites=" + json.dumps(suites, separators=(",", ":")), "parts=" + json.dumps(parts, separators=(",", ":"))]
    lines += [f"{zone}={'true' if zone in needed else 'false'}" for zone in FLAGS]
    return "\n".join(lines)


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--full" in args:
        print(outputs(zones([], full=True)))
    else:
        data = sys.stdin.read()
        print(outputs(zones(data.split("\0") if "-z" in args else data.splitlines())))
