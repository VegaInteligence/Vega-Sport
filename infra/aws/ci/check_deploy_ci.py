"""Verify full GitHub CI for a Deploy on main (GH196 / VI-136).

The Deploy workflow calls this after checkout and before assuming its AWS role.
Uses the runner's GitHub context and gh authentication, and exports `ci_run_id`
and `deploy_sha` to GITHUB_OUTPUT on success so downstream steps reuse the same
green CI run and deploy the exact verified commit via `git archive`.

When DEPLOY_COMMIT_SHA is empty (default), HEAD is checked first; if HEAD's CI
is not yet green (e.g. another PR merged onto main while CI was running), the
guard walks main's first-parent history and verifies the newest CI-green ancestor
(up to MAX_ANCESTORS commits back). Pass DEPLOY_COMMIT_SHA=head to require HEAD
strictly, or pass an explicit 40-char ancestor SHA on main.
"""

import json
import os
import re
import subprocess
import sys

WORKFLOW = ".github/workflows/ci.yml"
# On main, push runs every zone changed since the newest verified-green main ancestor (backend/ci/main_base.py)
# and workflow_dispatch runs --full; a pull request's run only checks its PR diff and never counts.
EVENTS = ("push", "workflow_dispatch")
MAIN = "refs/heads/main"
SHA = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
GH_SECONDS = 60
MAX_ANCESTORS = 30


class Refused(Exception):
    pass


class ApiError(Refused):
    """GitHub API transport/format error — never swallowed into ancestor fallback."""


class NotGreen(Refused):
    """Commit has no eligible CI run or its newest eligible CI run is not completed/success."""


def positive(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def command(argv):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=GH_SECONDS)
    except (OSError, subprocess.SubprocessError) as error:
        raise ApiError(f"{argv[0]} failed: {error}") from None


def runs_of(answer):
    """The runs of gh's --paginate --slurp answer: an array of pages, each {"workflow_runs": [run, ...], ...}."""
    try:
        pages = json.loads(answer)
    except ValueError:
        raise ApiError("gh's answer is not JSON") from None
    if not isinstance(pages, list) or not pages:
        raise ApiError("gh's answer is not an array of pages")
    runs = []
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("workflow_runs"), list):
            raise ApiError("a page of gh's answer has no workflow_runs list")
        runs += page["workflow_runs"]
    if not all(isinstance(run, dict) for run in runs):
        raise ApiError("a run of gh's answer is not an object")
    return runs


def single_page_runs(answer):
    """The runs of a single gh api page {"workflow_runs": [run, ...]} (or slurped array)."""
    try:
        parsed = json.loads(answer)
    except ValueError:
        raise ApiError("gh's answer is not JSON") from None
    if isinstance(parsed, list):
        return runs_of(answer)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("workflow_runs"), list):
        raise ApiError("gh's answer has no workflow_runs list")
    runs = parsed["workflow_runs"]
    if not all(isinstance(run, dict) for run in runs):
        raise ApiError("a run of gh's answer is not an object")
    return runs


def eligible(run, sha, repository_id):
    path = run.get("path")
    return (run.get("head_sha") == sha and run.get("head_branch") == "main" and run.get("event") in EVENTS
            and isinstance(path, str) and path.split("@", 1)[0] == WORKFLOW
            and all(isinstance(run.get(side), dict) and run[side].get("id") == repository_id
                    for side in ("repository", "head_repository")))


def valid_run(run):
    return (all(positive(run.get(key)) for key in ("id", "run_number", "run_attempt"))
            and isinstance(run.get("status"), str) and "conclusion" in run
            and isinstance(run["conclusion"], (str, type(None))))


def describe(run, server, repository):
    link = f"{server}/{repository}/actions/runs/{run['id']}/attempts/{run['run_attempt']}"
    return (f"run {run['id']} (#{run['run_number']}, attempt {run['run_attempt']}, {run['event']}) "
            f"status {run['status']}, conclusion {run['conclusion'] or 'none'}: {link}")


def verify_sha(repository, repository_id, sha, server):
    """Verify the exact commit SHA across all pages of its ci.yml runs on main."""
    query = command(["gh", "api", "--method", "GET", "--paginate", "--slurp",
                     f"repos/{repository}/actions/workflows/ci.yml/runs",
                     "-f", "branch=main", "-f", f"head_sha={sha}", "-F", "per_page=100"])
    if query.returncode != 0:
        raise ApiError(f"gh api failed (exit {query.returncode}): {' '.join(query.stderr.split())[:300]}")
    runs = runs_of(query.stdout)
    candidates = [run for run in runs if eligible(run, sha, repository_id)]
    if not candidates:
        raise NotGreen(f"no eligible CI run (ci.yml on main, from a push or a manual run) among the {len(runs)} returned")
    for run in candidates:
        if not valid_run(run):
            raise ApiError("an eligible run has no valid id, run_number, run_attempt, status or conclusion")
    newest = max(candidates, key=lambda run: (run["run_number"], run["run_attempt"]))
    if (newest["status"], newest["conclusion"]) != ("completed", "success"):
        raise NotGreen(f"the newest eligible CI run is not green: {describe(newest, server, repository)}")
    return newest


