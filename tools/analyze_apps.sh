#!/usr/bin/env bash
# tools/analyze_apps.sh — sheets of the reference apps with REA.
#
# Run it on your computer, with the phone connected over USB (USB debugging on)
# and the apps already installed from the Play Store:
#
#   bash tools/analyze_apps.sh                 # all four apps
#   bash tools/analyze_apps.sh tradingview     # just one
#   APK_DIR=~/apk bash tools/analyze_apps.sh   # folder for APKs and results (default ~/qts-apk)
#   SKIP_PULL=1 bash tools/analyze_apps.sh     # APKs already in $APK_DIR/<app>/base.apk
#
# For each app: copies the APK from the phone (REA pull-adb-package), reads the manifest and
# classes (JADX), strings (Apktool), signature and Flutter engine, looks for the chart
# and notification libraries, then writes docs/analyzed-apps/<app>.md with
# tools/app_report.py. APKs and results stay in $APK_DIR, outside the repo:
# they belong to third parties. The sheets must be reread before the commit.
#
# Requirements (free): Node.js, REA (npm i -g rea-agents), adb (Android platform-tools),
# a JDK, the jadx-headless-mcp 0.7.1 JAR in REA_JADX_MCP_JAR and Apktool >= 3.0.2 in
# REA_APKTOOL_COMMAND (or in the PATH). `rea inspect-adb-client` and `rea inspect-apktool-client`
# tell whether they are ready. Allowed use: reading declarations and libraries to understand
# features and interoperability, no code copied (REA's DISCLAIMER).

set -euo pipefail
cd "$(dirname "$0")/.."

APK_DIR="${APK_DIR:-$HOME/qts-apk}"
DOCS_DIR="docs/analyzed-apps"
REA="${REA:-rea}"

# slug|name|package (package names on the Play Store)
APPS=(
  "tradingview|TradingView|com.tradingview.tradingviewapp"
  "bts-backtest-strategy|BTS – Backtest Strategy|com.backtest"
  "tradetracer|TradeTracer|ai.tradetracer.app"
  "replay-trader|Replay Trader|nl.buqe.chartreplay"
)
# Classes searched for the libraries.
CLASS_QUERIES=(charting lightweight highcharts anychart vico WebView FirebaseMessagingService onesignal)

fail() { echo "✗ $*" >&2; exit 1; }
command -v "$REA" >/dev/null || fail "REA not found: npm i -g rea-agents"
command -v python >/dev/null || fail "python not found"
REA_VERSION="$("$REA" --version 2>/dev/null | head -1)"

case "$APK_DIR" in "$PWD"|"$PWD"/*) fail "APK_DIR is inside the repo: third-party APKs must stay outside" ;; esac
mkdir -p "$APK_DIR" "$DOCS_DIR"

DEVICE=""
if [[ "${SKIP_PULL:-0}" != 1 ]]; then
  "$REA" inspect-adb-client --json >/dev/null || fail "adb not ready: install platform-tools or set REA_ADB_PATH"
  DEVICE="$("$REA" list-adb-devices --json | python -c '
import json, sys
def walk(o):
    if isinstance(o, dict):
        if o.get("state") == "device" and o.get("serial"):
            yield o["serial"]
        for v in o.values():
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)
print(next(walk(json.load(sys.stdin)), ""))')"
  [[ -n "$DEVICE" ]] || fail "no phone ready: connect it, turn on USB debugging and accept the fingerprint on the phone"
  echo "Phone: $DEVICE"
fi

for entry in "${APPS[@]}"; do
  IFS="|" read -r slug name pkg <<<"$entry"
  if [[ $# -gt 0 ]] && [[ " $* " != *" $slug "* ]]; then continue; fi
  out="$APK_DIR/$slug"
  ev="$out/evidence"
  mkdir -p "$ev"
  echo "── $name ($pkg)"

  if [[ "${SKIP_PULL:-0}" != 1 ]]; then
    "$REA" pull-adb-package "$DEVICE" "$pkg" --output-directory "$out" --json >"$ev/pull.json" \
      || { echo "! $name: APK not copied (is the app installed?), see $ev/pull.json"; continue; }
  fi
  apk="$(find "$out" -name base.apk -print -quit)"
  [[ -n "$apk" ]] || apk="$(find "$out" -name '*.apk' -print -quit)"
  [[ -n "$apk" ]] || { echo "! $name: no APK in $out"; continue; }

  # Every step is optional: if a tool is missing the sheet says so, the other parts stay.
  run() { local file="$1"; shift; "$REA" "$@" --json >"$ev/$file" 2>"$ev/${file%.json}.err" || echo "  ! $1 failed (see $ev/${file%.json}.err)"; }
  run package.json   inspect-android-package "$apk" --detail summary --evidence_output "$ev/package-complete.json"
  run resources.json decode-android-resources "$apk" --string-tables-only
  run signature.json inspect-apk-signature "$apk"
  run flutter.json   identify-flutter-build "$apk"
  for q in "${CLASS_QUERIES[@]}"; do
    run "classes-$q.json" search-android-classes "$apk" "$q"
  done

  python tools/app_report.py --app "$name" --package "$pkg" --evidence "$ev" \
    --out "$DOCS_DIR/$slug.md" --rea-version "$REA_VERSION"
done

echo "Done. Reread the sheets in $DOCS_DIR before the commit; the APKs stay in $APK_DIR."
