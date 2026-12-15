#!/bin/sh
# Runs a Python script of the Claude Code hooks with the first Python 3.9+
# interpreter available: python3, python or the Windows "py" launcher.
# It discards fake aliases (e.g. the Microsoft Store one on Windows) by trying them.
# If Python is missing, the hook is skipped without blocking Claude.
script="$1"
shift

for py in python3 python; do
  if command -v "$py" >/dev/null 2>&1 &&
     "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' </dev/null >/dev/null 2>&1; then
    exec "$py" "$script" "$@"
  fi
done

if command -v py >/dev/null 2>&1 &&
   py -3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' </dev/null >/dev/null 2>&1; then
  exec py -3 "$script" "$@"
fi

echo "Claude Code hook skipped: Python 3.9 or later is needed (https://www.python.org/downloads/)." >&2
exit 0
