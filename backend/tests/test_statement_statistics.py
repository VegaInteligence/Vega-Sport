"""The statements' statistics of vega_v2, the logins' passwords and the PostgreSQL log (FAILURE_MODES_OPTIMISATIONS.md
GH171, written before these tests).

On a disposable local PostgreSQL 18 whose server preloads pg_stat_statements as database.yaml does
(VEGA_V2_STATEMENTS_TEST_DSN, database vega_v2_statements_test; CI preloads it too): a database cloned from
template_base.fresh(DSN), followed by `python -m vega.migrate` for login password rotation. The server's log is read
from its container for GH171-l..n (VEGA_V2_PG_CONTAINER: a container name or id for `docker logs`; CI's service
container). Rerun: PYTHONPATH=backend:backend/tests python3 -m unittest -v test_statement_statistics
"""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import signal
import time
import unittest
from urllib.parse import urlsplit, urlunsplit

from prerequisites import required
from template_base import fresh

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
MIGRATION = "179_statement_statistics.sql"
DSN = os.environ.get("VEGA_V2_STATEMENTS_TEST_DSN")
CONTAINER = os.environ.get("VEGA_V2_PG_CONTAINER")
DATABASE_YAML = (REPO / "infra/aws/database.yaml").read_text()
ROLES_YAML = (REPO / "infra/aws/deploy-roles.yaml").read_text()
PASSWORDS = {"V2_COLLECT_PASSWORD": "collectPWmarker" + "c" * 24, "V2_CALC_PASSWORD": "calcPWmarker" + "k" * 24,
             "V2_READ_PASSWORD": "readPWmarker" + "r" * 24}
COLUMNS = ["queryid", "command", "login", "toplevel", "calls", "rows", "total_ms", "mean_ms", "max_ms",
           "shared_blks_hit", "shared_blks_read", "temp_blks_written"]

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None


def local(dsn):
    target = urlsplit(dsn or "")
    return target.hostname in ("127.0.0.1", "localhost", "::1") and target.path == "/vega_v2_statements_test"


def run_migrate(backend, dsn, passwords=None, check=True):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": str(backend), "V2_MIGRATION_DATABASE_URL": dsn,
           **(passwords or {})}
    done = subprocess.run([sys.executable, "-m", "vega.migrate"], cwd=backend, env=env, capture_output=True, text=True, timeout=600)
    if not check:
        return done
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout.strip()


# What a server can hold of a role's password statement: its clear password, or a verifier (SCRAM or MD5).
VERIFIER = re.compile(r"SCRAM-SHA-256\$|md5[0-9a-f]{32}")
# RDS's administrator played by a login that is not a superuser (CREATEROLE, ADMIN on the logins and roles it rotates,
# as RDS's master holds them). Fictitious values.
ADMIN, ADMIN_PASSWORD = "vega_statements_admin", "adminFictive" + "a" * 20
USED = 20
# The worst settings a server can hold before its group applies (GH171-l, n).
WORST = {"pg_stat_statements.track": "all", "pg_stat_statements.track_utility": "on", "log_statement": "all",
         "log_min_duration_statement": "0", "log_error_verbosity": "verbose", "log_lock_waits": "on",
         "log_parameter_max_length": "-1", "log_parameter_max_length_on_error": "-1", "log_min_error_statement": "info",
         "deadlock_timeout": "200ms"}


def group_settings():
    """database.yaml's parameter group, the values a base can take (GH171-m): RDS's settings, not invented ones."""
    group = re.search(r"\n  Parameters:\n    Type: AWS::RDS::DBParameterGroup\n(?:    .*\n)+", DATABASE_YAML).group(0)
    values = dict(re.findall(r"\n        ([a-z_.]+): '?([^'\n]+)'?", group))
    # shared_preload_libraries (static), autovacuum_work_mem (cluster-level sighup), and rds.* (RDS's own)
    # cannot be set per database with ALTER DATABASE ... SET.
    return {
        k: v
        for k, v in values.items()
        if k not in ("shared_preload_libraries", "autovacuum_work_mem") and not k.startswith("rds.")
    }


def as_login(login, password):
    target = urlsplit(DSN)
    return urlunsplit(target._replace(netloc=f"{login}:{password}@{target.hostname}:{target.port}"))


