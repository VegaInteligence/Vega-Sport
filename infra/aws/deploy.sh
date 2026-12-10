#!/usr/bin/env bash
# Deploy the backend, from the repository root. The same steps run in
# .github/workflows/deploy.yml (vega-v2-deploy role) and on a workstation:
#
#   aws login --profile statarena
#   AWS_PROFILE=statarena PITCHAPI_API_KEY_FILE=~/pitchapi.key bash infra/aws/deploy.sh
#
# Steps (FAILURE_MODES_OPTIMISATIONS.md GH157/GH158): the preflight (the account's, the roles' grants) and the Deploy's
# own state (s3://<release bucket>/deploy/state.json, infra/aws/deploy_state.py: which run deploys, what it stopped);
# the base vega-football-db-postgres and its secrets; the worker's image, named by what it is made of
# (infra/aws/image_identity.py), built and pushed only when the registry does not hold it, before anything stops; the
# candidate's migrations and logins, applied while the worker and the backfill run when every pending migration is
# marked `-- vega:online`, else once both are stopped (their counts saved first); one update giving the services the
# image; the live stack (store, broadcast, full-state read, ingestor); the read API package, its stack and its
# distribution, the distribution's access logs (us-east-1); optionally the historical archive import; the alerts
# (alerts.yaml, and alerts-edge.yaml in us-east-1); the account API (account.yaml) once SSM /vega/v2/account-deploy is
# on (backend/account/DEPLOYMENT.md; its preflight runs first); then a check of the home's personal read through the
# distribution (infra/aws/smoke-favourites.mjs).
#
# DEPLOY_COMPONENTS (VI-135; all, or unset, is the whole Deploy above):
# - worker: the worker and the backfill alone, under the same state and lock (infra/aws/README.md);
# - api: the read API alone (WAF, API stack, edge logs, release-only verification, origin and favourites smokes);
# - alerts: the regional and edge alert stacks alone, preserving deployed worker/backfill/live/account/Panna flags;
# - auto: classifies git changes since the per-component commits stored in state.json (infra/aws/deploy_components.py)
#   and selects none, api, worker, alerts, or safely falls back to all.
#
# Environment: WORKER_DESIRED_COUNT (0, 1, or keep/unset: the count a Deploy saved when it stopped the services and could
# not restore them, else the stack's, else 1 on a first install), BACKFILL_DESIRED_COUNT (unset: the count a Deploy saved
# when it stopped the services and could not restore them, else the stack's: 1 while history is collected, 0 once it is), IMPORT_ARCHIVES
# (false), ARCHIVE_SOURCES_BUCKET (where the pinned archive sources are, under data/sources/; the stack's release bucket
# when unset), CFN_ROLE (CloudFormation service role, set by the workflow), IMAGE_TAG (the commit to deploy, git HEAD by
# default: its export is what is deployed; the worker's image has its own name), PITCHAPI_API_KEY or
# PITCHAPI_API_KEY_FILE (needed once, to create /vega/v2/pitchapi-key), LIVE_PROVIDER (empty: the live circuit is
# deployed, the schedule that starts its ingestor is off), MIGRATE_WAIT_ROUNDS (6: rounds of ten minutes a migrate task
# is waited for), MIGRATE_REPLAY_WINDOW (3600 s: how long after its asking a migrate request whose answer is unknown is
# replayed), CLOSE_ROUNDS and CLOSE_PAUSE (240 × 15 s: how long a stack's operation in progress is awaited before the
# first change), DEPLOY_LOCK_DIR (/tmp: where a workstation's run keeps its lock, a directory of this machine's own). The
# Deploy's state: s3://vega-v2-deploy-state-<account>-<region>/state.json, in the roles stack's bucket
# (GH157.3); another run's is taken over only once that run is known dead (infra/aws/README.md, Takeover and first install).
# VI-35: WAF_MODE (Count or Block; unset, the web ACL keeps its mode, Count the first time).
# GH191 (C7): WAF_PROBES (auto, on or off; unset, the web ACL keeps its ProbeRules, auto the first time).
# GH203 (D10): PREBUILT_PACKAGES_DIR (directory holding manifest.json and verified CI Lambda ZIPs; optional).
# GH220: SMOKE_TEAM and SMOKE_PLAYER, both or neither (public ids t_… and p_…): the club and the player step 12 follows;
# unset, it follows the home's player of the week and the team of his match (infra/aws/smoke-favourites.mjs).
set -euo pipefail
export AWS_REGION=${AWS_REGION:-us-east-2}
# Pure helpers placed before execution so tests can source them cleanly (VEGA_V2_SOURCE_HELPERS=1).
# Track parallel subshells (reconcile, SSM revisions, Wave 1, Wave 2, smoke tail) and drain/terminate them BEFORE releasing the Deploy state lock (DEP-6 / DEP-W2-3).
BG_PIDS=()
BG_TMPDIR=
kill_tree() {
  local parent=$1 child
  if command -v pgrep >/dev/null 2>&1; then
    for child in $(pgrep -P "$parent" 2>/dev/null || true); do
      kill_tree "$child"
    done
  fi
  kill -TERM "$parent" 2>/dev/null || true
}
stop_bg_jobs() {
  local pid
  if [ ${#BG_PIDS[@]} -gt 0 ]; then
    for pid in "${BG_PIDS[@]}"; do
      kill_tree "$pid"
    done
    for pid in "${BG_PIDS[@]}"; do
      wait "$pid" 2>/dev/null || true
    done
    BG_PIDS=()
  fi
  if [ -n "$BG_TMPDIR" ]; then
    rm -rf "$BG_TMPDIR"
    BG_TMPDIR=
  fi
}
# A call whose error matters (GH157): its output in AWS_OUT; failed, the error's code (the CLI's « An error occurred
# (<Code>) ») in AWS_CODE and its message in AWS_ERROR. A refusal is never read as an absence.
call() {
  local err
  err=$(mktemp)
  if AWS_OUT=$(aws "$@" 2>"$err"); then AWS_CODE=; AWS_ERROR=; rm -f "$err"; return 0; fi
  AWS_CODE=$(sed -n 's/.*An error occurred (\([A-Za-z0-9]*\)).*/\1/p' "$err" | head -n 1)
  AWS_ERROR=$(tr '\n' ' ' <"$err" | cut -c1-300)
  rm -f "$err"
  [ -n "$AWS_CODE" ] || AWS_CODE=Unknown
  return 1
}
sha256() { openssl dgst -sha256 -r "$@" | cut -d' ' -f1; }
# Read SSM parameter metadata (Version + LastModifiedDate, never WithDecryption) for a list of names in argument order
# (DEP-W2-1): single-session boto3 get_parameter() fast-path (single-parameter API only, matching DeployRole's
# ssm:GetParameter grant) with seamless fallback to parallel CLI get-parameter subshells when FAKE_STATE is set,
# boto3 is absent, or workstation credentials use `aws login`. Real SSM/IAM errors fail loudly.
SSM_VERSIONS=
ssm_versions() {
  SSM_VERSIONS=
  [ $# -gt 0 ] || return 0
  local out code ssm_dir idx=0 name names=() pids=() i rc val err_code
  if [ -z "${FAKE_STATE:-}" ] && command -v python3 >/dev/null 2>&1; then
    code=0
    out=$(python3 - "$@" <<'PY'
import os, sys

try:
    import boto3
except ImportError:
    sys.exit(42)

try:
    session = boto3.Session()
    if session.get_credentials() is None:
        sys.exit(42)
    client = session.client("ssm", region_name=os.environ.get("AWS_REGION") or None)
except Exception as err:
    if any(k in type(err).__name__ for k in ("Cred", "SSO", "Token")):
        sys.exit(42)
    print(f"deploy: could not initialize SSM client ({type(err).__name__}): {err}", file=sys.stderr)
    sys.exit(1)

lines = []
for param_name in sys.argv[1:]:
    try:
        resp = client.get_parameter(Name=param_name)
    except Exception as err:
        resp_err = getattr(err, "response", None)
        if isinstance(resp_err, dict) and isinstance(resp_err.get("Error"), dict):
            err_code = resp_err["Error"].get("Code") or "Unknown"
            print(f"deploy: the version of {param_name} could not be read ({err_code})", file=sys.stderr)
            sys.exit(1)
        if any(k in type(err).__name__ for k in ("Cred", "SSO", "Token")):
            sys.exit(42)
        print(f"deploy: the version of {param_name} could not be read ({type(err).__name__})", file=sys.stderr)
        sys.exit(1)
    p = resp["Parameter"]
    ts = p["LastModifiedDate"].astimezone().isoformat()
    lines.append(f"{param_name} {p['Version']}\t{ts}")

sys.stdout.write("\n".join(lines) + "\n")
PY
    ) || code=$?
    if [ "$code" = 0 ]; then
      SSM_VERSIONS="$out"$'\n'
      return 0
    elif [ "$code" != 42 ]; then
      exit 1
    fi
  fi
  ssm_dir=$(mktemp -d)
  BG_TMPDIR=$ssm_dir
  BG_PIDS=()
  for name in "$@"; do
    idx=$((idx + 1))
    names+=("$name")
    (
      trap - EXIT INT TERM HUP
      if call ssm get-parameter --name "$name" --query '[Parameter.Version,Parameter.LastModifiedDate]' --output text; then
        printf '%s' "$AWS_OUT" >"$ssm_dir/$idx.out"
      else
        printf '%s' "$AWS_CODE" >"$ssm_dir/$idx.code"
        exit 1
      fi
    ) &
    pids+=("$!")
    BG_PIDS+=("$!")
  done
  local failed_name= failed_code=
  for i in "${!pids[@]}"; do
    rc=0; wait "${pids[$i]}" || rc=$?
    if [ "$rc" != 0 ] && [ -z "$failed_name" ]; then
      failed_name=${names[$i]}
      failed_code=$(cat "$ssm_dir/$((i + 1)).code" 2>/dev/null || echo Unknown)
    fi
  done
  BG_PIDS=()
  if [ -n "$failed_name" ]; then
    rm -rf "$ssm_dir"
    BG_TMPDIR=
    echo "deploy: the version of $failed_name could not be read ($failed_code)" >&2
    exit 1
  fi
  for i in "${!names[@]}"; do
    val=$(cat "$ssm_dir/$((i + 1)).out")
    SSM_VERSIONS+="${names[$i]} $val"$'\n'
  done
  rm -rf "$ssm_dir"
  BG_TMPDIR=
}
# What the services read from SSM, by version only (no value): a rotation gives another revision, which replaces their
# tasks once so that they read it (step 2); a worker-only run compares it with the stack's (VI-135). ODDS: the optional
# /vega/v2/odds-api-key (The Odds API, bookmakers' odds of the coming matches), created once.
secrets_revision() {
  ssm_versions "$@"
  SECRETS=$(printf '%s' "$SSM_VERSIONS" | sha256)
}
# What ensure_logins() in migrate.py writes to PostgreSQL, by SSM metadata only (no value): a rotation of ANY
# DB login password (including /vega/v2/password-read, which SecretsRevision does not cover) or a change in
# Account/Panna login state changes LOGINS_SHA so Step 4 runs ensure_logins() instead of skipping (GH340 / DEP-2).
logins_revision() {
  local acc=$1 pan=$2
  shift 2
  ssm_versions "$@"
  LOGINS_SHA=$(printf 'account=%s\npanna=%s\n%s' "$acc" "$pan" "$SSM_VERSIONS" | sha256)
}
[ "${VEGA_V2_SOURCE_HELPERS:-}" = 1 ] && return 0
ACCOUNT=361769570630
REGISTRY="$ACCOUNT.dkr.ecr.$AWS_REGION.amazonaws.com"
RELEASES="vega-v2-releases-$ACCOUNT-$AWS_REGION"
# The Deploy's state: the one object of a bucket the roles stack creates, before anything a Deploy creates (GH157.3).
STATE_BUCKET="vega-v2-deploy-state-$ACCOUNT-$AWS_REGION"
SUBNETS=subnet-0233a9567335f56ce
TAG=${IMAGE_TAG:-$(git rev-parse HEAD)}
COMPONENTS=${DEPLOY_COMPONENTS:-all}
case "$COMPONENTS" in all|api|worker|alerts|auto) ;; *) echo "DEPLOY_COMPONENTS is all, api, worker, alerts or auto" >&2; exit 1 ;; esac
# What is deployed is the commit $TAG and nothing else: the image, the two Lambda packages
# and the templates are read from a clean export of that commit, never from the checkout.
# (A checkout can be edited while the deploy runs, by hand or by a second session: the
# change went out under a tag that does not hold it.) The export holds what the deploy
# reads: backend, infra, and dashboard for the site's files the image and the read API share.
if [ -z "${VEGA_V2_DEPLOY_EXPORT:-}" ]; then
  git_dir=$(git rev-parse --absolute-git-dir 2>/dev/null || true)
  prebuilt_abs=
  if [ -n "${PREBUILT_PACKAGES_DIR:-}" ]; then
    if [ -d "$PREBUILT_PACKAGES_DIR" ]; then
      prebuilt_abs=$(cd "$PREBUILT_PACKAGES_DIR" && pwd)
    else
      prebuilt_abs=$PREBUILT_PACKAGES_DIR
    fi
  fi
  export_dir=$(mktemp -d)
  trap 'rm -rf "$export_dir"' EXIT
  git archive --format=tar "$TAG" backend infra dashboard | tar -xf - -C "$export_dir"
  if [ "$COMPONENTS" != all ]; then
    if [ "$COMPONENTS" = worker ]; then
      if ! grep -Fqx 'COMPONENTS=${DEPLOY_COMPONENTS:-all}' "$export_dir/infra/aws/deploy.sh"; then
        echo "deploy: commit $TAG does not support worker mode" >&2
        exit 1
      fi
    elif ! grep -Fq 'all|api|worker|alerts|auto' "$export_dir/infra/aws/deploy.sh"; then
      echo "deploy: commit $TAG does not support $COMPONENTS mode" >&2
      exit 1
    fi
  fi
  (cd "$export_dir" && IMAGE_TAG=$TAG VEGA_V2_DEPLOY_EXPORT=1 VEGA_V2_DEPLOY_GIT_DIR="$git_dir" PREBUILT_PACKAGES_DIR="$prebuilt_abs" bash infra/aws/deploy.sh)
  exit
fi
COUNT=${WORKER_DESIRED_COUNT:-keep}
case "$COUNT" in 0|1|keep) ;; *) echo "WORKER_DESIRED_COUNT is 0, 1 or keep" >&2; exit 1 ;; esac
MIGRATE_ROUNDS=${MIGRATE_WAIT_ROUNDS:-6}
case "$MIGRATE_ROUNDS" in [1-9]|[1-9][0-9]) ;; *) echo "MIGRATE_WAIT_ROUNDS is 1 to 99" >&2; exit 1 ;; esac
case "${BACKFILL_DESIRED_COUNT:-}" in ""|0|1) ;; *) echo "BACKFILL_DESIRED_COUNT is 0 or 1" >&2; exit 1 ;; esac
case "${WAF_PROBES:-}" in ""|auto|on|off) ;; *) echo "WAF_PROBES is auto, on or off" >&2; exit 1 ;; esac
case "${PANNA_SCHEDULE_STATE:-}" in ""|DISABLED|ENABLED) ;; *) echo "PANNA_SCHEDULE_STATE is DISABLED or ENABLED" >&2; exit 1 ;; esac
# GH348 (Astra P2-09, Fable P2-5): validate live parameters strictly as bounded whole numbers / allowed enums before any AWS call.
case "${LIVE_PROVIDER:-}" in ""|pitchapi) ;; *) echo "LIVE_PROVIDER is empty or pitchapi" >&2; exit 1 ;; esac
case "${LIVE_EXPOSURE:-}" in ""|off|public) ;; *) echo "LIVE_EXPOSURE is off or public" >&2; exit 1 ;; esac
case "${LIVE_STREAM:-}" in ""|auto|off) ;; *) echo "LIVE_STREAM is auto or off" >&2; exit 1 ;; esac
while read -r _live_num _live_min _live_max; do
  _live_val=${!_live_num:-}
  if [ -n "$_live_val" ]; then
    if ! [[ "$_live_val" =~ ^(0|[1-9][0-9]{0,5})$ ]]; then
      echo "deploy: $_live_num must be a whole integer between $_live_min and $_live_max (got '$_live_val'); nothing is changed" >&2
      exit 1
    fi
    if [ "$_live_val" -lt "$_live_min" ] || [ "$_live_val" -gt "$_live_max" ]; then
      echo "deploy: $_live_num must be between $_live_min and $_live_max (got '$_live_val'); nothing is changed" >&2
      exit 1
    fi
  fi
done <<'LIVE_BOUNDS'
LIVE_POLL_INTERVAL 10 300
LIVE_MAX_RPM 1 550
LIVE_DAILY_BUDGET 0 15000
LIVE_QUOTA_RESERVE 500 12000
LIVE_BOUNDS
# VI-135: what this run deploys: all (the default), api, worker, alerts or auto. A partial run refuses what it would
# not do rather than leave it undone in silence.
if [ "$COMPONENTS" = worker ] || [ "$COMPONENTS" = api ] || [ "$COMPONENTS" = alerts ]; then
  asked=
  [ "${IMPORT_ARCHIVES:-false}" = true ] && asked+=" IMPORT_ARCHIVES=true (the archive import);"
  [ -n "${BACKFILL_DESIRED_COUNT:-}" ] && asked+=" BACKFILL_DESIRED_COUNT (the backfill keeps the stack's count);"
  [ -n "${PANNA_SCHEDULE_STATE:-}" ] && asked+=" PANNA_SCHEDULE_STATE (the PannaData schedule);"
  [ "$COMPONENTS" != api ] && [ -n "${WAF_MODE:-}" ] && asked+=" WAF_MODE (the web ACL);"
  [ "$COMPONENTS" != api ] && [ -n "${WAF_PROBES:-}" ] && asked+=" WAF_PROBES (the web ACL);"
  [ "$COMPONENTS" != worker ] && [ "$COUNT" != keep ] && asked+=" WORKER_DESIRED_COUNT=$COUNT (the worker keeps the stack's count);"
  if [ -n "$asked" ]; then
    echo "deploy: DEPLOY_COMPONENTS=$COMPONENTS deploys only its own component, and this run asks for more:$asked a full Deploy's (components all); nothing is changed" >&2
    exit 1
  fi
fi
# Copies of the read API's function that may run at once (api.yaml, ReservedConcurrency).
# Passed on every deploy: CloudFormation keeps a stack's previous value for a parameter
# that is not. The login's connection limit follows it (backend/vega/migrate.py).
API_COPIES=32
# The live ingestor stays off until a live provider is chosen (doc "Live"): LIVE_PROVIDER names its
# adapter (vega/live/adapters.py) and turns on the schedule that starts it.
ARCHIVES=${ARCHIVE_SOURCES_BUCKET:-}
role=(); [ -n "${CFN_ROLE:-}" ] && role=(--role-arn "$CFN_ROLE")
load_pitchapi_key() {
  if [ -z "${PITCHAPI_API_KEY:-}" ] && [ -n "${PITCHAPI_API_KEY_FILE:-}" ]; then
    PITCHAPI_API_KEY=$(cat "$PITCHAPI_API_KEY_FILE")
    export PITCHAPI_API_KEY
  fi
}
if [ "$COMPONENTS" = all ]; then load_pitchapi_key; fi
[ "$(aws sts get-caller-identity --query Account --output text)" = "$ACCOUNT" ] || { echo "wrong AWS account" >&2; exit 1; }
# The pinned archive sources live in the stack's own release bucket (data/sources/), next to
# the function packages: nothing of the stack reads another bucket.
[ -z "$ARCHIVES" ] && ARCHIVES=$RELEASES
output() { aws cloudformation describe-stacks --stack-name "$1" --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text 2>/dev/null || true; }
stack() { aws cloudformation deploy ${role[@]+"${role[@]}"} --no-fail-on-empty-changeset --stack-name "$1" --template-file "infra/aws/$2" "${@:3}"; }
run_task() {
  local family=$1 sg task
  shift
  sg=$(output vega-v2-database WorkerSecurityGroup)
  task=$(aws ecs run-task --cluster vega-v2 --task-definition "$family" --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$sg],assignPublicIp=ENABLED}" \
    "$@" --query 'tasks[0].taskArn' --output text)
  echo "$task"
}
ssm_value() { aws ssm get-parameter --name "$1" ${2:+--with-decryption} --query Parameter.Value --output text 2>/dev/null || true; }
# GH203 (D10): verify and return a prebuilt CI Lambda package for $TAG when PREBUILT_PACKAGES_DIR is set.
prebuilt_package() {
  local kind=$1 path
  [ -n "${PREBUILT_PACKAGES_DIR:-}" ] || return 1
  if path=$(python3 infra/aws/package_api.py verify "$PREBUILT_PACKAGES_DIR" --commit "$TAG" --kind "$kind" 2>/dev/null); then
    printf '%s\n' "$path"
    return 0
  fi
  echo "deploy: prebuilt $kind package unavailable or mismatched for $TAG; building locally" >&2
  return 1
}

