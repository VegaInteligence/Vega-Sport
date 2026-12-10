"""Stateful stand-ins of the tools infra/aws/deploy.sh calls, for its end-to-end tests (test_deploy_flow.py,
test_account_deploy.py; FAILURE_MODES_OPTIMISATIONS.md GH157/GH158).

One program, run under the names `aws`, `docker`, `python3`, `node` and `npm` (bin/<name> wrappers made by
`install`). Everything it knows and changes is one JSON state file (FAKE_STATE); every call is appended to FAKE_LOG.

- aws: CloudFormation stacks (status, parameters and the template's parameter keys, outputs; `deploy` keeps a previous
  value for a parameter it is not given, `update-stack --use-previous-template` resets one it is not given, as
  CloudFormation does), the worker stack's two services modelled from its parameters (desired count, task definition
  revision, starts, stops, replacements, a timeline), ECR (repository, images), ECS one-off tasks (the migrate task
  runs the real `python -m vega.migrate` of the image's own tree on FAKE_STATE's database, or a scripted exit code),
  SSM parameters with versions, S3 objects with conditional writes (If-None-Match, If-Match: 412). Errors are the CLI's
  (`An error occurred (<Code>) when calling the <Operation> operation: …`, exit 254). `denied` lists refusals.
- docker: `build --target context --output type=local` runs the real Docker (BuildKit's context, FAKE_DOCKER_REAL);
  `build -t …` keeps a copy of the built tree as the image; `push` puts it in ECR; `login` reads its token.
- python3: infra/aws/package_api.py writes a stand-in package; the other infra scripts run with the real Python.
- node: the real Node for infra/aws/*.mjs when FAKE_NODE_REAL is set, else a run that passed; npm: nothing.
- gh: `gh api repos/<owner>/<repo>/actions/runs/<run>/attempts/<attempt> --jq .status`, from `github` ("<run>-<attempt>":
  status), else GitHub's 404.

Reviews of 26 Nov 2026 (FAILURE_MODES_OPTIMISATIONS.md GH157.3): two Deploys may share one world (one FAKE_STATE):
every call holds a lock on it; `faults.pause` ({run, call, stack?, when_stack?}) suspends one run (its FAKE_RUN, else
GITHUB_RUN_ID) at one call, before the call does anything, until <FAKE_STATE>.resume exists, as a stopped process would.
CloudFormation: `faults.in_progress` ({stack: n}) shows a stack UPDATE_IN_PROGRESS to its next n status reads and refuses
a change meanwhile; a stack REVIEW_IN_PROGRESS (a creating change set never executed) is created anew by `deploy`;
`faults.deploy` "applied-lost" applies a change then loses the answer (exit 255, no error code), once. The worker stack
registers a task definition revision of vega-v2-migrate for each image its tasks take (`taskdefs`, its output
MigrationTaskDefinition). ECS one-off tasks: RunTask's answer `[tasks[0].taskArn, failures[0].reason]`; `faults.runtask`
(consumed in order, one per request): "refused" (no task, a failure), "lost" (the task created, the answer lost),
"unknown" (nothing done, no answer), "denied" (IAM refuses the call, whatever its token). One invocation of the CLI
sends up to AWS_MAX_ATTEMPTS requests (3 unset, the CLI v2's standard retry mode): after a timeout ("lost", "unknown")
it sends the request again, and only the last answer is the invocation's (counter-review of 06 h 28); each `aws` call
logs AWS_MAX_ATTEMPTS when its environment sets it. `faults.fresh_missing` (n): a migrate task just
created is not visible to DescribeTasks and ListTasks for its next n reads (MISSING); a task definition by revision runs
that revision's image; `startedBy` and `clientToken` are kept (a
request repeated with one token returns its task); `faults.migrate_running` ({"full"|"online": rounds}) keeps a migrate
task RUNNING for that many rounds of the waiter; `faults.list_lag` (n) answers the next n ListTasks by token empty, as
an eventually consistent list; a task marked `missing` answers MISSING; `overlaps` records a migrate task started while
another ran; no worker stack, no cluster. SSM keeps each region's parameters apart (`<region>:<name>` outside the
default region) and deletes. `faults.build_fail`: the image build fails. `faults.no_machine_identity`: the machine has
no identity of its own (`infra/aws/run_lock.py host` runs for real, its sources absent; GH157-af).

VI-135 (the worker-only Deploy): `docker pull` of a tag of vega-v2-worker answers as the registry does (refused when
`denied` names ecr:GetDownloadUrlForLayer, the grant the deploy role lacked; "manifest unknown" for a tag ECR does not
hold); `docker create` makes a container of a known image that never starts, `docker cp <id>:/app -` streams its /app as
a tar (sql, account/sql and panna/sql, from the image's backend/ tree, as backend/Dockerfile copies them), `docker rm`
removes it (`containers`). `update-stack` of the worker stack gives its task definition outputs the services' new
revisions, as `deploy` does; `faults["update-stack"]` "applied-lost" applies a change then loses the answer, once.
"""
import atexit
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import select
import shutil
import socket
import socketserver
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

HERE = Path(__file__).resolve()
NAMES = ("aws", "docker", "python3", "node", "npm", "gh")


class _Hang(Exception):
    """Raised after releasing locks when a fault asks the call to hang until killed or elapsed."""

    def __init__(self, seconds):
        self.seconds = seconds


class _ClientDisconnected(Exception):
    """Raised when a paused daemon client closes its socket (e.g. killed by SIGKILL) before resuming."""


_EXEC_LOCK = threading.Lock()
_DAEMON_LOCK = threading.Lock()
_DAEMON = None
_SHIM_CACHE = None

