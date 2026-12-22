#!/bin/sh
# Refresh the usage readings, one reader per account, all at once.
#
#   usage-refresh.sh [--force] [--only ROLE ...] [--if-claude-running]
#
#   --force               read even when the cached figure is still fresh
#   --only ROLE ...       only these roles: primary secondary codex codex2 codex3 grok cursor
#                         antigravity (every Antigravity account), models (every model list)
#   --if-claude-running   do nothing unless Claude is actually in use, which is
#                         what the launchd timer passes
#
# Each reader writes its own cache and its own one-line status file. This script
# owns four things only: the runtime mirror the scheduled agent runs from, the
# lock, which roles are due, and catching a reader that died without saying why.
# Which roles are due comes from swlib, so the staleness rule lives in one place.
set -u
umask 077

SW_HOME="${SW_HOME:-$HOME/.second-wind}"
CFG="$SW_HOME/config.json"
# shellcheck disable=SC1007  # CDPATH= is deliberate: cd must not consult it
HERE=$(CDPATH= cd "$(dirname "$0")" 2>/dev/null && pwd)
LOCK="$SW_HOME/.refresh.lock"

force=false
if_running=false
only=""
while [ $# -gt 0 ]; do
  case "$1" in
    --force) force=true ;;
    --if-claude-running) if_running=true ;;
    --only)
      shift
      while [ $# -gt 0 ]; do
        case "$1" in --*) break ;; esac
        only="$only $1"
        shift
      done
      continue ;;
    -h|--help) sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) printf 'usage-refresh.sh: unknown option %s\n' "$1" >&2; exit 2 ;;
  esac
  shift
done

[ -f "$CFG" ] || exit 0

# The scheduled agent runs the copy in $SW_HOME/runtime, because a LaunchAgent
# has no permission to read ~/Documents and dies on the skill folder itself.
# Every other caller runs the skill copy and refreshes that mirror here. Nothing
# below reads the skill directory: every path resolves against $HERE, so the
# mirrored copy never reaches back into a folder it cannot open.
# shellcheck disable=SC1007
RUNTIME=$(CDPATH= cd "$SW_HOME/runtime" 2>/dev/null && pwd)
if [ "$HERE" != "$RUNTIME" ]; then
  python3 "$HERE/swlib.py" --sync-runtime "$(dirname "$HERE")" >/dev/null 2>&1 || true
fi

if [ "$if_running" = true ]; then
  pgrep -x claude >/dev/null 2>&1 || pgrep -x Claude >/dev/null 2>&1 || exit 0
  # launchd runs an overdue timer in a dark wake: the Mac is asleep, wakes for
  # seconds of maintenance with no display and often no network, and sleeps
  # again. Nobody is using Claude then, and every reader that asks a server
  # fails. A dark wake is a wake without graphics. A state that cannot be
  # read does not stop the refresh.
  caps=$(pmset -g systemstate 2>/dev/null | sed -n 's/^Current System Capabilities are: *//p')
  case "$caps" in
    ""|*Graphics*) ;;
    *) exit 0 ;;
  esac
fi

mkdir -p "$SW_HOME" || exit 1
if ! mkdir "$LOCK" 2>/dev/null; then
  # A lock older than three minutes belonged to a run that will never finish.
  [ -n "$(find "$LOCK" -prune -mmin +3 -print 2>/dev/null)" ] || exit 0
  rmdir "$LOCK" 2>/dev/null
  mkdir "$LOCK" 2>/dev/null || exit 0
fi
trap 'rmdir "$LOCK" 2>/dev/null || true; exit 130' INT TERM
trap 'rmdir "$LOCK" 2>/dev/null || true' 0

# Same temp file and rename the Python side uses, so a hook reading a status
# never sees half a line.
status() {
  tmp="$SW_HOME/.status-$1.$$"
  printf '%s\n' "$2" > "$tmp" && mv "$tmp" "$SW_HOME/refresh-status-$1.txt"
}

# One call into swlib settles all three questions: where to run, which roles
# are enabled, readable and due, and whether the model picker is wanted. The
# staleness rule stays in swlib.freshness and is not reimplemented here.
plan=$(SW_HOME="$SW_HOME" SW_FORCE="$force" SW_ONLY="$only" python3 - "$HERE" <<'PY'
import os, sys
sys.path.insert(0, sys.argv[1])
import swlib
cfg = swlib.load_config()
refresh = cfg.get("refresh") or {}
force = os.environ.get("SW_FORCE") == "true"
only = os.environ.get("SW_ONLY", "").split()
named = swlib.named_readers(cfg)
print("workdir %s" % swlib.expand(refresh.get("workdir") or refresh.get("working_dir")
                                  or (swlib.sw_home() if named and not swlib.enabled_roles(cfg) else "")))
if named and force and not only:
    print("named yes")
print("picker %s" % ("on" if refresh.get("model_picker") is True else "off"))
for role in swlib.enabled_roles(cfg):
    if only and role not in only:
        continue
    if not swlib.reading_enabled(role, cfg):
        continue
    # Not twice in five minutes unless forced. Every session start asks for
    # a refresh of whatever is not fresh, and an account whose reads are
    # failing is never fresh: retried at each one, a rate limit never lifts.
    if force or (swlib.freshness(role, cfg=cfg) != "fresh"
                 and not swlib.recently_read(role)):
        print("role %s" % role)
PY
)
workdir=$(printf '%s\n' "$plan" | sed -n 's/^workdir //p')
picker=$(printf '%s\n' "$plan" | sed -n 's/^picker //p')
due=$(printf '%s\n' "$plan" | sed -n 's/^role //p')