# --- Account API (VI-38; backend/account/DEPLOYMENT.md, FAILURE_MODES.md section 10) ---
# One switch: SSM /vega/v2/account-deploy (String), on or off, created last by the owner. Absent
# or off, nothing of the account is touched: the Deploy is the one before the account, plus one
# line. On, every prerequisite is checked here, before anything changes; a missing or malformed
# one stops the Deploy naming it (never a Deploy stopped midway by a half-prepared account).
# Values are checked against account.yaml's AllowedPattern and never printed.
ACCOUNT=off
account_on=()
account_preflight() {
  local LC_ALL=C switch status value problems=() p name pattern need secure bytes
  switch=$(ssm_value /vega/v2/account-deploy)
  case "$switch" in
    "") echo "account: off (no SSM parameter /vega/v2/account-deploy): the account API is not deployed (backend/account/DEPLOYMENT.md, section 3)"; return 0 ;;
    off) echo "account: off (/vega/v2/account-deploy is off): the account API is not deployed (backend/account/DEPLOYMENT.md, section 3)"; return 0 ;;
    on) ;;
    *) problems+=("/vega/v2/account-deploy holds neither value allowed: it must be on or off") ;;
  esac
  if [ ${#problems[@]} = 0 ]; then
    [ "$(output vega-v2-deploy-roles AccountGrants)" = 2 ] ||
      problems+=("stack vega-v2-deploy-roles: its output AccountGrants is not 2: the owner updates it from the Mac with infra/aws/deploy-roles.yaml (backend/account/DEPLOYMENT.md, section 3)")
    # name, pattern (account.yaml's AllowedPattern, matched on the whole value), required or optional, String or
    # SecureString, and a length in bytes (min-max) where a pattern would repeat more than 255 times, which macOS's bash
    # 3.2 cannot compile (review of 07 h 09): the Neon key's 16 to 512 printable ASCII bytes but the space, under LC_ALL=C.
    while read -r name pattern need secure bytes; do
      value=$(ssm_value "$name" "$([ "$secure" = SecureString ] && echo decrypt)")
      if [ -z "$value" ]; then
        [ "$need" = optional ] || problems+=("$name: missing (SSM $secure; backend/account/DEPLOYMENT.md, section 3)")
      elif ! [[ $value =~ ^($pattern)$ ]] || { [ -n "$bytes" ] && { [ "${#value}" -lt "${bytes%-*}" ] || [ "${#value}" -gt "${bytes#*-}" ]; }; }; then
        problems+=("$name: malformed (SSM $secure, not of the form infra/aws/account.yaml accepts)")
      fi
    done <<'PREREQUISITES'
/vega/v2/neon-auth-url https://[A-Za-z0-9.-]+(/[A-Za-z0-9._~-]+)*/? required String
/vega/v2/neon-project-id [A-Za-z0-9_-]{1,64} required String
/vega/v2/neon-branch-id [A-Za-z0-9_-]{1,64} required String
/vega/v2/site-origins (https://[a-z0-9.-]+|http://localhost:[0-9]+)(,(https://[a-z0-9.-]+|http://localhost:[0-9]+))* required String
/vega/v2/neon-api-key [[:graph:]]+ optional SecureString 16-512
/vega/v2/account-database-url postgresql://vega_v2_account:[^@]+@[^/]+/vega_v2 optional SecureString
/vega/v2/pass-key/k1 [A-Za-z0-9_-]{43,} optional SecureString
PREREQUISITES
    # Absent, the stack is created at step 11; present, CloudFormation must be able to update it.
    status=$(aws cloudformation describe-stacks --stack-name vega-v2-account --query 'Stacks[0].StackStatus' --output text 2>/dev/null || true)
    case "$status" in
      ""|CREATE_COMPLETE|UPDATE_COMPLETE|UPDATE_ROLLBACK_COMPLETE|IMPORT_COMPLETE|IMPORT_ROLLBACK_COMPLETE) ;;
      ROLLBACK_COMPLETE) problems+=("stack vega-v2-account is ROLLBACK_COMPLETE (its first creation failed): the owner deletes it from the Mac (aws cloudformation delete-stack --profile statarena --region us-east-2 --stack-name vega-v2-account) and the next Deploy creates it again") ;;
      UPDATE_ROLLBACK_FAILED) problems+=("stack vega-v2-account is UPDATE_ROLLBACK_FAILED: the owner recovers it from the Mac (aws cloudformation continue-update-rollback --profile statarena --region us-east-2 --stack-name vega-v2-account)") ;;
      *) problems+=("stack vega-v2-account is $status: CloudFormation cannot update it now (backend/account/DEPLOYMENT.md, section 3)") ;;
    esac
  fi
  if [ ${#problems[@]} -gt 0 ]; then
    for p in "${problems[@]}"; do echo "account: $p" >&2; done
    echo "account: the Deploy stops before changing anything. To deploy without the account, set /vega/v2/account-deploy to off (aws ssm put-parameter --name /vega/v2/account-deploy --type String --overwrite --value off)." >&2
    return 1
  fi
  ACCOUNT=on
  account_on=(Account=true)
  echo "account: on: every prerequisite is present; the account API is deployed at step 11 (stack vega-v2-account)"
}
# A partial run (VI-135) reads neither switch: the account API, PannaData's login and the worker stack's Account and
# Panna stay as they are. An auto run defers them until it resolves to all.
if [ "$COMPONENTS" = all ]; then account_preflight; elif [ "$COMPONENTS" != auto ]; then echo "account, panna: not read ($COMPONENTS only: the account API, PannaData's login and the worker stack's Account and Panna are kept)"; fi
# --- end of the account preflight ---
# --- PannaData's login (GH278, backend/panna/README.md) ---
# One switch: SSM /vega/v2/panna-deploy (String), on or off, set by the owner. Absent, nothing of PannaData is touched.
# Off: Panna=false on the worker and alerts stacks, so the migrate task no longer gets the login's password (a rollback,
# backend/panna/ROLLBACK.sql, is then not undone by the next Deploy); the secrets stay in SSM.
# On: secrets.sh creates the login's password and URL (/vega/v2/password-panna, /vega/v2/panna-database-url),
# the migrate task applies backend/panna/sql and sets vega_v2_panna (4 connections), and the connections alarm counts
# them. The loader itself runs outside AWS; nothing of it is deployed.
PANNA=off
panna_on=()
panna_preflight() {
  local switch
  switch=$(ssm_value /vega/v2/panna-deploy)
  case "$switch" in
    ""|None) echo "panna: off (no SSM parameter /vega/v2/panna-deploy): nothing of PannaData is deployed (backend/panna/README.md)"; return 0 ;;
    off) echo "panna: off (/vega/v2/panna-deploy is off): Panna=false, the migrate task no longer sets the login (backend/panna/README.md)"
         panna_on=(Panna=false); return 0 ;;
    on) ;;
    *) echo "panna: /vega/v2/panna-deploy holds neither value allowed: it must be on or off; nothing is changed" >&2; exit 1 ;;
  esac
  PANNA=on
  panna_on=(Panna=true)
  echo "panna: on: the migrate task applies backend/panna/sql and sets the login vega_v2_panna"
}
if [ "$COMPONENTS" = all ]; then panna_preflight; fi
# --- end of the PannaData switch ---

# --- The Deploy's grants and its own state (GH157, GH157.3) -----------------------------------------------------------
# The roles of deploy-roles.yaml are the owner's (the workflow cannot update them): this Deploy needs their grants of
# the deploy state, observability and the scoped invocation of the read API (steps 11b and 11c), version 2; a worker-only
# run also pulls the worker's images (VI-135, ecr:GetDownloadUrlForLayer), version 3, which a full Deploy accepts too.
DEPLOY_GRANTS=
if [ "$COMPONENTS" = worker ]; then
  [ "$(output vega-v2-deploy-roles DeployGrants)" = 3 ] || {
    echo "deploy: stack vega-v2-deploy-roles: its output DeployGrants is not 3: a worker-only Deploy reads the migration files of the worker's images in the registry (docker pull: ecr:GetDownloadUrlForLayer); the owner updates the stack from the Mac with infra/aws/deploy-roles.yaml (infra/aws/README.md, The Deploy's grants); nothing is changed" >&2
    exit 1
  }
  DEPLOY_GRANTS=3
else
  DEPLOY_GRANTS=$(output vega-v2-deploy-roles DeployGrants)
  case "$DEPLOY_GRANTS" in
    2|3) ;;
    *) echo "deploy: stack vega-v2-deploy-roles: its output DeployGrants is not 2 or 3: the owner updates it from the Mac with infra/aws/deploy-roles.yaml (infra/aws/README.md, One-time setup); nothing is changed" >&2
       exit 1 ;;
  esac
fi
# The stacks' roles carry the permissions boundary vega-v2-workload-boundary (infra/aws/README.md, The workload boundary),
# which the roles stack creates and lets vega-v2-cloudformation set, and names in its output WorkloadBoundary. A run that
# deploys a stack holding roles needs it: all, api, worker, and auto, which may become any of them; the alerts hold none.
if [ "$COMPONENTS" != alerts ]; then
  case "$(output vega-v2-deploy-roles WorkloadBoundary)" in
    arn:aws:iam::*:policy/vega-v2-workload-boundary) ;;
    *) echo "deploy: stack vega-v2-deploy-roles: its output WorkloadBoundary is not the policy vega-v2-workload-boundary: the roles of the stacks this run deploys carry that permissions boundary, which the roles stack creates and lets vega-v2-cloudformation set; the owner updates the stack from the Mac with infra/aws/deploy-roles.yaml (infra/aws/README.md, The workload boundary); nothing is changed" >&2
       exit 1 ;;
  esac
fi
# Who deploys: a GitHub run (its run and attempt), else a workstation's: host:<this machine>:<its process>:<a token of its
# own, 32 random hex digits>. A workstation's run holds, from here, a lock every command it starts inherits (descriptor 9
# on <DEPLOY_LOCK_DIR, /tmp>/vega-deploy-<token>.lock, infra/aws/run_lock.py): while any process of the run lives, it is
# held (GH157-ad). This machine: its short name and a digest of its machine identity (run_lock.py host, GH157-u); a
# machine without one names no host and a workstation's Deploy stops there (GH157-af).
THIS_HOST=$(python3 infra/aws/run_lock.py host) || THIS_HOST=
LOCK_DIR=${DEPLOY_LOCK_DIR:-/tmp}
OWNER=${GITHUB_RUN_ID:+gh-$GITHUB_RUN_ID-${GITHUB_RUN_ATTEMPT:-1}}
if [ -z "$OWNER" ]; then
  if [ -z "$THIS_HOST" ]; then
    echo "deploy: this machine has no identity of its own (no /etc/machine-id, no IOPlatformUUID, or a placeholder): a workstation's Deploy is named by it, so that another machine of its short name is never taken for this one: deploy from GitHub Actions (the Deploy workflow), or give this machine an identity (on Linux: systemd-machine-id-setup). Nothing is changed." >&2
    exit 1
  fi
  RUN_TOKEN=$(python3 infra/aws/run_lock.py token)
  OWNER="host:$THIS_HOST:$$:$RUN_TOKEN"
  RUN_LOCK="$LOCK_DIR/vega-deploy-$RUN_TOKEN.lock"
  exec 9>>"$RUN_LOCK"
  python3 infra/aws/run_lock.py hold 9 || { echo "deploy: this run's lock $RUN_LOCK could not be taken: nothing is changed" >&2; exit 1; }
