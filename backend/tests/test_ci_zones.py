"""The CI runs only what a change can break (backend/ci/changed_suites.py, main_base.py, python_suites.py; ci.yml).

Failure modes guarded here (see also docs/audits/2026-12-06/ci-zone-isolation-failure-modes.md, GH #461 / VI-235):
- FM-CI-1: pure-frontend files outside the legacy 9-pattern SITE_ONLY allowlist (i18n/**, server/**, scripts/*,
  app/api/** except rapport, next.config.mjs, proxy.js, security-headers.mjs, vercel.json, package.json, bun.lock)
  still wait for backend suites;
- FM-CI-2: a dashboard/ file copied into the worker image or imported by backend/ or infra/aws/ skips its consumer
  zone(s) OR over-triggers unrelated backend zones;
- FM-CI-3: MatchNav.jsx or generic bare filenames (archive.js, README.md, EVIDENCE.md, package.json) leak across
  frontend/backend/docs trees in named_by();
- FM-CI-4: backend/infra/EVIDENCE.md changes trigger Site tests and build because TESTS["site"] scans tests/e2e/
  (never executed by CI) or ZONES["site"] includes all of backend/tests/fixtures/, or durations.json hits EVERYTHING;
- FM-CI-5: PannaData/REEP suites (67% of Python runtime) run on non-Panna backend/API/alerts PRs, OR a file imported
  by Panna tests / backend/vega/panna misses the panna zone (guarded by AST import contract);
- FM-CI-6: stale durations.json piles slow PannaData E2E modules onto one shard instead of balanced python-1..3,
  panna-1..4, deploy-1..4, api-1..2 shards (< 1.25x mean);
- FM-CI-7: push to main always forces --full instead of diffing from the newest verified-green first-parent ancestor
  via backend/ci/main_base.py (fail-closed to --full on error, force-push, workflow_dispatch, or missing green base),
  or skips concurrency-dropped / failed intermediate commits on main;
- a module that fails to import fails one part only instead of every part;
- ci.yml cancels main's run in progress or skips required safety guards.
"""

import ast
from collections import Counter
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend/ci"))
import changed_suites  # noqa: E402
import durations  # noqa: E402
import python_suites  # noqa: E402

CI = (ROOT / ".github/workflows/ci.yml").read_text()
REPO, REPO_ID = "VegaInteligence/Vega-Sport", 1441213700

FAKE_GH = """
import json, os, sys
name = os.path.basename(sys.argv[0])
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps([name, *sys.argv[1:]]) + "\\n")
if name != "gh":
    sys.exit(1)
with open(os.environ["FAKE_GH_ANSWER"]) as fp:
    answer = json.load(fp)
if isinstance(answer, list):
    idx_file = os.environ["FAKE_GH_ANSWER"] + ".idx"
    idx = int(open(idx_file).read()) if os.path.exists(idx_file) else 0
    item = answer[min(idx, len(answer) - 1)]
    with open(idx_file, "w") as fp:
        fp.write(str(idx + 1))
    answer = item
sys.stdout.write(answer["stdout"])
sys.stderr.write(answer["stderr"])
sys.exit(answer["code"])
"""


def needed(*paths, full=False):
    return changed_suites.zones(paths, full)


def page(*runs):
    return {"total_count": len(runs), "workflow_runs": list(runs)}