# Minimal POSIX C99 client shim: forwards aws/npm/gh and non-BuildKit docker calls over a Unix domain socket to the
# in-process Python daemon (~0.4 ms/call vs ~50 ms Python interpreter startup x ~180 calls per deploy.sh run).
# Calls that may exec real binaries (python3, node, docker build --target context, aws ecs run-task) exec Python directly.
_SHIM_C = r'''
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

extern char **environ;

static int write_all(int fd, const void *buf, size_t n) {
    const unsigned char *p = (const unsigned char *)buf;
    while (n > 0) {
        ssize_t w = write(fd, p, n);
        if (w < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        p += (size_t)w;
        n -= (size_t)w;
    }
    return 0;
}

static int read_all(int fd, void *buf, size_t n) {
    unsigned char *p = (unsigned char *)buf;
    while (n > 0) {
        ssize_t r = read(fd, p, n);
        if (r < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (r == 0) return -1;
        p += (size_t)r;
        n -= (size_t)r;
    }
    return 0;
}

static void exec_python(const char *tool, int argc, char **argv) {
    char **nargv = (char **)malloc((size_t)(argc + 5) * sizeof(char *));
    if (!nargv) _exit(127);
    char code[1024];
    snprintf(code, sizeof(code),
             "import sys; sys.path.insert(0, '%s'); import deploy_fakes; deploy_fakes.cli('%s')",
             FAKE_DIR, tool);
    nargv[0] = (char *)FAKE_PYTHON;
    nargv[1] = (char *)"-c";
    nargv[2] = code;
    for (int i = 1; i < argc; i++) nargv[2 + i] = argv[i];
    nargv[2 + argc] = NULL;
    execv(FAKE_PYTHON, nargv);
    _exit(127);
}

int main(int argc, char **argv) {
    const char *base = strrchr(argv[0], '/');
    const char *tool = base ? base + 1 : argv[0];

    /* Always delegate tools that exec real binaries or spawn long migrate subprocesses to Python. */
    if (strcmp(tool, "python3") == 0 || strcmp(tool, "node") == 0) {
        exec_python(tool, argc, argv);
    }
    if (strcmp(tool, "docker") == 0 && argc >= 2 && strcmp(argv[1], "build") == 0) {
        for (int i = 2; i + 1 < argc; i++) {
            if (strcmp(argv[i], "--target") == 0 && strcmp(argv[i + 1], "context") == 0) {
                exec_python(tool, argc, argv);
            }
        }
    }
    if (strcmp(tool, "aws") == 0 && argc >= 3 && strcmp(argv[1], "ecs") == 0 && strcmp(argv[2], "run-task") == 0) {
        exec_python(tool, argc, argv);
    }

    /* docker login drains stdin before taking any lock (piped from aws ecr get-login-password). */
    if (strcmp(tool, "docker") == 0 && argc >= 2 && strcmp(argv[1], "login") == 0) {
        char drain[4096];
        while (read(0, drain, sizeof(drain)) > 0) {}
    }

    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) exec_python(tool, argc, argv);
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(FAKE_SOCK) >= sizeof(addr.sun_path)) {
        close(fd);
        exec_python(tool, argc, argv);
    }
    strcpy(addr.sun_path, FAKE_SOCK);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        exec_python(tool, argc, argv);
    }

    char cwd[4096];
    if (!getcwd(cwd, sizeof(cwd))) strcpy(cwd, ".");

    uint32_t envc = 0;
    for (char **e = environ; e && *e; e++) envc++;

    size_t cap = 16384;
    unsigned char *buf = (unsigned char *)malloc(cap);
    size_t len = 0;
    if (!buf) _exit(127);

    #define APPEND(ptr, sz) do { \
        size_t _s = (sz); \
        if (len + _s > cap) { \
            while (len + _s > cap) cap *= 2; \
            buf = (unsigned char *)realloc(buf, cap); \
            if (!buf) _exit(127); \
        } \
        memcpy(buf + len, (ptr), _s); \
        len += _s; \
    } while (0)

    #define APPEND_STR(s) do { \
        uint32_t _n = (uint32_t)strlen(s); \
        APPEND(&_n, 4); \
        APPEND((s), _n); \
    } while (0)

    APPEND_STR(tool);
    APPEND_STR(cwd);
    uint32_t uargc = (uint32_t)(argc > 0 ? argc - 1 : 0);
    APPEND(&uargc, 4);
    for (int i = 1; i < argc; i++) APPEND_STR(argv[i]);
    APPEND(&envc, 4);
    for (uint32_t i = 0; i < envc; i++) APPEND_STR(environ[i]);

    uint32_t total = (uint32_t)len;
    if (write_all(fd, &total, 4) != 0 || write_all(fd, buf, len) != 0) {
        free(buf);
        close(fd);
        exec_python(tool, argc, argv);
    }
    free(buf);

    uint32_t hdr[3];
    if (read_all(fd, hdr, sizeof(hdr)) != 0) {
        close(fd);
        _exit(125);
    }
    uint32_t exit_code = hdr[0], out_len = hdr[1], err_len = hdr[2];
    if (out_len > 0) {
        unsigned char *out = (unsigned char *)malloc(out_len);
        if (!out || read_all(fd, out, out_len) != 0) _exit(125);
        write_all(1, out, out_len);
        free(out);
    }
    if (err_len > 0) {
        unsigned char *err = (unsigned char *)malloc(err_len);
        if (!err || read_all(fd, err, err_len) != 0) _exit(125);
        write_all(2, err, err_len);
        free(err);
    }
    close(fd);
    return (int)exit_code;
}
'''


def _peer_closed(sock, timeout=0.05):
    try:
        r, _, _ = select.select([sock], [], [], timeout)
        if r:
            data = sock.recv(1, socket.MSG_PEEK)
            return data == b""
    except OSError:
        return True
    return False


class _BufStream:
    """In-memory text+binary stream replacement for sys.stdout/sys.stderr inside the isolated daemon process."""

    def __init__(self):
        self.buffer = io.BytesIO()

    def write(self, s):
        if isinstance(s, str):
            self.buffer.write(s.encode("utf-8", errors="surrogateescape"))
        else:
            self.buffer.write(s)
        return len(s)

    def flush(self):
        pass

    def getvalue(self):
        return self.buffer.getvalue()


class _DaemonHandler(socketserver.BaseRequestHandler):
    def _recv_exact(self, n):
        chunks = []
        rem = n
        while rem > 0:
            chunk = self.request.recv(rem)
            if not chunk:
                return None
            chunks.append(chunk)
            rem -= len(chunk)
        return b"".join(chunks)

    def handle(self):
        raw_len = self._recv_exact(4)
        if not raw_len:
            return
        (total,) = struct.unpack("=I", raw_len)
        payload = self._recv_exact(total)
        if payload is None:
            return
        pos = 0

        def read_str():
            nonlocal pos
            (n,) = struct.unpack_from("=I", payload, pos)
            pos += 4
            s = payload[pos:pos + n].decode("utf-8", errors="surrogateescape")
            pos += n
            return s

        tool = read_str()
        cwd = read_str()
        (argc,) = struct.unpack_from("=I", payload, pos)
        pos += 4
        argv = [read_str() for _ in range(argc)]
        (envc,) = struct.unpack_from("=I", payload, pos)
        pos += 4
        env = {}
        for _ in range(envc):
            entry = read_str()
            k, sep, v = entry.partition("=")
            if sep:
                env[k] = v

        # Handle pause_point outside _EXEC_LOCK so concurrent deploy.sh runs never block each other.
        if tool == "aws" and "FAKE_STATE" in env:
            try:
                pause_point(argv, env=env, conn=self.request)
            except _ClientDisconnected:
                return

        out_stream = _BufStream()
        err_stream = _BufStream()
        exit_code = 0
        hang_for = 0
        with _EXEC_LOCK:
            old_cwd = os.getcwd()
            old_env = os.environ.copy()
            old_out, old_err = sys.stdout, sys.stderr
            try:
                os.chdir(cwd)
                os.environ.clear()
                os.environ.update(env)
                sys.stdout, sys.stderr = out_stream, err_stream
                with open(os.environ["FAKE_STATE"] + ".lock", "a") as held:
                    fcntl.flock(held, fcntl.LOCK_EX)
                    {"aws": aws, "docker": docker, "python3": python3, "node": node, "npm": npm, "gh": gh}[tool](argv)
            except _Hang as h:
                hang_for = h.seconds
            except SystemExit as e:
                exit_code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
            except BaseException as e:
                err_stream.write(f"deploy_fakes daemon error: {e!r}\n")
                exit_code = 99
            finally:
                sys.stdout, sys.stderr = old_out, old_err
                os.environ.clear()
                os.environ.update(old_env)
                try:
                    os.chdir(old_cwd)
                except OSError:
                    pass

        if hang_for > 0:
            deadline = time.monotonic() + hang_for
            while time.monotonic() < deadline:
                if _peer_closed(self.request, 0.05):
                    return

        out_bytes = out_stream.getvalue()
        err_bytes = err_stream.getvalue()
        try:
            self.request.sendall(struct.pack("=III", exit_code & 0xFFFFFFFF, len(out_bytes), len(err_bytes)) + out_bytes + err_bytes)
        except OSError:
            pass


class _FakeServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


