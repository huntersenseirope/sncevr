# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Edge cases for scripts/check_secrets.py: encodings, file names, symlinks, line endings, output hygiene."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_secrets.py"

# Built at runtime so that no key-shaped literal exists in this file.
GH_TOKEN = "gh" + "p_" + "A1" * 18
OPENAI = "sk" + "-proj-" + "a1b2c3d4" * 4
CONTROL = "CONTROL_API" + "_KEY"
XKEY = "X-API" + "-Key"


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _run(repo):
    return subprocess.run([sys.executable, str(SCRIPT), "--repo", str(repo)], capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    return tmp_path


def _track(repo, rel, data):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if isinstance(data, bytes) else data.encode())
    _git(repo, "add", "-f", rel)


@pytest.mark.parametrize("text", [
    f'key: "{GH_TOKEN}"',                        # YAML, double quotes
    f"key: '{GH_TOKEN}'",                        # YAML, single quotes
    f"export TOKEN={GH_TOKEN}",                  # shell / .env
    f"a\r\nTOKEN={GH_TOKEN}\r\nb\r\n",           # CRLF file
    pytest.param("x" * 1_000_000 + " " + GH_TOKEN, id="very-long-line"),  # id: a 1 MB test id overflows the env
    f"url = https://user:{GH_TOKEN}@github.com/x/y.git",
    f'{{"k": "{OPENAI}"}}',
    f"{CONTROL}: abcdefgh12345678",              # YAML
    f'{CONTROL}="abcdefgh12345678"',             # .env, quoted
    f'"{CONTROL}": "abcdefgh12345678"',          # JSON
    f"{CONTROL} = abcdefgh12345678",
])
def test_detected_in_different_surroundings(repo, text):
    _track(repo, "f.txt", text)
    r = _run(repo)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "f.txt:" in r.stdout


def test_non_utf8_text_file_is_still_scanned(repo):
    _track(repo, "latin1.txt", b"\xe9\xe8 caf\xe9 " + GH_TOKEN.encode())
    assert _run(repo).returncode == 1


@pytest.mark.parametrize("name", ["with space.txt", "caff\u00e8 \u2603.txt", "dir with space/\u00fcber.env"])
def test_unusual_file_names_are_scanned(repo, name):
    _track(repo, name, GH_TOKEN)
    r = _run(repo)
    assert r.returncode == 1 and name in r.stdout


def test_value_is_never_printed_for_any_rule(repo):
    _track(repo, "a.txt", "\n".join([GH_TOKEN, OPENAI, f"{CONTROL}=abcdefgh12345678"]))
    r = _run(repo)
    assert r.returncode == 1
    for part in ("A1A1", "a1b2c3d4", "abcdefgh12345678"):
        assert part not in r.stdout + r.stderr


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_symlinks_dangling_or_not_do_not_crash(repo):
    _track(repo, "real.txt", "harmless\n")
    os.symlink("real.txt", repo / "ok_link.txt")
    os.symlink("does-not-exist", repo / "dangling.txt")
    _git(repo, "add", "-f", "ok_link.txt", "dangling.txt")
    assert _run(repo).returncode == 0
    _track(repo, "real.txt", GH_TOKEN)
    r = _run(repo)
    assert r.returncode == 1 and "real.txt:1" in r.stdout


def test_gitlink_submodule_entry_is_skipped(repo):
    # A gitlink (mode 160000) is listed by `git ls-files` but is a directory on disk.
    _git(repo, "update-index", "--add", "--cacheinfo", "160000,1111111111111111111111111111111111111111,sub")
    (repo / "sub").mkdir()
    assert _run(repo).returncode == 0


def test_staged_but_uncommitted_file_is_scanned(repo):
    _track(repo, "staged.txt", GH_TOKEN)  # `git add` only, no commit
    assert _run(repo).returncode == 1


def test_word_fragments_like_risk_task_ask_are_not_flagged(repo):
    _track(repo, "words.txt", "risk-adjusted task-manager ask-me sk-learn disk-aaaaaaaaaaaaaaaaaaaaaaaa1 "
                              "mask-aaaaaaaaaaaaaaaaaaaaaaaa1 task-aaaaaaaaaaaaaaaaaaaaaaaa1\n"
                              f"{CONTROL}=$CONTROL_FROM_ENV\n{CONTROL}=${{{{ secrets.X }}}}\n{CONTROL}=short\n")
    assert _run(repo).returncode == 0


@pytest.mark.parametrize("prefix", ["ghp_", "ghs_", "gho_", "ghu_", "ghr_"])
def test_github_token_prefixes(repo, prefix):
    _track(repo, "t.txt", "x=" + "gh" + prefix[2:] + "A1" * 18)
    r = _run(repo)
    assert r.returncode == 1 and "GitHub token" in r.stdout


def test_anthropic_key_has_its_own_kind(repo):
    _track(repo, "t.txt", "k=" + "sk" + "-ant-" + "api03-" + "Ab_-" * 12)
    r = _run(repo)
    assert r.returncode == 1 and "Anthropic key" in r.stdout and "OpenAI" not in r.stdout