class ZonesTest(unittest.TestCase):
    def test_a_site_only_change_runs_the_site_only(self):
        self.assertEqual(needed("dashboard/frontend/src/components/MatchTabs.jsx", "tests/match-tabs.test.mjs",
                                "dashboard/frontend/app/match/[id]/page.jsx", "dashboard/frontend/src/styles.css",
                                "dashboard/frontend/public/logo.svg", "dashboard/frontend/src/views/Home.jsx"),
                         {"site"})
        self.assertIn('suites=[]', changed_suites.outputs(needed("dashboard/frontend/src/styles.css")))

    def test_a2_a_site_file_the_backend_imports_runs_only_its_consumer_zones(self):
        # Worker-only files copied into Dockerfile.dockerignore (not imported by Read API): no api/package/panna.
        for path in ("dashboard/frontend/src/services/format.js", "dashboard/frontend/src/services/wikidata-club.js"):
            with self.subTest(worker_only=path):
                self.assertEqual(needed(path), {"site", "python", "deploy", "image"})
        # Shared file copied into worker image AND imported by Read API AND template_base/curated:
        self.assertEqual(needed("dashboard/shared/competition-scope.js"),
                         {"site", "python", "panna", "deploy", "api", "image", "package"})
        # Shared file imported ONLY by Read API (not copied into worker image): skips image & panna.
        for path in ("dashboard/shared/inplay.js", "dashboard/shared/player-profile.js", "dashboard/shared/europe-pool.js"):
            with self.subTest(api_only=path):
                self.assertEqual(needed(path), {"site", "python", "deploy", "api", "package"})
        # Dashboard files imported ONLY by backend/api/test/*.test.mjs (directly or transitively): site + api only.
        for path in ("dashboard/frontend/app/api/rapport/route.js", "dashboard/frontend/src/season_data.js",
                     "dashboard/frontend/src/api-origin.js", "dashboard/frontend/src/packed_data.js"):
            with self.subTest(api_test_only=path):
                self.assertEqual(needed(path), {"site", "api"})
        # Shared curated JSON/JS read by vega.sources.curated (used by worker + panna):
        for path in ("dashboard/shared/cup-logos.json", "dashboard/shared/league-rules.json", "dashboard/shared/player-aliases.js"):
            with self.subTest(curated_shared=path):
                self.assertTrue({"site", "python", "panna", "deploy", "image"} <= needed(path), needed(path))

    def test_a3_pure_ui_services_and_hooks_run_only_the_site(self):
        for path in ("dashboard/frontend/src/services/match-nav.js", "dashboard/frontend/src/services/home-upcoming.js",
                     "dashboard/frontend/src/hooks/useSeason.js"):
            with self.subTest(path):
                self.assertEqual(needed(path), {"site"})

    def test_a4_site_service_imported_by_embedded_python_test_runs_python(self):
        # Codex P2 on PR #301: ServedHistoryTest in test_transfermarkt_history.py imports career-moves.js
        # inside an embedded JS snippet (and rapport/route.js imports it for api tests); never deploy/image/package/panna.
        self.assertEqual(needed("dashboard/frontend/src/services/career-moves.js"), {"site", "python", "api"})

    def test_a5_frontend_i18n_server_config_and_routes_run_site_only(self):
        # FM-CI-1 (GH #461): pure-frontend files outside the old SITE_ONLY allowlist never trigger backend jobs.
        pure_frontend = (
            "dashboard/frontend/src/i18n/messages/en.js",
            "dashboard/frontend/src/i18n/messages/fr.js",
            "dashboard/frontend/src/i18n/engine.js",
            "dashboard/frontend/src/i18n/countries.js",
            "dashboard/frontend/src/server/directory-route.jsx",
            "dashboard/frontend/src/server/home-bootstrap.js",
            "dashboard/frontend/src/brand-mark.js",
            "dashboard/frontend/app/api/og/route.jsx",
            "dashboard/frontend/app/api/standings/route.js",
            "dashboard/frontend/app/api/consent-region/route.js",
            "dashboard/frontend/next.config.mjs",
            "dashboard/frontend/proxy.js",
            "dashboard/frontend/security-headers.mjs",
            "dashboard/frontend/instrumentation-client.js",
            "dashboard/frontend/vercel.json",
            "dashboard/frontend/package.json",
            "dashboard/scripts/region-names.mjs",
            "dashboard/package.json",
            "dashboard/bun.lock",
            "dashboard/bunfig.toml",
            "dashboard/.env.example",
            "dashboard/shared/pages.js",
            "dashboard/shared/pages.json",
            "dashboard/shared/player-discipline.js",
        )
        for path in pure_frontend:
            with self.subTest(path):
                self.assertEqual(needed(path), {"site"}, f"{path} leaked into backend: {needed(path)}")

    def test_a6_matchnav_and_bare_filenames_never_leak_across_trees(self):
        # FM-CI-3 (GH #461): MatchNav.jsx and dashboard/frontend/src/services/archive.js are pure frontend;
        # EVIDENCE.md and docs README.md are pure docs notes and must trigger nothing.
        self.assertEqual(needed("dashboard/frontend/src/components/MatchNav.jsx"), {"site"})
        self.assertEqual(needed("dashboard/frontend/src/services/archive.js"), {"site"})
        self.assertEqual(needed("docs/audits/2026-12-06/preuves/gh450-alerts-anti-flap/EVIDENCE.md"), set())
        self.assertEqual(needed("docs/audits/2026-11-17/README.md"), set())

    def test_b_the_read_api_runs_its_suites_the_python_ones_and_the_deploy_s(self):
        self.assertEqual(needed("backend/api/src/routes/home.mjs"), {"python", "deploy", "api", "package"})

    def test_c_the_api_s_own_tests_run_the_api_suites_only(self):
        self.assertEqual(needed("backend/api/test/home-favourites.test.mjs"), {"api"})
        self.assertEqual(needed("backend/account/test/schema.test.mjs"), {"api"})

    def test_c2_what_the_api_s_seed_imports_from_the_python_suites_runs_the_api_suites(self):
        seed = (ROOT / "backend/api/test/seed.py").read_text()
        imported = re.findall(r"^[ \t]*from (\w+) import", seed, re.M)
        shared = [name for name in imported if (ROOT / "backend/tests" / f"{name}.py").exists()]
        self.assertEqual(sorted(shared), ["archive_fixtures", "cup_samples", "template_base", "test_open_matchday"])
        for name in shared:
            with self.subTest(name):
                self.assertTrue({"python", "api"} <= needed(f"backend/tests/{name}.py"), needed(f"backend/tests/{name}.py"))

    def test_d_the_worker_runs_the_python_and_panna_suites_not_the_api_s_nor_the_deploy_s(self):
        self.assertEqual(needed("backend/vega/worker.py"), {"python", "panna", "image"})
        # Pure non-Panna backend modules skip panna, api, and site.
        self.assertEqual(needed("backend/vega/award.py"), {"python", "image"})
        self.assertEqual(needed("backend/vega/live/ingestor.py"), {"python", "deploy", "image"})

    def test_d2_a_backend_module_the_site_s_tests_import_runs_them(self):
        # Codex's review of #247: tests/cup-sources.test.mjs imports backend/sources/projections/open-cups.mjs.
        for path in ("backend/sources/projections/open-cups.mjs", "backend/sources/projections/nations-results.mjs",
                     "backend/api/src/routes/nations.mjs", "backend/api/src/live.mjs",
                     "backend/tests/fixtures/match_m_08LEIz/players.json",
                     "backend/tests/fixtures/openfootball/editions.json"):
            with self.subTest(path):
                self.assertIn("site", needed(path))

    def test_d3_backend_and_evidence_changes_do_not_run_site(self):
        # FM-CI-4 (GH #461): backend/infra/account/fixture files never executed by tests/*.test.mjs must skip site.
        for path in (
            "backend/api/src/db.mjs",
            "backend/api/src/handler.mjs",
            "backend/api/package.json",
            "backend/api/test/seed.py",
            "backend/account/src/front.mjs",
            "backend/account/src/store.mjs",
            "backend/account/package.json",
            "infra/aws/alerts.yaml",
            "infra/aws/alerts-edge.yaml",
            "backend/vega/award.py",
            "backend/tests/fixtures/cfn-handlers.json",
            "backend/tests/fixtures/openligadb/dfb-2026.json",
            "backend/tests/fixtures/match_m_08LEIz/events.json",
            "backend/ci/durations.json",
        ):
            with self.subTest(path):
                self.assertNotIn("site", needed(path), f"{path} should not trigger site: {needed(path)}")

    def test_d4_panna_zone_isolation_and_ast_import_contract(self):
        # FM-CI-5 (GH #461): non-Panna backend edits must skip the ~1,120s PannaData suite.
        for path in (
            "infra/aws/alerts.yaml",
            "infra/aws/api.yaml",
            "backend/api/src/routes/home.mjs",
            "backend/account/src/front.mjs",
            "backend/vega/award.py",
            "backend/vega/live/ingestor.py",
            "backend/vega/artwork.py",
            "backend/tests/test_alerts.py",
            "backend/tests/test_deploy_flow.py",
        ):
            with self.subTest(non_panna=path):
                self.assertNotIn("panna", needed(path), f"{path} should not trigger panna: {needed(path)}")
        # Panna-only test edits run ONLY panna.
        for path in ("backend/tests/test_panna_phase3_and_track3_e2e.py", "backend/tests/test_reep_bridge_e2e.py"):
            with self.subTest(panna_test_only=path):
                self.assertEqual(needed(path), {"panna"})
        # Panna source edits trigger panna (plus python/image where relevant).
        self.assertTrue({"panna", "python", "image"} <= needed("backend/vega/panna/reconcile.py"))
        self.assertIn("panna", needed("backend/panna/loader.py"))
        self.assertIn("panna", needed("backend/panna/requirements.txt"))
        self.assertIn("panna", needed("backend/panna/sql/001_panna_schema.sql"))
        # AST contract: every local Python module imported by any panna test or backend/vega/panna/ MUST trigger panna.
        backend_dir = ROOT / "backend"
        scan_files = [
            p for p in sorted((backend_dir / "tests").glob("test_*.py"))
            if changed_suites.is_panna_module(p.stem)
        ] + sorted((backend_dir / "vega/panna").rglob("*.py"))
        self.assertGreaterEqual(len(scan_files), 16)
        deps = set()
        for fp in scan_files:
            tree = ast.parse(fp.read_text(errors="ignore"))
            rel_pkg = list(fp.relative_to(backend_dir).parts[:-1])
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    candidates = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        base = rel_pkg[:len(rel_pkg) - node.level + 1]
                        prefix = ".".join(base + ([node.module] if node.module else []))
                        candidates = [prefix] + [f"{prefix}.{a.name}" for a in node.names]
                    elif node.module:
                        candidates = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
                    else:
                        candidates = []
                else:
                    continue
                for mod in candidates:
                    parts = mod.split(".")
                    # Resolve to backend/<parts>.py or backend/<parts>/__init__.py or backend/tests/<parts>.py
                    for base_dir in (backend_dir, backend_dir / "tests"):
                        py = base_dir.joinpath(*parts).with_suffix(".py")
                        pkg = base_dir.joinpath(*parts) / "__init__.py"
                        if py.is_file():
                            deps.add(py.relative_to(ROOT).as_posix())
                        elif pkg.is_file():
                            deps.add(pkg.relative_to(ROOT).as_posix())
        self.assertTrue(deps, "expected local Python dependencies for panna")
        for dep in sorted(deps):
            with self.subTest(panna_dep=dep):
                self.assertIn("panna", needed(dep), f"panna depends on {dep} but changed_suites missed 'panna'")

    def test_e_the_sql_runs_every_suite(self):
        self.assertTrue({"python", "panna", "deploy", "api"} <= needed("backend/sql/180_matchdays.sql"))

    def test_f_a_deploy_file_runs_the_deploy_s_suites(self):
        for path in ("infra/aws/deploy.sh", "infra/aws/run_lock.py", "backend/vega/migrate.py", "backend/Dockerfile",
                     ".github/workflows/deploy.yml", "backend/tests/test_deploy_flow.py", "backend/tests/deploy_repo.py"):
            with self.subTest(path):
                self.assertIn("deploy", needed(path))
        self.assertEqual(needed("infra/aws/deploy.sh") & {"site", "api", "package", "image", "panna"}, set())

    def test_f2_the_api_s_inputs_outside_backend_run_its_suites_and_package(self):
        # Codex's review of #247: infra/aws/transport.mjs is bundled by api-index.mjs and tested by edge.test.mjs.
        for path in ("infra/aws/transport.mjs", "infra/aws/api-index.mjs", "infra/aws/live-index.mjs"):
            with self.subTest(path):
                self.assertTrue({"python", "deploy", "api", "package"} <= needed(path))
        self.assertIn("api", needed("infra/aws/api.yaml"))

    def test_g_the_ci_itself_or_a_manual_run_runs_everything_while_durations_runs_suites_only(self):
        everything = set(changed_suites.ZONES)
        self.assertEqual(needed(".github/workflows/ci.yml"), everything)
        self.assertEqual(needed("backend/ci/test_databases.py"), everything)
        self.assertEqual(needed("backend/ci/main_base.py"), everything)
        self.assertEqual(needed("backend/ci/durations.json"), {"python", "panna", "deploy", "api"})
        self.assertEqual(needed(full=True), everything)
        self.assertEqual(
            changed_suites.outputs(everything),
            'suites=["python","panna","deploy","api"]\n'
            'parts=["python-1","python-2","python-3","panna-1","panna-2","panna-3","panna-4",'
            '"deploy-1","deploy-2","deploy-3","deploy-4","api-1","api-2"]\n'
            'site=true\ninfra=true\nimage=true\npackage=true',
        )
        self.assertEqual(needed(), everything)
        self.assertEqual(needed("", " "), everything)

    def test_h_notes_nobody_reads_run_nothing(self):
        self.assertEqual(needed("WORKLOG.md", "docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md",
                                "docs/calculs/09-audit-2026-11/reviews/ci-zones.txt"), set())

    def test_h2_a_file_a_test_reads_by_name_runs_that_test_s_suite(self):
        # Astra's review of #247 (fddd7fd): genuine named test inputs still trigger their suites.
        cases = {
            "infra/aws/README.md": {"python", "deploy"},           # test_cost_caps.py:159, test_deploy_grants.py:356
            "backend/tests/fixtures/cfn-handlers.json": {"deploy"},  # test_deploy_grants.py:267
            "backend/account/src/contract.mjs": {"site"},            # tests/account-contract-parity.test.mjs
            ".github/workflows/pilot.yml": {"python"},               # test_pilot_bounds.py:207
            "backend/vega/planner.py": {"api"},                      # backend/api/test/ops.test.mjs:166
            "backend/tests/fixtures/match_m_08LEIz/players_halves.json": {"api"},  # player-halves-real.test.mjs:36
            "docs/audits/2026-11-17/controles/verification-integree/identites-838-registre.csv": {"python"},
        }
        for path, zones in cases.items():
            with self.subTest(path):
                self.assertTrue(zones <= needed(path), needed(path))

    def test_h2b_a_shared_fixture_runs_backend_suites_that_read_fixtures(self):
        # Codex's review of #247 (af2b636): match-families.test.mjs reads match_m_08LEIz/${name}, a path no literal names.
        self.assertEqual(needed("backend/tests/fixtures/match_m_08LEIz/events.json") & {"python", "deploy", "api", "site"},
                         {"python", "deploy", "api"})

    def test_h3_a_path_no_rule_knows_runs_everything(self):
        self.assertEqual(needed("dashboard/frontend/src/styles.css", "Makefile"), set(changed_suites.ZONES))
        self.assertEqual(needed(".gitignore"), set(changed_suites.ZONES))

    def test_h4_the_cli_reads_git_s_nul_separated_list(self):
        out = subprocess.run([sys.executable, str(ROOT / "backend/ci/changed_suites.py"), "-z"], capture_output=True,
                             text=True, input="dashboard/frontend/src/styles.css\0tests/a b.test.mjs\0", check=True).stdout
        self.assertEqual(out.splitlines(), ["suites=[]", "parts=[]", "site=true", "infra=false", "image=false", "package=false"])

    def test_i_the_three_groups_are_the_whole_discovery_once(self):
        ids = lambda part: [t.id() for t in python_suites.tests(python_suites.part(part))]
        whole, python, panna, deploy = ids("all"), ids("python"), ids("panna"), ids("deploy")
        self.assertEqual(sorted(python + panna + deploy), sorted(whole))
        self.assertFalse(set(python) & set(deploy))
        self.assertFalse(set(python) & set(panna))
        self.assertFalse(set(panna) & set(deploy))
        self.assertEqual({i.split(".")[0] for i in deploy}, set(changed_suites.DEPLOY_MODULES))
        self.assertTrue(panna and all(changed_suites.is_panna_module(i.split(".")[0]) for i in panna))
        self.assertIn("test_ci_zones.ZonesTest.test_i_the_three_groups_are_the_whole_discovery_once", python)

    def test_i2_the_matrix_s_parts_run_the_whole_discovery_each_test_once(self):
        ids = lambda part: [t.id() for t in python_suites.tests(python_suites.part(part))]
        whole = Counter(ids("all"))
        self.assertEqual(set(whole.values()), {1})
        parts = json.loads(re.search(r"parts=(\[.*\])", changed_suites.outputs(set(changed_suites.ZONES))).group(1))
        ran = Counter()
        for name in parts:
            if not name.startswith("api"):
                found = ids(name)
                self.assertTrue(found, f"{name} runs nothing")
                ran.update(found)
        self.assertEqual(ran, whole)
        self.assertEqual(
            parts,
            ["python-1", "python-2", "python-3",
             "panna-1", "panna-2", "panna-3", "panna-4",
             "deploy-1", "deploy-2", "deploy-3", "deploy-4",
             "api-1", "api-2"],
        )

    def test_i3_a_part_keeps_its_units_whole_and_in_discovery_order(self):
        order = {i: n for n, i in enumerate(t.id() for t in python_suites.discover())}
        owner = {}
        for name in python_suites.names()[4:]:
            found = [t.id() for t in python_suites.tests(python_suites.part(name))]
            self.assertEqual(found, sorted(found, key=order.get), name)
            for unit in {durations.unit(i) for i in found}:
                # A method of UNIT_BY_METHOD, or a whole module elsewhere, is never split between two parts.
                self.assertEqual(owner.setdefault(unit, name), name, unit)
        self.assertIn("test_deploy_flow.DeployFlowTest.test_GH157_x_runtask_refused_lost_unknown_missing_and_past_its_window", owner)
        for mod in (
            "test_account_deploy",
            "test_panna_deploy",
            "test_panna",
            "test_panna_s1",
            "test_panna_phase2_ownership_r2_e2e",
            "test_panna_phase3_and_track3_e2e",
            "test_pannadata_native_e2e",
            "test_panna_phase2_reconcile_r2_e2e",
            "test_panna_phase2c_e2e",
        ):
            self.assertTrue(any(u.startswith(f"{mod}.") for u in owner), f"{mod} must be split by method")

    def test_i4_the_parts_are_balanced_by_measured_time_and_a_new_unit_weighs_the_median(self):
        self.assertEqual(python_suites.assign(["a", "b", "c", "d"], 2, {"a": 5, "b": 4, "c": 3, "d": 2}),
                         {"a": 1, "b": 2, "c": 2, "d": 1})
        # An unknown unit weighs the median of the known ones (3), ties broken by id.
        self.assertEqual(python_suites.assign(["x", "a", "b"], 2, {"a": 5, "b": 1}), {"a": 1, "x": 2, "b": 2})
        weights = json.loads(python_suites.DURATIONS.read_text())
        for group in ("python", "panna", "deploy"):
            count = changed_suites.PARTS[group]
            tests = [t for t in python_suites.discover() if python_suites.group(t) == group]
            units = sorted({durations.unit(t.id()) for t in tests})
            known = [u for u in units if u in weights]
            # The file still describes the suites: a refresh is due once a fifth of the time is guessed.
            self.assertGreaterEqual(len(known), 0.9 * len(units), f"durations.json is stale for {group}")
            loads = [0.0] * count
            default = statistics.median(weights[u] for u in known)
            for u, i in python_suites.assign(units, count, weights).items():
                loads[i - 1] += weights.get(u, default)
            self.assertLess(max(loads), 1.25 * sum(loads) / count, (group, loads))

    def test_i5_a_module_that_fails_to_import_fails_every_part_before_any_test(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "test_broken.py").write_text("import no_such_module_anywhere\n")
            Path(tmp, "test_fine.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test_x(self): pass\n")
            with self.assertRaises(ImportError) as raised:
                python_suites.part("python-1", start=Path(tmp))
            self.assertIn("test_broken", str(raised.exception))
            with self.assertRaises(ImportError):
                python_suites.part("all", start=Path(tmp))
        # A part the matrix does not have is refused, not run empty.
        out = subprocess.run([sys.executable, str(ROOT / "backend/ci/python_suites.py"), "deploy-9"], capture_output=True, text=True)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("usage", out.stderr)

    def test_i6_durations_reads_a_ci_log(self):
        log = [
            "2026-11-26T09:53:17.7984913Z ##[endgroup]",
            "2026-11-26T09:53:45.0313890Z test_GH1 (test_deploy_flow.DeployFlowTest.test_GH1) ... ok",
            "2026-11-26T09:53:45.1000000Z test_GH2 (test_deploy_flow.DeployFlowTest.test_GH2)",
            "2026-11-26T09:53:50.0000000Z deploy.sh step 3",
            "2026-11-26T09:54:00.1000000Z A docstring's first line ... ok",
            "2026-11-26T09:54:01.1000000Z test_a (test_worker.WorkerTest.test_a) ... ok",
            "2026-11-26T09:54:03.1000000Z test_b (test_worker.WorkerTest.test_b) ... skipped 'no docker'",
        ]
        got = durations.from_log(log)
        self.assertEqual(set(got), {"test_deploy_flow.DeployFlowTest.test_GH1", "test_deploy_flow.DeployFlowTest.test_GH2", "test_worker"})
        self.assertAlmostEqual(got["test_deploy_flow.DeployFlowTest.test_GH1"], 27.2, places=1)
        self.assertAlmostEqual(got["test_deploy_flow.DeployFlowTest.test_GH2"], 15.07, places=1)
        self.assertAlmostEqual(got["test_worker"], 3.0, places=1)