fi
STATE=off STATE_ETAG= STATE_PHASE=idle STATE_OWNER= STATE_BEFORE_WORKER= STATE_BEFORE_BACKFILL= STATE_BEFORE_IMAGE= STATE_BEFORE_DIGEST=
STATE_CHANGED=false STATE_UNSAFE=false STATE_TOOK_OVER= STATE_TOOK_OVER_AGE= STATE_HOLDER= STATE_HOLDER_PHASE= STATE_HOLDER_AGE= STATE_ABANDONED=
STATE_MIGRATE_TOKEN= STATE_MIGRATE_PHASE= STATE_MIGRATE_ARN= STATE_MIGRATE_TASKDEF= STATE_MIGRATE_COMMAND= STATE_MIGRATE_SG= STATE_MIGRATE_ASKED= STATE_MIGRATE_SEEN=
STATE_DEPLOYED_ALL= STATE_DEPLOYED_API= STATE_DEPLOYED_WORKER= STATE_DEPLOYED_ALERTS= STATE_DEPLOYED_SQL_SHA= STATE_DEPLOYED_LOGINS_SHA=
TAKEOVER_PROOF= HOLDER_WHY=
# Another run is known dead (FAILURE_MODES_OPTIMISATIONS.md GH157.3), never for its age and never on a word alone: a
# GitHub run once GitHub says its attempt completed (a hosted runner's job is over, its machine gone); a workstation's run
# once its lock is found in this machine's lock directory and free (no process of it lives: the shell and every command it
# started); a run the owner attested dead (deploy_state.py abandon). A lock held: the run lives. A lock absent or
# unreadable here, or a name without a run token (an earlier Deploy's): nothing is proved — another machine's run (of any
# name or identity, a clone), or this one's before a restart or a cleaning of the lock directory — and only the owner's
# attestation lets the next Deploy take it over (GH157-ag), and never over its lock still held here (an attestation
# written on another machine, where that lock does not show). HOLDER_WHY says what would prove it otherwise.
known_dead() {
  local holder=$1 status host lock_state lock attest attested= over=
  TAKEOVER_PROOF= HOLDER_WHY=
  [ -n "$holder" ] || return 1
  if [ -n "$STATE_ABANDONED" ] && [ "$STATE_ABANDONED" = "$holder" ]; then
    attested=yes over=", and the owner's attestation does not stand over it"
  fi
  if [[ $holder =~ ^gh-([0-9]+)-([0-9]+)$ ]]; then
    if [ -z "${GITHUB_REPOSITORY:-}" ] || ! command -v gh >/dev/null 2>&1; then
      HOLDER_WHY="It is a GitHub run, and this run cannot ask GitHub (gh and GITHUB_REPOSITORY, as the workflow has them): run the Deploy from the workflow once that run has ended."
      return 1
    fi
    status=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/${BASH_REMATCH[1]}/attempts/${BASH_REMATCH[2]}" --jq .status 2>/dev/null) || status=
    if [ "$status" = completed ]; then TAKEOVER_PROOF="its GitHub run is completed: its runner is gone"; return 0; fi
    HOLDER_WHY="Its GitHub run is not known finished (GitHub answered: ${status:-nothing}): once it has ended, the next Deploy takes it over."
    return 1
  fi
  if [[ $holder =~ ^host:([^:]+):[0-9]+:[^:]+$ ]]; then
    host=${BASH_REMATCH[1]}
    read -r lock_state lock < <(python3 infra/aws/run_lock.py state "$holder") || lock_state=unreadable
    attest="once its processes are known gone (that machine off or restarted, or the run's shell and every command it started stopped), the owner attests it: python3 infra/aws/deploy_state.py abandon --bucket $STATE_BUCKET --holder '$holder' --reason '<what was checked>' (infra/aws/README.md); the next Deploy then takes it over"
    case "$lock_state" in
      free) TAKEOVER_PROOF="no process of its run lives (its lock $lock is here and free)"; return 0 ;;
      held) HOLDER_WHY="A process of its run is alive on this machine (its lock $lock is held: its shell, or a command it started such as an aws cloudformation deploy)$over: wait for them or stop them all; the next Deploy then takes it over."; return 1 ;;
    esac
    if [ -n "$attested" ]; then TAKEOVER_PROOF="the owner attested it dead (deploy_state.py abandon)"; return 0; fi
    case "$lock_state" in
      untokened) HOLDER_WHY="It ran on host $host under an earlier Deploy's name (no run token), which this run cannot check: nothing here proves it dead; $attest." ;;
      absent) HOLDER_WHY="Its lock $lock is not in this machine's lock directory (it ran on host $host: another machine, or this one before a restart or a cleaning of $LOCK_DIR), which this run cannot check: nothing here proves it dead; $attest." ;;
      *) HOLDER_WHY="Its lock $lock cannot be read here ($lock_state), which this run cannot check: nothing here proves it dead; $attest." ;;
    esac
    return 1
  fi
  if [ -n "$attested" ]; then TAKEOVER_PROOF="the owner attested it dead (deploy_state.py abandon)"; return 0; fi
  HOLDER_WHY="Its name is neither a GitHub run's nor a workstation's: the owner settles it (infra/aws/README.md, Takeover and first install)."
  return 1
}
take_state() {
  local out code=0
  out=$(python3 infra/aws/deploy_state.py acquire --bucket "$STATE_BUCKET" --owner "$OWNER") || code=$?
  if [ "$code" = 4 ]; then
    eval "$out"
    if known_dead "$STATE_HOLDER"; then
      code=0
      out=$(python3 infra/aws/deploy_state.py acquire --bucket "$STATE_BUCKET" --owner "$OWNER" --takeover "$STATE_HOLDER") || code=$?
    else
      echo "deploy: another Deploy ($STATE_HOLDER) holds the Deploy state (phase $STATE_HOLDER_PHASE, last seen $STATE_HOLDER_AGE min ago): a run is taken over only once known dead, whatever its age. $HOLDER_WHY Nothing is changed." >&2
      exit 1
    fi
  fi
  case "$code" in
    0) eval "$out"; STATE=on
       [ -n "$STATE_TOOK_OVER" ] && echo "deploy: taking over $STATE_TOOK_OVER ($TAKEOVER_PROOF; phase $STATE_PHASE, last seen $STATE_TOOK_OVER_AGE min ago): its saved counts and intents are kept"
       echo "deploy: the Deploy state is this run's ($OWNER)" ;;
    3) echo "deploy: the bucket $STATE_BUCKET, where the Deploy's state lives, does not exist: the owner updates the stack vega-v2-deploy-roles, which creates it (infra/aws/README.md, One-time setup); nothing is changed" >&2
       exit 1 ;;
    *) exit 1 ;;
  esac
}
# A change of the state: refused, the Deploy stops. Refused because another run wrote it (exit 5), the state is lost
# to this run: it changes nothing more, its exit neither restores nor releases anything (GH157-o, GH157-p).
lost_state() {
  STATE=lost
  echo "deploy: the Deploy state is another run's now: this run stops here and changes nothing more (no restore, no release)" >&2
}
set_state() {
  [ "$STATE" = on ] || return 0
  local out code=0
  out=$(python3 infra/aws/deploy_state.py set --bucket "$STATE_BUCKET" --owner "$OWNER" --etag "$STATE_ETAG" "$@") || code=$?
  [ "$code" = 5 ] && { lost_state; exit 1; }
  [ "$code" = 0 ] || exit 1
  eval "$out"
}
# Before each step that changes the worker, the backfill, the base or a stack: the state written again (still this
# run's).
hold_state() { set_state; }
# The same check where the run must go on whatever it finds (its exit): 1 when the state is not this run's.
still_ours() {
  [ "$STATE" = on ] || return 1
  local out code=0
  out=$(python3 infra/aws/deploy_state.py set --bucket "$STATE_BUCKET" --owner "$OWNER" --etag "$STATE_ETAG") || code=$?
  [ "$code" = 5 ] && { lost_state; return 1; }
  [ "$code" = 0 ] || return 1
  eval "$out"
}
release_state() {
  [ "$STATE" = on ] || return 0
  local out code=0
  out=$(python3 infra/aws/deploy_state.py release --bucket "$STATE_BUCKET" --owner "$OWNER" --etag "$STATE_ETAG" "$@") || code=$?
  [ "$code" = 5 ] && { lost_state; return 1; }
  [ "$code" = 0 ] || return 1
  eval "$out"
  STATE=released
}
# --- What a dead run left (GH157.3), reconciled before the first change, taken over or not -------------------------------
# Each stack's operation in progress is awaited to its end (CloudFormation finishes what was submitted, CLI or no CLI);
# REVIEW_IN_PROGRESS, a stack whose creating change set was never executed, is no operation: deploy makes its own change
# set on it. No change set is deleted: executing one deletes a stack's others, and a manual one is the owner's. Then
# each status is read again, and the migrate task the state names is settled.
STACKS="vega-v2-database:$AWS_REGION vega-v2-worker:$AWS_REGION vega-v2-live:$AWS_REGION vega-v2-api:$AWS_REGION vega-v2-alerts:$AWS_REGION vega-v2-account:$AWS_REGION vega-v2-waf:us-east-1 vega-v2-edge-logs:us-east-1 vega-v2-alerts-edge:us-east-1"
stack_status() {
  if call cloudformation describe-stacks --region "$2" --stack-name "$1" --query 'Stacks[0].StackStatus' --output text; then
    STATUS=$AWS_OUT
  elif [ "$AWS_CODE" = ValidationError ] && [[ $AWS_ERROR == *"does not exist"* ]]; then
    STATUS=
  else
    echo "deploy: the stack $1 could not be read ($AWS_CODE): nothing is changed" >&2; exit 1
  fi
}
reconcile() {
  local rec_dir idx=0 pair name region pids=() names=() regions=() busy= failed=0 i rc
  rec_dir=$(mktemp -d)
  BG_TMPDIR=$rec_dir
  BG_PIDS=()
  # Pass 1: probe every stack in parallel and await any *_IN_PROGRESS operations concurrently.
  for pair in $STACKS; do
    name=${pair%%:*} region=${pair#*:}
    idx=$((idx + 1))
    names+=("$name") regions+=("$region")
    (
      trap - EXIT INT TERM HUP
      local round
      for round in $(seq 1 "${CLOSE_ROUNDS:-240}"); do
        stack_status "$name" "$region"
        case "$STATUS" in
          REVIEW_IN_PROGRESS) break ;;
          *_IN_PROGRESS)
            [ "$round" = 1 ] && echo "deploy: $name is $STATUS (an operation submitted before this run): its end is awaited before any change"
            sleep "${CLOSE_PAUSE:-15}" ;;
          *) break ;;
        esac
      done
    ) >"$rec_dir/p1-$idx.out" 2>"$rec_dir/p1-$idx.err" &
    pids+=("$!")
    BG_PIDS+=("$!")
  done
  for i in "${!pids[@]}"; do
    rc=0; wait "${pids[$i]}" || rc=$?
    [ -s "$rec_dir/p1-$((i + 1)).out" ] && cat "$rec_dir/p1-$((i + 1)).out"
    [ -s "$rec_dir/p1-$((i + 1)).err" ] && cat "$rec_dir/p1-$((i + 1)).err" >&2
    [ "$rc" = 0 ] || failed=1
  done
  BG_PIDS=()
  if [ "$failed" != 0 ]; then rm -rf "$rec_dir"; BG_TMPDIR=; exit 1; fi
  # Pass 2: confirm in parallel that no stack remains *_IN_PROGRESS.
  pids=()
  for i in "${!names[@]}"; do
    name=${names[$i]} region=${regions[$i]}
    (
      trap - EXIT INT TERM HUP
      stack_status "$name" "$region"
      printf '%s' "$STATUS" >"$rec_dir/p2-$((i + 1)).status"
    ) >"$rec_dir/p2-$((i + 1)).out" 2>"$rec_dir/p2-$((i + 1)).err" &
    pids+=("$!")
    BG_PIDS+=("$!")
  done
  for i in "${!pids[@]}"; do
    rc=0; wait "${pids[$i]}" || rc=$?
    [ -s "$rec_dir/p2-$((i + 1)).err" ] && cat "$rec_dir/p2-$((i + 1)).err" >&2
    if [ "$rc" != 0 ]; then failed=1; continue; fi
    STATUS=$(cat "$rec_dir/p2-$((i + 1)).status")
    case "$STATUS" in REVIEW_IN_PROGRESS) ;; *_IN_PROGRESS) busy="$busy ${names[$i]} ($STATUS)" ;; esac
  done
  BG_PIDS=()
  rm -rf "$rec_dir"
  BG_TMPDIR=
  [ "$failed" = 0 ] || exit 1
  [ -z "$busy" ] || { echo "deploy: still in progress:$busy: nothing is changed" >&2; exit 1; }
  settle_migrate
}
# --- Migrate tasks (GH157.3): an intent durable before RunTask, an outcome known or the run stopped, never two at once.
MIGRATE_ATTEMPTS=3
# Waits for a task (its ARN, and when that ARN was first answered) until ECS says STOPPED: TASK_STATUS (STOPPED;
# MISSING when ECS no longer knows it; else its last status) and TASK_EXIT (its exit code, None without one); 1 unless
# STOPPED within MIGRATE_ROUNDS rounds of the waiter. ECS keeps a stopped task an hour at least, and a task stops after
# its ARN is answered: MISSING within MIGRATE_RETENTION seconds of that answer is a task not visible yet (DescribeTasks
# lagging behind RunTask, GH157-ae), waited for as a running one; only later is it a task ECS has forgotten.
wait_task() {
  local round failure seen=${2:-0}
  TASK_STATUS= TASK_EXIT=
  for round in $(seq 1 "$MIGRATE_ROUNDS"); do
    aws ecs wait tasks-stopped --cluster vega-v2 --tasks "$1" 2>/dev/null || true
    read -r TASK_STATUS TASK_EXIT failure < <(aws ecs describe-tasks --cluster vega-v2 --tasks "$1" --query '[tasks[0].lastStatus,tasks[0].containers[0].exitCode,failures[0].reason]' --output text 2>/dev/null)
    if [ "$failure" = MISSING ]; then
      if [ $(( $(date +%s) - seen )) -lt "${MIGRATE_RETENTION:-3600}" ]; then
        TASK_STATUS=PENDING
        sleep "${MIGRATE_REPLAY_PAUSE:-5}"
        continue
      fi
      TASK_STATUS=MISSING; return 1
    fi
    [ "$TASK_STATUS" = STOPPED ] && return 0
  done
  return 1
}
# RunTask with the intent's identity (token as startedBy and clientToken, the exact task definition, the command, the
# security group), asked again while its answer is unknown (up to MIGRATE_ATTEMPTS times): ASKED is task (ASKED_ARN),
# refused or unknown (ASKED_REASON: the last answer). A refusal (a failure, or a client error that rejects the request)
# is final for the request it answers, so it ends the tries; it settles the intent (refused) only when it answers the
# intent's very first request (`first`, nothing lost before it). After an answer lost, or for a later run's replay, it
# proves nothing of that first request, which may have started a task (GH157-ae): the intent stays unknown. The CLI
# sends each RunTask once (AWS_MAX_ATTEMPTS=1, that call only): its own retries (three requests in its standard mode)
# would answer only the last, hiding a first one whose answer was lost behind a refusal of the next; this loop retries.
ask_migrate() {
  local token=$1 taskdef=$2 command=$3 sg=$4 first=${5:-false} try overrides=() arn reason refusal lost=false
  [ "$command" = full ] || overrides=(--overrides "{\"containerOverrides\":[{\"name\":\"migrate\",\"command\":[\"$command\"]}]}")
  ASKED=unknown ASKED_ARN= ASKED_REASON=
  for try in $(seq 1 "$MIGRATE_ATTEMPTS"); do
    refusal=
    if AWS_MAX_ATTEMPTS=1 call ecs run-task --cluster vega-v2 --task-definition "$taskdef" --launch-type FARGATE \
        --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$sg],assignPublicIp=ENABLED}" \
        --started-by "$token" --client-token "$token" ${overrides[@]+"${overrides[@]}"} --query '[tasks[0].taskArn,failures[0].reason]' --output text; then
      read -r arn reason <<<"$AWS_OUT"
      if [ -n "$arn" ] && [ "$arn" != None ]; then ASKED=task ASKED_ARN=$arn; return 0; fi
      refusal=${reason:-no task}
    else
      case "$AWS_CODE" in
        InvalidParameterException|ClientException|AccessDeniedException|ClusterNotFoundException|PlatformUnknownException|PlatformTaskDefinitionIncompatibilityException|UnsupportedFeatureException|BlockedException)
          refusal="$AWS_CODE: $AWS_ERROR" ;;
        *) ASKED_REASON="$AWS_CODE: $AWS_ERROR"; lost=true ;;
      esac
    fi
    if [ -n "$refusal" ]; then
      if [ "$first" = true ] && [ "$lost" = false ] && [ "$try" = 1 ]; then ASKED=refused ASKED_REASON=$refusal; return 0; fi
      ASKED_REASON="refused ($refusal), which proves nothing of the first request"
      return 0
    fi
    [ "$try" = "$MIGRATE_ATTEMPTS" ] || sleep "${MIGRATE_REPLAY_PAUSE:-5}"
  done
}
# Any migrate task of the family still running stops before this run's own (a missing cluster: a first install's only).
busy_migrations() {
  local arn
  if ! call ecs list-tasks --cluster vega-v2 --family vega-v2-migrate --desired-status RUNNING --query taskArns --output text; then
    [ "$AWS_CODE" = ClusterNotFoundException ] && [ -z "$WORKER_STACK" ] && return 0
    echo "deploy: the migrate tasks could not be listed ($AWS_CODE): nothing is changed" >&2; exit 1
  fi
  for arn in $AWS_OUT; do
    [ "$arn" = None ] && continue
    echo "deploy: a migrate task runs ($arn): it stops before this run asks for its own"
    wait_task "$arn" "$(date +%s)" || { echo "deploy: it still runs after $MIGRATE_ROUNDS rounds of the waiter: nothing is changed" >&2; exit 1; }
  done
}
# The migrate task the state names (asked by a run that ended, this one's included before a crash), settled before any
# other: by its ARN, waited for until STOPPED; MISSING (stopped beyond ECS's retention) with none running: its outcome
# unknown, this run's own migrations reconcile the base's journal before any service starts. Without ARN: a task running
# under its token is waited for; else the same request is replayed (same token, task definition, command, group), which
# ECS answers with the task it created or creates once, within MIGRATE_REPLAY_WINDOW seconds of its asking; later the
# run stops and names the owner's entry. Never a second migrate task on an empty list.
settle_migrate() {
  local arn=$STATE_MIGRATE_ARN seen=${STATE_MIGRATE_SEEN:-${STATE_MIGRATE_ASKED:-0}} age
  [ -n "$STATE_MIGRATE_TOKEN" ] || return 0
  echo "deploy: the migrate task $STATE_MIGRATE_TOKEN an earlier run asked for (${STATE_MIGRATE_COMMAND:-full}, ${STATE_MIGRATE_TASKDEF:-its task definition}): settled before anything else"
  if [ -z "$arn" ]; then
    if ! call ecs list-tasks --cluster vega-v2 --started-by "$STATE_MIGRATE_TOKEN" --query taskArns --output text; then
      if [ "$AWS_CODE" = ClusterNotFoundException ] && [ -z "$WORKER_STACK" ]; then
        echo "deploy: no cluster yet (a first install): no task ran under it"; set_state migrate=; return 0
      fi
      echo "deploy: the migrate task $STATE_MIGRATE_TOKEN could not be looked up ($AWS_CODE): nothing is changed" >&2; exit 1
    fi
    if [ -n "$AWS_OUT" ] && [ "$AWS_OUT" != None ]; then
      arn=${AWS_OUT%%[[:space:]]*} seen=$(date +%s)
      set_state migrate.arn="$arn" migrate.phase=running migrate.seen="$seen"
    else
      age=$(( $(date +%s) - ${STATE_MIGRATE_ASKED:-0} ))
      if [ "$age" -gt "${MIGRATE_REPLAY_WINDOW:-3600}" ] || [ -z "$STATE_MIGRATE_TASKDEF" ]; then
        echo "deploy: it was asked $(( age / 60 )) min ago and runs under no task now: its outcome is unknown and is not guessed (a replay this late could start it again). Check ECS: the family's stopped tasks (aws ecs list-tasks --cluster vega-v2 --family vega-v2-migrate --desired-status STOPPED; ListTasks takes startedBy only alone), then theirs under that token (aws ecs describe-tasks --cluster vega-v2 --tasks <those ARNs> --query \"tasks[?startedBy=='$STATE_MIGRATE_TOKEN'].[taskArn,lastStatus,containers[0].exitCode]\"), else the migrate log (/ecs/vega-v2-worker) once ECS has forgotten it; then: python3 infra/aws/deploy_state.py resolve-migrate --bucket $STATE_BUCKET --token $STATE_MIGRATE_TOKEN (--arn <its task> | --none) --reason '<what was checked>'. Nothing is changed." >&2
        exit 1
      fi
      echo "deploy: no task listed under it (a list can lag behind a task just started): replayed with the same token ($STATE_MIGRATE_TOKEN) and parameters, which ECS answers with the task it created, or creates once"
      ask_migrate "$STATE_MIGRATE_TOKEN" "$STATE_MIGRATE_TASKDEF" "${STATE_MIGRATE_COMMAND:-full}" "$STATE_MIGRATE_SG"
      if [ "$ASKED" != task ]; then
        echo "deploy: the replay settles nothing ($ASKED_REASON): its intent stays unknown, nothing is changed; the next Deploy settles it again" >&2
        exit 1
      fi
      arn=$ASKED_ARN seen=$(date +%s)
      set_state migrate.arn="$arn" migrate.phase=running migrate.seen="$seen"
    fi
  fi
  if wait_task "$arn" "$seen"; then
    echo "deploy: it stopped (exit $TASK_EXIT)"
  elif [ "$TASK_STATUS" = MISSING ]; then
    busy_migrations
    echo "deploy: ECS no longer knows it (MISSING: stopped beyond its retention) and no migrate task runs: its outcome is unknown; this run's own migrations reconcile the base's journal before any service starts"
  else
    echo "deploy: it still runs after $MIGRATE_ROUNDS rounds of the waiter: nothing is changed; the next Deploy waits for it again" >&2
    exit 1
  fi
  set_state migrate=
}
# The worker stack with its deployed template: only the parameters given change (update-stack takes a template's
# default for a parameter it is not given, so every other one is given with its previous value).
WORKER_KEYS=
worker_has_param() {
  local key
  for key in $WORKER_KEYS; do
    [ "$key" = "$1" ] && return 0
  done
  return 1
}
previous_template() {
  local params=() key given
  for key in $WORKER_KEYS; do
    given=
    for pair in "$@"; do [ "${pair%%=*}" = "$key" ] && given=${pair#*=}; done
    if [ -n "$given" ]; then params+=("ParameterKey=$key,ParameterValue=$given"); else params+=("ParameterKey=$key,UsePreviousValue=true"); fi
  done
  if call cloudformation update-stack ${role[@]+"${role[@]}"} --stack-name vega-v2-worker --use-previous-template --capabilities CAPABILITY_IAM --parameters "${params[@]}"; then
    aws cloudformation wait stack-update-complete --stack-name vega-v2-worker
  elif [ "$AWS_CODE" = ValidationError ] && [[ $AWS_ERROR == *"No updates are to be performed"* ]]; then
    return 0
  else
    echo "deploy: the worker stack could not be updated ($AWS_CODE): $AWS_ERROR" >&2
    return 1
  fi
}
# The worker's image $IMAGE in the registry (step 3, and a worker-only run's): reused when the registry holds it (no build,
# no push), built and pushed when it answers ImageNotFoundException; any other answer stops the run with nothing stopped.
# When DEPLOY_BUILDX_CACHE is set (e.g. type=gha,scope=worker in deploy.yml), uses BuildKit layer caching with safe
# fallback to `docker build` when unset or when GHA cache runtime credentials are not exposed in the environment.
use_buildx_cache() {
  [ -n "${DEPLOY_BUILDX_CACHE:-}" ] || return 1
  case "$DEPLOY_BUILDX_CACHE" in
    *type=gha*)
      [ -n "${ACTIONS_RUNTIME_TOKEN:-}" ] && { [ -n "${ACTIONS_RESULTS_URL:-}" ] || [ -n "${ACTIONS_CACHE_URL:-}" ]; } ;;
    *) return 0 ;;
  esac
}
push_image() {
  if call ecr describe-images --repository-name vega-v2-worker --image-ids imageTag="$IMAGE" --query 'imageDetails[0].imageDigest' --output text; then
    echo "worker image $IMAGE: in the registry, reused (no build, no push)"
  elif [ "$AWS_CODE" = ImageNotFoundException ]; then
    aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY"
    if use_buildx_cache; then
      docker buildx build --platform linux/arm64 -f backend/Dockerfile \
        --cache-from "$DEPLOY_BUILDX_CACHE" --cache-to "$DEPLOY_BUILDX_CACHE,mode=max" \
        --load -t "$REGISTRY/vega-v2-worker:$IMAGE" .
    else
      docker build --platform linux/arm64 -f backend/Dockerfile -t "$REGISTRY/vega-v2-worker:$IMAGE" .
    fi
    docker push "$REGISTRY/vega-v2-worker:$IMAGE"
    echo "worker image $IMAGE: built and pushed"
  else
    echo "deploy: the image $IMAGE could not be looked up in the repository ($AWS_CODE): nothing is stopped" >&2
    exit 1
  fi
}
# Deterministic SHA-named release ZIP upload: skips `aws s3 cp` when S3 already holds the exact object.
upload_release() {
  local zip=$1 key=$2
  if call s3api head-object --bucket "$RELEASES" --key "$key"; then
    echo "release $key: already in s3://$RELEASES, skipped upload"
  elif [ "$AWS_CODE" = 404 ] || [ "$AWS_CODE" = NotFound ] || [ "$AWS_CODE" = NoSuchKey ]; then
    aws s3 cp "$zip" "s3://$RELEASES/$key" >/dev/null
  else
    echo "deploy: could not check s3://$RELEASES/$key ($AWS_CODE): nothing uploaded" >&2
    exit 1
  fi
}
# Stopped services may be restored at once only when nothing was submitted since they stopped, or when the worker stack,
# with no operation in progress, still holds the image and template they ran (an update rolled back): GH157.3, the
# intent before the stack's change. Never on the CLI's word: an answer can be lost after CloudFormation applied it.
restorable() {
  local image digest
  [ "$STATE_UNSAFE" = false ] && [ -n "$STATE_BEFORE_IMAGE" ] || return 1
  [ "$STATE_CHANGED" = false ] && return 0
  [ -n "$STATE_BEFORE_DIGEST" ] || return 1
  call cloudformation describe-stacks --stack-name vega-v2-worker --query 'Stacks[0].StackStatus' --output text || return 1
  case "$AWS_OUT" in *_IN_PROGRESS) return 1 ;; esac
  call cloudformation describe-stacks --stack-name vega-v2-worker --query "Stacks[0].Parameters[?ParameterKey=='ImageTag'].ParameterValue" --output text || return 1
  image=$AWS_OUT
  call cloudformation describe-stacks --stack-name vega-v2-worker --query "Stacks[0].Parameters[?ParameterKey=='TemplateDigest'].ParameterValue" --output text || return 1
  digest=$AWS_OUT
  [ "$image" = "$STATE_BEFORE_IMAGE" ] && [ "$digest" = "$STATE_BEFORE_DIGEST" ]
}
# On any failure: stopped services whose image and template are confirmed unchanged (restorable) are restored at once to
# their saved counts, after the state is written again (still this run's); otherwise they stay stopped with those counts
# and the next Deploy restores them once its own migrations succeed. Never an image started on a base it may not know.
on_exit() {
  local code=$?
  trap - EXIT
  stop_bg_jobs
  if [ "$code" != 0 ] && [ "$STATE" = on ]; then
    if [ "$STATE_PHASE" = stopped ] && restorable; then
      if still_ours; then
        echo "deploy: failed with the worker and the backfill stopped, their image and template unchanged on the stack: restoring them (worker $STATE_BEFORE_WORKER, backfill $STATE_BEFORE_BACKFILL, image $STATE_BEFORE_IMAGE)"
        local restore_extra=() restore_panna
        restore_panna=${STATE_BEFORE_PANNA_SCHEDULE:-${CUR_PANNA_SCHEDULE:-}}
        if [ -n "$restore_panna" ] && worker_has_param PannaScheduleState; then
          restore_extra=(PannaScheduleState="$restore_panna")
        fi
        if previous_template DesiredCount="$STATE_BEFORE_WORKER" BackfillDesiredCount="$STATE_BEFORE_BACKFILL" ${restore_extra[@]+"${restore_extra[@]}"}; then
          release_state --done || true
        else
          echo "deploy: they could not be restored: they stay stopped, and the next Deploy restores them (worker $STATE_BEFORE_WORKER, backfill $STATE_BEFORE_BACKFILL)"
          release_state || true
        fi
      fi
    elif [ "$STATE_PHASE" = stopped ]; then
      echo "deploy: the worker and the backfill stay stopped (worker $STATE_BEFORE_WORKER, backfill $STATE_BEFORE_BACKFILL saved): $([ "$STATE_UNSAFE" = true ] && echo "a migration of this candidate may have started" || { [ -z "$STATE_BEFORE_IMAGE" ] && echo "a first install" || echo "the candidate's template or image may be on the stack"; })"'; the next Deploy starts them once its own migrations succeed'
      release_state || true
    else
      release_state --done || true
    fi
  fi
  exit "$code"
}
# A partial run's exit (VI-135): it never restores nor resets anything. What a full Deploy left in the state (services
# it stopped and their saved counts, a candidate that may be on the stack, a migrate task not settled) is released as it
# was found, for the next full Deploy; otherwise the state is released idle.
inherited() { [ "$STATE_PHASE" = stopped ] || [ -n "$STATE_MIGRATE_TOKEN" ] || [ "$STATE_UNSAFE" = true ] || [ "$STATE_CHANGED" = true ]; }
on_exit_partial() {
  local code=$?
  trap - EXIT
  stop_bg_jobs
  if [ "$code" != 0 ] && [ "$STATE" = on ]; then
    if inherited; then release_state || true; else release_state --done || true; fi
  fi
  exit "$code"
}
if [ "$COMPONENTS" = all ]; then trap on_exit EXIT; else trap on_exit_partial EXIT; fi
trap 'exit 130' INT TERM HUP
take_state
live_param() {
  local query
  case "$1" in
    "Stacks[0]."*) query=$1 ;;
    *) query="Stacks[0].Parameters[?ParameterKey=='$1'].ParameterValue" ;;
  esac
  if call cloudformation describe-stacks --stack-name vega-v2-live --query "$query" --output text; then
    [ "$AWS_OUT" = None ] && AWS_OUT=
    printf '%s' "$AWS_OUT"
  elif [ "$AWS_CODE" = ValidationError ] && [[ $AWS_ERROR == *"does not exist"* ]]; then
    printf ''
  else
    echo "deploy: the stack vega-v2-live could not be read ($AWS_CODE): nothing is changed" >&2
    exit 1
  fi
}
live_output() {
  if call cloudformation describe-stacks --stack-name vega-v2-live --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; then
    [ "$AWS_OUT" = None ] && AWS_OUT=
    printf '%s' "$AWS_OUT"
  elif [ "$AWS_CODE" = ValidationError ] && [[ $AWS_ERROR == *"does not exist"* ]]; then
    printf ''
  else
    echo "deploy: warning: output $1 of vega-v2-live could not be read ($AWS_CODE)" >&2
    return 1
  fi
}
# VI-135: auto mode resolves to none, api, worker, alerts or safely falls back to all from committed git diffs and
# bidirectional live-config digest stored in state.json (zero extra CloudFormation describe-stacks calls).
if [ "$COMPONENTS" = auto ]; then
  if [ -n "${PANNA_SCHEDULE_STATE:-}" ]; then
    COMPONENTS=all
    echo "deploy: auto: selected all (PANNA_SCHEDULE_STATE=$PANNA_SCHEDULE_STATE requires a full Deploy)"
  else
    auto_flags=()
    inherited && auto_flags=(--inherited)
    auto_out=$(python3 infra/aws/deploy_components.py decide \
      --git-dir "${VEGA_V2_DEPLOY_GIT_DIR:-}" --target "$TAG" \
      --deployed-all "$STATE_DEPLOYED_ALL" --deployed-api "$STATE_DEPLOYED_API" \
      --deployed-worker "$STATE_DEPLOYED_WORKER" --deployed-alerts "$STATE_DEPLOYED_ALERTS" \
      --deployed-live-sha "$STATE_DEPLOYED_LIVE_SHA" \
      --waf-mode "${WAF_MODE:-}" --waf-probes "${WAF_PROBES:-}" --worker-count "$COUNT" \
      --backfill-count "${BACKFILL_DESIRED_COUNT:-}" --import-archives "${IMPORT_ARCHIVES:-false}" \
      --live-provider "${LIVE_PROVIDER:-}" --live-exposure "${LIVE_EXPOSURE:-}" \
      --live-poll-interval "${LIVE_POLL_INTERVAL:-}" --live-max-rpm "${LIVE_MAX_RPM:-}" \
      --live-daily-budget "${LIVE_DAILY_BUDGET:-}" --live-quota-reserve "${LIVE_QUOTA_RESERVE:-}" \
      --live-stream "${LIVE_STREAM:-}" \
      --deploy-grants "$DEPLOY_GRANTS" ${auto_flags[@]+"${auto_flags[@]}"})
    eval "$auto_out"
    if [ "$AUTO_COMPONENT" = none ]; then
      echo "deploy: auto: no backend component changed ($AUTO_REASON); nothing to deploy"
      release_state --done
      echo "done"
      exit 0
    fi
    COMPONENTS=$AUTO_COMPONENT
    echo "deploy: auto: selected $COMPONENTS ($AUTO_REASON)"
  fi
  if [ "$COMPONENTS" = all ]; then
    load_pitchapi_key
    account_preflight
    panna_preflight
    trap on_exit EXIT
  fi