def logs_in(login, password):
    try:
        with psycopg.connect(as_login(login, password), autocommit=True) as c:
            return c.execute("SELECT current_user").fetchone()[0] == login
    except psycopg.OperationalError:
        return False


def server_log(since):
    """The server's log (its container's output) from `since` (epoch seconds) on."""
    done = subprocess.run(["docker", "logs", "--since", str(since), CONTAINER], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-500:]
    return done.stdout + done.stderr


def preloaded(conn):
    return "pg_stat_statements" in conn.execute("SHOW shared_preload_libraries").fetchone()[0]


def recorded(conn, needle):
    """Statements of the whole server holding `needle` (as a superuser sees them)."""
    return conn.execute(
        f"SELECT query FROM {extension_schema(conn)}.pg_stat_statements(true) WHERE strpos(query, %s) > 0", (needle,)).fetchall()


def extension_schema(conn):
    row = conn.execute("SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace "
                       "WHERE e.extname = 'pg_stat_statements'").fetchone()
    return row[0] if row else None


@required(psycopg is not None and local(DSN), "VEGA_V2_STATEMENTS_TEST_DSN, a local vega_v2_statements_test base, and psycopg")
class StatementStatisticsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The logins are the server's, not the base's: the ones these tests create are dropped after them
        # (test_roles counts the vega_v2_* logins of the whole server).
        cls.db = fresh(DSN)
        cls.logins_before = {r for (r,) in cls.db.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE 'vega\\_v2\\_%'").fetchall()}
        cls.preloaded = preloaded(cls.db)
        # Innocent reads kept across rotations (checked by GH171-m): used often enough to outlast eviction.
        if cls.preloaded:
            for _ in range(USED):
                cls.db.execute("SELECT 'r' AS role, 'p' AS password").fetchone()
                cls.db.execute('SELECT current_user AS "user", \'x\' AS password').fetchone()
        cls.deployed = run_migrate(ROOT, DSN, PASSWORDS)
        # Everything read from the module is read here, before the other tests migrate other bases.
        cls.hits = {}
        if cls.preloaded and extension_schema(cls.db):
            for needle in (*PASSWORDS.values(), "PWmarker"):
                cls.hits[needle] = recorded(cls.db, needle)

    @classmethod
    def entries(cls):
        """This base's entries of the module: (login, text with spaces folded, calls)."""
        return [(login, re.sub(r"\s+", " ", q), calls) for login, q, calls in cls.db.execute(
            f"SELECT r.rolname, s.query, s.calls FROM {extension_schema(cls.db)}.pg_stat_statements(true) s "
            "JOIN pg_roles r ON r.oid = s.userid WHERE s.dbid = (SELECT oid FROM pg_database WHERE datname = current_database())").fetchall()]

    @classmethod
    def tearDownClass(cls):
        cls.drop_administrator()
        for login in sorted({"vega_v2_collect", "vega_v2_calc", "vega_v2_read"} - cls.logins_before):
            cls.db.execute(f'DROP ROLE IF EXISTS "{login}"')
        cls.db.close()

    # --- GH171-a: the extension and view without query text -----------------------------------------------------------

    def test_GH171_a_the_extension_and_the_view_without_the_text(self):
        self.assertRegex(self.deployed, r"^migrations applied=0 total=\d+ logins=vega_v2_collect,vega_v2_calc,vega_v2_read$")
        self.assertIsNotNone(extension_schema(self.db), "no pg_stat_statements in vega_v2")
        columns = [c for (c,) in self.db.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'ops' AND table_name = 'statement_stats' "
            "ORDER BY ordinal_position").fetchall()]
        self.assertEqual(columns, COLUMNS)
        source = (ROOT / "sql" / MIGRATION).read_text()
        self.assertRegex(source, r"(?m)^-- vega:online$", "179 is additive: applied while the collection runs (GH157)")

    # --- GH171-e, g: who reads it, and no password --------------------------------------------------------------------

    def test_GH171_e_no_grant_of_the_view_or_the_extension(self):
        schema = extension_schema(self.db)
        x = self.db.execute
        x("DROP ROLE IF EXISTS vega_statements_nobody")
        x("CREATE ROLE vega_statements_nobody")
        self.addCleanup(x, "DROP ROLE IF EXISTS vega_statements_nobody")
        for role in ("vega_statements_nobody", "vega_collect", "vega_calc", "vega_read"):
            with self.subTest(role=role):
                self.assertFalse(x("SELECT has_table_privilege(%s, 'ops.statement_stats', 'SELECT')", (role,)).fetchone()[0])
                for view in ("pg_stat_statements", "pg_stat_statements_info"):
                    self.assertFalse(x("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, f"{schema}.{view}")).fetchone()[0], view)
                for function in ("pg_stat_statements(boolean)", "pg_stat_statements_info()", "pg_stat_statements_reset(oid,oid,bigint,boolean)"):
                    self.assertFalse(x("SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, f"{schema}.{function}")).fetchone()[0], function)

    def test_GH171_g_the_logins_work_and_no_password_is_recorded(self):
        self.assertTrue(self.preloaded, "the server must preload pg_stat_statements, as database.yaml does (ci.yml)")
        target = urlsplit(DSN)
        for role, key in (("collect", "V2_COLLECT_PASSWORD"), ("calc", "V2_CALC_PASSWORD"), ("read", "V2_READ_PASSWORD")):
            with self.subTest(role=role):
                login = urlunsplit(target._replace(netloc=f"vega_v2_{role}:{PASSWORDS[key]}@{target.hostname}:{target.port}"))
                with psycopg.connect(login, autocommit=True) as c:
                    self.assertEqual(c.execute("SELECT current_user").fetchone()[0], f"vega_v2_{role}")
                self.assertEqual(len(self.hits.get(PASSWORDS[key], ["no extension"])), 0, f"the password of vega_v2_{role} is in pg_stat_statements")
        self.assertEqual(len(self.hits.get("PWmarker", ["no extension"])), 0)

    # --- GH171-l, m, n: no secret of a rotation kept ------------------------------------------------------------------

    # Helpers of GH171-l, m, n: settings for this base's new sessions, the administrator, a rotation, a held row, and
    # what the module and the log hold of the secrets.
    def settle(self, settings):
        for key, value in settings.items():
            self.db.execute(f"ALTER DATABASE vega_v2_statements_test SET {key} = '{value}'")
        self.addCleanup(self.db.execute, "ALTER DATABASE vega_v2_statements_test RESET ALL")

    @classmethod
    def drop_administrator(cls):
        if cls.db.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ADMIN,)).fetchone():
            # Its two grants in this base, the memberships it granted while rotating (the superuser's own grants of the
            # same memberships stay), then the login.
            cls.db.execute(f"REVOKE ALL ON ops.schema_migrations FROM {ADMIN}")
            cls.db.execute(f"REVOKE ALL ON SCHEMA ops FROM {ADMIN}")
            for role in ("collect", "calc", "read"):
                if cls.db.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (f"vega_v2_{role}",)).fetchone():
                    cls.db.execute(f"REVOKE vega_{role} FROM vega_v2_{role} GRANTED BY {ADMIN}")
            cls.db.execute(f"DROP ROLE {ADMIN}")

    def administrator(self):
        from psycopg import sql
        x = self.db.execute
        self.drop_administrator()
        x(sql.SQL("CREATE ROLE {} LOGIN CREATEROLE NOSUPERUSER PASSWORD {}").format(sql.Identifier(ADMIN), sql.Literal(ADMIN_PASSWORD)))
        for role in ("vega_v2_collect", "vega_v2_calc", "vega_v2_read", "vega_collect", "vega_calc", "vega_read"):
            x(f"GRANT {role} TO {ADMIN} WITH ADMIN OPTION")
        x(f"GRANT USAGE ON SCHEMA ops TO {ADMIN}")
        x(f"GRANT SELECT ON ops.schema_migrations TO {ADMIN}")
        self.assertFalse(x(f"SELECT rolsuper FROM pg_roles WHERE rolname = '{ADMIN}'").fetchone()[0])
        return as_login(ADMIN, ADMIN_PASSWORD)

    def rotation(self, dsn, passwords, wait=True):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": str(ROOT), "V2_MIGRATION_DATABASE_URL": dsn, **passwords}
        process = subprocess.Popen([sys.executable, "-m", "vega.migrate"], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if not wait:
            return process
        out, err = process.communicate(timeout=300)
        return process.returncode, out + err

    def hold(self, login):
        """Another session holds the login's row until rolled back."""
        holder = psycopg.connect(DSN)
        holder.execute(f"ALTER ROLE {login} CONNECTION LIMIT 7")
        self.addCleanup(holder.close)
        return holder

    def waiting(self, user, timeout=20):
        """The pid of `user`'s backend once it waits on a lock."""
        for _ in range(int(timeout / 0.02)):
            row = self.db.execute("SELECT pid FROM pg_stat_activity WHERE usename = %s AND wait_event_type = 'Lock'", (user,)).fetchone()
            if row:
                return row[0]
            time.sleep(0.02)
        self.fail(f"{user} never waited on a lock")

    def assert_nothing_kept(self, secrets, since, what):
        texts = [q for (q,) in self.db.execute(
            f"SELECT query FROM {extension_schema(self.db)}.pg_stat_statements(true) "
            "WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())").fetchall()]
        for text in texts:
            self.assertFalse([s for s in secrets if s in text] or VERIFIER.search(text), f"{what}: pg_stat_statements holds {text[:200]}")
        time.sleep(0.5)
        for line in server_log(since).splitlines():
            self.assertFalse([s for s in secrets if s in line] or VERIFIER.search(line), f"{what}: the log holds {line[:200]}")

    @required(CONTAINER is not None and shutil.which("docker") is not None,
              "VEGA_V2_PG_CONTAINER (the local server's container) and docker, to read the server's log")
    def test_GH171_l_an_administrator_without_the_secure_mode_is_refused_before_anything_is_sent(self):
        self.assertTrue(self.preloaded, "the server must preload pg_stat_statements, as database.yaml does (ci.yml)")
        since = int(time.time()) - 2
        admin = self.administrator()
        self.settle(WORST)
        rotated = {"V2_COLLECT_PASSWORD": "lCollectPWmarkerRot" + "c" * 12, "V2_CALC_PASSWORD": "lCalcPWmarkerRot" + "k" * 12,
                   "V2_READ_PASSWORD": "lReadPWmarkerRot" + "r" * 12}
        holder = self.hold("vega_v2_read")
        try:
            code, out = self.rotation(admin, rotated)
        finally:
            holder.rollback()
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"LOGINS_REFUSED .*log_error_verbosity is verbose")
        self.assertRegex(out, r"pg_stat_statements\.track_utility is on")
        self.assert_nothing_kept(list(rotated.values()), since, "refused")
        for role, key in (("collect", "V2_COLLECT_PASSWORD"), ("calc", "V2_CALC_PASSWORD"), ("read", "V2_READ_PASSWORD")):
            self.assertTrue(logs_in(f"vega_v2_{role}", PASSWORDS[key]), f"vega_v2_{role} keeps its password")

    @required(CONTAINER is not None and shutil.which("docker") is not None,
              "VEGA_V2_PG_CONTAINER (the local server's container) and docker, to read the server's log")
    def test_GH171_m_an_administrator_under_the_group_s_settings_fails_cancels_and_retries_without_a_trace(self):
        self.assertTrue(self.preloaded, "the server must preload pg_stat_statements, as database.yaml does (ci.yml)")
        since = int(time.time()) - 2
        admin = self.administrator()
        group = group_settings()
        self.assertEqual((group["pg_stat_statements.track_utility"], group["log_error_verbosity"]), ("0", "terse"))
        self.settle({**group, "deadlock_timeout": "4s"})  # a lock wait long enough to act during it
        before = {(login, text): calls for login, text, calls in self.entries()}
        secrets, old = [], dict(PASSWORDS)

        def passwords(tag):
            new = {"V2_COLLECT_PASSWORD": f"m{tag}CollectPWmarker" + "c" * 10, "V2_CALC_PASSWORD": f"m{tag}CalcPWmarker" + "k" * 10,
                   "V2_READ_PASSWORD": f"m{tag}ReadPWmarker" + "r" * 10}
            secrets.extend(new.values())
            return new

        def still(passwords_now, what):
            for role, key in (("collect", "V2_COLLECT_PASSWORD"), ("calc", "V2_CALC_PASSWORD"), ("read", "V2_READ_PASSWORD")):
                self.assertTrue(logs_in(f"vega_v2_{role}", passwords_now[key]), f"{what}: vega_v2_{role}'s password")

        # The last login's row held: the first two set, the third refused, all rolled back.
        holder = self.hold("vega_v2_read")
        code, out = self.rotation(admin, passwords("a"))
        holder.rollback()
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"the password of vega_v2_read could not be set \(55P03\)")
        self.assert_nothing_kept(secrets, since, "failed on the last login")
        still(old, "failed on the last login")
        # Cancelled during its nested statement (the client's cancel).
        holder = self.hold("vega_v2_read")
        process = self.rotation(admin, passwords("b"), wait=False)
        pid = self.waiting(ADMIN)
        self.db.execute("SELECT pg_cancel_backend(%s)", (pid,))
        out = "".join(process.communicate(timeout=60))
        holder.rollback()
        self.assertEqual(process.returncode, 1, out)
        self.assertRegex(out, r"the password of vega_v2_read could not be set \(57014\)")
        self.assert_nothing_kept(secrets, since, "cancelled")
        still(old, "cancelled")
        # Stopped by its own statement_timeout.
        self.db.execute(f"ALTER ROLE {ADMIN} SET statement_timeout = '700ms'")
        holder = self.hold("vega_v2_read")
        code, out = self.rotation(admin, passwords("c"))
        holder.rollback()
        self.db.execute(f"ALTER ROLE {ADMIN} RESET statement_timeout")
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"the password of vega_v2_read could not be set \(57014\)")
        self.assert_nothing_kept(secrets, since, "timed out")
        still(old, "timed out")
        # Its client killed mid-rotation, the server's session left to end.
        holder = self.hold("vega_v2_read")
        process = self.rotation(admin, passwords("d"), wait=False)
        pid = self.waiting(ADMIN)
        process.send_signal(signal.SIGKILL)
        process.communicate(timeout=60)
        holder.rollback()
        for _ in range(500):
            if not self.db.execute("SELECT 1 FROM pg_stat_activity WHERE pid = %s", (pid,)).fetchone():
                break
            time.sleep(0.02)
        self.assert_nothing_kept(secrets, since, "client killed")
        still(old, "client killed")
        # Two rotations at once: one of them at least sets its passwords.
        a, b = passwords("e"), passwords("f")
        first, second = self.rotation(admin, a, wait=False), self.rotation(admin, b, wait=False)
        outs = ["".join(p.communicate(timeout=120)) for p in (first, second)]
        self.assertIn(0, (first.returncode, second.returncode), outs)
        self.assert_nothing_kept(secrets, since, "two at once")
        # The retry, then a second rotation: the new passwords log in, innocent entries keep their counts (no purge).
        for tag in ("g", "h"):
            new = passwords(tag)
            code, out = self.rotation(admin, new)
            self.assertEqual(code, 0, out)
            self.assertRegex(out, r"logins=vega_v2_collect,vega_v2_calc,vega_v2_read$")
            self.assert_nothing_kept(secrets, since, f"rotation {tag}")
            still(new, f"rotation {tag}")
        after = {(login, text): calls for login, text, calls in self.entries()}
        innocent = [key for key in before if "AS role" in key[1] or "AS password" in key[1]]
        self.assertTrue(innocent, before)
        for key in innocent:
            self.assertEqual(after.get(key), before[key], f"{key}: an innocent entry kept its count")
        # The logins as the class found them, for the other tests.
        self.assertEqual(self.rotation(DSN, PASSWORDS)[0], 0)

    @required(CONTAINER is not None and shutil.which("docker") is not None,
              "VEGA_V2_PG_CONTAINER (the local server's container) and docker, to read the server's log")
    def test_GH171_n_a_superuser_sets_the_secure_mode_for_its_transaction(self):
        self.assertTrue(self.preloaded, "the server must preload pg_stat_statements, as database.yaml does (ci.yml)")
        since = int(time.time()) - 2
        self.settle(WORST)
        failing = {"V2_COLLECT_PASSWORD": "nFailCollectPWmarker" + "c" * 10, "V2_CALC_PASSWORD": "nFailCalcPWmarker" + "k" * 10,
                   "V2_READ_PASSWORD": "nFailReadPWmarker" + "r" * 10}
        holder = self.hold("vega_v2_read")
        code, out = self.rotation(DSN, failing)
        holder.rollback()
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"the password of vega_v2_read could not be set \(55P03\)")
        self.assert_nothing_kept(list(failing.values()), since, "failed")
        done = {"V2_COLLECT_PASSWORD": "nDoneCollectPWmarker" + "c" * 10, "V2_CALC_PASSWORD": "nDoneCalcPWmarker" + "k" * 10,
                "V2_READ_PASSWORD": "nDoneReadPWmarker" + "r" * 10}
        code, out = self.rotation(DSN, done)
        self.assertEqual(code, 0, out)
        self.assert_nothing_kept(list(failing.values()) + list(done.values()), since, "succeeded")
        self.assertTrue(logs_in("vega_v2_read", done["V2_READ_PASSWORD"]))
        # The logins as the class found them, for the other tests.
        self.assertEqual(self.rotation(DSN, PASSWORDS)[0], 0)

    # --- GH171-i, j: the templates -----------------------------------------------------------------------------------

    def test_GH171_i_the_parameter_group_and_the_instance(self):
        group = re.search(r"\n  Parameters:\n    Type: AWS::RDS::DBParameterGroup\n(?:    .*\n)+", DATABASE_YAML).group(0)
        settings = dict(re.findall(r"\n        ([a-z_.]+): '?([^'\n]+)'?", group))
        self.assertEqual(settings.get("shared_preload_libraries"), "pg_stat_statements", "unchanged: a static parameter (a restart)")
        expected = {"pg_stat_statements.track": "all", "pg_stat_statements.track_utility": "0", "track_io_timing": "1",
                    "log_parameter_max_length": "0", "log_parameter_max_length_on_error": "0", "log_error_verbosity": "terse",
                    "log_lock_waits": "1", "log_temp_files": "10240", "log_min_duration_statement": "2000"}
        for key, value in expected.items():
            self.assertEqual(settings.get(key), value, key)
        self.assertFalse([key for key in settings if key.startswith("auto_explain")], "no auto_explain setting")
        instance = re.search(r"\n  Database:\n    Type: AWS::RDS::DBInstance\n(?:    .*\n)+", DATABASE_YAML).group(0)
        self.assertRegex(instance, r"\n      EnablePerformanceInsights: !If \[HasInsights, true, false\]\n")
        self.assertRegex(instance, r"\n      PerformanceInsightsRetentionPeriod: !If \[HasInsights, 7, !Ref AWS::NoValue\]\n")
        self.assertRegex(instance, r"\n      DatabaseInsightsMode: !If \[HasInsights, standard, !Ref AWS::NoValue\]\n")
        self.assertRegex(instance, r"\n      EnableCloudwatchLogsExports: \[postgresql\]\n")
        self.assertRegex(instance, r"\n    DependsOn: PostgresqlLog\n")
        log = re.search(r"\n  PostgresqlLog:\n    Type: AWS::Logs::LogGroup\n(?:    .*\n)+", DATABASE_YAML).group(0)
        self.assertIn("LogGroupName: /aws/rds/instance/vega-football-db-postgres/postgresql", log)
        self.assertIn("RetentionInDays: 14", log)
        self.assertRegex(DATABASE_YAML, r"HasInsights: !Not \[!Or \[!Equals \[!Ref InstanceClass, db\.t4g\.micro\], !Equals \[!Ref InstanceClass, db\.t4g\.small\]\]\]")

    def test_GH171_j_the_cloudformation_role_may_create_the_log_group_only(self):
        logs = re.search(r"- Sid: Logs\n(?:(?!\s+- Sid:).*\n)+", ROLES_YAML).group(0)
        self.assertIn("log-group:/aws/rds/instance/vega-football-db-postgres/postgresql*", logs)
        self.assertNotRegex(logs, r"log-group:/aws/rds/\*")


if __name__ == "__main__":
    unittest.main()
