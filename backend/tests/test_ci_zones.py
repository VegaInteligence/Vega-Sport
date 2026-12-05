"""The CI runs only what a change can break (backend/ci/changed_suites.py, python_suites.py; ci.yml).

Failure modes guarded here:
- a site-only change still waits for the Python, Deploy and API suites (the 23 minutes of 26 Nov 2026);
- a site file the backend imports (src/services/, shared/, app/api/, the manifest) skips the backend's suites;
- a change to the read API or the SQL skips the API's own suites, or a Deploy file skips the Deploy's suites;
- a module of backend/tests the API's seed imports (the template base, the archive and cup samples) skips the API's
  suites, whose 58 files all start from that seed;
- a change to the CI itself, a push to main or a manual run skips anything;
- a file a test reads by name (README, fixture, workflow, Python module read by a Node test, a renamed component)
  skips that test's suite (Astra's review of #247, eight cases);
- a path no rule knows, or an empty list, skips anything; notes nobody reads start a suite;
- the parts of the Python and Deploy suites miss a test of the whole discovery, run one twice, leave one empty or
  drift apart (one part far longer than another: the 18 minutes of the Deploy's suites in one entry);
- the Python suites grow and stay in two parts: 672 s of tests on 30 Nov 2026 (362 s two days before), python-1 and
  python-2 the slowest jobs of main's six last runs (4 min 53 s to 6 min 50 s, the Deploy's and the API's parts
  4 min 21 s at most);
- a module that fails to import is counted in a part, or fails one part only, instead of failing every part;
- ci.yml no longer feeds the zones and the parts to its jobs, or cancels main's run in progress (all eleven of main's
  runs cancelled on 26 Nov 2026, main never checked whole).
"""

from collections import Counter
from pathlib import Path
import json
import re
import statistics
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend/ci"))
import changed_suites  # noqa: E402
import durations  # noqa: E402
import python_suites  # noqa: E402

CI = (ROOT / ".github/workflows/ci.yml").read_text()


def needed(*paths, full=False):
    return changed_suites.zones(paths, full)