fi
# A partial run starts only from a state no full Deploy left unfinished, before any operation is awaited or a migrate
# task settled (settle_migrate could replay one).
if [ "$COMPONENTS" != all ] && inherited; then
  left=
  [ "$STATE_PHASE" = stopped ] && left+=" the worker and the backfill stopped by a full Deploy (saved: worker ${STATE_BEFORE_WORKER:-?}, backfill ${STATE_BEFORE_BACKFILL:-?}), which the next full Deploy starts once its migrations succeed;"
  [ -n "$STATE_MIGRATE_TOKEN" ] && left+=" the migrate task $STATE_MIGRATE_TOKEN, not settled, which the next full Deploy settles first;"
  { [ "$STATE_CHANGED" = true ] || [ "$STATE_UNSAFE" = true ]; } && left+=" a candidate that may be on the worker stack (changed $STATE_CHANGED, unsafe $STATE_UNSAFE);"
  echo "deploy: $COMPONENTS only: the Deploy state holds what a full Deploy left:$left a $COMPONENTS-only run neither restores nor resets it: run the Deploy with components all; nothing is changed" >&2
  exit 1
fi
# GH348 (Claude P2-5): refuse explicit partial deploys when live configuration env vars are provided
# (including GitHub Actions clearing V2_LIVE_PROVIDER='') and differ from deployed.live_sha.
# Workstation partial runs that leave all LIVE_* unset preserve deployed stack flags (VI-135-j).
if [ "$COMPONENTS" != all ]; then
  if [ -n "${LIVE_PROVIDER+x}" ] || [ -n "${LIVE_EXPOSURE+x}" ] || [ -n "${LIVE_POLL_INTERVAL+x}" ] || [ -n "${LIVE_MAX_RPM+x}" ] || [ -n "${LIVE_DAILY_BUDGET+x}" ] || [ -n "${LIVE_QUOTA_RESERVE+x}" ] || [ -n "${LIVE_STREAM+x}" ]; then
    cand_live_sha=$(python3 infra/aws/deploy_components.py live-digest \
      --live-provider "${LIVE_PROVIDER:-}" --live-exposure "${LIVE_EXPOSURE:-}" \
      --live-poll-interval "${LIVE_POLL_INTERVAL:-}" --live-max-rpm "${LIVE_MAX_RPM:-}" \
      --live-daily-budget "${LIVE_DAILY_BUDGET:-}" --live-quota-reserve "${LIVE_QUOTA_RESERVE:-}" \
      --live-stream "${LIVE_STREAM:-}")
    if [ "$STATE_DEPLOYED_LIVE_SHA" = dirty ]; then
      echo "deploy: $COMPONENTS only: a previous live configuration deploy did not finish: run the Deploy with components all; nothing is changed" >&2
      exit 1
    elif [ -n "$STATE_DEPLOYED_LIVE_SHA" ] && [ "$cand_live_sha" != "$STATE_DEPLOYED_LIVE_SHA" ]; then
      echo "deploy: $COMPONENTS only: live configuration differs from deployed.live_sha: run the Deploy with components all; nothing is changed" >&2
      exit 1
    elif [ -z "$STATE_DEPLOYED_LIVE_SHA" ] && { [ -n "${LIVE_PROVIDER:-}" ] || [ "${LIVE_EXPOSURE:-off}" != off ] || [ -n "${LIVE_POLL_INTERVAL:-}" ] || [ -n "${LIVE_MAX_RPM:-}" ] || [ -n "${LIVE_DAILY_BUDGET:-}" ] || [ -n "${LIVE_QUOTA_RESERVE:-}" ] || [ "${LIVE_STREAM:-auto}" != auto ]; }; then
      echo "deploy: $COMPONENTS only: live configuration parameters require a full Deploy (components all); nothing is changed" >&2
      exit 1
    fi
  fi
fi
worker_param() {
  call cloudformation describe-stacks --stack-name vega-v2-worker --query "Stacks[0].Parameters[?ParameterKey=='$1'].ParameterValue" --output text ||
    { echo "deploy: the stack vega-v2-worker could not be read ($AWS_CODE): nothing is changed" >&2; exit 1; }
  [ "$AWS_OUT" = None ] && AWS_OUT=
  printf '%s' "$AWS_OUT"
}
# The worker stack as it is (when needed by all or worker): absent (a first install), else its parameters; any other
# answer stops here. A stack in REVIEW_IN_PROGRESS was never created (a first install's change set never executed).
WORKER_STACK=
if [ "$COMPONENTS" = all ] || [ "$COMPONENTS" = worker ]; then
  if call cloudformation describe-stacks --stack-name vega-v2-worker --query 'Stacks[0].StackStatus' --output text; then
    WORKER_STACK=$AWS_OUT
    [ "$WORKER_STACK" = REVIEW_IN_PROGRESS ] && { echo "deploy: the stack vega-v2-worker is REVIEW_IN_PROGRESS (never created): a first install"; WORKER_STACK=; }
  elif ! { [ "$AWS_CODE" = ValidationError ] && [[ $AWS_ERROR == *"does not exist"* ]]; }; then
    echo "deploy: the stack vega-v2-worker could not be read ($AWS_CODE): nothing is changed" >&2
    exit 1
  fi
fi
# A partial run changes its own stacks alone: their operations in progress are the ones it awaits.
case "$COMPONENTS" in
  worker) STACKS="vega-v2-worker:$AWS_REGION" ;;
  api)    STACKS="vega-v2-waf:us-east-1 vega-v2-api:$AWS_REGION vega-v2-edge-logs:us-east-1" ;;
  alerts) STACKS="vega-v2-alerts:$AWS_REGION vega-v2-alerts-edge:us-east-1" ;;
esac
reconcile
CUR_IMAGE= CUR_COUNT=0 CUR_BACKFILL=0 CUR_SECRETS= CUR_DIGEST= CUR_TASK_IMAGE= CUR_ACCOUNT= CUR_PANNA= CUR_PANNA_SCHEDULE=
if [ -n "$WORKER_STACK" ]; then
  call cloudformation describe-stacks --stack-name vega-v2-worker --query 'Stacks[0].Parameters[].ParameterKey' --output text ||
    { echo "deploy: the stack vega-v2-worker could not be read ($AWS_CODE): nothing is changed" >&2; exit 1; }
  WORKER_KEYS=$AWS_OUT
  CUR_IMAGE=$(worker_param ImageTag) CUR_COUNT=$(worker_param DesiredCount) CUR_BACKFILL=$(worker_param BackfillDesiredCount)
  CUR_SECRETS=$(worker_param SecretsRevision) CUR_DIGEST=$(worker_param TemplateDigest)
  if [ "$COMPONENTS" = all ]; then
    CUR_TASK_IMAGE=$(worker_param TaskImageTag) CUR_ACCOUNT=$(worker_param Account) CUR_PANNA=$(worker_param Panna)
    if worker_has_param PannaScheduleState; then
      CUR_PANNA_SCHEDULE=$(worker_param PannaScheduleState)
    fi
  fi
fi
# The repository, and the release bucket beside it, as they are before any change (GH157-d, GH157-s): a first install
# when neither the worker stack nor the repository exists; the bucket missing beside either is not one.
REPO=
if [ "$COMPONENTS" = all ] || [ "$COMPONENTS" = worker ]; then
  if call ecr describe-repositories --repository-names vega-v2-worker --query 'repositories[0].repositoryName' --output text; then
    REPO=present
  elif [ "$AWS_CODE" = RepositoryNotFoundException ]; then
    REPO=absent
  else
    echo "deploy: the repository vega-v2-worker could not be read ($AWS_CODE): nothing is stopped" >&2
    exit 1
  fi
fi
if [ "$COMPONENTS" = all ] && { [ -n "$WORKER_STACK" ] || [ "$REPO" = present ]; }; then
  if ! call s3api head-bucket --bucket "$RELEASES"; then
    case "$AWS_CODE" in
      404|NoSuchBucket|NotFound)
        echo "deploy: the release bucket $RELEASES does not exist while ${WORKER_STACK:+the stack vega-v2-worker ($WORKER_STACK)}${WORKER_STACK:+$([ "$REPO" = present ] && echo " and ")}$([ "$REPO" = present ] && echo "the repository vega-v2-worker") exist: this is not a first install. The owner restores the bucket (infra/aws/README.md); nothing is changed" >&2 ;;
      *) echo "deploy: the release bucket $RELEASES could not be read ($AWS_CODE): nothing is changed" >&2 ;;
    esac
    exit 1
  fi
fi
# --- VI-135: the worker alone (DEPLOY_COMPONENTS=worker; infra/aws/README.md, Worker only) ---
# The existing worker stack's two services take the candidate's image and nothing else changes: the deployed template
# (the candidate's own, by TemplateDigest), the tasks' pinned image (TaskImageTag: the migrate and archive task
# definitions do not change), both service counts and the remaining stack parameters keep their deployed values. Only when the candidate holds the migration files of both deployed images: the services' (ImageTag) and the
# tasks' (TaskImageTag), which an interrupted full Deploy may have advanced alone. Files compared, not the base's journal.
if [ "$COMPONENTS" = worker ]; then
  DIGEST=$(sha256 infra/aws/worker.yaml)
  TASK_IMAGE= why=
  if [ -z "$WORKER_STACK" ]; then
    why="the stack vega-v2-worker does not exist (a first install): a full Deploy creates it"
  elif [ "$REPO" = absent ]; then
    why="the repository vega-v2-worker does not exist while the stack vega-v2-worker does: the owner recreates it (infra/aws/README.md)"
  else
    TASK_IMAGE=$(worker_param TaskImageTag)
    stack_status vega-v2-worker "$AWS_REGION"
    case "$STATUS" in
      CREATE_COMPLETE|UPDATE_COMPLETE|UPDATE_ROLLBACK_COMPLETE|IMPORT_COMPLETE|IMPORT_ROLLBACK_COMPLETE)
        if ! [[ $CUR_DIGEST =~ ^[a-f0-9]{64}$ ]]; then
          why="the stack vega-v2-worker names no TemplateDigest (no Deploy recorded its template): a full Deploy applies and records the candidate's"
        elif [ "$CUR_DIGEST" != "$DIGEST" ]; then
          why="the stack's template (TemplateDigest ${CUR_DIGEST:0:12}) is not the candidate's infra/aws/worker.yaml (${DIGEST:0:12}): a template change is a full Deploy's"
        elif ! [[ $TASK_IMAGE =~ ^[a-f0-9]{12,64}$ ]]; then
          why="the stack's TaskImageTag is empty: the migrate and archive tasks would take the services' new image; a full Deploy pins it"
        elif ! [[ $CUR_IMAGE =~ ^[a-f0-9]{12,64}$ ]]; then
          why="the stack's ImageTag ('$CUR_IMAGE') is not an image identity"
        elif ! [[ $CUR_COUNT =~ ^[01]$ && $CUR_BACKFILL =~ ^[01]$ ]]; then
          why="the stack's counts are not 0 or 1 (DesiredCount '$CUR_COUNT', BackfillDesiredCount '$CUR_BACKFILL')"
        elif [ "$COUNT" != keep ] && [ "$COUNT" != "$CUR_COUNT" ]; then
          why="run a full Deploy to change the worker count and update its alarms"
        fi ;;
      *) why="the stack vega-v2-worker is $STATUS: CloudFormation cannot update it now" ;;
    esac
    # A secret rotated in SSM since the last full Deploy: the services' new tasks would read the new value while the logins
    # still hold the old one (a full Deploy's migrate task sets them first).
    if [ -z "$why" ]; then
      collect_parameter=$(worker_param CollectUrlParameter)
      calc_parameter=$(worker_param CalcUrlParameter)
      pitch_parameter=$(worker_param PitchApiKeyParameter)
      odds_parameter=$(worker_param OddsApiKeyParameter)
      youtube_parameter=$(worker_param YoutubeApiKeyParameter)
      vk_parameter=$(worker_param VkApiTokenParameter)
      china_highlights_parameter=$(worker_param ChinaHighlightsApiKeyParameter)
      china_highlights_base_parameter=$(worker_param ChinaHighlightsApiBaseParameter)
      if [ -z "$collect_parameter" ] || [ -z "$calc_parameter" ] || [ -z "$pitch_parameter" ]; then
        why="the worker stack must name the collect, calc and PitchAPI secret parameters"
      elif ! [[ $CUR_SECRETS =~ ^[a-f0-9]{64}$ ]]; then
        why="the stack vega-v2-worker names no SecretsRevision: a full Deploy records the revision of the services' secrets"
      else
        parameters=("$collect_parameter" "$calc_parameter" "$pitch_parameter" ${odds_parameter:+"$odds_parameter"} ${youtube_parameter:+"$youtube_parameter"} ${vk_parameter:+"$vk_parameter"} ${china_highlights_parameter:+"$china_highlights_parameter"} ${china_highlights_base_parameter:+"$china_highlights_base_parameter"})
        TZ=UTC secrets_revision "${parameters[@]}"
        if [ "$SECRETS" != "$CUR_SECRETS" ] && [ "${TZ:-}" != UTC ]; then
          # Accept a digest recorded by a legacy full deploy from this workstation.
          secrets_revision "${parameters[@]}"
        fi
        if [ "$SECRETS" != "$CUR_SECRETS" ]; then
          why="the referenced secrets differ from the last full Deploy (SecretsRevision ${CUR_SECRETS:0:12}, now ${SECRETS:0:12}): run a full Deploy to reconcile them"
        fi
      fi
    fi
  fi
  [ -z "$why" ] || { echo "deploy: worker only: $why; nothing is changed" >&2; exit 1; }
  COUNT=$CUR_COUNT
  BACKFILL=$CUR_BACKFILL
  echo "== W1. Worker image (linux/arm64) of commit $TAG"
  IMAGE=$(python3 infra/aws/image_identity.py) || { echo "deploy: the worker image's identity could not be computed: nothing is changed" >&2; exit 1; }
  push_image
  echo "== W2. Migration files of the candidate and of the deployed images (ImageTag $CUR_IMAGE, TaskImageTag $TASK_IMAGE)"
  if [ "$IMAGE" != "$CUR_IMAGE" ] || [ "$IMAGE" != "$TASK_IMAGE" ]; then
    aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY"
  fi
  code=0
  python3 infra/aws/migration_manifest.py --registry "$REGISTRY" --candidate "$IMAGE" ImageTag="$CUR_IMAGE" TaskImageTag="$TASK_IMAGE" || code=$?
  case "$code" in
    0) ;;
    3) echo "deploy: worker only: the candidate's migration files are not those of the deployed images (above): a migration is a full Deploy's (components all); the worker stack is unchanged" >&2; exit 1 ;;
    *) echo "deploy: worker only: the images' migration files could not be read (above). Check repository access and the pinned images. A full Deploy refreshes expired pins" >&2; exit 1 ;;
  esac
  echo "== W3. Update worker ($COUNT tasks) and backfill ($BACKFILL tasks) to image $IMAGE"
  set_state deployed.worker=dirty
  if ! previous_template ImageTag="$IMAGE"; then
    echo "deploy: worker only: the update of vega-v2-worker did not complete (${AWS_CODE:-its waiter}): its outcome is CloudFormation's (the stack may hold the candidate already); nothing else is changed and the run ends without done. The next Deploy awaits any operation on the stack before it changes anything; a worker-only Deploy of this commit then finds the update made, or makes it once" >&2
    exit 1
  fi
  [ "$AWS_CODE" = ValidationError ] && echo "worker stack: nothing to update (it holds this image and these counts already)"
  echo "== W4. The worker stack and the services as deployed (the worker and the backfill only: no read API, no HTTP check)"
  failed=
  for pair in "ImageTag=$IMAGE" "TaskImageTag=$TASK_IMAGE" "DesiredCount=$COUNT" "BackfillDesiredCount=$BACKFILL" "TemplateDigest=$CUR_DIGEST"; do
    key=${pair%%=*}
    if call cloudformation describe-stacks --stack-name vega-v2-worker --query "Stacks[0].Parameters[?ParameterKey=='$key'].ParameterValue" --output text && [ "$AWS_OUT" = "${pair#*=}" ]; then continue; fi
    failed+=" $key (${AWS_CODE:-$AWS_OUT}, not ${pair#*=})"
  done
  if [ -n "$failed" ]; then echo "worker stack: FAILED:$failed"; else echo "worker stack: ImageTag, TaskImageTag, DesiredCount, BackfillDesiredCount and TemplateDigest as deployed"; fi
  node infra/aws/verify-deploy.mjs --services "vega-v2-worker=$COUNT@$(output vega-v2-worker WorkerTaskDefinition),vega-v2-backfill=$BACKFILL@$(output vega-v2-worker BackfillTaskDefinition)" || failed+=" services"
  [ -z "$failed" ] || { echo "deploy: FAILED the checks above: the worker stack keeps what it was given; the run ends without done" >&2; exit 1; }
  release_state --done deployed.worker="$TAG"
  echo "done"
  exit 0
