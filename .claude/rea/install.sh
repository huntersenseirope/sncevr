#!/usr/bin/env bash
# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
# Installs what REA needs to analyse APKs, on Linux and macOS (including Claude Code cloud
# sessions). All free, no administrator:
#   - JADX headless MCP 0.7.1 (JAR, SHA-256 checked): manifest, classes, decompilation
#   - Apktool 3.0.2 (JAR, SHA-256 checked) and its launcher: resources and strings
#   - REA 6.10.1 in the npx cache, so the MCP server starts at once
# Folder: ${REA_TOOLS_DIR:-~/.cache/rea-tools}, shared by all the repos on the machine.
# Needs Java 17+ (JADX and Apktool) and Node ^22.23.4 / ^24.22.1 / >=26.12.1 (REA).
#
# The flags are called by name from other files (session_start.sh, CLAUDE.md, the rea skill): change them together.
#
#   bash .claude/rea/install.sh               installs and waits (about 30 s the first time)
#   bash .claude/rea/install.sh --background  starts in the background (the SessionStart hook does it)
#   bash .claude/rea/install.sh --wait        waits for the background installation and says how it went
#   bash .claude/rea/install.sh --status      prints the state without doing anything
set -u

REA_VERSION=6.10.1
JADX_URL=https://github.com/1013503897/jadx-headless-mcp/releases/download/v0.7.1/jadx-headless-mcp-0.7.1-all.jar
JADX_JAR=jadx-headless-mcp-0.7.1-all.jar
JADX_SHA=6e5eacf500b64292bfb73c49797c1958f6ee44646e43e868039ae7feb573ff75
APKTOOL_URL=https://github.com/iBotPeaches/Apktool/releases/download/v3.0.2/apktool_3.0.2.jar
APKTOOL_SHA=eee4669a704a14e0623407e6701b0b91887e61e1e4049cb7a82833e14ae8b5fd

DIR="${REA_TOOLS_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/rea-tools}"
STATE="$DIR/.install-state"
PIDFILE="$DIR/.install-pid"
LOGFILE="$DIR/install.log"
SELF="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
mkdir -p "$DIR"

sha() { if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }
state() { cat "$STATE" 2>/dev/null || echo "absent"; }
running_now() { grep -q '^running_now' "$STATE" 2>/dev/null && kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null; }
ready() { grep -q '^ready' "$STATE" 2>/dev/null && [ -f "$DIR/$JADX_JAR" ] && [ -x "$DIR/apktool" ] && [ -x "$DIR/bin/rea" ]; }

case "${1:-}" in
  --status)
    echo "REA: $(state) ($DIR)"; exit 0 ;;
  --background)
    if ready; then echo "REA: already ready ($DIR)"; exit 0; fi
    if running_now; then echo "REA: installation already running"; exit 0; fi
    echo "running_now $(date -u +%FT%TZ)" > "$STATE"
    if command -v setsid >/dev/null 2>&1; then
      setsid nohup bash "$SELF" > "$LOGFILE" 2>&1 < /dev/null &
    else
      nohup bash "$SELF" > "$LOGFILE" 2>&1 < /dev/null &
    fi
    echo $! > "$PIDFILE"
    echo "REA: installation started in the background (log: $LOGFILE)"
    exit 0 ;;
  --wait)
    for _ in $(seq 1 300); do running_now || break; sleep 1; done
    if ready; then echo "REA: ready ($DIR)"; exit 0; fi
    if running_now; then echo "REA: installation still running after 5 minutes, log: $LOGFILE"; exit 1; fi
    if grep -q '^failed' "$STATE" 2>/dev/null; then
      echo "REA: $(state). Log: $LOGFILE"; tail -n 15 "$LOGFILE" 2>/dev/null; exit 1
    fi
    echo "REA: not installed, installing it now"
    exec bash "$SELF" ;;
  "" ) ;;
  *) echo "unknown option: $1 (use --background, --wait or --status)"; exit 2 ;;
esac

# The real installation (in the foreground, or launched by --background).
echo "running_now $(date -u +%FT%TZ)" > "$STATE"
echo $$ > "$PIDFILE"
fail() { echo "failed $(date -u +%FT%TZ): $1" > "$STATE"; echo "ERROR: $1"; exit 1; }

download() { # URL FILE SHA
  local url=$1 dest=$2 want=$3 tmp
  if [ -f "$dest" ] && [ "$(sha "$dest")" = "$want" ]; then echo "  already present: $(basename "$dest")"; return 0; fi
  tmp="$dest.part"
  curl -fsSL --retry 3 --retry-delay 2 -o "$tmp" "$url" || { rm -f "$tmp"; return 1; }
  local got; got=$(sha "$tmp")
  if [ "$got" != "$want" ]; then rm -f "$tmp"; echo "  SHA-256 mismatch for $(basename "$dest"): $got"; return 1; fi
  mv "$tmp" "$dest"
  echo "  downloaded: $(basename "$dest")"
}

echo "== Java"
if command -v java >/dev/null 2>&1; then
  java -version 2>&1 | grep -v '^Picked up' | head -1
else
  echo "  Java not found: JADX and Apktool will not start. Install a JDK 17+ (e.g. Temurin)."
fi

echo "== JADX headless 0.7.1"
download "$JADX_URL" "$DIR/$JADX_JAR" "$JADX_SHA" || fail "JADX download failed (needs github.com)"

echo "== Apktool 3.0.2"
download "$APKTOOL_URL" "$DIR/apktool.jar" "$APKTOOL_SHA" || fail "Apktool download failed (needs github.com)"
cat > "$DIR/apktool" <<'SH'
#!/bin/sh
exec java -jar "$(dirname "$0")/apktool.jar" "$@"
SH
chmod +x "$DIR/apktool"

# `rea` command with a pinned version and the tools already set, for the repos' scripts that
# call `rea` from the PATH (the SessionStart hook puts $DIR/bin in the session's PATH).
mkdir -p "$DIR/bin"
cat > "$DIR/bin/rea" <<SH
#!/bin/sh
D="\$(cd "\$(dirname "\$0")/.." && pwd)"
: "\${REA_JADX_MCP_JAR:=\$D/$JADX_JAR}"
: "\${REA_APKTOOL_COMMAND:=\$D/apktool}"
: "\${REA_MCP_TOOL_FAMILIES:=android,apktool,artifact,adb,flutter}"
export REA_JADX_MCP_JAR REA_APKTOOL_COMMAND REA_MCP_TOOL_FAMILIES
exec npx -y rea-agents@$REA_VERSION "\$@"
SH
chmod +x "$DIR/bin/rea"

echo "== REA $REA_VERSION (npx cache)"
if command -v npx >/dev/null 2>&1; then
  npx -y "rea-agents@$REA_VERSION" --version || echo "  npx could not download REA: it will try again when the MCP server starts"
else
  echo "  npx not found: Node.js is needed"
fi

echo "ready $(date -u +%FT%TZ)" > "$STATE"
echo "REA: ready in $DIR"
