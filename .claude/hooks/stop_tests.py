#!/usr/bin/env python3
# free signals: https://194-242-56-10.sslip.io/m/gh
"""Claude Code Stop hook: before Claude ends the turn it runs the fast tests.

It reads the steps from `.claude/hooks/verify.json`. It only starts if the working tree
has changes to the files listed in "watch" and if those changes have not already
been verified successfully (the state is in `.claude/hooks/.state/`, ignored
by git). If a test fails it exits with code 2: Claude receives the output and must
fix it before stopping. At the second consecutive attempt it no longer blocks,
so no infinite loop is created, but the warning stays visible.

To skip it in a session: CLAUDE_SKIP_STOP_TESTS=1
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def git(root: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=root, capture_output=True,
                              text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def changed_files(root: Path) -> list[str]:
    files = []
    for line in git(root, "status", "--porcelain", "--untracked-files=all").splitlines():
        path = line[3:].split(" -> ")[-1].strip().strip('"')
        if path:
            files.append(path)
    return files


def fingerprint(root: Path, files: list[str]) -> str:
    h = hashlib.sha256()
    h.update(git(root, "diff", "HEAD", "--", *files).encode())
    for name in sorted(files):
        p = root / name
        if p.is_file():
            h.update(name.encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def resolve(cmd: list[str]) -> list[str] | None:
    exe = shutil.which(cmd[0])
    return [exe, *cmd[1:]] if exe else None


def main() -> int:
    if os.environ.get("CLAUDE_SKIP_STOP_TESTS") == "1":
        return 0
    try:
        data = json.load(sys.stdin)
    except ValueError:
        data = {}
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or ".").resolve()
    config_path = root / ".claude/hooks/verify.json"
    if not config_path.is_file():
        return 0
    config = json.loads(config_path.read_text(encoding="utf-8"))

    watched = [f for f in changed_files(root)
               if any(fnmatch.fnmatch(f, pat) for pat in config.get("watch", ["*"]))]
    if not watched:
        return 0

    state_dir = root / ".claude/hooks/.state"
    stamp = state_dir / "last_green"
    digest = fingerprint(root, watched)
    if stamp.is_file() and stamp.read_text().strip() == digest:
        return 0

    failures, skipped = [], []
    for step in config["steps"]:
        missing = [r for r in step.get("requires", []) if not (root / r).exists()]
        probe = resolve(step["probe"]) if step.get("probe") else []
        probe_ok = probe is not None and (not probe or subprocess.run(
            probe, cwd=root, capture_output=True).returncode == 0)
        cmd = resolve(step["run"])
        if missing or not probe_ok or cmd is None:
            skipped.append(f"{step['name']} (environment not ready: {step.get('setup', 'see AGENTS.md')})")
            continue
        try:
            proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True,
                                  timeout=step.get("timeout", 240))
        except subprocess.TimeoutExpired:
            failures.append(f"### {step['name']}: timed out")
            continue
        if proc.returncode != 0:
            tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-60:])
            failures.append(f"### {step['name']} failed ({' '.join(step['run'])})\n{tail}")

    if failures:
        message = ("Automatic tests failed on the changes in progress. Fix them before "
                                      "closing, or explain to the user why the failure does not depend "
                                      "on your changes.\n\n" + "\n\n".join(failures))
        if data.get("stop_hook_active"):
            print(json.dumps({"systemMessage": "Warning: the tests still fail.\n"
                              + "\n\n".join(failures)[-3000:]}))
            return 0
        print(message, file=sys.stderr)
        return 2

    # No failure: this version of the changes is not checked again.
    state_dir.mkdir(parents=True, exist_ok=True)
    stamp.write_text(digest)
    if skipped:
        print(json.dumps({"systemMessage": "Tests not run: " + "; ".join(skipped)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
