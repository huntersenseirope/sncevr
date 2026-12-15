"""/health carries the deployed commit, read from the REVISION file the deploy writes in the package."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
from main import read_commit

# 40 lowercase hex characters built from pieces (never one whole key-like literal)
SHA = "0123456789abcdef" * 2 + "01234567"
assert re.fullmatch(r"[0-9a-f]{40}", SHA)


def _write(tmp_path, content: bytes) -> Path:
    p = tmp_path / "REVISION"
    p.write_bytes(content)
    return p


def test_read_commit_valid_with_and_without_newline(tmp_path):
    assert read_commit(_write(tmp_path, SHA.encode() + b"\n")) == SHA[:12]
    assert read_commit(_write(tmp_path, SHA.encode())) == SHA[:12]


def test_read_commit_accepts_a_string_path(tmp_path):
    assert read_commit(str(_write(tmp_path, SHA.encode() + b"\n"))) == SHA[:12]


def test_read_commit_missing_file(tmp_path):
    assert read_commit(tmp_path / "REVISION") is None


def test_read_commit_directory(tmp_path):
    assert read_commit(tmp_path) is None


@pytest.mark.parametrize("content", [
    b"",
    b"\n",
    SHA.upper().encode() + b"\n",
    SHA[:39].encode() + b"\n",
    (SHA + "a").encode() + b"\n",
    (SHA[:39] + "g").encode() + b"\n",
    SHA.encode() + b"\n\n",
    SHA.encode() + b" \n",
    SHA.encode() + b" ",
    b" " + SHA.encode(),
    SHA.encode() + b"\r\n",
    b"\xff\xfe" + SHA.encode(),
    SHA[:38].encode() + "é".encode() + b"\n",
    SHA.encode() + b"\x00",
])
def test_read_commit_malformed(tmp_path, content):
    assert read_commit(_write(tmp_path, content)) is None


def test_read_commit_big_file_is_rejected_after_reading_a_little(tmp_path):
    assert read_commit(_write(tmp_path, SHA.encode() + b"\n" + b"a" * 1_000_000)) is None
    assert read_commit(_write(tmp_path, b"a" * 1_000_000)) is None


def test_the_module_constant_has_no_commit_in_the_test_tree():
    assert main.COMMIT is None, "no REVISION file next to main.py in the repository"


def test_health_has_no_commit_key_by_default():
    with TestClient(main.app) as client:
        body = client.get("/health").json()
    assert "commit" not in body
    assert set(body) == {"status", "version", "bot_running", "kill_switch"}
    assert body["status"] == "ok"


def test_health_carries_the_commit_when_known(monkeypatch):
    monkeypatch.setattr(main, "COMMIT", SHA[:12])
    with TestClient(main.app) as client:
        body = client.get("/health").json()
    assert body["commit"] == SHA[:12]
    assert set(body) == {"status", "version", "bot_running", "kill_switch", "commit"}


def test_health_commit_survives_gzip(monkeypatch):
    monkeypatch.setattr(main, "COMMIT", SHA[:12])
    with TestClient(main.app) as client:
        r = client.get("/health", headers={"Accept-Encoding": "gzip"})
    assert r.json()["commit"] == SHA[:12]


def test_revision_is_not_excluded_from_the_image():
    ignored = {l.strip() for l in (Path(main.__file__).parent / ".dockerignore").read_text().splitlines()}
    assert not {"REVISION", "/REVISION", "REVISION*", "*"} & ignored


def test_only_health_carries_the_commit(monkeypatch):
    """The key is a /health contract: no other endpoint may start showing it."""
    monkeypatch.setattr(main, "COMMIT", SHA[:12])
    with TestClient(main.app) as client:
        for path in ("/api/status", "/api/strategies", "/api/signals", "/api/bot/equity"):
            r = client.get(path)
            assert r.status_code == 200, path
            assert SHA[:12] not in r.text, path