class MainBaseTest(unittest.TestCase):
    """FM-CI-7 (GH #461): backend/ci/main_base.py resolves the newest verified-green main ancestor fail-closed."""

    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.TemporaryDirectory()
        cls.checkout, cls.bin = Path(cls.work.name, "checkout"), Path(cls.work.name, "bin")
        cls.checkout.mkdir()
        cls.bin.mkdir()
        git = ["git", "-c", "init.defaultBranch=main", "-c", "user.name=CI test", "-c", "user.email=ci@example.invalid",
               "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q"], cwd=cls.checkout, check=True)
        cls.shas = []
        for msg in ("commit A (oldest green)", "commit B (intermediate)", "commit C (HEAD)"):
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", msg], cwd=cls.checkout, check=True)
            cls.shas.append(
                subprocess.run(["git", "rev-parse", "HEAD"], cwd=cls.checkout, check=True, capture_output=True, text=True).stdout.strip()
            )
        cls.sha_a, cls.sha_b, cls.sha_head = cls.shas
        fake = cls.bin / "gh"
        fake.write_text(f"#!{sys.executable}\n{FAKE_GH}")
        fake.chmod(0o755)

    @classmethod
    def tearDownClass(cls):
        cls.work.cleanup()

    def ci_run(self, number, sha, **changes):
        base = {"id": 48000000000 + number, "run_number": number, "run_attempt": 1, "event": "push",
                "status": "completed", "conclusion": "success", "head_sha": sha, "head_branch": "main",
                "path": ".github/workflows/ci.yml", "repository": {"id": REPO_ID, "full_name": REPO},
                "head_repository": {"id": REPO_ID, "full_name": REPO}}
        return {**base, **changes}

    def run_helper(self, answers, **env):
        script = ROOT / "backend/ci/main_base.py"
        with tempfile.TemporaryDirectory() as scratch:
            log, answer_file = Path(scratch, "calls"), Path(scratch, "answer.json")
            log.touch()
            answer_file.write_text(json.dumps(answers))
            variables = {
                **os.environ,
                "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                "FAKE_LOG": str(log),
                "FAKE_GH_ANSWER": str(answer_file),
                "GITHUB_REPOSITORY": REPO,
                "GITHUB_REPOSITORY_ID": str(REPO_ID),
                "GITHUB_SHA": self.sha_head,
                "GH_TOKEN": "test-token",
            }
            for k, v in env.items():
                if v is None:
                    variables.pop(k, None)
                else:
                    variables[k] = v
            done = subprocess.run([sys.executable, str(script)], cwd=self.checkout, env=variables,
                                  capture_output=True, text=True, timeout=60)
            calls = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertNotIn("Traceback", done.stderr)
        return done, calls

    def test_mb1_consecutive_green_ancestor_returns_parent_b(self):
        q1 = {"stdout": json.dumps(page(self.ci_run(22, self.sha_head, status="in_progress", conclusion=None),
                                        self.ci_run(21, self.sha_b),
                                        self.ci_run(20, self.sha_a))), "stderr": "", "code": 0}
        q2 = {"stdout": json.dumps([page(self.ci_run(21, self.sha_b))]), "stderr": "", "code": 0}
        done, calls = self.run_helper([q1, q2])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), self.sha_b)
        self.assertEqual(len(calls), 2)

    def test_mb2_concurrency_dropped_or_failed_b_skips_to_green_a(self):
        # B had no run (dropped by concurrency); A is verified green -> returns A so HEAD diffs A..C!
        q1 = {"stdout": json.dumps(page(self.ci_run(20, self.sha_a))), "stderr": "", "code": 0}
        q2 = {"stdout": json.dumps([page(self.ci_run(20, self.sha_a))]), "stderr": "", "code": 0}
        done, _ = self.run_helper([q1, q2])
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout.strip(), self.sha_a)

        # B failed; A is verified green -> skips B and returns A!
        q1_fail = {"stdout": json.dumps(page(self.ci_run(21, self.sha_b, conclusion="failure"),
                                             self.ci_run(20, self.sha_a))), "stderr": "", "code": 0}
        done_fail, _ = self.run_helper([q1_fail, q2])
        self.assertEqual(done_fail.returncode, 0)
        self.assertEqual(done_fail.stdout.strip(), self.sha_a)

    def test_mb3_newer_failed_rerun_on_b_caught_by_paginated_verify_and_falls_back_to_a(self):
        q1 = {"stdout": json.dumps(page(self.ci_run(21, self.sha_b), self.ci_run(20, self.sha_a))), "stderr": "", "code": 0}
        q2_b_bad = {"stdout": json.dumps([page(self.ci_run(21, self.sha_b),
                                               self.ci_run(21, self.sha_b, run_attempt=2, conclusion="failure"))]), "stderr": "", "code": 0}
        q3_a_ok = {"stdout": json.dumps([page(self.ci_run(20, self.sha_a))]), "stderr": "", "code": 0}
        done, calls = self.run_helper([q1, q2_b_bad, q3_a_ok])
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout.strip(), self.sha_a)
        self.assertEqual(len(calls), 3)

    def test_mb4_ignores_head_pull_request_and_fork_runs(self):
        fork = {"id": 999, "full_name": "fork/Vega-Sport"}
        q1 = {"stdout": json.dumps(page(
            self.ci_run(23, self.sha_head),
            self.ci_run(22, self.sha_b, event="pull_request"),
            self.ci_run(21, self.sha_b, head_repository=fork),
            self.ci_run(20, self.sha_a, event="workflow_dispatch"),
        )), "stderr": "", "code": 0}
        q2 = {"stdout": json.dumps([page(self.ci_run(20, self.sha_a, event="workflow_dispatch"))]), "stderr": "", "code": 0}
        done, _ = self.run_helper([q1, q2])
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout.strip(), self.sha_a)

    def test_mb5_api_failure_malformed_json_or_no_green_ancestor_fails_closed_to_empty(self):
        for name, ans, env in (
            ("gh error", [{"stdout": "", "stderr": "HTTP 500", "code": 1}], {}),
            ("bad json", [{"stdout": "<html>", "stderr": "", "code": 0}], {}),
            ("no green ancestor", [{"stdout": json.dumps(page()), "stderr": "", "code": 0}], {}),
            ("missing repo id", [], {"GITHUB_REPOSITORY_ID": None}),
        ):
            with self.subTest(name):
                done, _ = self.run_helper(ans, **env)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(done.stdout.strip(), "")