class ZonesTest(unittest.TestCase):
    def test_a_site_only_change_runs_the_site_only(self):
        self.assertEqual(needed("dashboard/frontend/src/components/MatchTabs.jsx", "tests/match-tabs.test.mjs",
                                "dashboard/frontend/app/match/[id]/page.jsx", "dashboard/frontend/src/styles.css",
                                "dashboard/frontend/public/logo.svg", "dashboard/frontend/src/views/Home.jsx"),
                         {"site"})
        self.assertIn('suites=[]', changed_suites.outputs(needed("dashboard/frontend/src/styles.css")))

    def test_a2_a_site_file_the_backend_imports_runs_the_backend_s_zones(self):
        backend = {"site", "python", "deploy", "api", "image", "package"}
        for path in ("dashboard/frontend/src/services/format.js", "dashboard/frontend/src/services/wikidata-club.js",
                     "dashboard/shared/competition-scope.js", "dashboard/frontend/app/api/rapport/route.js",
                     "dashboard/manifest/manifest.json", "dashboard/package.json", "dashboard/bun.lock"):
            with self.subTest(path):
                self.assertEqual(needed(path), backend)

    def test_a3_pure_ui_services_and_hooks_run_only_the_site(self):
        for path in ("dashboard/frontend/src/services/match-nav.js", "dashboard/frontend/src/services/home-upcoming.js",
                     "dashboard/frontend/src/hooks/useSeason.js"):
            with self.subTest(path):
                self.assertEqual(needed(path), {"site"})

    def test_a4_site_service_imported_by_embedded_python_test_runs_python(self):
        # Codex P2 on PR #301: ServedHistoryTest in test_transfermarkt_history.py imports career-moves.js
        # inside an embedded JS snippet; edits to career-moves.js must retain python suite coverage.
        self.assertEqual(needed("dashboard/frontend/src/services/career-moves.js"), {"site", "python"})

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

    def test_d_the_worker_runs_the_python_suites_not_the_api_s_nor_the_deploy_s(self):
        self.assertEqual(needed("backend/vega/worker.py"), {"python", "image"})

    def test_d2_a_backend_module_the_site_s_tests_import_runs_them(self):
        # Codex's review of #247: tests/cup-sources.test.mjs imports backend/sources/projections/open-cups.mjs.
        for path in ("backend/sources/projections/open-cups.mjs", "backend/api/src/routes/nations.mjs", "backend/api/src/live.mjs"):
            with self.subTest(path):
                self.assertIn("site", needed(path))

    def test_e_the_sql_runs_every_suite(self):
        self.assertTrue({"python", "deploy", "api"} <= needed("backend/sql/180_matchdays.sql"))

    def test_f_a_deploy_file_runs_the_deploy_s_suites(self):
        for path in ("infra/aws/deploy.sh", "infra/aws/run_lock.py", "backend/vega/migrate.py", "backend/Dockerfile",
                     ".github/workflows/deploy.yml", "backend/tests/test_deploy_flow.py", "backend/tests/deploy_repo.py"):
            with self.subTest(path):
                self.assertIn("deploy", needed(path))
        self.assertEqual(needed("infra/aws/deploy.sh") & {"site", "api", "package", "image"}, set())

    def test_f2_the_api_s_inputs_outside_backend_run_its_suites_and_package(self):
        # Codex's review of #247: infra/aws/transport.mjs is bundled by api-index.mjs and tested by edge.test.mjs.
        for path in ("infra/aws/transport.mjs", "infra/aws/api-index.mjs", "infra/aws/live-index.mjs"):
            with self.subTest(path):
                self.assertTrue({"python", "deploy", "api", "package"} <= needed(path))
        self.assertIn("api", needed("infra/aws/api.yaml"))

    def test_g_the_ci_itself_a_push_to_main_or_a_manual_run_runs_everything(self):
        everything = set(changed_suites.ZONES)
        self.assertEqual(needed(".github/workflows/ci.yml"), everything)
        self.assertEqual(needed("backend/ci/test_databases.py"), everything)
        self.assertEqual(needed(full=True), everything)
        self.assertEqual(changed_suites.outputs(everything),
                         'suites=["python","deploy","api"]\n'
                         'parts=["python-1","python-2","python-3","python-4","deploy-1","deploy-2","deploy-3","deploy-4","api-1","api-2"]\nsite=true\ninfra=true\nimage=true\npackage=true')
        self.assertEqual(needed(), everything)
        self.assertEqual(needed("", " "), everything)

    def test_h_notes_nobody_reads_run_nothing(self):
        self.assertEqual(needed("WORKLOG.md", "docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md",
                                "docs/calculs/09-audit-2026-11/reviews/ci-zones.txt"), set())

    def test_h2_a_file_a_test_reads_by_name_runs_that_test_s_suite(self):
        # Astra's review of #247 (fddd7fd): each change below broke a test whose suite did not run.
        cases = {
            "infra/aws/README.md": {"python", "deploy"},           # test_cost_caps.py:159, test_deploy_grants.py:356
            "backend/tests/fixtures/cfn-handlers.json": {"deploy"},  # test_deploy_grants.py:267
            "backend/account/src/contract.mjs": {"site"},            # tests/account-contract-parity.test.mjs
            ".github/workflows/pilot.yml": {"python"},               # test_pilot_bounds.py:207
            "backend/vega/planner.py": {"api"},                      # backend/api/test/ops.test.mjs:166
            "backend/tests/fixtures/match_m_08LEIz/players_halves.json": {"api"},  # player-halves-real.test.mjs:36
            "docs/audits/2026-11-17/controles/verification-integree/identites-838-registre.csv": {"python"},
            "dashboard/frontend/src/components/MatchNav.jsx": {"python", "deploy"},  # renamed: the old path
        }
        for path, zones in cases.items():
            with self.subTest(path):
                self.assertTrue(zones <= needed(path), needed(path))

    def test_h2b_a_shared_fixture_runs_every_suite_that_reads_fixtures(self):
        # Codex's review of #247 (af2b636): match-families.test.mjs reads match_m_08LEIz/${name}, a path no literal names.
        self.assertEqual(needed("backend/tests/fixtures/match_m_08LEIz/events.json") & {"python", "deploy", "api", "site"},
                         {"python", "deploy", "api", "site"})

    def test_h3_a_path_no_rule_knows_runs_everything(self):
        self.assertEqual(needed("dashboard/frontend/src/styles.css", "Makefile"), set(changed_suites.ZONES))
        self.assertEqual(needed(".gitignore"), set(changed_suites.ZONES))

    def test_h4_the_cli_reads_git_s_nul_separated_list(self):
        import subprocess
        out = subprocess.run([sys.executable, str(ROOT / "backend/ci/changed_suites.py"), "-z"], capture_output=True,
                             text=True, input="dashboard/frontend/src/styles.css\0tests/a b.test.mjs\0", check=True).stdout
        self.assertEqual(out.splitlines(), ["suites=[]", "parts=[]", "site=true", "infra=false", "image=false", "package=false"])

    def test_i_the_two_parts_are_the_whole_discovery_once(self):
        ids = lambda part: [t.id() for t in python_suites.tests(python_suites.part(part))]
        whole, python, deploy = ids("all"), ids("python"), ids("deploy")
        self.assertEqual(sorted(python + deploy), sorted(whole))
        self.assertFalse(set(python) & set(deploy))
        self.assertEqual({i.split(".")[0] for i in deploy}, set(changed_suites.DEPLOY_MODULES))
        self.assertIn("test_ci_zones.ZonesTest.test_i_the_two_parts_are_the_whole_discovery_once", python)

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
        self.assertEqual(parts, ["python-1", "python-2", "python-3", "python-4", "deploy-1", "deploy-2", "deploy-3", "deploy-4", "api-1", "api-2"])

    def test_i3_a_part_keeps_its_units_whole_and_in_discovery_order(self):
        order = {i: n for n, i in enumerate(t.id() for t in python_suites.discover())}
        owner = {}
        for name in python_suites.names()[3:]:
            found = [t.id() for t in python_suites.tests(python_suites.part(name))]
            self.assertEqual(found, sorted(found, key=order.get), name)
            for unit in {durations.unit(i) for i in found}:
                # A method of UNIT_BY_METHOD, or a whole module elsewhere, is never split between two parts.
                self.assertEqual(owner.setdefault(unit, name), name, unit)
        self.assertIn("test_deploy_flow.DeployFlowTest.test_GH157_x_runtask_refused_lost_unknown_missing_and_past_its_window", owner)
        self.assertTrue(any(u.startswith("test_account_deploy.") for u in owner), "test_account_deploy split by method")
        self.assertTrue(any(u.startswith("test_panna_deploy.") for u in owner), "test_panna_deploy split by method")
        self.assertTrue(any(u.startswith("test_panna.") for u in owner), "test_panna split by method")
        self.assertTrue(any(u.startswith("test_panna_s1.") for u in owner), "test_panna_s1 split by method")

    def test_i4_the_parts_are_balanced_by_measured_time_and_a_new_unit_weighs_the_median(self):
        self.assertEqual(python_suites.assign(["a", "b", "c", "d"], 2, {"a": 5, "b": 4, "c": 3, "d": 2}),
                         {"a": 1, "b": 2, "c": 2, "d": 1})
        # An unknown unit weighs the median of the known ones (3), ties broken by id.
        self.assertEqual(python_suites.assign(["x", "a", "b"], 2, {"a": 5, "b": 1}), {"a": 1, "x": 2, "b": 2})
        weights = json.loads(python_suites.DURATIONS.read_text())
        for group, count in (("python", changed_suites.PARTS["python"]), ("deploy", changed_suites.PARTS["deploy"])):
            tests = [t for t in python_suites.discover() if python_suites.group(t) == group]
            units = sorted({durations.unit(t.id()) for t in tests})
            known = [u for u in units if u in weights]
            # The file still describes the suites: a refresh is due once a fifth of the time is guessed.
            self.assertGreaterEqual(len(known), 0.8 * len(units), f"durations.json is stale for {group}")
            loads = [0.0] * count
            default = statistics.median(weights[u] for u in known)
            for u, i in python_suites.assign(units, count, weights).items():
                loads[i - 1] += weights.get(u, default)
            self.assertLess(max(loads), 1.25 * sum(loads) / count, (group, loads))

    def test_i5_a_module_that_fails_to_import_fails_every_part_before_any_test(self):
        import subprocess
        import tempfile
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