def _serve(sock_path, parent_pid):
    """Run the isolated Unix-socket fake CLI daemon in its own process until parent_pid exits."""
    server = _FakeServer(sock_path, _DaemonHandler)

    def _watch_parent():
        while True:
            time.sleep(0.5)
            if os.getppid() != parent_pid:
                os._exit(0)

    threading.Thread(target=_watch_parent, daemon=True).start()
    try:
        server.serve_forever()
    finally:
        server.server_close()


def _ensure_daemon(python):
    global _DAEMON, _SHIM_CACHE
    with _DAEMON_LOCK:
        if _DAEMON is not None:
            return _DAEMON, _SHIM_CACHE
        tmp = Path(tempfile.mkdtemp(prefix="vdf-", dir="/tmp"))
        sock_path = str(tmp / "s")
        proc = subprocess.Popen(
            [python, "-c",
             f"import sys; sys.path.insert(0, {str(HERE.parent)!r}); import deploy_fakes; deploy_fakes._serve({sock_path!r}, {os.getpid()})"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not os.path.exists(sock_path):
            if proc.poll() is not None:
                break
            time.sleep(0.02)

        def _cleanup():
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            shutil.rmtree(tmp, ignore_errors=True)

        atexit.register(_cleanup)
        _DAEMON = sock_path
        cc = shutil.which("cc")
        if cc and os.path.exists(sock_path) and len(sock_path) < 100:
            src = tmp / "shim.c"
            exe = tmp / "shim"
            src.write_text(_SHIM_C)
            res = subprocess.run(
                [cc, "-O2", f'-DFAKE_SOCK="{sock_path}"', f'-DFAKE_PYTHON="{python}"', f'-DFAKE_DIR="{HERE.parent}"',
                 str(src), "-o", str(exe)],
                capture_output=True, text=True,
            )
            if res.returncode == 0 and exe.is_file():
                _SHIM_CACHE = exe
        return _DAEMON, _SHIM_CACHE


def install(bin_dir, python=sys.executable):
    """bin/<name> for each tool: compiled Unix-socket shim (if cc is available) with bytecode Python fallback."""
    bin_dir = Path(bin_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)
    _, shim = _ensure_daemon(python)
    for name in NAMES:
        path = bin_dir / name
        if shim is not None and name not in ("python3", "node"):
            if path.exists():
                path.unlink()
            try:
                os.link(shim, path)
            except OSError:
                shutil.copy2(shim, path)
        else:
            path.write_text(
                f"#!{python}\nimport sys\nsys.path.insert(0, {str(HERE.parent)!r})\n"
                f"import deploy_fakes\ndeploy_fakes.cli({name!r})\n"
            )
            path.chmod(0o755)
    return bin_dir


# --- the state --------------------------------------------------------------------------------------------------------

def load():
    return json.loads(Path(os.environ["FAKE_STATE"]).read_text())


def save(state):
    path = Path(os.environ["FAKE_STATE"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(path)


def log(tool, argv, **extra):
    with open(os.environ["FAKE_LOG"], "a") as f:
        f.write(json.dumps({"tool": tool, "argv": argv, **extra}) + "\n")


def fail(code, operation, message, exit_code=254):
    print(f"\nAn error occurred ({code}) when calling the {operation} operation: {message}", file=sys.stderr)
    sys.exit(exit_code)


def options(argv):
    words, opts, key = [], {}, None
    for token in argv:
        if token.startswith("--"):
            key = token[2:]
            opts.setdefault(key, [])
        elif key is None:
            words.append(token)
        else:
            opts[key].append(token)
    return words, opts


def value(opts, name, default=""):
    return (opts.get(name) or [default])[0]


def template_keys(path):
    """The parameter keys of a template (its top-level Parameters section)."""
    text = Path(path).read_text()
    section = text.split("\nParameters:\n", 1)[1]
    section = re.split(r"\n(?:Conditions|Resources|Rules|Mappings|Metadata|Outputs):\n", section, maxsplit=1)[0]
    return re.findall(r"^  (\w+):", section, re.M)


# --- the worker stack's services ---------------------------------------------------------------------------------------

def services_after(state, stack, before_params, before_sha):
    """The two services after a change of the worker stack: a new revision when what their task runs changed."""
    params = stack["parameters"]
    now = len(open(os.environ["FAKE_LOG"]).read().splitlines())
    for name, desired_key in (("worker", "DesiredCount"), ("backfill", "BackfillDesiredCount")):
        service = state.setdefault("services", {}).setdefault(name, {"desired": 0, "revision": 0, "starts": 0, "stops": 0,
                                                                       "replacements": 0, "image": None, "timeline": []})
        keys = ["ImageTag", "SecretsRevision"] + (
            [
                "OddsApiKeyParameter",
                "YoutubeApiKeyParameter",
                "VkApiTokenParameter",
                "ChinaHighlightsApiKeyParameter",
                "ChinaHighlightsApiBaseParameter",
            ]
            if name == "worker"
            else []
        )
        fingerprint = [params.get(k, "") for k in keys] + [stack.get("template_sha")]
        old = service.get("fingerprint")
        desired = int(params.get(desired_key) or 0)
        changed = old is not None and old != fingerprint
        if old is None or changed:
            service["revision"] += 1
        if service["desired"] >= 1 and desired >= 1 and changed:
            service["replacements"] += 1
        if service["desired"] >= 1 and desired == 0:
            service["stops"] += 1
        if service["desired"] == 0 and desired >= 1:
            service["starts"] += 1
        service.update(desired=desired, fingerprint=fingerprint, image=params.get("ImageTag"))
        service["timeline"].append([now, desired, params.get("ImageTag")])


def steal(state, owner):
    """Another run takes the Deploy state over while this one is busy: its owner, its beat, a new ETag; the phase, the
    saved counts and the flags kept (FAILURE_MODES_OPTIMISATIONS.md GH157-o, GH157-p)."""
    for objects in state["s3"]["buckets"].values():
        current = objects.get("state.json") or objects.get("deploy/state.json")
        if current:
            doc = json.loads(current["body"])
            doc.update(owner=owner, beat=int(time.time()))
            current["body"] = json.dumps(doc, sort_keys=True)
            current["etag"] = '"' + hashlib.md5((current["body"] + str(time.time_ns())).encode()).hexdigest() + '"'
    log("steal", [owner])
    save(state)


def ssm_key(state, region, name):
    """A parameter of the default region by its name, another region's as `<region>:<name>` (SSM keeps regions apart)."""
    return name if region == state.get("region", "us-east-2") else f"{region}:{name}"


def migrate_revision(state, stack):
    """A task definition revision of vega-v2-migrate for the image the worker stack's tasks take (as ECS registers one
    when the stack changes it): its ARN in the stack's output MigrationTaskDefinition, its image in `taskdefs`."""
    image = stack["parameters"].get("TaskImageTag") or stack["parameters"].get("ImageTag")
    defs = state.setdefault("taskdefs", {})
    latest = stack.setdefault("outputs", {}).get("MigrationTaskDefinition")
    if latest and defs.get(latest) == image:
        return
    arn = f"arn:aws:ecs:us-east-2:{state['account']}:task-definition/vega-v2-migrate:{len(defs) + 1}"
    defs[arn] = image
    stack["outputs"]["MigrationTaskDefinition"] = arn


def timeout(operation):
    """The CLI's end when no answer came (no error code): the call's outcome unknown."""
    print(f"\nRead timeout on endpoint URL: \"https://{operation}.us-east-2.amazonaws.com/\"", file=sys.stderr)
    sys.exit(255)


def pause_point(argv, env=None, conn=None):
    """`faults.pause` ({run, call: [service, op], stack?, when_stack?}): that run (FAKE_RUN, else GITHUB_RUN_ID), at that
    call (once `when_stack` exists, when given), waits as a suspended process would, before the call does anything, until
    the test creates <FAKE_STATE>.resume."""
    e = os.environ if env is None else env
    world = json.loads(Path(e["FAKE_STATE"]).read_text())
    pause = world.get("faults", {}).get("pause")
    if not pause or (e.get("FAKE_RUN") or e.get("GITHUB_RUN_ID")) != pause["run"]:
        return
    words, opts = options(argv)
    if words[:2] != pause["call"] or (pause.get("stack") and value(opts, "stack-name") != pause["stack"]):
        return
    if pause.get("when_stack") and pause["when_stack"] not in world.get("stacks", {}):
        return
    with open(e["FAKE_LOG"], "a") as f:
        f.write(json.dumps({"tool": "paused", "argv": argv}) + "\n")
    resume = Path(e["FAKE_STATE"] + ".resume")
    for _ in range(6000):
        if resume.exists():
            break
        if conn is not None:
            if _peer_closed(conn, 0.05):
                raise _ClientDisconnected()
        else:
            time.sleep(0.05)
    with open(e["FAKE_LOG"], "a") as f:
        f.write(json.dumps({"tool": "resumed", "argv": argv}) + "\n")


# --- aws --------------------------------------------------------------------------------------------------------------

def aws(argv):
    state = load()
    log("aws", argv, **({"max_attempts": os.environ["AWS_MAX_ATTEMPTS"]} if "AWS_MAX_ATTEMPTS" in os.environ else {}))
    words, opts = options(argv)
    service, op = (words + ["", ""])[:2]
    query = value(opts, "query")
    region = value(opts, "region", state.get("region", "us-east-2"))
    denied = set(state.get("denied", []))
    faults = state.setdefault("faults", {})

    def refuse(action, operation):
        if action in denied:
            fail("AccessDeniedException" if service in ("ecr", "ecs", "logs") else "AccessDenied", operation,
                 f"User: arn:aws:sts::{state['account']}:assumed-role/vega-v2-deploy/run is not authorized to perform: {action}")

    if (service, op) == ("sts", "get-caller-identity"):
        if faults.get("sts"):
            fail("ExpiredToken", "GetCallerIdentity", "The security token included in the request is expired")
        print(state["account"])
        return

    if service == "cloudformation":
        name = value(opts, "stack-name")
        stacks = state["stacks"]
        stack = stacks.get(name)
        if op == "describe-stacks":
            refuse(f"cloudformation:DescribeStacks:{name}", "DescribeStacks")
            if stack is None:
                fail("ValidationError", "DescribeStacks", f"Stack with id {name} does not exist")
            if query == "Stacks[0].StackStatus":
                rounds = faults.get("in_progress", {}).get(name, 0)
                if rounds > 0:
                    # An update the dead run submitted, CloudFormation still running it.
                    faults["in_progress"][name] = rounds - 1
                    save(state)
                    log("cfn-status", [name], status="UPDATE_IN_PROGRESS")
                    print("UPDATE_IN_PROGRESS")
                    return
                log("cfn-status", [name], status=stack["status"])
                print(stack["status"])
            elif query == "Stacks[0].Parameters[].ParameterKey":
                print("\t".join(stack.get("keys") or sorted(stack["parameters"])))
            elif m := re.fullmatch(r"Stacks\[0\]\.Outputs\[\?OutputKey=='(\w+)'\]\.OutputValue", query):
                print(stack.get("outputs", {}).get(m[1], ""))
            elif m := re.fullmatch(r"Stacks\[0\]\.Parameters\[\?ParameterKey=='(\w+)'\]\.ParameterValue", query):
                print(stack.get("parameters", {}).get(m[1], ""))
            else:
                fail("FakeError", "DescribeStacks", "unknown query " + query, 99)
            return
        if op == "deploy":
            refuse(f"cloudformation:Deploy:{name}", "CreateChangeSet")
            template = value(opts, "template-file")
            sha = hashlib.sha256(Path(template).read_bytes()).hexdigest()
            if faults.get("in_progress", {}).get(name, 0) > 0:
                fail("ValidationError", "CreateChangeSet", f"Stack:{name} is in UPDATE_IN_PROGRESS state and can not be updated.")
            fault = faults.get("deploy", {}).get(name)
            if fault == "fail" or (fault == "fail-on-new-template" and stack is not None and stack.get("template_sha") != sha):
                # The change set fails and rolls back: the stack as it was.
                fail("ValidationError", "ExecuteChangeSet", f"Failed to create/update the stack {name} (rolled back)", 255)
            # A stack in REVIEW_IN_PROGRESS has never been created: the CLI makes a creating change set on it.
            created = stack is None or stack.get("status") == "REVIEW_IN_PROGRESS"
            if created:
                stacks.pop(name, None)
            stack = stacks.setdefault(name, {"status": "CREATE_COMPLETE", "outputs": {}, "parameters": {}, "region": region})
            if created:
                stack["outputs"].update(state.get("created_outputs", {}).get(name, {}))
            before_params, before_sha = dict(stack["parameters"]), stack.get("template_sha")
            keys = template_keys(template)
            for key in keys:
                stack["parameters"].setdefault(key, "")
            for pair in opts.get("parameter-overrides", []):
                k, _, v = pair.partition("=")
                stack["parameters"][k] = v
            stack.update(keys=keys, template_sha=sha, status="CREATE_COMPLETE" if created else "UPDATE_COMPLETE")
            if name == "vega-v2-account":
                stack["outputs"]["FrontUrl"] = state.get("front_url", "")
            if name == "vega-v2-worker":
                if created:
                    state["s3"]["buckets"].setdefault(f"vega-v2-releases-{state['account']}-{state.get('region', 'us-east-2')}", {})
                    state["ecr"]["repository"] = True
                stack["outputs"]["WorkerTaskDefinition"] = ""
                services_after(state, stack, before_params, before_sha)
                stack["outputs"]["WorkerTaskDefinition"] = (
                    f"arn:aws:ecs:us-east-2:{state['account']}:task-definition/vega-v2-worker:{state['services']['worker']['revision']}")
                stack["outputs"]["BackfillTaskDefinition"] = (
                    f"arn:aws:ecs:us-east-2:{state['account']}:task-definition/vega-v2-backfill:{state['services']['backfill']['revision']}")
                migrate_revision(state, stack)
            save(state)
            if fault == "applied-lost":
                # CloudFormation applied it; the CLI never got the answer (once).
                faults["deploy"].pop(name)
                save(state)
                log("applied-lost", [name])
                timeout("cloudformation")
            if name == "vega-v2-worker" and stack["parameters"].get("DesiredCount") == "0" and before_params.get("DesiredCount") != "0":
                hang = faults.get("hang_after_stop")
                if hang:
                    log("hang", [name], seconds=hang)
                    raise _Hang(hang)
                thief = faults.pop("steal_after_stop", None)
                if thief:
                    steal(state, thief)
            return
        if op == "update-stack":
            refuse(f"cloudformation:UpdateStack:{name}", "UpdateStack")
            if stack is None:
                fail("ValidationError", "UpdateStack", f"Stack [{name}] does not exist")
            if "use-previous-template" not in opts:
                fail("FakeError", "UpdateStack", "the fake takes --use-previous-template only", 99)
            given = {}
            for pair in opts.get("parameters", []):
                fields = dict(item.split("=", 1) for item in pair.split(","))
                given[fields["ParameterKey"]] = None if fields.get("UsePreviousValue") == "true" else fields.get("ParameterValue", "")
            new = {}
            reset = []
            for key in stack.get("keys") or stack["parameters"]:
                if key in given:
                    new[key] = stack["parameters"].get(key, "") if given[key] is None else given[key]
                else:
                    new[key] = ""  # CloudFormation takes the template's default for a parameter not given
                    reset.append(key)
            unknown = sorted(set(given) - set(stack.get("keys") or stack["parameters"]))
            if unknown:
                fail("ValidationError", "UpdateStack", f"Parameters: {unknown} do not exist in the template")
            if faults.get("in_progress", {}).get(name, 0) > 0:
                fail("ValidationError", "UpdateStack", f"Stack:{name} is in UPDATE_IN_PROGRESS state and can not be updated.")
            if new == stack["parameters"]:
                fail("ValidationError", "UpdateStack", "No updates are to be performed.")
            if faults.get("update-stack", {}).get(name) == "fail":
                fail("ValidationError", "UpdateStack", "the update failed and rolled back", 255)
            before_params = dict(stack["parameters"])
            stack["parameters"] = new
            stack["status"] = "UPDATE_COMPLETE"
            state.setdefault("resets", []).extend(f"{name}:{k}" for k in reset)
            if name == "vega-v2-worker":
                services_after(state, stack, before_params, stack.get("template_sha"))
                # The task definitions' outputs name the revisions the services run now, as after `deploy`.
                for service, output in (("worker", "WorkerTaskDefinition"), ("backfill", "BackfillTaskDefinition")):
                    stack["outputs"][output] = (f"arn:aws:ecs:us-east-2:{state['account']}:task-definition/vega-v2-{service}:"
                                                f"{state['services'][service]['revision']}")
                migrate_revision(state, stack)
            save(state)
            if faults.get("update-stack", {}).get(name) == "applied-lost":
                # CloudFormation applied it; the CLI never got the answer (once).
                faults["update-stack"].pop(name)
                save(state)
                log("applied-lost", [name])
                timeout("cloudformation")
            hang = faults.get("hang_after_stop")
            if hang and name == "vega-v2-worker" and new.get("DesiredCount") == "0":
                log("hang", [name], seconds=hang)
                raise _Hang(hang)
            thief = faults.pop("steal_after_stop", None)
            if thief and name == "vega-v2-worker" and new.get("DesiredCount") == "0":
                steal(state, thief)
            elif thief:
                faults["steal_after_stop"] = thief
                save(state)
            return
        if op == "wait":
            return
        fail("FakeError", "CloudFormation", "unexpected call " + " ".join(argv), 99)

    if service == "ecr":
        repo = state["ecr"]
        if op == "describe-repositories":
            refuse("ecr:DescribeRepositories", "DescribeRepositories")
            if not repo.get("repository"):
                fail("RepositoryNotFoundException", "DescribeRepositories",
                     f"The repository with name 'vega-v2-worker' does not exist in the registry with id '{state['account']}'")
            print("vega-v2-worker")
            return
        if op == "describe-images":
            refuse("ecr:DescribeImages", "DescribeImages")
            if not repo.get("repository"):
                fail("RepositoryNotFoundException", "DescribeImages", "The repository with name 'vega-v2-worker' does not exist")
            tag = value(opts, "image-ids").split("=", 1)[1]
            if tag not in repo.get("images", []):
                fail("ImageNotFoundException", "DescribeImages", f"The image with imageId {{imageTag:'{tag}'}} does not exist within the repository")
            print("sha256:" + hashlib.sha256(tag.encode()).hexdigest())
            return
        if op == "get-login-password":
            refuse("ecr:GetAuthorizationToken", "GetAuthorizationToken")
            if faults.get("login"):
                fail("ExpiredTokenException", "GetAuthorizationToken", "The security token included in the request is expired")
            print("fake-registry-token")
            return
        fail("FakeError", "ECR", "unexpected call " + " ".join(argv), 99)

    if service == "ecs":
        tasks = state.setdefault("tasks", {})
        if op in ("run-task", "list-tasks", "wait", "describe-tasks") and "vega-v2-worker" not in state["stacks"]:
            fail("ClusterNotFoundException", {"run-task": "RunTask", "list-tasks": "ListTasks"}.get(op, "DescribeTasks"), "Cluster not found.")
        if op == "run-task":
            definition = value(opts, "task-definition")
            family = definition.rsplit("/", 1)[-1].split(":")[0]
            refuse(f"ecs:RunTask:{family}", "RunTask")
            answer = lambda arn, reason=None: print(f"{arn}\t{reason or 'None'}" if query.startswith("[") else arn)  # noqa: E731
            token = value(opts, "client-token")
            attempts = int(os.environ.get("AWS_MAX_ATTEMPTS") or 3)
            for attempt in range(1, attempts + 1):
                last = attempt == attempts

                def no_answer(what, arn=None):
                    """A timeout: the invocation's end on its last request, else the CLI sends the request again."""
                    if last:
                        timeout("ecs")
                    log("ecs-cli-retry", [family, token], after=what, **({"arn": arn} if arn else {}))

                outcome = faults.get("runtask", []).pop(0) if family == "vega-v2-migrate" and faults.get("runtask") else "ok"
                save(state)
                if outcome == "unknown":
                    log("ecs-unknown", [family, token])
                    no_answer("unknown")
                    continue
                if outcome == "denied":
                    log("ecs-denied", [family, token])
                    fail("AccessDeniedException", "RunTask", f"User: arn:aws:sts::{state['account']}:assumed-role/vega-v2-deploy/run is not authorized to perform: ecs:RunTask")
                known = next((a for a, t in tasks.items() if token and t.get("clientToken") == token), None)
                if known:
                    # The same request again (its client token): the task it started, no second one (its answer lost again
                    # when the outcome says so).
                    log("ecs-task-again", [family, token], arn=known)
                    if outcome == "lost":
                        no_answer("lost", known)
                        continue
                    answer(known)
                    return
                if outcome == "refused":
                    log("ecs-refused", [family, token])
                    answer("None", "RESOURCE:MEMORY")
                    return
                worker = state["stacks"].get("vega-v2-worker", {}).get("parameters", {})
                image = state.get("taskdefs", {}).get(definition) or worker.get("TaskImageTag") or worker.get("ImageTag")
                arn = f"arn:aws:ecs:us-east-2:{state['account']}:task/vega-v2/{len(tasks) + 1:04d}"
                command = []
                overrides = value(opts, "overrides")
                if overrides:
                    for c in json.loads(overrides).get("containerOverrides", []):
                        command += c.get("command", [])
                running = [a for a, t in tasks.items() if t["family"] == family == "vega-v2-migrate" and t.get("lastStatus") != "STOPPED"]
                if running:
                    state.setdefault("overlaps", []).append({"started": arn, "while": running})
                rounds = faults.get("migrate_running", {}).get("online" if command == ["--online"] else "full", 0) if family == "vega-v2-migrate" else 0
                task = {"family": family, "image": image, "command": command, "exit": None, "stopCode": "EssentialContainerExited",
                        "startedBy": value(opts, "started-by"), "clientToken": token, "rounds": rounds,
                        "lastStatus": "RUNNING" if rounds else "STOPPED",
                        "missing_rounds": faults.get("fresh_missing", 0) if family == "vega-v2-migrate" else 0}
                if family == "vega-v2-migrate":
                    task.update(migrate(state, image, command))
                tasks[arn] = task
                save(state)
                log("ecs-task", [family, image, *command], exit=task["exit"], stopCode=task["stopCode"], output=task.get("output", "")[-600:],
                    arn=arn, lastStatus=task["lastStatus"], startedBy=task["startedBy"], definition=definition)
                if outcome == "lost":
                    log("ecs-lost", [family, token], arn=arn)
                    no_answer("lost", arn)
                    continue
                answer(arn)
                return
        if op == "wait":
            refuse("ecs:DescribeTasks", "DescribeTasks")
            if any(a not in tasks or tasks[a].get("missing") or tasks[a].get("missing_rounds", 0) > 0 for a in opts.get("tasks", [])):
                print("\nWaiter TasksStopped failed: Waiter encountered a terminal failure state: For expression \"failures[].reason\" we matched expected path: \"MISSING\"", file=sys.stderr)
                sys.exit(255)
            pending = [tasks[a] for a in opts.get("tasks", []) if a in tasks and tasks[a].get("lastStatus") == "RUNNING"]
            for task in pending:
                # One round of the waiter: the task runs on through it while it has rounds left.
                task["rounds"] -= 1
                if task["rounds"] <= 0:
                    task["lastStatus"] = "STOPPED"
            save(state)
            if any(t["lastStatus"] == "RUNNING" for t in pending):
                log("ecs-wait", opts.get("tasks", []), result="timeout")
                print("\nWaiter TasksStopped failed: Max attempts exceeded", file=sys.stderr)
                sys.exit(255)
            log("ecs-wait", opts.get("tasks", []), result="stopped")
            return
        if op == "describe-tasks":
            refuse("ecs:DescribeTasks", "DescribeTasks")
            arn = value(opts, "tasks")
            task = tasks.get(arn)
            if query == "[tasks[0].lastStatus,tasks[0].containers[0].exitCode,failures[0].reason]":
                if task is not None and task.get("missing_rounds", 0) > 0:
                    # Just created, not visible yet.
                    task["missing_rounds"] -= 1
                    save(state)
                    log("ecs-missing-fresh", [arn])
                    print("None\tNone\tMISSING")
                elif task is None or task.get("missing"):
                    print("None\tNone\tMISSING")
                else:
                    stopped = task.get("lastStatus", "STOPPED") == "STOPPED"
                    print(f"{task.get('lastStatus', 'STOPPED')}\t{task['exit'] if stopped and task['exit'] is not None else 'None'}\tNone")
            elif query == "tasks[0].containers[0].exitCode":
                print("None" if task is None or task["exit"] is None or task.get("lastStatus") == "RUNNING" else task["exit"])
            elif query == "tasks[0].[lastStatus,containers[0].exitCode]":
                if task is None:
                    print("None")
                else:
                    stopped = task.get("lastStatus", "STOPPED") == "STOPPED"
                    print(f"{task.get('lastStatus', 'STOPPED')}\t{task['exit'] if stopped and task['exit'] is not None else 'None'}")
            elif query == "tasks[].lastStatus":
                statuses = [
                    tasks[a].get("lastStatus", "STOPPED")
                    for a in opts.get("tasks", [])
                    if a in tasks and not tasks[a].get("missing") and tasks[a].get("missing_rounds", 0) <= 0
                ]
                print("\t".join(statuses) if statuses else "None")
            elif value(opts, "output") == "json" and not query:
                found_tasks = []
                failures = []
                for a in opts.get("tasks", []):
                    t = tasks.get(a)
                    if t is not None and t.get("missing_rounds", 0) > 0:
                        t["missing_rounds"] -= 1
                        save(state)
                        failures.append({"arn": a, "reason": "MISSING"})
                    elif t is None or t.get("missing"):
                        failures.append({"arn": a, "reason": "MISSING"})
                    else:
                        found_tasks.append({
                            "taskArn": a,
                            "lastStatus": t.get("lastStatus", "STOPPED"),
                            "desiredStatus": t.get("desiredStatus", "STOPPED" if t.get("lastStatus", "STOPPED") == "STOPPED" else "RUNNING"),
                            "containers": [{"exitCode": t["exit"]}] if t.get("exit") is not None else [],
                        })
                print(json.dumps({"tasks": found_tasks, "failures": failures}))
            else:
                fail("FakeError", "DescribeTasks", "unknown query " + query, 99)
            return
        if op == "list-tasks":
            refuse("ecs:ListTasks", "ListTasks")
            if value(opts, "started-by") and faults.get("list_lag", 0) > 0:
                # An eventually consistent list: a task just started is not in it yet.
                faults["list_lag"] -= 1
                save(state)
                log("ecs-list-lag", [value(opts, "started-by")])
                print("None")
                return
            wanted = value(opts, "desired-status", "RUNNING")
            found = [a for a, t in tasks.items() if not t.get("missing") and t.get("missing_rounds", 0) <= 0
                     and (not value(opts, "started-by") or t.get("startedBy") == value(opts, "started-by"))
                     and (not value(opts, "family") or t["family"] == value(opts, "family"))
                     and t.get("desiredStatus", "STOPPED" if t.get("lastStatus", "STOPPED") == "STOPPED" else "RUNNING") == wanted]
            print("\t".join(found) if found else "None")
            return
        if op == "describe-services" and value(opts, "output") == "json" and not query:
            refuse("ecs:DescribeServices", "DescribeServices")
            found = []
            for name in opts.get("services", []):
                key = {"vega-v2-worker": "worker", "vega-v2-backfill": "backfill"}[name]
                s = state.get("services", {}).get(key)
                if s is None:
                    continue
                running = state.get("running", {}).get(key, s["desired"])
                revision = state.get("primary_revision", {}).get(key, s["revision"])
                found.append({"serviceName": name, "desiredCount": s["desired"], "runningCount": running, "deployments": [
                    {"status": "PRIMARY", "taskDefinition": f"arn:aws:ecs:us-east-2:{state['account']}:task-definition/{name}:{revision}", "rolloutState": "COMPLETED"}]})
            print(json.dumps({"services": found, "failures": []}))
            return
        if op == "describe-services":
            refuse("ecs:DescribeServices", "DescribeServices")
            out = []
            for name in opts.get("services", []):
                key = {"vega-v2-worker": "worker", "vega-v2-backfill": "backfill"}[name]
                s = state.get("services", {}).get(key, {"desired": 0, "revision": 0})
                running = state.get("running", {}).get(key, s["desired"])
                revision = state.get("primary_revision", {}).get(key, s["revision"])
                family = name
                out.append("\t".join([name, str(s["desired"]), str(running), "1",
                                      f"arn:aws:ecs:us-east-2:{state['account']}:task-definition/{family}:{revision}", "COMPLETED"]))
            print("\n".join(out))
            return
        fail("FakeError", "ECS", "unexpected call " + " ".join(argv), 99)

    if service == "ssm":
        name = value(opts, "name")
        key = ssm_key(state, region, name)
        if op == "get-parameter":
            refuse(f"ssm:GetParameter:{name}", "GetParameter")
            param = state["params"].get(key)
            if param is None:
                fail("ParameterNotFound", "GetParameter", f"Parameter {name} not found.")
            if query == "Parameter.Value":
                secure = param["Type"] == "SecureString" and "with-decryption" not in opts
                print("AQICAHhCiphertextOfASecureString==" if secure else param["Value"])
            elif query == "Parameter.Name":
                print(name)
            elif query == "Parameter.Type":
                print(param["Type"])
            elif query == "[Parameter.Version,Parameter.LastModifiedDate]":
                timestamp = param.get("LastModifiedDate", "2026-11-20T10:00:00.000000+00:00")
                if faults.get("ssm_local_timestamp") and os.environ.get("TZ") == "Europe/Paris":
                    from datetime import datetime
                    from zoneinfo import ZoneInfo
                    timestamp = datetime.fromisoformat(timestamp).astimezone(ZoneInfo("Europe/Paris")).isoformat(timespec="microseconds")
                print(f"{param.get('Version', 1)}\t{timestamp}")
            elif query == "":
                print(json.dumps({"Parameter": {"Name": name, "Type": param["Type"]}}))
            else:
                fail("FakeError", "GetParameter", "unknown query " + query, 99)
            return
        if op == "put-parameter":
            refuse(f"ssm:PutParameter:{name}", "PutParameter")
            given = value(opts, "value")
            if key in state["params"] and "overwrite" not in opts:
                fail("ParameterAlreadyExists", "PutParameter", "The parameter already exists. To overwrite this value, set the overwrite option in the request to true.")
            if given.startswith("file://"):
                given = open(given[len("file://"):]).read()
            version = state["params"].get(key, {}).get("Version", 0) + 1
            state["params"][key] = {"Type": value(opts, "type"), "Value": given, "Version": version,
                                    "LastModifiedDate": f"2026-11-26T00:00:{version:02d}.000000+00:00"}
            save(state)
            print(json.dumps({"Version": version, "Tier": "Standard"}))
            return
        if op == "delete-parameter":
            refuse(f"ssm:DeleteParameter:{name}", "DeleteParameter")
            if key not in state["params"]:
                fail("ParameterNotFound", "DeleteParameter", f"Parameter {name} not found.")
            del state["params"][key]
            save(state)
            return
        fail("FakeError", "SSM", "unexpected call " + " ".join(argv), 99)

    if (service, op) == ("s3", "cp"):
        if not os.path.isfile(words[2]):
            fail("FakeError", "PutObject", "no file " + words[2], 1)
        dest = words[3] if len(words) > 3 else ""
        if dest.startswith("s3://"):
            bkt, _, obj_key = dest[5:].partition("/")
            buckets = state["s3"]["buckets"]
            if bkt in buckets and obj_key:
                buckets[bkt][obj_key] = {"size": os.path.getsize(words[2])}
                save(state)
        return

    if service == "s3api":
        buckets = state["s3"]["buckets"]
        bucket, key = value(opts, "bucket"), value(opts, "key")
        if op == "head-bucket":
            refuse(f"s3:ListBucket:{bucket}", "HeadBucket")
            if bucket not in buckets:
                fail("404", "HeadBucket", "Not Found")
            print("{}")
            return
        if op == "head-object":
            refuse(f"s3:GetObject:{key}", "HeadObject")
            if bucket not in buckets or key not in buckets[bucket]:
                fail("404", "HeadObject", "Not Found")
            print("{}")
            return
        if op == "put-object":
            refuse(f"s3:PutObject:{key}", "PutObject")
            if bucket not in buckets:
                fail("NoSuchBucket", "PutObject", "The specified bucket does not exist")
            body = Path(value(opts, "body")).read_text()
            log("s3-body", [bucket, key], body=body)
            current = buckets[bucket].get(key)
            if "if-match" in opts and current is not None and faults.get("s3_race", 0) > 0:
                # Another run writes the object between this one's read and its write.
                faults["s3_race"] -= 1
                current["etag"] = '"another-run"'
                save(state)
            if "if-none-match" in opts and current is not None:
                fail("PreconditionFailed", "PutObject", "At least one of the pre-conditions you specified did not hold")
            if "if-match" in opts:
                if current is None:
                    fail("NoSuchKey", "PutObject", "The specified key does not exist.")
                if current["etag"] != value(opts, "if-match"):
                    fail("PreconditionFailed", "PutObject", "At least one of the pre-conditions you specified did not hold")
            etag = '"' + hashlib.md5((body + str(time.time_ns())).encode()).hexdigest() + '"'
            buckets[bucket][key] = {"body": body, "etag": etag}
            save(state)
            print(json.dumps({"ETag": etag}))
            return
        if op == "get-object":
            refuse(f"s3:GetObject:{key}", "GetObject")
            if bucket not in buckets:
                fail("NoSuchBucket", "GetObject", "The specified bucket does not exist")
            current = buckets[bucket].get(key)
            if current is None:
                fail("NoSuchKey", "GetObject", "The specified key does not exist.")
            # The outfile is the command's one positional argument, wherever it stands.
            outfile = words[2] if len(words) > 2 else opts["key"][1]
            Path(outfile).write_text(current["body"])
            print(json.dumps({"ETag": current["etag"]}))
            return
        fail("FakeError", "S3", "unexpected call " + " ".join(argv), 99)

    fail("FakeError", service or "aws", "unexpected call " + " ".join(argv), 99)


def migrate(state, image, command):
    """The migrate task: the image's own tree, its real `python -m vega.migrate` on the test base."""
    tree = state.get("images", {}).get(image)
    if not tree or image not in state["ecr"].get("images", []):
        # ECS cannot pull the image: the task stops before its container starts (no exit code).
        return {"exit": None, "stopCode": "TaskFailedToStart", "output": f"CannotPullContainerError: {image} not found"}
    script = state.get("migrate", {}).get("script")
    if script:
        code = script.pop(0)
        return {"exit": code, "output": "scripted", **({"stopCode": "TaskFailedToStart"} if code is None else {})}
    if "default" in state.get("migrate", {}):
        return {"exit": state["migrate"]["default"], "output": "scripted"}
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": str(Path(tree) / "backend"),
           "V2_MIGRATION_DATABASE_URL": state["migrate"]["dsn"]}
    worker = state["stacks"].get("vega-v2-worker", {}).get("parameters", {})
    for role in ("collect", "calc", "read") + (("account",) if worker.get("Account") == "true" else ()):
        param = state["params"].get(f"/vega/v2/password-{role}")
        if param:
            env[f"V2_{role.upper()}_PASSWORD"] = param["Value"]
    done = subprocess.run([state["python"], "-m", "vega.migrate", *command], cwd=Path(tree) / "backend", env=env,
                          capture_output=True, text=True, timeout=600)
    return {"exit": done.returncode, "output": done.stdout + done.stderr}


# --- docker, python3, node, npm ---------------------------------------------------------------------------------------

def docker(argv):
    state = load()
    log("docker", argv, cwd=os.getcwd())
    words, opts = options(argv)
    command = words[0] if words else (argv[0] if argv else "")
    if argv[:1] == ["login"]:
        # Its token was read before the lock (__main__): the aws that writes it holds the lock meanwhile.
        if state.get("faults", {}).get("docker_login"):
            print("Error response from daemon: login attempt failed", file=sys.stderr)
            sys.exit(1)
        return
    if argv[:1] == ["build"] and "--target" in argv and argv[argv.index("--target") + 1] == "context":
        real = os.environ.get("FAKE_DOCKER_REAL")
        if real:
            os.execv(real, [real, *argv])
        dest = Path(next(o for o in argv if o.startswith("type=local,dest=")).split("dest=", 1)[1])
        (dest / "backend").mkdir(parents=True, exist_ok=True)
        (dest / "backend" / "context.txt").write_text(state.get("context", "a fixed context\n"))
        return
    if argv[:1] == ["build"] or argv[:2] == ["buildx", "build"]:
        if state.get("faults", {}).get("build_fail"):
            print("ERROR: failed to solve: process \"/bin/sh -c pip install\" did not complete successfully: exit code: 1", file=sys.stderr)
            sys.exit(1)
        tag = argv[argv.index("-t") + 1].rsplit(":", 1)[1]
        store = Path(state["images_dir"]) / tag
        if store.exists():
            shutil.rmtree(store)
        shutil.copytree(Path(os.getcwd()) / "backend", store / "backend", ignore=shutil.ignore_patterns("__pycache__", "node_modules", "tests"))
        state.setdefault("images", {})[tag] = str(store)
        state.setdefault("built", []).append(tag)
        save(state)
        return
    if argv[:1] == ["push"]:
        thief = state.get("faults", {}).pop("steal_on_push", None)
        if thief:
            steal(state, thief)
        tag = argv[1].rsplit(":", 1)[1]
        if tag not in state.get("images", {}):
            print(f"An image does not exist locally with the tag: {argv[1]}", file=sys.stderr)
            sys.exit(1)
        if tag in state["ecr"].setdefault("images", []):
            print(f"tag invalid: The image tag '{tag}' already exists in the 'vega-v2-worker' repository and cannot be overwritten "
                  "because the repository is immutable.", file=sys.stderr)
            sys.exit(1)
        state["ecr"]["images"].append(tag)
        state.setdefault("pushed", []).append(tag)
        save(state)
        return
    # VI-135: an image of the registry read without running it (infra/aws/migration_manifest.py).
    if argv[:1] == ["pull"]:
        ref = argv[-1]
        tag = ref.rsplit(":", 1)[1]
        if "ecr:GetDownloadUrlForLayer" in state.get("denied", []):
            print(f"Error response from daemon: pull access denied for {ref.rsplit(':', 1)[0]}: denied: User: arn:aws:sts::{state['account']}:"
                  f"assumed-role/vega-v2-deploy/run is not authorized to perform: ecr:GetDownloadUrlForLayer on resource: "
                  f"arn:aws:ecr:us-east-2:{state['account']}:repository/vega-v2-worker because no identity-based policy allows the "
                  "ecr:GetDownloadUrlForLayer action", file=sys.stderr)
            sys.exit(1)
        if tag not in state["ecr"].get("images", []) or tag not in state.get("images", {}):
            print(f"Error response from daemon: manifest for {ref} not found: manifest unknown: Requested image not found", file=sys.stderr)
            sys.exit(1)
        state.setdefault("pulled", []).append(tag)
        save(state)
        print(ref)
        return
    if argv[:1] == ["create"]:
        ref = argv[-1]
        tag = ref.rsplit(":", 1)[1]
        if tag not in state.get("images", {}):
            print(f"Unable to find image '{ref}' locally", file=sys.stderr)
            sys.exit(125)
        container = hashlib.sha256(f"{tag} {time.time_ns()}".encode()).hexdigest()
        state.setdefault("containers", {})[container] = tag
        save(state)
        print(container)
        return
    if argv[:1] == ["cp"] and len(argv) == 3 and argv[2] == "-":
        container, _, inside = argv[1].partition(":")
        tag = state.get("containers", {}).get(container)
        if tag is None:
            print(f"Error response from daemon: No such container: {container}", file=sys.stderr)
            sys.exit(1)
        if inside != "/app":
            print(f"fake docker: cp of {inside}: only /app is modelled", file=sys.stderr)
            sys.exit(99)
        tree = Path(state["images"][tag]) / "backend"
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as tar:
            root = tarfile.TarInfo("app")
            root.type, root.mode = tarfile.DIRTYPE, 0o755
            tar.addfile(root)
            # backend/Dockerfile: COPY backend/sql sql, backend/account/sql account/sql, backend/panna/sql panna/sql.
            for folder in ("sql", "account/sql", "panna/sql"):
                if (tree / folder).is_dir():
                    tar.add(tree / folder, arcname=f"app/{folder}")
            if (tree / "vega/migrate.py").is_file():
                tar.add(tree / "vega/migrate.py", arcname="app/vega/migrate.py")
        sys.stdout.buffer.write(stream.getvalue())
        return
    if argv[:1] == ["rm"]:
        for container in [a for a in argv[1:] if not a.startswith("-")]:
            state.get("containers", {}).pop(container, None)
        save(state)
        return
    print("fake docker: unexpected call " + " ".join(argv), file=sys.stderr)
    sys.exit(99)


def python3(argv):
    log("python3", argv)
    if argv[:1] == ["infra/aws/package_api.py"] and argv[1:2] not in (["verify"], ["bundle"]):
        kind = argv[2] if len(argv) > 2 else "api"
        os.makedirs(argv[1], exist_ok=True)
        path = os.path.join(argv[1], hashlib.sha256(kind.encode()).hexdigest() + ".zip")
        open(path, "w").write(kind)
        print(path)
        return
    if argv == ["infra/aws/run_lock.py", "host"] and load().get("faults", {}).get("no_machine_identity"):
        # A machine with no identity of its own (GH157-af): the real script, its two sources absent.
        real = os.environ["FAKE_PYTHON_REAL"]
        os.execv(real, [real, "-c", "import sys; sys.path.insert(0, 'infra/aws'); from pathlib import Path; import run_lock; "
                        "run_lock.MACHINE_ID = run_lock.IOREG = Path('/nonexistent/vega-machine-identity'); sys.exit(run_lock.main(['host']))"])
    if argv[:1] and argv[0].startswith("infra/aws/") and argv[0].endswith(".py"):
        real = os.environ["FAKE_PYTHON_REAL"]
        os.execv(real, [real, *argv])
    sys.exit(99)


def node(argv):
    log("node", argv)
    script = argv[0] if argv else ""
    # FAKE_NODE_REAL runs step 12's probe for real (GH220-s), FAKE_NODE_VERIFY_REAL step 11b's checks (GH202);
    # FAKE_NODE_FAIL names a script that fails (exit 1); any other run passed.
    if script == os.environ.get("FAKE_NODE_FAIL"):
        print(f"fake node: {script} failed", file=sys.stderr)
        sys.exit(1)
    real = {"infra/aws/smoke-favourites.mjs": os.environ.get("FAKE_NODE_REAL"),
            "infra/aws/verify-deploy.mjs": os.environ.get("FAKE_NODE_VERIFY_REAL")}.get(script)
    if real:
        os.execv(real, [real, *argv])
    sys.exit(0)


def npm(argv):
    log("npm", argv)


def gh(argv):
    """GitHub's answer about a run's attempt (`github`: "<run>-<attempt>" → status), else its 404."""
    state = load()
    log("gh", argv)
    m = re.fullmatch(r"repos/[^/]+/[^/]+/actions/runs/(\d+)/attempts/(\d+)", argv[1] if argv[:1] == ["api"] and len(argv) > 1 else "")
    status = state.get("github", {}).get(f"{m[1]}-{m[2]}") if m else None
    if status is None:
        print("gh: Not Found (HTTP 404)", file=sys.stderr)
        sys.exit(1)
    print(status if "--jq" in argv and argv[argv.index("--jq") + 1:][:1] == [".status"] else json.dumps({"status": status}))


def cli(tool=None):
    tool = tool or globals().get("TOOL") or os.path.basename(sys.argv[0])
    if tool == "aws":
        pause_point(sys.argv[1:])
    # A tool fed by another's output reads it before taking the lock (`aws ecr get-login-password | docker login`: the
    # aws holds the lock while it writes the token).
    if tool == "docker" and sys.argv[1:2] == ["login"]:
        sys.stdin.read()
    # One call at a time in one world (two Deploys may share it); a tool that hands over to a real program releases it
    # then (the lock's descriptor is not inherited).
    try:
        with open(os.environ["FAKE_STATE"] + ".lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            {"aws": aws, "docker": docker, "python3": python3, "node": node, "npm": npm, "gh": gh}[tool](sys.argv[1:])
    except _Hang as h:
        time.sleep(h.seconds)


if __name__ == "__main__":
    cli()