fi
# --- end of the worker alone ---
# --- VI-135: read API alone (DEPLOY_COMPONENTS=api) and alerts alone (DEPLOY_COMPONENTS=alerts) ---
if [ "$COMPONENTS" = api ]; then
  stack_status vega-v2-api "$AWS_REGION"
  case "$STATUS" in
    ""|REVIEW_IN_PROGRESS)
      echo "deploy: api only: the stack vega-v2-api does not exist (a first install): a full Deploy creates it; nothing is changed" >&2
      exit 1 ;;
    CREATE_COMPLETE|UPDATE_COMPLETE|UPDATE_ROLLBACK_COMPLETE|IMPORT_COMPLETE|IMPORT_ROLLBACK_COMPLETE) ;;
    *)
      echo "deploy: api only: the stack vega-v2-api is $STATUS: CloudFormation cannot update it now; nothing is changed" >&2
      exit 1 ;;
  esac
  if ! call s3api head-bucket --bucket "$RELEASES"; then
    echo "deploy: api only: the release bucket $RELEASES could not be read ($AWS_CODE): nothing is changed" >&2
    exit 1
  fi
  if [ -z "$STATE_DEPLOYED_SQL_SHA" ]; then
    echo "deploy: api only: the Deploy state records no SQL migration digest from a full Deploy: run a full Deploy (components all) first; nothing is changed" >&2
    exit 1
  fi
  cand_sql_sha=$(python3 infra/aws/deploy_components.py sql-digest)
  if [ "$cand_sql_sha" != "$STATE_DEPLOYED_SQL_SHA" ]; then
    echo "deploy: api only: the candidate's migration files differ from the last full Deploy (${STATE_DEPLOYED_SQL_SHA:0:12} vs ${cand_sql_sha:0:12}): run a full Deploy (components all); nothing is changed" >&2
    exit 1
  fi
  public_read_flags=()
elif [ "$COMPONENTS" = alerts ]; then
  stack_status vega-v2-worker "$AWS_REGION"
  case "$STATUS" in
    ""|REVIEW_IN_PROGRESS)
      echo "deploy: alerts only: the stack vega-v2-worker does not exist (a first install): a full Deploy creates it; nothing is changed" >&2
      exit 1 ;;
  esac
  stack_status vega-v2-api "$AWS_REGION"
  case "$STATUS" in
    ""|REVIEW_IN_PROGRESS)
      echo "deploy: alerts only: the stack vega-v2-api does not exist (a first install): a full Deploy creates it; nothing is changed" >&2
      exit 1 ;;
  esac
  COUNT=$(worker_param DesiredCount)
  BACKFILL=$(worker_param BackfillDesiredCount)
  if ! [[ $COUNT =~ ^[01]$ && $BACKFILL =~ ^[01]$ ]]; then
    echo "deploy: alerts only: the worker stack's counts are not 0 or 1 (DesiredCount '$COUNT', BackfillDesiredCount '$BACKFILL'); nothing is changed" >&2
    exit 1
  fi
  account_param=$(worker_param Account)
  [ "$account_param" = true ] && account_on=(Account=true)
  panna_param=$(worker_param Panna)
  [ -n "$panna_param" ] && panna_on=(Panna="$panna_param")
  panna_sched=$(worker_param PannaScheduleState)
  PANNA_SCHEDULE=DISABLED; [ "$panna_sched" = ENABLED ] && PANNA_SCHEDULE=ENABLED
  media=$(output vega-v2-api ApiOrigin)
  dist_id=$(output vega-v2-api DistributionId)
  if [ -z "$media" ] || [ "$media" = None ] || [ -z "$dist_id" ] || [ "$dist_id" = None ]; then
    echo "deploy: alerts only: the stack vega-v2-api must export ApiOrigin and DistributionId; nothing is changed" >&2
    exit 1
  fi
  if [ -z "${LIVE_PROVIDER:-}" ]; then
    if call cloudformation describe-stacks --stack-name vega-v2-alerts --query "Stacks[0].Parameters[?ParameterKey=='WatchLive'].ParameterValue" --output text; then
      [ "$AWS_OUT" = true ] && LIVE_PROVIDER=deployed
    elif ! { [ "$AWS_CODE" = ValidationError ] && [[ $AWS_ERROR == *"does not exist"* ]]; }; then
      echo "deploy: alerts only: the stack vega-v2-alerts could not be read ($AWS_CODE): nothing is changed" >&2
      exit 1
    fi
  fi
fi
if [ "$COMPONENTS" = all ]; then
# A first install's target (GH157.3): saved as a stop's counts are, before anything is created; a failure afterwards
# leaves it for the next run (keep). Never written over saved counts.
if [ -z "$WORKER_STACK" ] && [ "$REPO" = absent ] && [ "$STATE_PHASE" != stopped ]; then
  target_worker=1; [ "$COUNT" = keep ] || target_worker=$COUNT
  set_state phase=stopped before.worker="$target_worker" before.backfill="${BACKFILL_DESIRED_COUNT:-0}" before.image= before.digest= before.panna_schedule="${PANNA_SCHEDULE_STATE:-DISABLED}" changed=true unsafe=false
  echo "deploy: a first install: its target (worker $target_worker, backfill ${BACKFILL_DESIRED_COUNT:-0}) saved before anything is created"
fi
# The worker and the backfill keep the counts they have (0 or 1) unless WORKER_DESIRED_COUNT and BACKFILL_DESIRED_COUNT
# say otherwise; services an earlier Deploy stopped and could not restore, or a first install's, get the counts saved
# (GH157-y, GH157-z).
if [ "$COUNT" = keep ]; then
  if [ "$STATE_PHASE" = stopped ] && [ -n "$STATE_BEFORE_WORKER" ]; then COUNT=$STATE_BEFORE_WORKER
  elif [ -n "$WORKER_STACK" ]; then COUNT=${CUR_COUNT:-1}
  else COUNT=1; fi
  case "$COUNT" in 0|1) ;; *) COUNT=1 ;; esac
fi
BACKFILL=${BACKFILL_DESIRED_COUNT:-}
if [ -z "$BACKFILL" ]; then
  if [ "$STATE_PHASE" = stopped ] && [ -n "$STATE_BEFORE_BACKFILL" ]; then BACKFILL=$STATE_BEFORE_BACKFILL
  else BACKFILL=${CUR_BACKFILL:-0}; fi
  case "$BACKFILL" in 0|1) ;; *) BACKFILL=0 ;; esac
fi
# Track A F12: preserve deployed PannaScheduleState unless PANNA_SCHEDULE_STATE overrides (default DISABLED);
# when recovering a stopped Deploy whose migration failed after disabling the schedule, restore state.json's saved value.
PANNA_SCHEDULE=${PANNA_SCHEDULE_STATE:-}
if [ -z "$PANNA_SCHEDULE" ]; then
  if [ "$STATE_PHASE" = stopped ] && [ -n "${STATE_BEFORE_PANNA_SCHEDULE:-}" ]; then
    PANNA_SCHEDULE=$STATE_BEFORE_PANNA_SCHEDULE
  else
    PANNA_SCHEDULE=${CUR_PANNA_SCHEDULE:-DISABLED}
  fi
fi
case "$PANNA_SCHEDULE" in DISABLED|ENABLED) ;; *) PANNA_SCHEDULE=DISABLED ;; esac
# Only a fresh database can opt out of the origin reads, and only before its first publication.
public_read_flags=()
if [ -z "$WORKER_STACK" ] && [ "$REPO" = absent ]; then
  stack_status vega-v2-database "$AWS_REGION"
  case "$STATUS" in ""|REVIEW_IN_PROGRESS) public_read_flags=(--allow-empty) ;; esac
fi
# --- end of the Deploy's state ---