def first_parent_ancestors(head_sha):
    """Return up to MAX_ANCESTORS first-parent commit SHAs starting at HEAD."""
    listed = command(["git", "rev-list", "--first-parent", f"-n{MAX_ANCESTORS}", head_sha])
    if listed.returncode != 0:
        return [head_sha]
    return [line.strip() for line in listed.stdout.splitlines() if SHA.fullmatch(line.strip())]


def resolve(env):
    """Return (deploy_sha, green_run, skipped_head_reason_or_None), else raise Refused."""
    missing = [name for name in ("GITHUB_REPOSITORY", "GITHUB_REPOSITORY_ID", "GITHUB_SHA", "GITHUB_REF")
               if not env.get(name)]
    if missing:
        raise Refused(f"{', '.join(missing)} not set")
    repository, sha, ref = env["GITHUB_REPOSITORY"], env["GITHUB_SHA"], env["GITHUB_REF"]
    if ref != MAIN:
        raise Refused(f"GITHUB_REF is {ref!r}, not {MAIN}: a Deploy ships main only")
    if not SHA.fullmatch(sha):
        raise Refused(f"GITHUB_SHA {sha!r} is not a commit SHA")
    if not REPOSITORY.fullmatch(repository) or not re.fullmatch(r"[1-9][0-9]*", env["GITHUB_REPOSITORY_ID"]):
        raise Refused("GITHUB_REPOSITORY or GITHUB_REPOSITORY_ID is malformed")
    head = command(["git", "rev-parse", "HEAD"])
    if head.returncode != 0 or head.stdout.strip() != sha:
        raise Refused(f"the checkout's HEAD is {head.stdout.strip() or 'unknown'}, not GITHUB_SHA")

    repository_id = int(env["GITHUB_REPOSITORY_ID"])
    server = env.get("GITHUB_SERVER_URL") or "https://github.com"
    requested = (env.get("DEPLOY_COMMIT_SHA") or "").strip().lower()

    if requested.lower() == "head":
        target, allow_fallback = sha, False
    elif requested:
        if not SHA.fullmatch(requested):
            raise Refused(f"DEPLOY_COMMIT_SHA {requested!r} is not a 40-char commit SHA")
        if requested != sha:
            anc = command(["git", "merge-base", "--is-ancestor", requested, sha])
            if anc.returncode != 0:
                raise Refused(f"DEPLOY_COMMIT_SHA {requested} is not an ancestor of main HEAD {sha}")
        target, allow_fallback = requested, False
    else:
        target, allow_fallback = sha, True

    try:
        return target, verify_sha(repository, repository_id, target, server), None
    except NotGreen as head_reason:
        if not allow_fallback:
            raise
        ancestors = first_parent_ancestors(sha)
        older = [cand for cand in ancestors if cand != sha]
        if not older:
            raise
        # One single query to find the newest green ancestor candidate on main, then full paginated verify (GH196-c).
        recent = command(["gh", "api", "--method", "GET",
                          f"repos/{repository}/actions/workflows/ci.yml/runs",
                          "-f", "branch=main", "-F", "per_page=100"])
        if recent.returncode != 0:
            raise ApiError(f"gh api failed (exit {recent.returncode}): {' '.join(recent.stderr.split())[:300]}")
        runs = single_page_runs(recent.stdout)
        older_set = set(older)
        by_sha = {}
        for run in runs:
            cand = run.get("head_sha")
            if isinstance(cand, str) and cand in older_set and eligible(run, cand, repository_id) and valid_run(run):
                by_sha.setdefault(cand, []).append(run)
        for cand in older:
            cand_runs = by_sha.get(cand)
            if not cand_runs:
                continue
            newest_seen = max(cand_runs, key=lambda r: (r["run_number"], r["run_attempt"]))
            if (newest_seen["status"], newest_seen["conclusion"]) != ("completed", "success"):
                continue
            try:
                verified = verify_sha(repository, repository_id, cand, server)
            except NotGreen:
                continue
            return cand, verified, str(head_reason)
        raise Refused(f"{head_reason}; no verified CI-green ancestor found in the last {len(older)} commits on main") from None


def check(env):
    """Backwards-compatible entry point returning the verified green CI run."""
    _, run, _ = resolve(env)
    return run


def main():
    sha = os.environ.get("GITHUB_SHA", "")
    requested = (os.environ.get("DEPLOY_COMMIT_SHA") or "").strip().lower()
    label_sha = requested if SHA.fullmatch(requested) else sha
    commit = f" for {label_sha}" if SHA.fullmatch(label_sha) else ""
    try:
        deploy_sha, run, skipped_head_reason = resolve(os.environ)
    except Refused as refusal:
        print(f"Deploy refused{commit}: {refusal}", file=sys.stderr)
        return 1
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as out:
            out.write(f"ci_run_id={run['id']}\n")
            out.write(f"deploy_sha={deploy_sha}\n")
    server = os.environ.get("GITHUB_SERVER_URL") or "https://github.com"
    if skipped_head_reason:
        print(
            f"HEAD {sha} skipped ({skipped_head_reason}); deploying newest CI-green ancestor "
            f"{deploy_sha} on main: {describe(run, server, os.environ['GITHUB_REPOSITORY'])}"
        )
    else:
        print(f"CI green for {deploy_sha} on main: {describe(run, server, os.environ['GITHUB_REPOSITORY'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