class WorkflowTest(unittest.TestCase):
    def test_j_ci_yml_feeds_the_zones_to_its_jobs(self):
        self.assertIn("python3 backend/ci/changed_suites.py", CI)
        self.assertIn("git diff --name-only --no-renames -z", CI)
        self.assertRegex(CI, r"github\.ref == 'refs/heads/main'")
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
        for zone in ("site", "infra", "image", "package"):
            self.assertIn(f"if: needs.changes.outputs.{zone} == 'true'", CI)
        self.assertIn("run: python backend/ci/python_suites.py ${{ matrix.part }}", CI)
        self.assertEqual(set(json.loads(re.search(r'suites=(\[.*\])', changed_suites.outputs(set(changed_suites.ZONES))).group(1))),
                         set(changed_suites.SUITES))

    def test_k_ci_yml_dead_triggers_conditional_setup_and_guards(self):
        # #205: dead legacy branch pattern removed.
        self.assertNotIn("claude/v2-", CI)
        # Conditional heavy setup: pyarrow only for python-* shards running panna tests, npm ci skipped on deploy-*.
        self.assertIn("backend/panna/requirements.txt", CI)
        self.assertRegex(CI, r"startsWith\(matrix\.part,\s*'python-'\)")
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
        all_dbs = test_databases.selected("all")
        self.assertEqual(set(api_dbs), {"VEGA_V2_API_NODE_TEST_DSN", "VEGA_V2_ACCOUNT_TEST_DSN"})
        self.assertEqual(set(deploy_dbs), {"VEGA_V2_DEPLOY_FLOW_TEST_DSN"})
        self.assertEqual(set(api_dbs) | set(deploy_dbs) | set(python_dbs), set(all_dbs))
        self.assertEqual(all_dbs, test_databases.SUITES)

    def test_m_api_sharding_coverage_balance_and_isolation(self):
        import subprocess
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
        self.assertGreaterEqual(len(known), 0.8 * len(units), "durations.json missing API file timings")
        loads = [0.0] * changed_suites.PARTS["api"]
        default = statistics.median(weights[u] for u in known)
        for u, idx in python_suites.assign(units, changed_suites.PARTS["api"], weights).items():
            loads[idx - 1] += weights.get(u, default)
        self.assertLess(max(loads), 1.25 * sum(loads) / len(loads), ("api", loads))
        # Unknown shard is refused.
        bad = subprocess.run([sys.executable, str(ROOT / "backend/ci/api_suites.py"), "api-9"], capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        # Wrong local DB must be refused BEFORE invoking seed.py (CI-3 / Codex P2).
        import os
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
        # Every referenced Python test DB is covered by at least one shard.
        self.assertIn("VEGA_V2_PANNA_TEST_DSN", py_union)
        self.assertIn("VEGA_V2_STORE_TEST_DSN", py_union)
        # Standalone CLI/import without PYTHONPATH=backend must resolve python-* parts cleanly (CI-7).
        import os
        import subprocess
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        probe = subprocess.run(
            [sys.executable, "-c",
             f"import sys; sys.path.insert(0, {str(ROOT / 'backend/ci')!r}); "
             "import test_databases; d = test_databases.selected('python', part='python-4'); "
             "assert d and len(d) < len(test_databases.PYTHON_KEYS), d"],
            cwd=ROOT, env=clean_env, capture_output=True, text=True,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)

    def test_o_ci_yml_perf_optimisations(self):
        # Sharded API parts accepted by Changed zones regex and unique artifact names.
        self.assertIn("api-[0-9]+", CI)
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
        self.assertRegex(CI, r"test_panna")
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