echo "== 1. Database vega-football-db-postgres (about 10 minutes the first time)"
PRIOR_SQL_SHA=$STATE_DEPLOYED_SQL_SHA
PRIOR_LOGINS_SHA=$STATE_DEPLOYED_LOGINS_SHA
PRIOR_DEPLOYED_ALL=$STATE_DEPLOYED_ALL
set_state deployed.all=dirty deployed.sql_sha=dirty deployed.logins_sha=dirty deployed.live_sha=dirty
# Account=true once the account is on (its store's security group); unset, the stack keeps its value.
database=(); [ "$ACCOUNT" = on ] && database=(--parameter-overrides Account=true)
stack vega-v2-database database.yaml ${database[@]+"${database[@]}"}
echo "== 2. Secrets"
hold_state
VEGA_ACCOUNT=$ACCOUNT VEGA_PANNA=$PANNA bash infra/aws/ci/secrets.sh
ODDS=$(aws ssm get-parameter --name /vega/v2/odds-api-key --query Parameter.Name --output text 2>/dev/null || true)
YOUTUBE=$(aws ssm get-parameter --name /vega/v2/youtube-api-key --query Parameter.Name --output text 2>/dev/null || true)
VK=$(aws ssm get-parameter --name /vega/v2/vk-api-token --query Parameter.Name --output text 2>/dev/null || true)
CHINA_HL=$(aws ssm get-parameter --name /vega/v2/china-highlights-api-key --query Parameter.Name --output text 2>/dev/null || true)
CHINA_HL_BASE=$(aws ssm get-parameter --name /vega/v2/china-highlights-api-base --query Parameter.Name --output text 2>/dev/null || true)
TZ=UTC secrets_revision /vega/v2/collect-database-url /vega/v2/calc-database-url /vega/v2/pitchapi-key ${ODDS:+"$ODDS"} ${YOUTUBE:+"$YOUTUBE"} ${VK:+"$VK"} ${CHINA_HL:+"$CHINA_HL"} ${CHINA_HL_BASE:+"$CHINA_HL_BASE"}
desired_account=${CUR_ACCOUNT:-false}
[ ${#account_on[@]} -gt 0 ] && desired_account=true
desired_panna=${CUR_PANNA:-false}
[ ${#panna_on[@]} -gt 0 ] && desired_panna=${panna_on[0]#Panna=}
login_params=(/vega/v2/password-collect /vega/v2/password-calc /vega/v2/password-read)
[ "$desired_account" = true ] && login_params+=(/vega/v2/password-account)
[ "$desired_panna" = true ] && login_params+=(/vega/v2/password-panna)
TZ=UTC logins_revision "$desired_account" "$desired_panna" "${login_params[@]}"
DIGEST=$(sha256 infra/aws/worker.yaml)
worker=(ArchiveSourcesBucket="$ARCHIVES" OddsApiKeyParameter="$ODDS" YoutubeApiKeyParameter="$YOUTUBE" VkApiTokenParameter="$VK" ChinaHighlightsApiKeyParameter="$CHINA_HL" ChinaHighlightsApiBaseParameter="$CHINA_HL_BASE" SecretsRevision="$SECRETS" TemplateDigest="$DIGEST" ${account_on[@]+"${account_on[@]}"} ${panna_on[@]+"${panna_on[@]}"})
# Only pass PannaScheduleState when explicitly overridden or when the deployed/target schedule is ENABLED;
# otherwise worker.yaml's Default: DISABLED applies without touching Panna parameters when Panna is absent.
panna_sched_stop=()
panna_sched_target=()
if [ -n "${PANNA_SCHEDULE_STATE:-}" ] || [ "${CUR_PANNA_SCHEDULE:-}" = ENABLED ] || [ "${PANNA_SCHEDULE:-DISABLED}" = ENABLED ]; then
  panna_sched_stop=(PannaScheduleState=DISABLED)
  panna_sched_target=(PannaScheduleState="$PANNA_SCHEDULE")
fi

echo "== 3. Worker image (linux/arm64) of commit $TAG"
IMAGE=$(python3 infra/aws/image_identity.py) || { echo "deploy: the worker image's identity could not be computed: nothing is stopped" >&2; exit 1; }
FRESH=false
if [ "$REPO" = absent ] && [ -z "$WORKER_STACK" ]; then
  echo "a first install: the worker stack creates the repository and the buckets, the worker and the backfill at 0"
  hold_state
  stack vega-v2-worker worker.yaml --capabilities CAPABILITY_IAM \
    --parameter-overrides ImageTag="$IMAGE" TaskImageTag="$IMAGE" DesiredCount=0 BackfillDesiredCount=0 ${panna_sched_stop[@]+"${panna_sched_stop[@]}"} "${worker[@]}"
  FRESH=true
elif [ "$REPO" = absent ]; then
  echo "deploy: the repository vega-v2-worker does not exist while the stack vega-v2-worker does: the owner recreates it (infra/aws/README.md); nothing is stopped" >&2
  exit 1
fi
push_image

echo "== 4. Migrations and logins"
# The migrate task of the image, durable (GH157.3): its intent in the state before RunTask (token, the worker stack's
# exact MigrationTaskDefinition, command, security group, time), its ARN once known, cleared once it is seen stopped.
# MIGRATE_CODE: its exit code (None: none), refused (no task ran), unknown (RunTask's answer never known: the intent
# stays for the next Deploy) or running (still running after the waiter's rounds: kept too).
migrate_task() {
  local command=${1:-full} token taskdef sg seen
  settle_migrate
  busy_migrations
  MIGRATE_SEQ=$(( ${MIGRATE_SEQ:-0} + 1 ))
  token="vm-$(date +%s)-${MIGRATE_SEQ}$$"
  taskdef=$(output vega-v2-worker MigrationTaskDefinition)
  sg=$(output vega-v2-database WorkerSecurityGroup)
  if [ -z "$taskdef" ] || [ "$taskdef" = None ]; then
    echo "deploy: the worker stack names no MigrationTaskDefinition: no migrate task is asked" >&2
    MIGRATE_CODE=refused; return
  fi
  set_state migrate.token="$token" migrate.phase=asked migrate.taskdef="$taskdef" migrate.command="$command" migrate.sg="$sg" migrate.asked="$(date +%s)"
  ask_migrate "$token" "$taskdef" "$command" "$sg" true
  case "$ASKED" in
    task) seen=$(date +%s); set_state migrate.arn="$ASKED_ARN" migrate.phase=running migrate.seen="$seen" ;;
    refused)
      set_state migrate=
      echo "deploy: RunTask refused the migrate task ($ASKED_REASON): no task runs" >&2
      MIGRATE_CODE=refused; echo "migration task${1:+ $1}: exit $MIGRATE_CODE"; return ;;
    *)
      echo "deploy: RunTask's answer for the migrate task $token is unknown (the last of its tries: $ASKED_REASON): its intent stays in the Deploy state, and the next Deploy settles it (the same request, the same token) before anything" >&2
      MIGRATE_CODE=unknown; echo "migration task${1:+ $1}: exit $MIGRATE_CODE"; return ;;
  esac
  if wait_task "$ASKED_ARN" "$seen"; then
    MIGRATE_CODE=${TASK_EXIT:-None}
    set_state migrate=
  elif [ "$TASK_STATUS" = MISSING ]; then
    MIGRATE_CODE=unknown
    echo "deploy: ECS does not know the migrate task it started ($ASKED_ARN): its intent stays; the next Deploy settles it" >&2
  else
    MIGRATE_CODE=running
    echo "deploy: the migrate task $token ($ASKED_ARN) still runs after $MIGRATE_ROUNDS rounds of the waiter: it stays in the Deploy state, and the next Deploy waits for it before anything" >&2
  fi
  echo "migration task${1:+ $1}: exit $MIGRATE_CODE"
}
STOP=true
CAND_SQL_SHA=$(python3 infra/aws/deploy_components.py sql-digest)
can_online_template=false
if [[ $CUR_DIGEST =~ ^[a-f0-9]{64}$ ]] && worker_has_param TaskImageTag \
   && { [ ${#account_on[@]} -eq 0 ] || worker_has_param Account; } \
   && { [ ${#panna_on[@]} -eq 0 ] || worker_has_param Panna; }; then
  can_online_template=true
fi
if [ "$FRESH" = false ] && [ "$STATE_PHASE" != stopped ] && [ "$STATE_UNSAFE" = false ] && [ "$STATE_CHANGED" = false ] \
   && [[ $CUR_DIGEST =~ ^[a-f0-9]{64}$ ]] \
   && [[ $PRIOR_SQL_SHA =~ ^[a-f0-9]{64}$ ]] && [ "$CAND_SQL_SHA" = "$PRIOR_SQL_SHA" ] \
   && [[ $PRIOR_LOGINS_SHA =~ ^[a-f0-9]{64}$ ]] && [ "$LOGINS_SHA" = "$PRIOR_LOGINS_SHA" ] \
   && [ -n "$CUR_SECRETS" ] && [ "$SECRETS" = "$CUR_SECRETS" ] \
   && [ "${CUR_ACCOUNT:-false}" = "$desired_account" ] && [ "${CUR_PANNA:-false}" = "$desired_panna" ] \
   && [ -n "$CUR_TASK_IMAGE" ] && [ "$CUR_TASK_IMAGE" = "$CUR_IMAGE" ]; then
  STOP=false
  echo "migrations and logins skipped (sql_sha, logins_sha and secrets unchanged)"
elif [ "$FRESH" = false ] && [ "$STATE_PHASE" != stopped ] && [ "$can_online_template" = true ]; then
  MIGRATE_PLAN=unknown MIGRATE_PLAN_REASON=
  mp_out=$(python3 infra/aws/deploy_components.py migrate-plan \
    --git-dir "${VEGA_V2_DEPLOY_GIT_DIR:-}" --deployed-all "$PRIOR_DEPLOYED_ALL" --target "$TAG" \
    --prior-sql-sha "$PRIOR_SQL_SHA" --vector "${V2_VECTOR:-}") && eval "$mp_out"
  if [ "$MIGRATE_PLAN" = offline ]; then
    echo "a pending migration is not marked '-- vega:online' ($MIGRATE_PLAN_REASON): the worker and the backfill stop for it"
  else
    # Keep the deployed template, TemplateDigest, and services untouched until online migrations succeed (GH157-g / DEP-8):
    # only TaskImageTag (and already-present Account/Panna switches) change via --use-previous-template. If migrate --online
    # exits 0, Step 5 applies candidate worker.yaml once with 0 stops; exit 4 leaves TemplateDigest/ImageTag untouched;
    # exit 3 preserves accurate CUR_DIGEST for restorable().
    hold_state
    previous_template TaskImageTag="$IMAGE" ${account_on[@]+"${account_on[@]}"} ${panna_on[@]+"${panna_on[@]}"}
    migrate_task --online
    case "$MIGRATE_CODE" in
      0) STOP=false; echo "migrations applied while the worker and the backfill run" ;;
      3) echo "a pending migration is not marked '-- vega:online': the worker and the backfill stop for it" ;;
      4) echo "deploy: the base holds a migration this image does not know (an older commit than the base): nothing is stopped, nothing applied" >&2; exit 1 ;;
      *) echo "deploy: the online migrations failed (exit $MIGRATE_CODE): the worker and the backfill were never stopped; a migration marked online keeps their code working" >&2; exit 1 ;;
    esac
  fi
elif [ "$FRESH" = false ] && [ "$STATE_PHASE" = stopped ]; then
  echo "the worker and the backfill were stopped by an earlier Deploy (saved: worker $STATE_BEFORE_WORKER, backfill $STATE_BEFORE_BACKFILL)"
elif [ "$FRESH" = false ]; then
  echo "the worker stack's template is not the candidate's (or not known): the worker and the backfill stop before its migrations"
fi
# Unified fail-closed ECS family drain (Astra P1-06, Claude R4 P1-2, W11/#167, GH348):
# - Retains ARNs ever seen in RUNNING (`running_arns`) until explicitly verified lastStatus==STOPPED
#   (MISSING on any running_arn ALWAYS fails closed!).
# - Tracks ARNs seen ONLY in desiredStatus=STOPPED (`stopped_only_arns`), describes them in the SAME
#   iteration even while other tasks run, drops each ARN once verified lastStatus==STOPPED, and treats
#   MISSING as resolved ONLY for already-verified or aged-out stopped_only ARNs no longer returned by
#   list-tasks STOPPED (while STILL failing closed on STOPPING or continuously-listed MISSING tasks!).
# Uses only DeployRole's existing ecs:ListTasks + ecs:DescribeTasks grants (never ecs:StopTask).
wait_ecs_family_stopped() {
  local family=$1 wait_s=$2 poll_s=$3 label=$4 hold_flag=${5:-nohold}
  local deadline now_s arn still_active active_list unresolved has_running
  local running_arns=() stopped_only_arns=() verified_stopped_arns=() cur_stopped_arns=()
  local to_describe=() aged_out_flags=() batch=() idx res_file active_file next_arr=() r_arn
  deadline=$(( $(date +%s) + wait_s ))
  while true; do
    if ! call ecs list-tasks --cluster vega-v2 --family "$family" --desired-status RUNNING --query taskArns --output text; then
      echo "deploy: the ${label}s could not be listed ($AWS_CODE): offline migrations aborted while ${label} work may still run" >&2
      return 1
    fi
    has_running=false
    still_active=false
    active_list=
    for arn in $AWS_OUT; do
      [ -z "$arn" ] || [ "$arn" = None ] && continue
      has_running=true
      still_active=true
      active_list+="${active_list:+ }$arn"
      case " ${running_arns[*]+${running_arns[*]}} " in *" $arn "*) ;; *) running_arns+=("$arn") ;; esac
      # If an ARN ever appears in RUNNING, remove it from stopped_only_arns & verified_stopped_arns.
      next_arr=()
      for r_arn in ${stopped_only_arns[@]+"${stopped_only_arns[@]}"}; do [ "$r_arn" != "$arn" ] && next_arr+=("$r_arn"); done
      stopped_only_arns=(${next_arr[@]+"${next_arr[@]}"})
      next_arr=()
      for r_arn in ${verified_stopped_arns[@]+"${verified_stopped_arns[@]}"}; do [ "$r_arn" != "$arn" ] && next_arr+=("$r_arn"); done
      verified_stopped_arns=(${next_arr[@]+"${next_arr[@]}"})
    done
    if ! call ecs list-tasks --cluster vega-v2 --family "$family" --desired-status STOPPED --query taskArns --output text; then
      echo "deploy: the ${label}s could not be listed ($AWS_CODE): offline migrations aborted while ${label} work may still run" >&2
      return 1
    fi
    cur_stopped_arns=()
    for arn in $AWS_OUT; do
      [ -z "$arn" ] || [ "$arn" = None ] && continue
      cur_stopped_arns+=("$arn")
      case " ${running_arns[*]+${running_arns[*]}} ${verified_stopped_arns[*]+${verified_stopped_arns[*]}} ${stopped_only_arns[*]+${stopped_only_arns[*]}} " in
        *" $arn "*) ;;
        *) stopped_only_arns+=("$arn") ;;
      esac
    done
    # Build describe batch: ALWAYS inspect stopped_only_arns in the same iteration even while other tasks run!
    # Inspect running_arns once has_running=false (all running tasks have moved out of desiredStatus=RUNNING).
    to_describe=()
    aged_out_flags=()
    for arn in ${stopped_only_arns[@]+"${stopped_only_arns[@]}"}; do
      to_describe+=("$arn")
      case " ${cur_stopped_arns[*]+${cur_stopped_arns[*]}} " in
        *" $arn "*) ;;
        *) aged_out_flags+=(--aged-out "$arn") ;;
      esac
    done
    if [ "$has_running" = false ]; then
      for arn in ${running_arns[@]+"${running_arns[@]}"}; do
        to_describe+=("$arn")
      done
    fi
    for arn in ${verified_stopped_arns[@]+"${verified_stopped_arns[@]}"}; do
      aged_out_flags+=(--aged-out "$arn")
    done
    if [ ${#to_describe[@]} -gt 0 ]; then
      res_file=$(mktemp)
      active_file=$(mktemp)
      idx=0
      while [ "$idx" -lt "${#to_describe[@]}" ]; do
        batch=("${to_describe[@]:idx:100}")
        idx=$((idx + 100))
        if ! call ecs describe-tasks --cluster vega-v2 --tasks "${batch[@]}" --output json; then
          rm -f "$res_file" "$active_file"
          echo "deploy: could not verify ${label} status (aws ecs describe-tasks failed: $AWS_CODE)" >&2
          return 1
        fi
        if [ -f infra/aws/deploy_components.py ]; then
          if ! unresolved=$(python3 infra/aws/deploy_components.py check-ecs-stopped --resolved-file "$res_file" --active-file "$active_file" ${aged_out_flags[@]+"${aged_out_flags[@]}"} "${batch[@]}" <<<"$AWS_OUT"); then
            still_active=true
            active_list+="${active_list:+ }$unresolved"
          fi
        else
          if ! unresolved=$(python3 -c '
import json, sys

args = sys.argv[1:]
aged_out = set()
resolved_file = ""
active_file = ""
expected = []
i = 0
while i < len(args):
    if args[i] == "--aged-out" and i + 1 < len(args):
        aged_out.add(args[i + 1]); i += 2
    elif args[i] == "--resolved-file" and i + 1 < len(args):
        resolved_file = args[i + 1]; i += 2
    elif args[i] == "--active-file" and i + 1 < len(args):
        active_file = args[i + 1]; i += 2
    else:
        expected.append(args[i]); i += 1
try:
    doc = json.loads(sys.stdin.read())
except Exception as err:
    print(f"INVALID_JSON({err})")
    sys.exit(2)
if not isinstance(doc, dict):
    print("INVALID_PAYLOAD")
    sys.exit(2)
by_arn = {}
for t in doc.get("tasks") or []:
    if isinstance(t, dict) and t.get("taskArn"):
        by_arn[t["taskArn"]] = t.get("lastStatus")
fail_by_arn = {}
extra_failures = []
for f in doc.get("failures") or []:
    if isinstance(f, dict):
        f_arn = f.get("arn")
        f_reason = f.get("reason") or "FAILURE"
        if f_arn:
            fail_by_arn[f_arn] = f_reason
        else:
            extra_failures.append(f"FAILURE:{f_reason}")
bad = list(extra_failures)
resolved = []
active_seen = []
for arn in expected:
    if arn in by_arn and by_arn[arn] == "STOPPED":
        resolved.append(arn)
    elif arn in fail_by_arn:
        if fail_by_arn[arn] == "MISSING" and arn in aged_out:
            resolved.append(arn)
        else:
            bad.append(f"{arn}(FAILURE:{fail_by_arn[arn]})")
    elif arn not in by_arn:
        bad.append(f"{arn}(UNREPORTED)")
    else:
        active_seen.append(arn)
        bad.append(f"{arn}({by_arn[arn]})")
for f_arn, f_reason in fail_by_arn.items():
    if f_arn not in expected:
        if not (f_reason == "MISSING" and f_arn in aged_out):
            bad.append(f"{f_arn}(FAILURE:{f_reason})")
if resolved_file and resolved:
    with open(resolved_file, "a", encoding="utf-8") as rf:
        for arn in resolved:
            rf.write(arn + "\n")
if active_file and active_seen:
    with open(active_file, "a", encoding="utf-8") as af:
        for arn in active_seen:
            af.write(arn + "\n")
if bad:
    print(" ".join(bad))
    sys.exit(1)
' --resolved-file "$res_file" --active-file "$active_file" ${aged_out_flags[@]+"${aged_out_flags[@]}"} "${batch[@]}" <<<"$AWS_OUT"); then
            still_active=true
            active_list+="${active_list:+ }$unresolved"
          fi
        fi
      done
      # R5 P2-3: promote any ARN observed with non-STOPPED lastStatus (e.g. STOPPING/DEPROVISIONING) into running_arns
      # so it can NEVER be masked by --aged-out if it subsequently turns MISSING!
      if [ -s "$active_file" ]; then
        while IFS= read -r arn; do
          [ -z "$arn" ] && continue
          case " ${running_arns[*]+${running_arns[*]}} " in *" $arn "*) ;; *) running_arns+=("$arn") ;; esac
          next_arr=()
          for r_arn in ${stopped_only_arns[@]+"${stopped_only_arns[@]}"}; do [ "$r_arn" != "$arn" ] && next_arr+=("$r_arn"); done
          stopped_only_arns=(${next_arr[@]+"${next_arr[@]}"})
          next_arr=()
          for r_arn in ${verified_stopped_arns[@]+"${verified_stopped_arns[@]}"}; do [ "$r_arn" != "$arn" ] && next_arr+=("$r_arn"); done
          verified_stopped_arns=(${next_arr[@]+"${next_arr[@]}"})
        done <"$active_file"
      fi
      # Immediately promote every verified STOPPED / aged-out stopped_only ARN so it is NEVER re-described again!
      if [ -s "$res_file" ]; then
        while IFS= read -r arn; do
          [ -z "$arn" ] && continue
          case " ${verified_stopped_arns[*]+${verified_stopped_arns[*]}} " in *" $arn "*) ;; *) verified_stopped_arns+=("$arn") ;; esac
          next_arr=()
          for r_arn in ${running_arns[@]+"${running_arns[@]}"}; do [ "$r_arn" != "$arn" ] && next_arr+=("$r_arn"); done
          running_arns=(${next_arr[@]+"${next_arr[@]}"})
          next_arr=()
          for r_arn in ${stopped_only_arns[@]+"${stopped_only_arns[@]}"}; do [ "$r_arn" != "$arn" ] && next_arr+=("$r_arn"); done
          stopped_only_arns=(${next_arr[@]+"${next_arr[@]}"})
        done <"$res_file"
      fi
      rm -f "$res_file" "$active_file"
    fi
    if [ "$has_running" = false ] && [ "$still_active" = false ] && [ ${#running_arns[@]} -eq 0 ] && [ ${#stopped_only_arns[@]} -eq 0 ]; then
      # If we verified any tasks, re-confirm no new RUNNING or unseen STOPPED task appeared while describing.
      if [ ${#verified_stopped_arns[@]} -gt 0 ]; then
        if ! call ecs list-tasks --cluster vega-v2 --family "$family" --desired-status RUNNING --query taskArns --output text; then
          echo "deploy: the ${label}s could not be re-listed ($AWS_CODE): offline migrations aborted" >&2
          return 1
        fi
        for arn in $AWS_OUT; do
          [ -z "$arn" ] || [ "$arn" = None ] && continue
          still_active=true
          active_list+="${active_list:+ }$arn"
          case " ${running_arns[*]+${running_arns[*]}} " in *" $arn "*) ;; *) running_arns+=("$arn") ;; esac
        done
        if [ "$still_active" = false ]; then
          if ! call ecs list-tasks --cluster vega-v2 --family "$family" --desired-status STOPPED --query taskArns --output text; then
            echo "deploy: the ${label}s could not be re-listed ($AWS_CODE): offline migrations aborted" >&2
            return 1
          fi
          for arn in $AWS_OUT; do
            [ -z "$arn" ] || [ "$arn" = None ] && continue
            case " ${verified_stopped_arns[*]+${verified_stopped_arns[*]}} " in
              *" $arn "*) ;;
              *)
                stopped_only_arns+=("$arn")
                still_active=true
                active_list+="${active_list:+ }$arn(NEW)"
                ;;
            esac
          done
        fi
      fi
      if [ "$still_active" = false ]; then
        return 0
      fi
    fi
    now_s=$(date +%s)
    if [ "$now_s" -ge "$deadline" ]; then
      echo "deploy: ${label}(s) still active or unverified after ${wait_s}s: $active_list" >&2
      return 1
    fi
    if [ "$hold_flag" = hold ] && declare -F hold_state >/dev/null 2>&1; then
      echo "deploy: waiting for ${label}(s) to stop before offline migrations: $active_list"
      hold_state
    fi
    if [ "$poll_s" -gt 0 ]; then
      sleep "$poll_s"
    fi
  done
}
quiesce_daily_tasks() {
  local wait_s poll_s
  wait_s=${DAILY_STOP_WAIT_SECONDS:-$(( ${MIGRATE_ROUNDS:-6} * 600 ))}
  poll_s=${DAILY_STOP_POLL_SECONDS:-5}
  wait_ecs_family_stopped vega-v2-daily "$wait_s" "$poll_s" "daily task" hold || exit 1
}
quiesce_panna_sync_tasks() {
  local wait_s poll_s
  wait_s=${PANNA_STOP_WAIT_SECONDS:-$(( ${MIGRATE_ROUNDS:-6} * 600 ))}
  poll_s=${PANNA_STOP_POLL_SECONDS:-5}
  wait_ecs_family_stopped vega-v2-panna-sync "$wait_s" "$poll_s" "panna sync task" hold || exit 1
}
disable_live_stack() {
  local live_keys cur_provider params=() key
  if ! call cloudformation describe-stacks --stack-name vega-v2-live --query 'Stacks[0].Parameters[].ParameterKey' --output text; then
    if [ "$AWS_CODE" = ValidationError ] && [[ $AWS_ERROR == *"does not exist"* ]]; then
      return 0
    fi
    echo "deploy: the stack vega-v2-live could not be read ($AWS_CODE): $AWS_ERROR" >&2
    return 1
  fi
  live_keys=$AWS_OUT
  [ -z "$live_keys" ] || [ "$live_keys" = None ] && return 0
  cur_provider=$(live_param LiveProvider)
  if [ -z "$cur_provider" ]; then
    return 0
  fi
  echo "deploy: disabling vega-v2-live schedule before blocking migrations (was LiveProvider=$cur_provider)"
  for key in $live_keys; do
    if [ "$key" = LiveProvider ]; then
      params+=("ParameterKey=LiveProvider,ParameterValue=")
    elif [ "$key" = LiveExposure ]; then
      params+=("ParameterKey=LiveExposure,ParameterValue=off")
    elif [ "$key" = LiveRolloverAt ]; then
      params+=("ParameterKey=LiveRolloverAt,ParameterValue=")
    else
      params+=("ParameterKey=$key,UsePreviousValue=true")
    fi
  done
  if call cloudformation update-stack ${role[@]+"${role[@]}"} --stack-name vega-v2-live --use-previous-template --capabilities CAPABILITY_IAM --parameters "${params[@]}"; then
    aws cloudformation wait stack-update-complete --stack-name vega-v2-live
  elif [ "$AWS_CODE" = ValidationError ] && [[ $AWS_ERROR == *"No updates are to be performed"* ]]; then
    return 0
  else
    echo "deploy: the live stack could not be disabled ($AWS_CODE): $AWS_ERROR" >&2
    return 1
  fi
}
wait_live_ingestor_stopped() {
  local wait_s poll_s
  wait_s=${LIVE_STOP_WAIT_SECONDS:-120}
  poll_s=${LIVE_STOP_POLL_SECONDS:-3}
  wait_ecs_family_stopped vega-v2-live "$wait_s" "$poll_s" "live ingestor" nohold
}
if [ "$STOP" = true ]; then
  if [ "$FRESH" = false ] && [ "$STATE_PHASE" != stopped ]; then
    # Save counts and mark changed=true before the merged stop + candidate template update (GH157.3).
    # If CloudFormation fails and rolls back, restorable() confirms ImageTag and TemplateDigest unchanged.
    set_state phase=stopped before.worker="${CUR_COUNT:-0}" before.backfill="${CUR_BACKFILL:-0}" before.image="$CUR_IMAGE" before.digest="$CUR_DIGEST" before.panna_schedule="${CUR_PANNA_SCHEDULE:-}" changed=true unsafe=false
    echo "deploy: the counts saved (worker ${CUR_COUNT:-0}, backfill ${CUR_BACKFILL:-0}) before the worker and the backfill stop"
  else
    set_state changed=true
  fi
  echo "deploy: disabling vega-v2-panna-daily schedule before blocking migrations (was ${CUR_PANNA_SCHEDULE:-DISABLED}, target $PANNA_SCHEDULE)"
  stack vega-v2-worker worker.yaml --capabilities CAPABILITY_IAM \
    --parameter-overrides ImageTag="$IMAGE" TaskImageTag="$IMAGE" DesiredCount=0 BackfillDesiredCount=0 ${panna_sched_stop[@]+"${panna_sched_stop[@]}"} "${worker[@]}"
  quiesce_daily_tasks
  quiesce_panna_sync_tasks
  if [ "$FRESH" = false ]; then
    disable_live_stack
    wait_live_ingestor_stopped
  fi
  set_state unsafe=true
  migrate_task
  [ "$MIGRATE_CODE" = 0 ] || { echo "deploy: the migrations failed (exit $MIGRATE_CODE)" >&2; exit 1; }
  set_state unsafe=false
fi
echo "== 5. Worker: $COUNT task(s); backfill: $BACKFILL task(s); panna schedule: $PANNA_SCHEDULE, on image $IMAGE"
hold_state
stack vega-v2-worker worker.yaml --capabilities CAPABILITY_IAM \
  --parameter-overrides ImageTag="$IMAGE" TaskImageTag="$IMAGE" DesiredCount="$COUNT" BackfillDesiredCount="$BACKFILL" ${panna_sched_target[@]+"${panna_sched_target[@]}"} "${worker[@]}"
