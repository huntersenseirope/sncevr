#!/usr/bin/env bash
# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
# SessionStart hook: prepares the environment at every start of a cloud Claude Code session.
# Outside the cloud it does nothing (see in_cloud in session_lib.sh).
source "${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/session_lib.sh"
in_cloud || exit 0
cd "$ROOT" || exit 0

install_once python-deps "requirements.txt requirements-dev.txt" python3 -m pip install -q -r requirements-dev.txt
note "Standard verification: python -m pytest -q"
# REA (APK analysis from the chat): JADX, Apktool and REA in ~/.cache/rea-tools, in the background.
note "$(bash "$ROOT/.claude/rea/install.sh" --background 2>&1 | tail -n 1). Before analysing APKs: bash .claude/rea/install.sh --wait (skill rea)"
REA_DIR="${REA_TOOLS_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/rea-tools}"
export_env "PATH=\"$REA_DIR/bin:\$PATH\""
export_env "REA_JADX_MCP_JAR=\"$REA_DIR/jadx-headless-mcp-0.7.1-all.jar\""
export_env "REA_APKTOOL_COMMAND=\"$REA_DIR/apktool\""
finish