@pytest.mark.parametrize("bom,enc", [(b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")])
def test_utf16_text_file(repo, bom, enc):
    _track(repo, "ps.txt", bom + ("TOKEN=" + GH_TOKEN + "\r\n").encode(enc))
    r = _run(repo)
    assert r.returncode == 1 and "ps.txt:1" in r.stdout


def test_binary_with_nul_and_no_bom_is_still_skipped(repo):
    _track(repo, "blob.bin", b"\x00\x01" + GH_TOKEN.encode())
    assert _run(repo).returncode == 0


@pytest.mark.parametrize("text", [
    f'os.getenv("{CONTROL}", "abcdefgh12345678")',
    f"os.environ.get('{CONTROL}', 'abcdefgh12345678')",
    f'os.environ["{CONTROL}"] = "abcdefgh12345678"',
    f"{CONTROL.lower()} = 'abcdefgh12345678'",
    f'curl -H "{XKEY}: abcdefgh12345678" http://localhost:10000/api/state',
    f"curl -H '{XKEY.lower()}: abcdefgh12345678' http://localhost",
])
def test_control_api_key_commit_forms(repo, text):
    _track(repo, "f.py", text)
    r = _run(repo)
    assert r.returncode == 1, text
    assert "abcdefgh12345678" not in r.stdout + r.stderr


@pytest.mark.parametrize("text", [
    f'os.getenv("{CONTROL}", "")',
    f'os.getenv("{CONTROL}")',
    f'os.environ["{CONTROL}"]',
    f'os.environ["{CONTROL}"] = os.environ["OTHER_VALUE_NAME"]',
    f'{CONTROL.lower()} = os.environ.get("OTHER_NAME_HERE")',
    f'{CONTROL} = os.environ.get("OTHER_NAME_HERE")',
    f'os.environ.setdefault("{CONTROL}", "<key>")',
    f'names = ("{CONTROL}", "STANDBY_PRIMARY_URL")',
    'curl -H "X-API-Key: $CONTROL_API_KEY" http://localhost',
    'curl -H "X-API-Key: <your-key>" http://localhost',
    'headers = {"X-API-Key": get_the_key("name")}',
    f'os.getenv("{CONTROL}", "<key>")',
])
def test_control_api_key_references_are_not_flagged(repo, text):
    _track(repo, "f.py", text)
    assert _run(repo).returncode == 0, text


ENV_PLACEHOLDER = f"{CONTROL}=" + "change-this" + "-key\n"


def test_env_example_allows_only_the_exact_placeholder(repo):
    _track(repo, ".env.example", "PORT=1\n" + ENV_PLACEHOLDER)
    assert _run(repo).returncode == 0
    _track(repo, ".env.example", f"{CONTROL}=" + "abcdefgh12345678" + "\n")
    r = _run(repo)
    assert r.returncode == 1 and ".env.example:1" in r.stdout


def test_env_example_other_kinds_are_still_checked(repo):
    _track(repo, ".env.example", ENV_PLACEHOLDER + "T=" + GH_TOKEN + "\n")
    r = _run(repo)
    assert r.returncode == 1 and ".env.example:2" in r.stdout


def test_scan_always_starts_from_the_repo_root(repo):
    _track(repo, "top.txt", GH_TOKEN)
    _track(repo, "sub/ok.txt", "harmless\n")
    for cwd, args in ((repo / "sub", []), (repo / "sub", ["--repo", "."]), (repo, ["--repo", "sub"])):
        r = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd, capture_output=True, text=True)
        assert r.returncode == 1 and "top.txt:1" in r.stdout, (cwd, args)


@pytest.mark.parametrize("name", [
    "quanttradingsystem_deploy", "quanttradingsystem_deploy.pem", "quanttradingsystem_deploy_ed25519",
    "id_quanttradingsystem_deploy", "keys/id_ed25519_quanttradingsystem_deploy", "QuantTradingSystem_Deploy",
])
def test_deploy_key_name_variants(repo, name):
    _track(repo, name, "harmless\n")
    assert _run(repo).returncode == 1


def test_deploy_key_public_variants_are_allowed(repo):
    _track(repo, "id_quanttradingsystem_deploy.pub", "ssh-ed25519 AAAA public\n")
    assert _run(repo).returncode == 0


# Accepted limits, documented in the README: non-strict xfail so a future improvement shows up as XPASS.
@pytest.mark.xfail(reason="accepted limit: values hidden inside base64 / encoded lines are not decoded", strict=False)
def test_base64_encoded_secret(repo):
    import base64
    _track(repo, "b64.txt", base64.b64encode(("TOKEN=" + GH_TOKEN).encode()).decode())
    assert _run(repo).returncode == 1


@pytest.mark.xfail(reason="accepted limit: no per-line exceptions, only per file/kind/exact line", strict=False)
def test_per_line_exception_marker(repo):
    _track(repo, "x.txt", GH_TOKEN + "  # secrets-ok\n")
    assert _run(repo).returncode == 0


@pytest.mark.xfail(reason="accepted limit: CONTROL_API_KEY values shorter than 12 characters are not flagged",
                   strict=False)
def test_short_control_api_key_value(repo):
    _track(repo, "x.env", f"{CONTROL}=abc123\n")
    assert _run(repo).returncode == 1