set_state phase=running before= changed=false unsafe=false
fi
deploy_live_stack() {
  local live_zip live_key now_epoch live_expires expires live_image existing_live_image
  local prev_live_provider prev_live_td live_running new_live_td rollover_at pass1_rollover_at
  local td_changed _pair _k _want _cur deploy_live_started_epoch live_stopped_old stopped_arns _old_running post_pass2_td
  local need_stopped_check stopped_window_floor prev_rollover_at pass1_fresh_rollover _batch_old
  local -a _batch
  echo "== 6. Live: store, broadcast, full-state read, ingestor schedule (provider '${LIVE_PROVIDER:-}', exposure '${LIVE_EXPOSURE:-off}', stream '${LIVE_STREAM:-auto}', $([ -n "${LIVE_PROVIDER:-}" ] && echo on || echo off))"
  if live_zip=$(prebuilt_package live); then
    echo "live package $(basename "$live_zip"): reused from CI artifact"
  else
    live_zip=$(python3 infra/aws/package_api.py "${RUNNER_TEMP:-$(mktemp -d)}/live-package" live | tail -1)
  fi
  live_key="releases/v2-live/$(basename "$live_zip")"
  upload_release "$live_zip" "$live_key"
  # GH #198: reuse ApiKeyExpires while >= 300 days remain (AppSync allows 365 at most) and keep the existing
  # ImageTag while LIVE_PROVIDER is empty so an unchanged live stack resolves to an empty changeset.
  now_epoch=$(date +%s)
  live_expires=$(live_param "Stacks[0].Parameters[?ParameterKey=='ApiKeyExpires'].ParameterValue")
  if [[ "$live_expires" =~ ^[0-9]+$ ]] && [ "$live_expires" -ge $(( now_epoch + 300 * 86400 )) ]; then
    expires=$live_expires
  else
    expires=$(( ( now_epoch / 3600 ) * 3600 + 360 * 86400 ))
  fi
  live_image=$IMAGE
  prev_live_provider=
  prev_live_td=
  prev_rollover_at=
  live_running=
  pass1_rollover_at=
  pass1_fresh_rollover=false
  deploy_live_started_epoch=$(date +%s)
  if [ -z "${LIVE_PROVIDER:-}" ]; then
    existing_live_image=$(live_param "Stacks[0].Parameters[?ParameterKey=='ImageTag'].ParameterValue")
    if [ -n "$existing_live_image" ] && [ "$existing_live_image" != None ]; then
      live_image=$existing_live_image
    fi
  else
    # PL-49 / R1-P1-7 / R2-P1-3 / R9-P1-2 (Upgrade #4): read current vega-v2-live params via live_param/live_output
    # (never swallowing real AWS errors with || true), preserve any pending future LiveRolloverAt on unchanged Pass 1,
    # and schedule one-time RolloverSchedule (now+120s) directly in Pass 1 whenever a live task is RUNNING and inputs change!
    prev_live_provider=$(live_param LiveProvider)
    if [ -n "$prev_live_provider" ]; then
      prev_live_td=$(live_output IngestorTaskDefinition) || { echo "deploy: the stack vega-v2-live outputs could not be read: nothing is changed" >&2; exit 1; }
      prev_rollover_at=$(live_param LiveRolloverAt)
      if call ecs list-tasks --cluster vega-v2 --family vega-v2-live --desired-status RUNNING --query taskArns --output text; then
        [ "$AWS_OUT" != None ] && live_running=$AWS_OUT
      else
        echo "deploy: running vega-v2-live tasks could not be listed (${AWS_CODE:-error}): nothing is changed" >&2
        exit 1
      fi
    fi
    prev_rollover_future=false
    if [ -n "$prev_rollover_at" ]; then
      if python3 -c '
from datetime import datetime, timedelta, timezone
import sys
val = (sys.argv[1] or "").strip()
if not val or val == "None":
    sys.exit(1)
dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
if dt.tzinfo is None:
    dt = dt.replace(tzinfo=timezone.utc)
sys.exit(0 if dt >= datetime.now(timezone.utc) + timedelta(seconds=60) else 1)
' "$prev_rollover_at" 2>/dev/null; then
        prev_rollover_future=true
      fi
    fi
    inputs_changed=false
    old_running_behind=false
    if [ -n "$live_running" ]; then
      for _pair in \
        "ImageTag=$live_image" \
        "LiveProvider=${LIVE_PROVIDER:-}" \
        "LiveExposure=${LIVE_EXPOSURE:-off}" \
        "LivePollInterval=${LIVE_POLL_INTERVAL:-10}" \
        "LiveMaxRpm=${LIVE_MAX_RPM:-50}" \
        "LiveDailyBudget=${LIVE_DAILY_BUDGET:-4000}" \
        "LiveQuotaReserve=${LIVE_QUOTA_RESERVE:-3000}" \
        "LiveStream=${LIVE_STREAM:-auto}"; do
        _k=${_pair%%=*}
        _want=${_pair#*=}
        _cur=$(live_param "$_k")
        if [ "$_cur" != "$_want" ]; then
          inputs_changed=true
          break
        fi
      done
      if [ "$inputs_changed" = false ] && [ -n "$prev_live_td" ]; then
        # R7-P1-3(d) / R8-P2-1 / R12-P2-2: detect older-revision tasks still RUNNING behind current stack TD
        # across ALL 100-ARN batches (validating failures[]), tracked separately from parameter inputs_changed!
        # shellcheck disable=SC2086
        set -- $live_running
        while [ "$#" -gt 0 ]; do
          _batch=("${@:1:100}")
          if [ "$#" -gt 100 ]; then shift 100; else shift "$#"; fi
          if call ecs describe-tasks --cluster vega-v2 --tasks "${_batch[@]}" --output json; then
            if [ -n "$AWS_OUT" ]; then
              _old_running=$(python3 -c '
import json, sys
prev_td = sys.argv[1]
data = json.loads(sys.stdin.read() or "{}")
if data.get("failures"):
    sys.exit(2)
for t in data.get("tasks") or []:
    td = t.get("taskDefinitionArn") or ""
    if td and td != prev_td:
        print(t.get("taskArn") or td)
        break
' "$prev_live_td" <<<"$AWS_OUT") || { echo "deploy: running vega-v2-live describe-tasks returned failures: nothing is changed" >&2; exit 1; }
              if [ -n "$_old_running" ]; then
                old_running_behind=true
              fi
            fi
          else
            echo "deploy: running vega-v2-live tasks could not be described (${AWS_CODE:-error}): nothing is changed" >&2
            exit 1
          fi
        done
      fi
    fi
    if [ "$inputs_changed" = true ]; then
      pass1_rollover_at=$(python3 -c 'from datetime import datetime, timedelta, timezone; print((datetime.now(timezone.utc) + timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%S"))')
      pass1_fresh_rollover=true
      echo "deploy: live task definition inputs changed while running; scheduling zero-blackout handoff in Pass 1 at ${pass1_rollover_at}Z"
    elif [ "$prev_rollover_future" = true ]; then
      # R9-P1-2(b) / R12-P2-2: preserve an already-pending future RolloverSchedule instead of wiping OR postponing it!
      pass1_rollover_at=$prev_rollover_at
      echo "deploy: preserving pending live rollover schedule at ${pass1_rollover_at}"
    elif [ "$old_running_behind" = true ]; then
      pass1_rollover_at=$(python3 -c 'from datetime import datetime, timedelta, timezone; print((datetime.now(timezone.utc) + timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%S"))')
      pass1_fresh_rollover=true
      echo "deploy: older live task definition still running behind current stack; scheduling zero-blackout handoff in Pass 1 at ${pass1_rollover_at}Z"
    fi
  fi
  stack vega-v2-live live.yaml --capabilities CAPABILITY_IAM \
    --parameter-overrides ImageTag="$live_image" ReleaseKey="$live_key" ApiKeyExpires="$expires" \
    LiveProvider="${LIVE_PROVIDER:-}" LiveExposure="${LIVE_EXPOSURE:-off}" \
    LivePollInterval="${LIVE_POLL_INTERVAL:-10}" LiveMaxRpm="${LIVE_MAX_RPM:-50}" \
    LiveDailyBudget="${LIVE_DAILY_BUDGET:-4000}" LiveQuotaReserve="${LIVE_QUOTA_RESERVE:-3000}" \
    LiveStream="${LIVE_STREAM:-auto}" LiveRolloverAt="$pass1_rollover_at"
  if [ -z "${LIVE_PROVIDER:-}" ]; then
    wait_live_ingestor_stopped
  elif [ -n "$prev_live_provider" ]; then
    # R6-P1-3: ALWAYS fail closed if post-stack IngestorTaskDefinition is empty when updating an active live stack!
    new_live_td=$(live_output IngestorTaskDefinition) || { echo "deploy: vega-v2-live output IngestorTaskDefinition could not be read after update; cannot verify zero-blackout rollover" >&2; exit 1; }
    if [ -z "$new_live_td" ]; then
      echo "deploy: vega-v2-live output IngestorTaskDefinition is empty after update; cannot verify zero-blackout rollover" >&2
      exit 1
    fi
    if [ "$pass1_fresh_rollover" != true ]; then
      need_stopped_check=false
      stopped_window_floor=$deploy_live_started_epoch
      if [ "$new_live_td" != "$prev_live_td" ]; then
        if [ -z "$live_running" ]; then
          if call ecs list-tasks --cluster vega-v2 --family vega-v2-live --desired-status RUNNING --query taskArns --output text; then
            [ "$AWS_OUT" != None ] && live_running=$AWS_OUT
          else
            echo "deploy: post-update vega-v2-live tasks could not be listed (${AWS_CODE:-error}); cannot verify zero-blackout rollover" >&2
            exit 1
          fi
        fi
        [ -z "$live_running" ] && need_stopped_check=true
      elif [ -z "$pass1_rollover_at" ]; then
        # R8-P1-4 / R9-P1-2(a) / R10-P2-3: on same-revision retry with no preserved future LiveRolloverAt, scan
        # across the full 15-min schedule interval (900 s) and suppress Pass 2 ONLY when zero old tasks are STOPPING
        # and a healthy current-revision task is already stably RUNNING (startedAt > latest_old_stopped_at or uptime >= 120 s)!
        need_stopped_check=true
        stopped_window_floor=$(( deploy_live_started_epoch - 900 ))
      fi
      live_stopped_old=
      live_stopping_old=false
      latest_old_stopped_at=
      unresolved_stopped_arns=
      if [ "$need_stopped_check" = true ]; then
        # R6-P1-3 / R7-P1-3 / R8-P1-4 / R8-P2-1 / R10-P2-3 / R11-P2-2 / R11-P2-3:
        # Describe ALL 100-ARN batches (validating failures[] on every batch), re-describe any old STOPPED tasks
        # with missing/empty stoppedAt once (failing safe into live_stopping_old=true if still unresolved), and
        # refresh RUNNING tasks AFTER Pass 1 requiring startedAt > latest_old_stopped_at + 65s or uptime >= 120s!
        stopped_arns=
        if call ecs list-tasks --cluster vega-v2 --family vega-v2-live --desired-status STOPPED --query taskArns --output text; then
          [ "$AWS_OUT" != None ] && stopped_arns=$AWS_OUT
        else
          echo "deploy: post-update stopped vega-v2-live tasks could not be listed (${AWS_CODE:-error}); cannot verify zero-blackout rollover" >&2
          exit 1
        fi
        if [ -n "$stopped_arns" ]; then
          # shellcheck disable=SC2086
          set -- $stopped_arns
          while [ "$#" -gt 0 ]; do
            _batch=("${@:1:100}")
            if [ "$#" -gt 100 ]; then shift 100; else shift "$#"; fi
            if call ecs describe-tasks --cluster vega-v2 --tasks "${_batch[@]}" --output json; then
              _batch_info=$(python3 -c '
import json, sys
from datetime import datetime
started_epoch = float(sys.argv[1])
new_td = sys.argv[2]
raw_in = sys.stdin.read()
data = json.loads(raw_in) if raw_in.strip() else {}
if data.get("failures"):
    sys.exit(2)
stopping = False
max_stopped = None
unresolved = []
for t in data.get("tasks") or []:
    td = t.get("taskDefinitionArn") or ""
    if td == new_td:
        continue
    last_status = str(t.get("lastStatus") or "").upper()
    if last_status and last_status != "STOPPED":
        stopping = True
        continue
    raw = t.get("stoppedAt")
    ts = None
    if isinstance(raw, (int, float)):
        ts = float(raw)
    elif isinstance(raw, str) and raw.strip():
        try:
            ts = float(raw)
        except ValueError:
            try:
                ts = datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
            except ValueError:
                ts = None
    if ts is None:
        arn = t.get("taskArn") or ""
        if arn:
            unresolved.append(arn)
        else:
            stopping = True
    elif ts >= started_epoch:
        max_stopped = ts if max_stopped is None else max(max_stopped, ts)
print(1 if stopping else 0, "-" if max_stopped is None else max_stopped, " ".join(unresolved))
' "$stopped_window_floor" "$new_live_td" <<<"$AWS_OUT") || { echo "deploy: post-update stopped vega-v2-live describe-tasks returned failures; cannot verify zero-blackout rollover" >&2; exit 1; }
              read -r _b_stopping _b_max_stopped _b_unresolved <<<"$_batch_info"
              if [ "$_b_stopping" = "1" ]; then
                live_stopping_old=true
              fi
              if [ "$_b_max_stopped" != "-" ] && [ -n "$_b_max_stopped" ]; then
                latest_old_stopped_at=$(python3 -c 'import sys; a, b = sys.argv[1], sys.argv[2]; print(b if not a else max(float(a), float(b)))' "$latest_old_stopped_at" "$_b_max_stopped")
              fi
              if [ -n "${_b_unresolved:-}" ]; then
                unresolved_stopped_arns="${unresolved_stopped_arns:+$unresolved_stopped_arns }$_b_unresolved"
              fi
            else
              echo "deploy: post-update stopped vega-v2-live tasks could not be described (${AWS_CODE:-error}); cannot verify zero-blackout rollover" >&2
              exit 1
            fi
          done
        fi
        # R11-P2-3 / R12-P2-3: ALWAYS re-describe old STOPPED tasks with missing/empty stoppedAt once (even when
        # another task in the batch was STOPPING!) so every batch is validated for failures[] and unresolved tasks fail safe!
        if [ -n "$unresolved_stopped_arns" ]; then
          # shellcheck disable=SC2086
          set -- $unresolved_stopped_arns
          while [ "$#" -gt 0 ]; do
            _batch=("${@:1:100}")
            if [ "$#" -gt 100 ]; then shift 100; else shift "$#"; fi
            if call ecs describe-tasks --cluster vega-v2 --tasks "${_batch[@]}" --output json; then
              _retry_info=$(python3 -c '
import json, sys
from datetime import datetime
started_epoch = float(sys.argv[1])
new_td = sys.argv[2]
raw_in = sys.stdin.read()
data = json.loads(raw_in) if raw_in.strip() else {}
if data.get("failures"):
    sys.exit(2)
tasks = data.get("tasks") or []
stopping = not tasks
max_stopped = None
for t in tasks:
    td = t.get("taskDefinitionArn") or ""
    if td == new_td:
        continue
    last_status = str(t.get("lastStatus") or "").upper()
    if last_status and last_status != "STOPPED":
        stopping = True
        continue
    raw = t.get("stoppedAt")
    ts = None
    if isinstance(raw, (int, float)):
        ts = float(raw)
    elif isinstance(raw, str) and raw.strip():
        try:
            ts = float(raw)
        except ValueError:
            try:
                ts = datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
            except ValueError:
                ts = None
    if ts is None:
        stopping = True
    elif ts >= started_epoch:
        max_stopped = ts if max_stopped is None else max(max_stopped, ts)
print(1 if stopping else 0, "-" if max_stopped is None else max_stopped)
' "$stopped_window_floor" "$new_live_td" <<<"$AWS_OUT") || { echo "deploy: post-update unresolved stopped vega-v2-live describe-tasks returned failures; cannot verify zero-blackout rollover" >&2; exit 1; }
              read -r _r_stopping _r_max_stopped <<<"$_retry_info"
              if [ "$_r_stopping" = "1" ]; then
                live_stopping_old=true
              fi
              if [ "$_r_max_stopped" != "-" ] && [ -n "$_r_max_stopped" ]; then
                latest_old_stopped_at=$(python3 -c 'import sys; a, b = sys.argv[1], sys.argv[2]; print(b if not a else max(float(a), float(b)))' "$latest_old_stopped_at" "$_r_max_stopped")
              fi
            else
              echo "deploy: post-update unresolved stopped vega-v2-live tasks could not be described (${AWS_CODE:-error}); cannot verify zero-blackout rollover" >&2
              exit 1
            fi
          done
        fi
        if [ "$live_stopping_old" = true ]; then
          live_stopped_old=stopping
        elif [ -n "$latest_old_stopped_at" ]; then
          if [ "$new_live_td" = "$prev_live_td" ]; then
            # R11-P2-2: refresh RUNNING tasks AFTER Pass 1 (never reuse stale pre-Pass-1 RUNNING!) and require
            # startedAt > latest_old_stopped_at + 65 s (past old 60 s lease TTL) OR uptime >= 120 s to suppress Pass 2!
            post_running=
            if call ecs list-tasks --cluster vega-v2 --family vega-v2-live --desired-status RUNNING --query taskArns --output text; then
              [ "$AWS_OUT" != None ] && post_running=$AWS_OUT
            else
              echo "deploy: post-update running vega-v2-live tasks could not be listed (${AWS_CODE:-error}); cannot verify zero-blackout rollover" >&2
              exit 1
            fi
            post_cur_min_started=
            post_cur_max_started=
            if [ -n "$post_running" ]; then
              # shellcheck disable=SC2086
              set -- $post_running
              while [ "$#" -gt 0 ]; do
                _batch=("${@:1:100}")
                if [ "$#" -gt 100 ]; then shift 100; else shift "$#"; fi
                if call ecs describe-tasks --cluster vega-v2 --tasks "${_batch[@]}" --output json; then
                  _post_run_info=$(python3 -c '
import json, sys
from datetime import datetime
new_td = sys.argv[1]
raw_in = sys.stdin.read()
data = json.loads(raw_in) if raw_in.strip() else {}
if data.get("failures"):
    sys.exit(2)
min_s = None
max_s = None
for t in data.get("tasks") or []:
    td = t.get("taskDefinitionArn") or ""
    if td != new_td:
        continue
    last_status = str(t.get("lastStatus") or "").upper()
    if last_status and last_status != "RUNNING":
        continue
    raw = t.get("startedAt")
    ts = None
    if isinstance(raw, (int, float)):
        ts = float(raw)
    elif isinstance(raw, str) and raw.strip():
        try:
            ts = float(raw)
        except ValueError:
            try:
                ts = datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
            except ValueError:
                ts = None
    if ts is not None:
        min_s = ts if min_s is None else min(min_s, ts)
        max_s = ts if max_s is None else max(max_s, ts)
print("-" if min_s is None else min_s, "-" if max_s is None else max_s)
' "$new_live_td" <<<"$AWS_OUT") || { echo "deploy: post-update running vega-v2-live describe-tasks returned failures; cannot verify zero-blackout rollover" >&2; exit 1; }
                  read -r _p_min _p_max <<<"$_post_run_info"
                  if [ "$_p_min" != "-" ] && [ -n "$_p_min" ]; then
                    post_cur_min_started=$(python3 -c 'import sys; a, b = sys.argv[1], sys.argv[2]; print(b if not a else min(float(a), float(b)))' "$post_cur_min_started" "$_p_min")
                  fi
                  if [ "$_p_max" != "-" ] && [ -n "$_p_max" ]; then
                    post_cur_max_started=$(python3 -c 'import sys; a, b = sys.argv[1], sys.argv[2]; print(b if not a else max(float(a), float(b)))' "$post_cur_max_started" "$_p_max")
                  fi
                else
                  echo "deploy: post-update running vega-v2-live tasks could not be described (${AWS_CODE:-error}); cannot verify zero-blackout rollover" >&2
                  exit 1
                fi
              done
            fi
            if [ -n "$post_cur_min_started" ] && [ -n "$post_cur_max_started" ]; then
              post_now_epoch=$(date +%s)
              if ! python3 -c '
import sys
now_ep = float(sys.argv[1])
old_stopped = float(sys.argv[2])
cur_min = float(sys.argv[3])
cur_max = float(sys.argv[4])
sys.exit(0 if (cur_max > (old_stopped + 65.0) or (now_ep - cur_min) >= 120.0) else 1)
' "$post_now_epoch" "$latest_old_stopped_at" "$post_cur_min_started" "$post_cur_max_started"; then
                live_stopped_old="stopped:${latest_old_stopped_at}"
              fi
            else
              live_stopped_old="stopped:${latest_old_stopped_at}"
            fi
          else
            live_stopped_old="stopped:${latest_old_stopped_at}"
          fi
        fi
      fi
      if { [ "$new_live_td" != "$prev_live_td" ] && [ -n "$live_running" ]; } || [ -n "$live_stopped_old" ]; then
        rollover_at=$(python3 -c 'from datetime import datetime, timedelta, timezone; print((datetime.now(timezone.utc) + timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%S"))')
        echo "deploy: live task definition rolled over (${prev_live_td:-previous} -> $new_live_td) while active; scheduling zero-blackout handoff at ${rollover_at}Z"
        stack vega-v2-live live.yaml --capabilities CAPABILITY_IAM \
          --parameter-overrides ImageTag="$live_image" ReleaseKey="$live_key" ApiKeyExpires="$expires" \
          LiveProvider="${LIVE_PROVIDER:-}" LiveExposure="${LIVE_EXPOSURE:-off}" \
          LivePollInterval="${LIVE_POLL_INTERVAL:-10}" LiveMaxRpm="${LIVE_MAX_RPM:-50}" \
          LiveDailyBudget="${LIVE_DAILY_BUDGET:-4000}" LiveQuotaReserve="${LIVE_QUOTA_RESERVE:-3000}" \
          LiveStream="${LIVE_STREAM:-auto}" LiveRolloverAt="$rollover_at"
        post_pass2_td=$(live_output IngestorTaskDefinition) || { echo "deploy: vega-v2-live output IngestorTaskDefinition could not be read after Pass 2 rollover update" >&2; exit 1; }
        if [ -z "$post_pass2_td" ]; then
          echo "deploy: vega-v2-live output IngestorTaskDefinition is empty after Pass 2 rollover update" >&2
          exit 1
        fi
      fi
    fi
  fi
}
deploy_api_pkg_and_waf() {
  local out_dir=$1 zip local_key waf_mode waf_probes local_acl
  echo "== 7. Read API package"
  if zip=$(prebuilt_package api); then
    echo "read API package $(basename "$zip"): reused from CI artifact"
  else
    npm ci --ignore-scripts --prefix backend/api >/dev/null
    zip=$(python3 infra/aws/package_api.py "${RUNNER_TEMP:-$(mktemp -d)}/api-package" | tail -1)
  fi
  local_key="releases/v2-api/$(basename "$zip")"
  upload_release "$zip" "$local_key"
  # BEGIN VI-35 web ACL
  # The distribution's per-address limit (waf.yaml). A web ACL of CloudFront scope lives in
  # us-east-1 only. Its mode is kept unless WAF_MODE names one; the site's server key
  # (/vega/v2/edge-key) takes the site's own reads out of the counts.
  # Setting SSM /vega/v2/waf-deploy=off skips creating/attaching the Web ACL (WebAclArn="")
  # unless WAF_MODE or WAF_PROBES is passed explicitly.
  if [ "$(ssm_value /vega/v2/waf-deploy)" = off ] && [ -z "${WAF_MODE:-}" ] && [ -z "${WAF_PROBES:-}" ]; then
    echo "== 7b. Web ACL of the distribution: off (SSM /vega/v2/waf-deploy is off; skipped)"
    local_acl=""
  else
    echo "== 7b. Web ACL of the distribution (us-east-1, mode ${WAF_MODE:-kept}, probes ${WAF_PROBES:-kept})"
    waf_mode=(); [ -n "${WAF_MODE:-}" ] && waf_mode=(Mode="$WAF_MODE")
    waf_probes=(); [ -n "${WAF_PROBES:-}" ] && waf_probes=(ProbeRules="$WAF_PROBES")
    stack vega-v2-waf waf.yaml --region us-east-1 --parameter-overrides SiteKey="$edge" ${waf_mode[@]+"${waf_mode[@]}"} ${waf_probes[@]+"${waf_probes[@]}"}
    local_acl=$(aws cloudformation describe-stacks --region us-east-1 --stack-name vega-v2-waf \
      --query "Stacks[0].Outputs[?OutputKey=='WebAclArn'].OutputValue" --output text)
  fi
  # END VI-35 web ACL
  printf '%s' "$local_key" >"$out_dir/api_key"
  printf '%s' "$local_acl" >"$out_dir/web_acl"
}
if [ "$COMPONENTS" = all ] || [ "$COMPONENTS" = api ]; then
  if [ "$COMPONENTS" = api ]; then set_state deployed.api=dirty; else hold_state; fi
  edge=$(aws ssm get-parameter --name /vega/v2/edge-key --with-decryption --query Parameter.Value --output text)
  [ -n "${GITHUB_ACTIONS:-}" ] && echo "::add-mask::$edge"
  wave1_dir=$(mktemp -d)
  BG_TMPDIR=$wave1_dir
  if [ "$COMPONENTS" = all ]; then
    # Wave 1: live stack runs in parallel with read API packaging + WAF (independent stacks; hold_state done in parent).
    BG_PIDS=()
    (
      trap - EXIT INT TERM HUP
      deploy_live_stack
    ) >"$wave1_dir/live.out" 2>"$wave1_dir/live.err" &
    pid_live=$!
    BG_PIDS+=("$pid_live")
    (
      trap - EXIT INT TERM HUP
      deploy_api_pkg_and_waf "$wave1_dir"
    ) >"$wave1_dir/apiwaf.out" 2>"$wave1_dir/apiwaf.err" &
    pid_apiwaf=$!
    BG_PIDS+=("$pid_apiwaf")
    rc_live=0; wait "$pid_live" || rc_live=$?
    rc_apiwaf=0; wait "$pid_apiwaf" || rc_apiwaf=$?
    BG_PIDS=()
    [ -s "$wave1_dir/live.out" ] && cat "$wave1_dir/live.out"
    [ -s "$wave1_dir/live.err" ] && cat "$wave1_dir/live.err" >&2
    [ -s "$wave1_dir/apiwaf.out" ] && cat "$wave1_dir/apiwaf.out"
    [ -s "$wave1_dir/apiwaf.err" ] && cat "$wave1_dir/apiwaf.err" >&2
    if [ "$rc_live" != 0 ] || [ "$rc_apiwaf" != 0 ]; then rm -rf "$wave1_dir"; BG_TMPDIR=; exit 1; fi
  else
    deploy_api_pkg_and_waf "$wave1_dir"
  fi
  key=$(cat "$wave1_dir/api_key")
  web_acl=$(cat "$wave1_dir/web_acl")
  rm -rf "$wave1_dir"
  BG_TMPDIR=
  echo "== 8. Read API stack and distribution"
  hold_state
  url=$(aws ssm get-parameter --name /vega/v2/read-database-url --with-decryption --query Parameter.Value --output text)
  [ -n "${GITHUB_ACTIONS:-}" ] && echo "::add-mask::$url"
  ops=$(aws ssm get-parameter --name /vega/v2/ops-key --with-decryption --query Parameter.Value --output text)
  [ -n "${GITHUB_ACTIONS:-}" ] && echo "::add-mask::$ops"
  media=$(output vega-v2-api ApiOrigin)
  api() { stack vega-v2-api api.yaml --capabilities CAPABILITY_IAM --parameter-overrides ReleaseKey="$key" ReadDatabaseUrl="$url" OpsKey="$ops" MediaBaseUrl="$1" ReservedConcurrency="$API_COPIES" WebAclArn="$web_acl"; }
  if [ -n "$media" ] && [ "$media" != None ]; then api "$media/"; else
    api ""
    media=$(output vega-v2-api ApiOrigin)
    api "$media/"  # the distribution's domain is known now: serve the media map
  fi
  echo "read API: $media"
fi
deploy_edge_logs_stack() {
  # GH149: the distribution's access logs (standard logging v2), set up in us-east-1 where CloudFront's delivery lives: each
  # record holds the request's family (api.yaml EdgeFamily), its result, times and size, nothing naming a visitor or a path.
  echo "== 8b. Access logs of the distribution (us-east-1, vega-v2-api-access, 14 days)"
  stack vega-v2-edge-logs edge-logs.yaml --region us-east-1 --parameter-overrides DistributionId="$(output vega-v2-api DistributionId)"
}
if [ "$COMPONENTS" = api ]; then
  hold_state
  deploy_edge_logs_stack
fi
if [ "$COMPONENTS" = all ] && [ "${IMPORT_ARCHIVES:-false}" = true ] && [ -n "$ARCHIVES" ]; then
  echo "== 9. Historical archives (runs for a while; logs /ecs/vega-v2-worker, prefix archives)"
  hold_state
  run_task vega-v2-archives
fi
if [ "$COMPONENTS" = all ] || [ "$COMPONENTS" = alerts ]; then
if [ "$COMPONENTS" = alerts ]; then set_state deployed.alerts=dirty; fi
# --- Alerts (alerts.yaml here, alerts-edge.yaml in us-east-1; README, Alerts) ---
# After the read API stack: the edge stack names its distribution. The addresses are never
# in the repository: SSM /vega/v2/alert-email, set once by the account owner, one address
# or two separated by a comma (two people run the service). Without it the topics have no
# subscription and the deploy goes on.
hold_state
alert_emails=$(aws ssm get-parameter --name /vega/v2/alert-email --with-decryption --query Parameter.Value --output text 2>/dev/null || true)
[ "$alert_emails" = None ] && alert_emails=
alert_emails=${alert_emails//[[:space:]]/}
IFS=, read -r alert_email alert_email2 alert_more <<<"$alert_emails" || true
if [ -n "$alert_email" ]; then
  if [ -n "${GITHUB_ACTIONS:-}" ]; then
    echo "::add-mask::$alert_email"
    [ -n "$alert_email2" ] && echo "::add-mask::$alert_email2"
  fi
  [ -n "$alert_more" ] && echo "alerts: /vega/v2/alert-email holds more than two addresses: the first two are subscribed (README, Alerts)"
else
  alert_email2=
  echo "alerts: no SSM parameter /vega/v2/alert-email: the alarms notify a topic with no e-mail subscription (README, Alerts)"
fi
watch_worker=true; [ "$COUNT" = 0 ] && watch_worker=false
watch_backfill=true; [ "$BACKFILL" = 0 ] && watch_backfill=false
watch_live=false; [ -n "${LIVE_PROVIDER:-}" ] && watch_live=true
watch_panna_sync=false; [ "${PANNA_SCHEDULE:-DISABLED}" = ENABLED ] && watch_panna_sync=true
panna_sync_on=()
if [ -n "${PANNA_SCHEDULE_STATE:-}" ] || [ "${CUR_PANNA_SCHEDULE:-}" = ENABLED ] || [ "$watch_panna_sync" = true ]; then
  panna_sync_on=(WatchPannaSync="$watch_panna_sync")
fi
dist_id=$(output vega-v2-api DistributionId)
# Wave 2: deploy independent post-API stacks in parallel (edge-logs + alerts + alerts-edge; hold_state done in parent).
wave2_dir=$(mktemp -d)
BG_TMPDIR=$wave2_dir
BG_PIDS=()
pid_edge_logs=
if [ "${COMPONENTS:-}" = all ]; then
  (
    trap - EXIT INT TERM HUP
    deploy_edge_logs_stack
  ) >"$wave2_dir/edge-logs.out" 2>"$wave2_dir/edge-logs.err" &
  pid_edge_logs=$!
  BG_PIDS+=("$pid_edge_logs")
fi
(
  trap - EXIT INT TERM HUP
  echo "== 10. Alerts: topic vega-v2-alerts and its alarms (here and in us-east-1)"
stack vega-v2-alerts alerts.yaml --parameter-overrides AlertEmail="$alert_email" AlertEmail2="$alert_email2" WatchWorker="$watch_worker" WatchBackfill="$watch_backfill" WatchLive="$watch_live" \
  ${account_on[@]+"${account_on[@]}"} ${panna_on[@]+"${panna_on[@]}"} ${panna_sync_on[@]+"${panna_sync_on[@]}"}
) >"$wave2_dir/alerts.out" 2>"$wave2_dir/alerts.err" &
pid_alerts=$!
BG_PIDS+=("$pid_alerts")
(
  trap - EXIT INT TERM HUP
stack vega-v2-alerts-edge alerts-edge.yaml --region us-east-1 --parameter-overrides AlertEmail="$alert_email" AlertEmail2="$alert_email2" \
  DistributionId="$dist_id" ApiDomain="${media#https://}"
) >"$wave2_dir/alerts-edge.out" 2>"$wave2_dir/alerts-edge.err" &
pid_alerts_edge=$!
BG_PIDS+=("$pid_alerts_edge")
rc_edge_logs=0 rc_alerts=0 rc_alerts_edge=0
[ -n "$pid_edge_logs" ] && { wait "$pid_edge_logs" || rc_edge_logs=$?; }
wait "$pid_alerts" || rc_alerts=$?
wait "$pid_alerts_edge" || rc_alerts_edge=$?
BG_PIDS=()
for f in edge-logs alerts alerts-edge; do
  [ -s "$wave2_dir/$f.out" ] && cat "$wave2_dir/$f.out"
  [ -s "$wave2_dir/$f.err" ] && cat "$wave2_dir/$f.err" >&2
done
rm -rf "$wave2_dir"
BG_TMPDIR=
if [ "$rc_edge_logs" != 0 ] || [ "$rc_alerts" != 0 ] || [ "$rc_alerts_edge" != 0 ]; then exit 1; fi
# --- end of alerts ---
fi
if [ "$COMPONENTS" = alerts ]; then
  release_state --done deployed.alerts="$TAG"
  echo "done"
  exit 0
fi
# --- Account API (VI-38): last, so that its failure leaves everything else deployed. It imports
# the database's security group (step 1) and its store connects as the login the migrate task set
# (step 5). Secrets reach the stack as NoEcho parameters, as the read API's URL does (step 8).
if [ "$COMPONENTS" = all ] && [ "$ACCOUNT" = on ]; then
  echo "== 11. Account API: front and store (stack vega-v2-account)"
  hold_state
  if front_zip=$(prebuilt_package account-front) && store_zip=$(prebuilt_package account-store); then
    echo "account packages $(basename "$front_zip"), $(basename "$store_zip"): reused from CI artifact"
  else
    npm ci --ignore-scripts --prefix backend/account >/dev/null
    account_dir="${RUNNER_TEMP:-$(mktemp -d)}/account-package"
    front_zip=$(python3 infra/aws/package_api.py "$account_dir" account-front | tail -1)
    store_zip=$(python3 infra/aws/package_api.py "$account_dir" account-store | tail -1)
  fi
  front_key="releases/v2-account/$(basename "$front_zip")"
  store_key="releases/v2-account/$(basename "$store_zip")"
  upload_release "$front_zip" "$front_key"
  upload_release "$store_zip" "$store_key"
  account_url=$(aws ssm get-parameter --name /vega/v2/account-database-url --with-decryption --query Parameter.Value --output text)
  [ -n "${GITHUB_ACTIONS:-}" ] && echo "::add-mask::$account_url"
  pass_key=$(aws ssm get-parameter --name /vega/v2/pass-key/k1 --with-decryption --query Parameter.Value --output text)
  [ -n "${GITHUB_ACTIONS:-}" ] && echo "::add-mask::$pass_key"
  neon_key=$(ssm_value /vega/v2/neon-api-key decrypt)
  if [ -n "$neon_key" ]; then
    [ -n "${GITHUB_ACTIONS:-}" ] && echo "::add-mask::$neon_key"
  else
    echo "account: no SSM parameter /vega/v2/neon-api-key: DELETE /account answers 503 DELETION_UNAVAILABLE and erases nothing"
  fi
  # One pass key today (k1); a rotation adds k2 to PassKeys and later moves PassKeyCurrent.
  stack vega-v2-account account.yaml --capabilities CAPABILITY_IAM --parameter-overrides FrontReleaseKey="$front_key" StoreReleaseKey="$store_key" \
    AccountDatabaseUrl="$account_url" NeonAuthUrl="$(ssm_value /vega/v2/neon-auth-url)" SiteOrigins="$(ssm_value /vega/v2/site-origins)" \
    PassKeys="k1:$pass_key" PassKeyCurrent=k1 NeonApiKey="$neon_key" NeonProjectId="$(ssm_value /vega/v2/neon-project-id)" \
    NeonBranchId="$(ssm_value /vega/v2/neon-branch-id)"
  echo "account API: $(output vega-v2-account FrontUrl)"
fi
# --- end of the account API ---
# The deployment as served (FAILURE_MODES_OPTIMISATIONS.md, GH202 / GH257 / GH220.3 / DEP-W2-3): run all three
# read-only verification probes (11b verify-deploy, 11c smoke-public-reads, 12 smoke-favourites) concurrently,
# replay their logs in deterministic 11b -> 11c -> 12 order, and report all failures before exiting without "done".
# Tracked in BG_PIDS/BG_TMPDIR so stop_bg_jobs() drains them before lock release on SIGTERM/SIGHUP.
release=${key#releases/v2-api/}; release=${release%.zip}
services_arg=
if [ "$COMPONENTS" != api ]; then
  services_arg="vega-v2-worker=$COUNT@$(output vega-v2-worker WorkerTaskDefinition),vega-v2-backfill=$BACKFILL@$(output vega-v2-worker BackfillTaskDefinition)"
fi
smoke_dir=$(mktemp -d)
BG_TMPDIR=$smoke_dir
BG_PIDS=()
(
  trap - EXIT INT TERM HUP
  if [ "$COMPONENTS" = api ]; then
    node infra/aws/verify-deploy.mjs "$media" --release "$release"
  else
    node infra/aws/verify-deploy.mjs "$media" --release "$release" --services "$services_arg"
  fi
) >"$smoke_dir/11b.out" 2>"$smoke_dir/11b.err" &
pid_11b=$!
BG_PIDS+=("$pid_11b")
(
  trap - EXIT INT TERM HUP
  node infra/aws/smoke-public-reads.mjs --release "$release" ${public_read_flags[@]+"${public_read_flags[@]}"}
) >"$smoke_dir/11c.out" 2>"$smoke_dir/11c.err" &
pid_11c=$!
BG_PIDS+=("$pid_11c")
(
  trap - EXIT INT TERM HUP
  node infra/aws/smoke-favourites.mjs "$media" ${SMOKE_TEAM:+--team "$SMOKE_TEAM"} ${SMOKE_PLAYER:+--player "$SMOKE_PLAYER"}
) >"$smoke_dir/12.out" 2>"$smoke_dir/12.err" &
pid_12=$!
BG_PIDS+=("$pid_12")
rc_11b=0; wait "$pid_11b" || rc_11b=$?
rc_11c=0; wait "$pid_11c" || rc_11c=$?
rc_12=0; wait "$pid_12" || rc_12=$?
BG_PIDS=()
if [ "$COMPONENTS" = api ]; then
  echo "== 11b. The deployment as served: the read API's release and /api/health"
else
  echo "== 11b. The deployment as served: the read API's release, /api/health, the worker and the backfill"
fi
[ -s "$smoke_dir/11b.out" ] && cat "$smoke_dir/11b.out"
[ -s "$smoke_dir/11b.err" ] && cat "$smoke_dir/11b.err" >&2
echo "== 11c. Public reads of the deployed Lambda (without CloudFront)"
[ -s "$smoke_dir/11c.out" ] && cat "$smoke_dir/11c.out"
[ -s "$smoke_dir/11c.err" ] && cat "$smoke_dir/11c.err" >&2
echo "== 12. The home's personal read (a club, a player, both)"
[ -s "$smoke_dir/12.out" ] && cat "$smoke_dir/12.out"
[ -s "$smoke_dir/12.err" ] && cat "$smoke_dir/12.err" >&2
rm -rf "$smoke_dir"
BG_TMPDIR=
failed_checks=
[ "$rc_11b" != 0 ] && failed_checks=11b
[ "$rc_11c" != 0 ] && failed_checks="${failed_checks:+$failed_checks and }11c"
[ -z "$failed_checks" ] || echo "deploy: FAILED the checks of step $failed_checks above: everything is deployed; the run ends without done" >&2
if [ -n "$failed_checks" ] || [ "$rc_12" != 0 ]; then exit 1; fi
if [ "$COMPONENTS" = api ]; then
  release_state --done deployed.api="$TAG"
else
  sql_sha=$(python3 infra/aws/deploy_components.py sql-digest)
  live_sha=$(python3 infra/aws/deploy_components.py live-digest \
    --live-provider "${LIVE_PROVIDER:-}" --live-exposure "${LIVE_EXPOSURE:-}" \
    --live-poll-interval "${LIVE_POLL_INTERVAL:-}" --live-max-rpm "${LIVE_MAX_RPM:-}" \
    --live-daily-budget "${LIVE_DAILY_BUDGET:-}" --live-quota-reserve "${LIVE_QUOTA_RESERVE:-}" \
    --live-stream "${LIVE_STREAM:-}")
  release_state --done deployed.all="$TAG" deployed.api="$TAG" deployed.worker="$TAG" deployed.alerts="$TAG" deployed.sql_sha="$sql_sha" deployed.logins_sha="$LOGINS_SHA" deployed.live_sha="$live_sha"
fi
echo "done"