class WorkflowTest(unittest.TestCase):
    def test_j_ci_yml_feeds_the_zones_to_its_jobs(self):
        self.assertIn("python3 backend/ci/changed_suites.py", CI)
        self.assertIn("python3 backend/ci/main_base.py", CI)
        self.assertIn("git diff --name-only --no-renames -z", CI)
        self.assertRegex(CI, r"github\.ref == 'refs/heads/main'")
        # Main pushes are zone-scoped via main_base.py (only workflow_dispatch or forced runs set FULL=true).
        self.assertNotIn("github.ref == 'refs/heads/main' || github.event.forced", CI)
        self.assertRegex(CI, r"permissions:\n(?:  .*\n)*  actions: read\n")
        # Every change is classified (no workflow-level paths filter); only a PR's or main's older run is cancelled.
        self.assertNotRegex(CI, r"\n    paths:")
        self.assertIn("github.run_id", CI)
        # Main's run in progress is never cancelled: only a pull request's (or a branch push's own) is.
        self.assertIn("cancel-in-progress: ${{ github.ref != 'refs/heads/main' }}", CI)
        self.assertNotIn("cancel-in-progress: true", CI)
        self.assertIn("parts: ${{ steps.zones.outputs.parts }}", CI)
        self.assertIn("part: ${{ fromJSON(needs.changes.outputs.parts) }}", CI)
        self.assertIn("if: needs.changes.outputs.parts != '[]'", CI)
        self.assertNotIn("matrix.suite", CI)
        self.assertIn("if: startsWith(matrix.part, 'deploy-')", CI)
        self.assertIn("if: startsWith(matrix.part, 'panna-')", CI)
        for zone in ("site", "infra", "image", "package"):
            self.assertIn(f"if: needs.changes.outputs.{zone} == 'true'", CI)
        self.assertIn("run: python backend/ci/python_suites.py ${{ matrix.part }}", CI)
        self.assertEqual(set(json.loads(re.search(r'suites=(\[.*\])', changed_suites.outputs(set(changed_suites.ZONES))).group(1))),
                         set(changed_suites.SUITES))

    def test_k_ci_yml_dead_triggers_conditional_setup_and_guards(self):
        # #205: dead legacy branch pattern removed.
        self.assertNotIn("claude/v2-", CI)
        # Conditional heavy setup: pyarrow only for panna-* shards, npm ci skipped on deploy-* and panna-*.
        self.assertIn("backend/panna/requirements.txt", CI)
        self.assertIn("panna-[0-9]+", CI)
        self.assertRegex(CI, r"startsWith\(matrix\.part,\s*'panna-'\)")
        self.assertIn("--suite", CI)
        self.assertIn("shared_preload_libraries=pg_stat_statements", CI)
        # #209: shellcheck and Lambda ZIP size budget.
        self.assertIn("shellcheck", CI)
        # #200: Docker Buildx GHA layer cache in image job.
        self.assertIn("type=gha", CI)

    def test_l_test_databases_supports_suite_filtering(self):
        import test_databases
        api_dbs = test_databases.selected("api")
        deploy_dbs = test_databases.selected("deploy")
        python_dbs = test_databases.selected("python")
        panna_dbs = test_databases.selected("panna")
        all_dbs = test_databases.selected("all")
        self.assertEqual(set(api_dbs), {"VEGA_V2_API_NODE_TEST_DSN", "VEGA_V2_ACCOUNT_TEST_DSN"})
        self.assertEqual(set(deploy_dbs), {"VEGA_V2_DEPLOY_FLOW_TEST_DSN"})
        self.assertTrue(panna_dbs, "panna suite must resolve its test DBs")
        self.assertIn("VEGA_V2_PANNA_TEST_DSN", panna_dbs)
        self.assertIn("VEGA_V2_PANNADATA_E2E_DSN", panna_dbs)
        self.assertEqual(set(api_dbs) | set(deploy_dbs) | set(python_dbs) | set(panna_dbs), set(all_dbs))
        self.assertEqual(all_dbs, test_databases.SUITES)

    def test_m_api_sharding_coverage_balance_and_isolation(self):
        import api_suites

        all_files = api_suites.discover()
        self.assertGreaterEqual(len(all_files), 60)
        parts = [f"api-{i}" for i in range(1, changed_suites.PARTS["api"] + 1)]
        self.assertEqual(parts, ["api-1", "api-2"])
        seen = Counter()
        for name in parts:
            files = api_suites.part_files(name)
            self.assertTrue(files, f"{name} runs nothing")
            seen.update(files)
        self.assertEqual(seen, Counter(all_files))
        # 100% isolated per-file template cloning in context.mjs (no shared mutable DB marker).
        ctx_src = (ROOT / "backend/api/test/context.mjs").read_text()
        self.assertIn("VEGA_API_SEED_KEY", ctx_src)
        self.assertNotIn("VEGA_API_SEED_MARKER", ctx_src)
        # Measured balance across api shards (< 1.25x mean).
        weights = json.loads(python_suites.DURATIONS.read_text())
        units = [f"api/{f.name}" for f in all_files]
        known = [u for u in units if u in weights]
        self.assertGreaterEqual(len(known), 0.9 * len(units), "durations.json missing API file timings")
        loads = [0.0] * changed_suites.PARTS["api"]
        default = statistics.median(weights[u] for u in known)
        for u, idx in python_suites.assign(units, changed_suites.PARTS["api"], weights).items():
            loads[idx - 1] += weights.get(u, default)
        self.assertLess(max(loads), 1.25 * sum(loads) / len(loads), ("api", loads))
        # Unknown shard is refused.
        bad = subprocess.run([sys.executable, str(ROOT / "backend/ci/api_suites.py"), "api-9"], capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        # Wrong local DB must be refused BEFORE invoking seed.py (CI-3 / Codex P2).
        wrong_db_env = {**os.environ, "VEGA_V2_API_NODE_TEST_DSN": "postgresql://postgres:pw@127.0.0.1:5432/vega_v2_panna_test"}
        wrong_db = subprocess.run([sys.executable, str(ROOT / "backend/ci/api_suites.py"), "api-1"], env=wrong_db_env, capture_output=True, text=True)
        self.assertNotEqual(wrong_db.returncode, 0)
        self.assertIn("dedicated local API test DB required", wrong_db.stderr)

    def test_n_test_databases_filters_per_part(self):
        import test_databases

        api1 = test_databases.selected("api", part="api-1")
        api2 = test_databases.selected("api", part="api-2")
        self.assertEqual(set(api1), {"VEGA_V2_API_NODE_TEST_DSN", "VEGA_V2_ACCOUNT_TEST_DSN"})
        self.assertEqual(set(api2), {"VEGA_V2_API_NODE_TEST_DSN"})
        py_union = set()
        for i in range(1, changed_suites.PARTS["python"] + 1):
            subset = test_databases.selected("python", part=f"python-{i}")
            self.assertLess(len(subset), len(test_databases.PYTHON_KEYS), f"python-{i} should create only its own DBs")
            py_union |= set(subset)
        self.assertIn("VEGA_V2_STORE_TEST_DSN", py_union)
        self.assertNotIn("VEGA_V2_PANNA_S1_TEST_DSN", py_union, "python shards should not create Panna-S1-only DBs")

        panna_union = set()
        for i in range(1, changed_suites.PARTS["panna"] + 1):
            subset = test_databases.selected("panna", part=f"panna-{i}")
            self.assertTrue(subset, f"panna-{i} must create its needed DBs")
            self.assertLess(len(subset), len(test_databases.PYTHON_KEYS), f"panna-{i} should create only its own DBs")
            panna_union |= set(subset)
        self.assertIn("VEGA_V2_PANNA_TEST_DSN", panna_union)
        self.assertIn("VEGA_V2_PANNADATA_E2E_DSN", panna_union)

        # Standalone CLI/import without PYTHONPATH=backend must resolve python-* and panna-* parts cleanly (CI-7).
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        probe = subprocess.run(
            [sys.executable, "-c",
             f"import sys; sys.path.insert(0, {str(ROOT / 'backend/ci')!r}); "
             "import test_databases; "
             "d1 = test_databases.selected('python', part='python-3'); "
             "d2 = test_databases.selected('panna', part='panna-1'); "
             "assert d1 and d2 and len(d1) < len(test_databases.PYTHON_KEYS) and len(d2) < len(test_databases.PYTHON_KEYS), (d1, d2)"],
            cwd=ROOT, env=clean_env, capture_output=True, text=True,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)

    def test_o_ci_yml_perf_optimisations(self):
        # Sharded API & Panna parts accepted by Changed zones regex and unique artifact names.
        self.assertIn("api-[0-9]+", CI)
        self.assertIn("panna-[0-9]+", CI)
        self.assertIn("startsWith(matrix.part, 'api')", CI)
        self.assertIn("name: public-reads-evidence-${{ matrix.part }}", CI)
        self.assertIn("python backend/ci/api_suites.py", CI)
        self.assertIn("public-cold-reads", CI)
        self.assertRegex(CI, r"matrix\.part == 'api-1'")
        # PG18 tmpfs mount with startup POSTGRES_INITDB_ARGS (no docker restart wiping tmpfs!).
        self.assertIn("--tmpfs /var/lib/postgresql:rw,size=2g", CI)
        self.assertIn("POSTGRES_INITDB_ARGS:", CI)
        for flag in (
            "-c shared_preload_libraries=pg_stat_statements",
            "-c fsync=off",
            "-c full_page_writes=off",
            "-c checkpoint_timeout=1h",
        ):
            self.assertIn(flag, CI)
        self.assertNotIn("synchronous_commit=off", CI, "synchronous_commit=off defers WAL flush and blocks immediate VACUUM visibility-map marking")
        self.assertNotIn("docker restart", CI, "docker restart wipes --tmpfs and erases postgresql.auto.conf")
        # Pip & npm caching + conditional pyarrow install + per-part DB creation.
        self.assertIn("cache: 'pip'", CI)
        self.assertIn("cache: 'npm'", CI)
        self.assertIn("--part", CI)
        # Deploy workflow exposes GHA cache runtime credentials before inline docker buildx (DEP-5 / Codex P1).
        deploy_yml = (ROOT / ".github/workflows/deploy.yml").read_text()
        self.assertIn("docker/setup-buildx-action@v3", deploy_yml)
        self.assertIn("crazy-max/ghaction-github-runtime@", deploy_yml)
        self.assertIn("DEPLOY_BUILDX_CACHE: type=gha,scope=worker", deploy_yml)

    def test_p_wave2_d10_and_conditional_deploy_setup(self):
        # GH #203 (D10): CI bundles all 4 Lambdas + manifest.json into a single lambda-packages artifact.
        self.assertIn("python3 infra/aws/package_api.py bundle", CI)
        self.assertIn("--commit", CI)
        self.assertIn("name: lambda-packages", CI)
        # Deploy workflow keeps fetch-depth & setup-node, downloads & verifies lambda-packages with graceful fallback,
        # skips setup-bun on hit, and skips buildx/github-runtime on api/alerts deploys (DEP-W2-2).
        deploy_yml = (ROOT / ".github/workflows/deploy.yml").read_text()
        self.assertIn("fetch-depth: 0", deploy_yml)
        self.assertIn("ref: ${{ github.sha }}", deploy_yml)
        self.assertIn("actions/setup-node@v7", deploy_yml)
        self.assertIn("name: lambda-packages", deploy_yml)
        self.assertIn("actions/download-artifact@", deploy_yml)
        self.assertIn("continue-on-error: true", deploy_yml)
        self.assertIn("CI_RUN_ID: ${{ steps.ci_gate.outputs.ci_run_id }}", deploy_yml)
        self.assertRegex(
            deploy_yml,
            r'"gh",\s*"api",\s*"--method",\s*"GET",\s*"--paginate",\s*"--slurp",\s*f"repos/\{repo\}/actions/runs/\{run_id\}/artifacts"',
            "Codex P2: artifacts lookup with -F per_page=100 must specify --method GET",
        )
        self.assertIn("package_api.py verify", deploy_yml)
        self.assertIn("--offline", deploy_yml)
        self.assertIn("PREBUILT_PACKAGES_DIR:", deploy_yml)
        self.assertRegex(deploy_yml, r"steps\.prebuilt\.outputs\.ready != 'true'")
        self.assertRegex(deploy_yml, r"inputs\.components != 'api' && inputs\.components != 'alerts'")
        # setup-node stays unconditional (needed by steps 11b/11c/12 smokes and offline artifact check).
        node_block = re.search(r"- uses: actions/setup-node@v7\n((?:        .*\n)*)", deploy_yml)
        self.assertIsNotNone(node_block)
        self.assertNotIn("if:", node_block.group(0))

    def test_q_ci_yml_lint_and_vi45_hygiene_guards(self):
        self.assertIn("ruff check --select E9,F63,F7,F82 backend/ infra/aws/*.py", CI)
        self.assertIn("8398d327ee", CI)
        self.assertIn("git ls-files data/ dashboard/data/ dashboard/outputs/", CI)
        self.assertIn("prettier --check", CI)


if __name__ == "__main__":
    unittest.main()
