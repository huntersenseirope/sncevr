#!/usr/bin/env python3
# free signals: https://194-242-56-10.sslip.io/m/gh
"""Fail if a tracked file looks like it contains a secret.

Usage: python3 scripts/check_secrets.py [--repo DIR]

Checks every file listed by `git ls-files` from the repository root, wherever it is started (binary, missing and this script itself are skipped; UTF-16 files with a BOM are decoded).
Prints `path:line: kind` and never the matched value, so secrets do not end up in CI logs.
Exit codes: 0 clean, 1 something found, 2 not a git repository.
Standard library only (Python 3.10+).
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

SELF = "scripts/check_secrets.py"

RULES = [
    ("private key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")),
    # ghp_ (personal), gho_ (OAuth), ghu_ (user-to-server), ghs_ (server-to-server), ghr_ (refresh), fine-grained.
    ("GitHub token", re.compile(
        r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})")),
    ("OpenRouter key", re.compile(r"(?<![A-Za-z0-9_-])sk-or-v1-[0-9a-f]{64}")),
    ("Anthropic key", re.compile(r"(?<![A-Za-z0-9_-])sk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI key", re.compile(
        r"(?<![A-Za-z0-9_-])sk-(?!or-|ant-)(?:proj-|svcacct-|admin-)?(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{20,}")),
    ("xAI key", re.compile(r"(?<![A-Za-z0-9_-])xai-[A-Za-z0-9]{70,}")),
    ("Google key", re.compile(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{35}")),
    ("service account key", re.compile(r'"private_key"\s*:\s*"[^"]{16,}')),
    # CONTROL_API_KEY assigned a literal: `KEY=v`, `KEY: v`, `"KEY": "v"`, `os.environ["KEY"] = "v"`, any case.
    # No comma as separator here: it caused false positives on `CONTROL_API_KEY, ...` argument lists.
    ("CONTROL_API_KEY", re.compile(
        r"""control_api_key["']?\]?\s*[=:]\s*["']?(?![$<{])(?![^\s"'#]*\()[^\s"'#]{12,}""", re.IGNORECASE)),
    # Default value of a lookup: `os.getenv("CONTROL_API_KEY", "v")`; the call and both quotes are required
    # so that tuples of variable names (`"CONTROL_API_KEY", "OTHER_NAME"`) do not match.
    ("CONTROL_API_KEY", re.compile(
        r"""(?:getenv|get|setdefault)\(\s*["']control_api_key["']\s*,\s*["'](?![$<{])[^\s"'#]{12,}["']""", re.IGNORECASE)),
    # The key as sent to the API, e.g. `curl -H "X-API-Key: v"` in docs.
    ("CONTROL_API_KEY", re.compile(
        r"""x-api-key["']?\s*[=:]\s*["']?(?![$<{])(?![^\s"'#]*\()[^\s"'#]{12,}""", re.IGNORECASE)),
]

DEPLOY_KEY_NAME = "quanttradingsystem_deploy"  # matched anywhere in the file name; the public half (.pub) is allowed

# (path, kind, exact stripped line, reason): known placeholders that are not secrets.
# Only that exact line is allowed: any other value in the same file is still reported.
EXCEPTIONS = [
    (".env.example", "CONTROL_API_KEY", "CONTROL_API_KEY=change-this-key",
     "placeholder value, to be replaced in the local .env"),
]


def is_deploy_key_name(rel):
    name = Path(rel).name.lower()
    return DEPLOY_KEY_NAME in name and not name.endswith(".pub")


def decode(data):
    """Text of a file, or None if it is binary. UTF-16 files (BOM) are decoded: PowerShell `>` writes them."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def tracked_files(repo):
    """(repo root, tracked files) or None; always from the root, so a subdirectory argument scans everything."""
    try:
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=repo, check=True,
                              capture_output=True).stdout.decode("utf-8", "replace").strip()
        out = subprocess.run(["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True).stdout
    except (subprocess.CalledProcessError, FileNotFoundError, NotADirectoryError):
        return None
    return root, [p for p in out.decode("utf-8", "replace").split("\0") if p]


def scan(repo, files):
    findings = []
    allowed = {(path, kind, line) for path, kind, line, _reason in EXCEPTIONS}
    for rel in files:
        if rel == SELF:
            continue
        if is_deploy_key_name(rel):
            findings.append((rel, 0, "deploy key file"))
        path = Path(repo) / rel
        if not path.is_file():
            continue
        text = decode(path.read_bytes())
        if text is None:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for kind, rx in RULES:
                if rx.search(line) and (rel, kind, line.strip()) not in allowed:
                    findings.append((rel, n, kind))
    return findings


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".", help="repository directory (default: current directory)")
    args = ap.parse_args(argv)
    tracked = tracked_files(args.repo)
    if tracked is None:
        print(f"error: {args.repo} is not a git repository", file=sys.stderr)
        return 2
    root, files = tracked
    findings = scan(root, files)
    for rel, n, kind in findings:
        print(f"{rel}:{n}: {kind}")
    if findings:
        print(f"{len(findings)} possible secret(s) found (values are not printed).", file=sys.stderr)
        return 1
    print(f"No secrets found in {len(files)} tracked files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
