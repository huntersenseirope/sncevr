"""Secret check (scripts/check_secrets.py): fake keys are built at runtime so this file stays clean."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_secrets.py"
SELF_REL = "scripts/check_secrets.py"

# Fake values, concatenated so that no literal key-shaped string exists in this file.
FAKES = {
    "private key": "-----BEGIN " + "OPENSSH PRIVATE" + " KEY-----\nabc\n",
    "GitHub token": "token = " + "gh" + "p_" + "A1" * 18 + "\n",
    "OpenRouter key": "k = " + "sk-or" + "-v1-" + "ab" * 32 + "\n",
    "OpenAI key": "k = " + "sk" + "-proj-" + "a1b2c3d4" * 4 + "\n",
    "xAI key": "k = " + "xa" + "i-" + "x" * 80 + "\n",
    "Google key": "k = " + "AI" + "za" + "x" * 35 + "\n",
    "service account key": '{"private' + '_key": "' + "x" * 40 + '"}\n',
    "CONTROL_API_KEY": "CONTROL_API" + "_KEY=" + "0123456789abcdef" * 2 + "\n",
}


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _run(repo):
    return subprocess.run([sys.executable, str(SCRIPT), "--repo", str(repo)], capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    return tmp_path


def _track(repo, rel, content, *, binary=False):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content if binary else content.encode())
    _git(repo, "add", "-f", rel)


@pytest.mark.parametrize("kind", sorted(FAKES))
def test_each_kind_is_detected_without_printing_the_value(repo, kind):
    _track(repo, "notes/leak.txt", "ok line\n" + FAKES[kind])
    r = _run(repo)
    assert r.returncode == 1, r.stdout + r.stderr
    out = r.stdout + r.stderr
    assert "notes/leak.txt:" in out and kind in out
    assert "BEGIN" not in out
    for tail in ("A1" * 18, "ab" * 32, "x" * 35, "0123456789abcdef" * 2):
        assert tail not in out


def test_clean_repo_passes(repo):
    _track(repo, "a.txt", "risk-adjusted task-list sk-learn\nCONTROL_API_KEY=test-key\n")
    assert _run(repo).returncode == 0


def test_deploy_key_file_name_is_flagged_but_pub_is_allowed(repo):
    _track(repo, "keys/quanttradingsystem_deploy", "harmless\n")
    assert _run(repo).returncode == 1
    _git(repo, "rm", "-q", "-f", "--cached", "keys/quanttradingsystem_deploy")
    _track(repo, "keys/quanttradingsystem_deploy.pub", "ssh-ed25519 AAAA public\n")
    assert _run(repo).returncode == 0


def test_env_example_exception_only_applies_to_that_file(repo):
    line = "CONTROL_API_KEY=" + "change-this" + "-key\n"
    _track(repo, ".env.example", line)
    assert _run(repo).returncode == 0
    _track(repo, "other.env", line)
    assert _run(repo).returncode == 1


def test_script_excludes_itself_by_relative_path(repo):
    _track(repo, SELF_REL, FAKES["GitHub token"])
    assert _run(repo).returncode == 0
    _track(repo, "scripts/other.py", FAKES["GitHub token"])
    assert _run(repo).returncode == 1


def test_untracked_missing_and_binary_files_are_skipped(repo):
    (repo / "untracked.txt").write_text(FAKES["GitHub token"])
    _track(repo, "gone.txt", FAKES["GitHub token"])
    (repo / "gone.txt").unlink()
    _track(repo, "blob.bin", b"\x00" + FAKES["GitHub token"].encode(), binary=True)
    assert _run(repo).returncode == 0


def test_not_a_git_repo_exits_2(tmp_path):
    assert _run(tmp_path).returncode == 2


def test_the_real_repo_is_clean():
    r = subprocess.run([sys.executable, str(SCRIPT)], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
