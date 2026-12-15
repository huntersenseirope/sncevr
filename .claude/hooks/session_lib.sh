# shellcheck shell=bash
# Common functions for session_start.sh (Claude Code SessionStart hook).
# Designed for cloud sessions: every session starts from a fresh copy of the
# repo, so dependencies must be installed at every start. Installations
# are skipped if already done on this machine (state in .claude/hooks/.state/).

ROOT="${CLAUDE_PROJECT_DIR:-$(pwd)}"
STATE="$ROOT/.claude/hooks/.state"
mkdir -p "$STATE"
LOG="$STATE/session-setup.log"
NOTES_FILE="$STATE/notes.txt"
: > "$NOTES_FILE"
echo "=== session start $(date -u +%FT%TZ)" >> "$LOG"

# Only in cloud sessions (CLAUDE_CODE_REMOTE=true); CLAUDE_SETUP_FORCE=1 to force it elsewhere.
in_cloud() { [ "${CLAUDE_CODE_REMOTE:-}" = "true" ] || [ "${CLAUDE_SETUP_FORCE:-}" = "1" ]; }

note() { echo "- $1" >> "$NOTES_FILE"; echo "[$(date +%T)] $1" >> "$LOG"; }

# Variable available to all later commands of the session (CLAUDE_ENV_FILE).
export_env() {
  [ -n "${CLAUDE_ENV_FILE:-}" ] && echo "export $1" >> "$CLAUDE_ENV_FILE"
  eval "export $1"
}

# install_once NAME "FILE..." COMMAND...: runs COMMAND only if the FILEs changed
# since the last successful installation on this machine.
install_once() {
  local name=$1 files=$2; shift 2
  local stamp="$STATE/$name.sha256"
  if (cd "$ROOT" && sha256sum --check --status "$stamp") 2>/dev/null; then
    note "$name: already ready"
    return 0
  fi
  rm -f "$stamp"
  if (cd "$ROOT" && "$@") >> "$LOG" 2>&1; then
    # shellcheck disable=SC2086
    (cd "$ROOT" && sha256sum $files > "$stamp") 2>/dev/null || rm -f "$stamp"
    note "$name: installed"
  else
    note "$name: installation FAILED, details in .claude/hooks/.state/session-setup.log"
  fi
}

# background NAME SCRIPT [ARG...]: starts a long installation without blocking the session.
# State in .claude/hooks/.state/NAME.status (running/ready/failed), log in NAME.log.
background() {
  local name=$1; shift
  local status="$STATE/$name.status" pidfile="$STATE/$name.pid"
  if grep -q '^ready' "$status" 2>/dev/null; then
    note "$name: already ready"
    return 0
  fi
  if grep -q '^running' "$status" 2>/dev/null && kill -0 "$(cat "$pidfile" 2>/dev/null)" 2>/dev/null; then
    note "$name: installation still running in the background"
    return 0
  fi
  echo running > "$status"
  STATUS_FILE="$status" setsid nohup bash "$@" > "$STATE/$name.log" 2>&1 < /dev/null &
  echo $! > "$pidfile"
  note "$name: installation started in the background (a few minutes). Before using it run: bash .claude/hooks/wait_setup.sh $name"
}

# finish [reload]: message for Claude and, with "reload", a new search for the skills.
finish() {
  local reload=${1:-}
  NOTES_FILE="$NOTES_FILE" RELOAD="$reload" python3 - <<'PY' || { cat "$NOTES_FILE"; }
import json, os
notes = open(os.environ["NOTES_FILE"], encoding="utf-8").read().strip()
out = {"hookSpecificOutput": {"hookEventName": "SessionStart",
       "additionalContext": "Automatic preparation of the environment (.claude/hooks/session_start.sh):\n" + notes}}
if os.environ.get("RELOAD") == "reload":
    out["hookSpecificOutput"]["reloadSkills"] = True
print(json.dumps(out, ensure_ascii=False))
PY
  exit 0
}