if [ -z "$workdir" ] || [ ! -d "$workdir" ]; then
  for role in primary secondary codex codex2 codex3 grok cursor; do
    status "$role" "FAILED: no readers' working directory exists. Rerun setup.py --write."
  done
  exit 1
fi
cd "$workdir" 2>/dev/null || exit 1

# A reader writes its own status file and prints the same line. This catches
# the one case it cannot: a crash before it got that far. Comparing file times
# would not do, because a status written in the same second as the marker is
# not newer than it.
run_reader() {
  role=$1
  shift
  out="$SW_HOME/.refresh-$role.out"
  err="$SW_HOME/.refresh-$role.err"
  if ! python3 "$@" >"$out" 2>"$err"; then
    case "$(sed -n '1p' "$out" 2>/dev/null)" in
      OK*|FAILED:*|"LOGIN EXPIRED:"*|"NO CLI SIGN-IN:"*|"TRUST PROMPT:"*|"PARSER MISMATCH:"*) ;;
      *)
        # The last line, not the first: a Python crash opens with "Traceback
        # (most recent call last):" and names the fault at the end.
        detail=$(grep -v '^[[:space:]]*$' "$err" 2>/dev/null | tail -n 1)
        status "$role" "FAILED: ${detail:-the usage reader stopped without saying why.}" ;;
    esac
  fi
  rm -f "$out" "$err"
}

start() {
  role=$1; binary=$2; shift 2
  if ! command -v "$binary" >/dev/null 2>&1; then
    status "$role" "FAILED: $binary is not on PATH."
    return
  fi
  (run_reader "$role" "$@" --cwd "$workdir" || true) &
  pids="$pids $!"
}

pids=""
# Explicit panel refresh only. Adding a sign-in alone must not schedule
# background usage reads for it. The periodic mirror has no CLI entry point.
if [ -f "$HERE/second_wind.py" ] && printf '%s\n' "$plan" | grep -q '^named yes$'; then
  (python3 "$HERE/second_wind.py" usage --named --refresh >/dev/null 2>&1 || true) &
  pids="$pids $!"
fi
for role in $due; do
  case "$role" in
    primary|secondary)
      start "$role" claude "$HERE/claude-usage.py" --role "$role" ;;
    codex|codex2|codex3)
      start "$role" codex "$HERE/codex-status.py" --role "$role" ;;
    grok)   start grok grok "$HERE/grok-usage.py" ;;
    cursor) start cursor cursor-agent "$HERE/cursor-usage.py" ;;
  esac
done
# Antigravity accounts are named accounts, not roles. Their reader asks agy's
# own /usage and costs no tokens, but every run starts agy's server and its
# background updater, so the timer keeps a reading younger than an hour. The
# runner refreshes the account it just used, so a fresh figure follows a job.
case " $only " in
  "  "|*" antigravity "*)
    older=60
    [ "$force" = true ] && older=0
    (python3 "$HERE/antigravity-usage.py" --if-older "$older" --cwd "$workdir" >/dev/null 2>&1 || true) &
    pids="$pids $!" ;;
esac
# Each account's model list: the Codex ones are files the client keeps, the
# others are a list command. Claude prompts require explicit opt-in.
# models.py skips any list read within its own interval.
case " $only " in
  "  "|*" models "*)
    (python3 "$HERE/models.py" --refresh --cwd "$workdir" >/dev/null 2>&1 || true) &
    pids="$pids $!" ;;
esac
for pid in $pids; do wait "$pid" || true; done
# The status files are overwritten every run and the diary keeps only the kind,
# so the reason for every failure is kept here, or an outage cannot be
# explained after it ends.
flog="$SW_HOME/log/refresh-failures.log"
mkdir -p "$SW_HOME/log" 2>/dev/null
stamp=$(date -u +%Y-%m-%dT%H:%M:%SZ)
for role in $due; do
  line=$(sed -n '1p' "$SW_HOME/refresh-status-$role.txt" 2>/dev/null)
  case "$line" in
    OK*) ;;
    *) printf '%s %s %s\n' "$stamp" "$role" "$line" | cut -c1-600 >> "$flog" ;;
  esac
done
if [ -f "$flog" ] && [ "$(wc -l < "$flog")" -gt 4000 ]; then
  tail -n 2000 "$flog" > "$flog.tmp" && mv "$flog.tmp" "$flog"
fi
# A plan that changed under the same sign-in is accepted here, once the
# readers have said what they saw, so the next job is not refused for it.
if [ -n "$due" ]; then
  python3 "$HERE/swlib.py" --settle-plans >/dev/null 2>&1 || true
fi
# The diary, when it is on: which kind of status each reader ended in this run.
if [ -n "$due" ]; then
  python3 "$HERE/swlib.py" --field-note-refresh >/dev/null 2>&1 || true
fi

# The model picker describes the readings, so it runs after them.
if [ "$picker" = on ]; then
  python3 "$HERE/model-picker.py" >/dev/null 2>&1 || true
fi
exit 0
