"""
Repeatable data with `dataset=`.

`dataset=<fingerprint>` pins the data of a run: the response stays the same (no new key) and,
with the same data, is byte-for-byte identical to the one without dataset. On the server the archive
(`utils/dataset_store.py`) keeps the data of the last runs; the site without a server compares the fingerprint
with the data it has. Same error texts for API and site.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main
from strategy.quant_model import MovingAverageCrossover, StrategyParams
from utils import data_fetcher as df_mod
from utils.dataset_store import DatasetStore
from web import report, static_api, studies
from web.report import DATASET_RE, DatasetUnavailableError, dataset_sha256, parse_dataset

BASE = {"symbol": "SPY", "period": "2y", "interval": "1d", "short_window": "10", "long_window": "30"}
STUDY_PATHS = {"holdout": "/api/backtest/holdout", "monte_carlo": "/api/backtest/monte-carlo",
               "signal_study": "/api/backtest/signal-study", "grid": "/api/backtest/grid"}
SHA_A = "a" * 64


def _dump(obj) -> str:
    return json.dumps(obj, sort_keys=True, allow_nan=False)


@pytest.fixture
def frozen_now(monkeypatch):
    """The mock series ends «now»: frozen time, so two requests see the same data."""
    monkeypatch.setattr(df_mod, "utc_now", lambda: pd.Timestamp("2026-12-09 13:37:11"))
    main.engine.fetcher.clear_cache()
    yield
    main.engine.fetcher.clear_cache()


@pytest.fixture
def store(tmp_path, monkeypatch, frozen_now):
    """Archive on in a folder of the test, in place of the main one (off)."""
    s = DatasetStore(tmp_path / "datasets", max_files=50, max_bytes=100 * 1024 * 1024)
    monkeypatch.setattr(main, "dataset_store", s)
    return s


@pytest.fixture
def no_store(monkeypatch, frozen_now):
    s = DatasetStore(None, max_files=50, max_bytes=100 * 1024 * 1024)
    monkeypatch.setattr(main, "dataset_store", s)
    return s


def _client():
    return TestClient(main.app)


def _mock(symbol="SPY", period="2y", interval="1d") -> pd.DataFrame:
    return df_mod.generate_mock_ohlcv(symbol, period, interval)


def _meta(symbol="SPY", interval="1d", period="2y", source="mock") -> dict:
    return {"symbol": symbol, "interval": interval, "period": period, "data_source": source}


class Spy:
    """Fake fetcher: mock data with the close multiplied by `factor`, counts the calls."""

    def __init__(self, factor: float = 1.01) -> None:
        self.factor = factor
        self.calls = 0

    def __call__(self, symbol, period="2y", interval="1d", use_cache=True):
        self.calls += 1
        period = df_mod.clamp_period(period, interval)
        data = df_mod.generate_mock_ohlcv(symbol, period, interval)
        data["close"] = data["close"] * self.factor
        info = df_mod.DataInfo(symbol=symbol.upper(), interval=interval, requested_source="mock", source="mock",
                               rows=len(data), last_bar=data.index[-1].isoformat(), fetched_at=0.0)
        return data, info


# ------------------------------------------------------------------ parse_dataset
@pytest.mark.parametrize("raw", [SHA_A, SHA_A.upper(), f"  {SHA_A.upper()}\t", "0123456789abcdef" * 4])
def test_parse_dataset_accepts_hex_in_any_case_and_strips(raw):
    assert parse_dataset(raw) == raw.strip().lower()


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_parse_dataset_empty_is_absent(raw):
    assert parse_dataset(raw) is None


BAD_VALUES = [
    ("a" * 63, "'" + "a" * 40 + "…'"),
    ("a" * 65, "'" + "a" * 40 + "…'"),
    ("a" * 63 + "g", "'" + "a" * 40 + "…'"),
    ("xyz", "'xyz'"),
    (" xyz ", "'xyz'"),
    ("b" * 301, "'" + "b" * 40 + "…'"),
]


@pytest.mark.parametrize(("raw", "echo"), BAD_VALUES)
def test_parse_dataset_exact_error_text(raw, echo):
    with pytest.raises(ValueError) as exc:
        parse_dataset(raw)
    assert str(exc.value) == ("dataset must be a SHA-256 fingerprint of 64 hexadecimal characters (0-9, a-f), "
                              f"received {echo}")
    assert not isinstance(exc.value, LookupError)


@pytest.mark.parametrize("raw", [v for v, _ in BAD_VALUES])
def test_format_error_is_identical_in_api_and_static_site(raw, no_store):
    q = {**BASE, "dataset": raw}
    with _client() as client:
        details = {path: client.get(path, params=q) for path in ("/api/backtest", "/api/backtest/costs",
                                                                  "/api/backtest/holdout")}
    texts = set()
    for fn in (static_api.backtest, static_api.costs, studies.holdout):
        with pytest.raises(ValueError) as exc:
            fn(q, None)
        texts.add(str(exc.value))
    (text,) = texts
    for r in details.values():
        assert r.status_code == 422, r.text
        assert r.json()["detail"] == text


# ------------------------------------------------------------------ DatasetStore
@pytest.mark.parametrize(("period", "interval"), [("2y", "1d"), ("60d", "5m")])
def test_store_round_trip_keeps_fingerprint_and_frame(tmp_path, period, interval):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=50 * 1024 * 1024)
    data = _mock("BTC-USD", period, interval)
    sha = dataset_sha256(data)
    assert s.save(data, sha, _meta("BTC-USD", interval, period, "yahoo"))
    got = s.load(sha, "BTC-USD", interval, period)
    assert got is not None
    back, meta = got
    assert dataset_sha256(back) == sha
    pd.testing.assert_frame_equal(back, data, check_freq=False)
    assert meta["data_source"] == "yahoo" and meta["sha256"] == sha and meta["rows"] == len(data)
    assert meta["symbol"] == "BTC-USD" and meta["v"] == 1
    assert (tmp_path / "ds" / f"{sha}.npz").is_file()
    if os.name == "posix":
        assert (tmp_path / "ds").stat().st_mode & 0o777 == 0o700
        assert (tmp_path / "ds" / f"{sha}.npz").stat().st_mode & 0o077 == 0


def test_store_files_have_no_pickled_objects(tmp_path):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    data = _mock()
    sha = dataset_sha256(data)
    s.save(data, sha, _meta())
    with np.load(tmp_path / "ds" / f"{sha}.npz", allow_pickle=False) as z:
        assert all(z[k].dtype != object for k in z.files)


@pytest.mark.parametrize("other", [("QQQ", "1d", "2y"), ("SPY", "1wk", "2y"), ("SPY", "1d", "5y")])
def test_store_ignores_other_metadata(tmp_path, other):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    data = _mock()
    sha = dataset_sha256(data)
    s.save(data, sha, _meta())
    assert s.load(sha, *other) is None
    assert s.load(sha, "spy", "1d", "2y") is not None          # case-insensitive symbol
    assert (tmp_path / "ds" / f"{sha}.npz").is_file()


def test_store_drops_a_file_whose_fingerprint_changed(tmp_path, caplog):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    data = _mock()
    sha = dataset_sha256(data)
    s.save(data, sha, _meta())
    path = tmp_path / "ds" / f"{sha}.npz"
    with np.load(path, allow_pickle=False) as z:
        arrays = {k: z[k] for k in z.files}
    key = next(k for k in arrays if k != "meta" and k != "index_ns")
    arrays[key] = arrays[key].copy()
    arrays[key][3] += 1.0                                          # one value changed, metadata unchanged
    with open(path, "wb") as fh:
        np.savez_compressed(fh, **arrays)
    with caplog.at_level(logging.WARNING):
        assert s.load(sha, "SPY", "1d", "2y") is None
    assert not path.exists()
    assert any(r.levelname == "WARNING" and sha[:12] in r.getMessage() for r in caplog.records)


def test_store_drops_a_damaged_file(tmp_path, caplog):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    data = _mock()
    sha = dataset_sha256(data)
    s.save(data, sha, _meta())
    path = tmp_path / "ds" / f"{sha}.npz"
    raw = bytearray(path.read_bytes())
    raw[len(raw) // 2] ^= 0xFF                                     # one byte changed in the middle of the file
    path.write_bytes(bytes(raw))
    with caplog.at_level(logging.WARNING):
        assert s.load(sha, "SPY", "1d", "2y") is None
    assert not path.exists()
    assert any(r.levelname == "WARNING" for r in caplog.records)


def test_store_ignores_non_npz_and_symlinks(tmp_path):
    root = tmp_path / "ds"
    s = DatasetStore(root, max_files=10, max_bytes=10 * 1024 * 1024)
    (root / f"{'b' * 64}.npz").write_text("are not an npz", encoding="utf-8")
    assert s.load("b" * 64, "SPY", "1d", "2y") is None
    data = _mock()
    sha = dataset_sha256(data)
    other = DatasetStore(tmp_path / "elsewhere", max_files=10, max_bytes=10 * 1024 * 1024)
    other.save(data, sha, _meta())
    if not hasattr(os, "symlink"):
        pytest.skip("without symlinks")
    try:
        os.symlink(tmp_path / "elsewhere" / f"{sha}.npz", root / f"{sha}.npz")
    except OSError:
        pytest.skip("symlinks not allowed")
    assert s.load(sha, "SPY", "1d", "2y") is None
    assert (tmp_path / "elsewhere" / f"{sha}.npz").is_file()          # the target is not touched
    # A save replaces the link with a real file, without writing into the target.
    before = (tmp_path / "elsewhere" / f"{sha}.npz").stat().st_mtime_ns
    assert s.save(data, sha, _meta())
    assert not (root / f"{sha}.npz").is_symlink()
    assert (tmp_path / "elsewhere" / f"{sha}.npz").stat().st_mtime_ns == before


@pytest.mark.parametrize("bad", ["../x", "../" + "a" * 61, "A" * 64, "a" * 63, "/etc/passwd", "a" * 64 + "/..", ""])
def test_store_never_touches_the_filesystem_for_invalid_fingerprints(tmp_path, monkeypatch, bad):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)

    def boom(*a, **k):
        raise AssertionError("filesystem touched")

    import utils.dataset_store as mod
    monkeypatch.setattr(mod.np, "load", boom)
    monkeypatch.setattr(mod.os, "replace", boom)
    monkeypatch.setattr(mod.os, "utime", boom)
    monkeypatch.setattr(mod.Path, "is_file", boom)
    monkeypatch.setattr(mod.Path, "is_symlink", boom)
    assert s.load(bad, "SPY", "1d", "2y") is None
    assert s.save(_mock(), bad, _meta()) is False
    assert list((tmp_path / "ds").iterdir()) == []


def _clocked_store(root, **limits):
    now = [1_000_000.0]

    def clock():
        now[0] += 10.0
        return now[0]

    return DatasetStore(root, clock=clock, **limits)


def _frames(n):
    base = _mock()
    return [base.assign(close=base["close"] + i) for i in range(n)]


def test_store_evicts_the_least_recently_used_by_count(tmp_path):
    s = _clocked_store(tmp_path / "ds", max_files=2, max_bytes=100 * 1024 * 1024)
    frames = _frames(3)
    shas = [dataset_sha256(f) for f in frames]
    s.save(frames[0], shas[0], _meta())
    s.save(frames[1], shas[1], _meta())
    assert s.load(shas[0], "SPY", "1d", "2y") is not None           # one hit: the first becomes the most recent
    s.save(frames[2], shas[2], _meta())
    names = {p.name for p in (tmp_path / "ds").glob("*.npz")}
    assert names == {f"{shas[0]}.npz", f"{shas[2]}.npz"}


def test_store_evicts_by_size_but_never_the_new_file(tmp_path):
    frames = _frames(3)
    probe = DatasetStore(tmp_path / "probe", max_files=10, max_bytes=100 * 1024 * 1024)
    probe.save(frames[0], dataset_sha256(frames[0]), _meta())
    size = next((tmp_path / "probe").glob("*.npz")).stat().st_size
    s = _clocked_store(tmp_path / "ds", max_files=100, max_bytes=int(size * 2.5))
    shas = [dataset_sha256(f) for f in frames]
    for f, sha in zip(frames, shas):
        assert s.save(f, sha, _meta())
    names = {p.name for p in (tmp_path / "ds").glob("*.npz")}
    assert names == {f"{shas[1]}.npz", f"{shas[2]}.npz"}
    tiny = _clocked_store(tmp_path / "tiny", max_files=100, max_bytes=1)
    for f, sha in zip(frames, shas):
        tiny.save(f, sha, _meta())
    assert {p.name for p in (tmp_path / "tiny").glob("*.npz")} == {f"{shas[2]}.npz"}


def test_saving_an_existing_fingerprint_only_refreshes_it(tmp_path):
    s = _clocked_store(tmp_path / "ds", max_files=10, max_bytes=100 * 1024 * 1024)
    data = _mock()
    sha = dataset_sha256(data)
    s.save(data, sha, _meta())
    path = tmp_path / "ds" / f"{sha}.npz"
    first = path.stat()
    s.save(data, sha, _meta())
    second = path.stat()
    assert second.st_mtime > first.st_mtime and second.st_ino == first.st_ino


def test_old_temporary_files_are_removed_at_start(tmp_path):
    root = tmp_path / "ds"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    old, new, other = (root / f"{SHA_A}.{'1' * 16}.tmp", root / f"{SHA_A}.{'2' * 16}.tmp", root / "note.txt")
    for p in (old, new, other):
        p.write_bytes(b"x")
    os.utime(old, (1_000_000.0 - 3 * 3600, 1_000_000.0 - 3 * 3600))
    os.utime(new, (1_000_000.0 - 60, 1_000_000.0 - 60))
    DatasetStore(root, max_files=10, max_bytes=10 * 1024 * 1024, clock=lambda: 1_000_000.0)
    assert not old.exists() and new.exists() and other.exists()


def test_two_threads_saving_the_same_fingerprint(tmp_path):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=100 * 1024 * 1024)
    data = _mock("BTC-USD", "60d", "5m")
    sha = dataset_sha256(data)
    barrier = threading.Barrier(4)
    results = []

    def work():
        barrier.wait()
        results.append(s.save(data, sha, _meta("BTC-USD", "5m", "60d")))

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(results)
    assert [p.name for p in (tmp_path / "ds").iterdir()] == [f"{sha}.npz"]


def test_disabled_store_writes_nothing(tmp_path):
    s = DatasetStore(None, max_files=10, max_bytes=10 * 1024 * 1024)
    data = _mock()
    sha = dataset_sha256(data)
    assert s.save(data, sha, _meta()) is False
    assert s.load(sha, "SPY", "1d", "2y") is None
    assert not s.enabled and s.disabled_reason


def test_unusable_folder_turns_the_store_off_and_backtests_still_work(tmp_path, monkeypatch, caplog, frozen_now):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")                      # a folder below a file: also holds for root
    with caplog.at_level(logging.WARNING):
        s = DatasetStore(blocker / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    assert not s.enabled and s.disabled_reason
    assert any(r.levelname == "WARNING" for r in caplog.records)
    monkeypatch.setattr(main, "dataset_store", s)
    with _client() as client:
        assert client.get("/api/backtest", params=BASE).status_code == 200


@pytest.mark.skipif(os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="POSIX permissions, not as root")
def test_read_only_folder_turns_the_store_off(tmp_path):
    parent = tmp_path / "ro"
    parent.mkdir()
    parent.chmod(0o500)
    try:
        s = DatasetStore(parent / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
        assert not s.enabled and s.disabled_reason
    finally:
        parent.chmod(0o700)


def test_from_settings_paths(tmp_path, monkeypatch):
    class Cfg:
        dataset_max_files = 7
        dataset_max_mb = 3

    for raw in ("", "off", "OFF"):
        Cfg.dataset_dir = raw
        assert DatasetStore.from_settings(Cfg).root is None
    Cfg.dataset_dir = "auto"
    import tempfile
    # No real /tmp/qts-datasets: the system's temporary folder is the test's.
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    auto = DatasetStore.from_settings(Cfg)
    assert auto.root == tmp_path / "qts-datasets" and auto.enabled
    Cfg.dataset_dir = str(tmp_path / "mine")
    mine = DatasetStore.from_settings(Cfg)
    assert mine.root == tmp_path / "mine" and mine.max_files == 7 and mine.max_bytes == 3 * 1024 * 1024
    assert "at most 7 file" in mine.describe()


def test_settings_defaults_and_limits(monkeypatch):
    from config import Settings

    for name in ("DATASET_DIR", "DATASET_MAX_FILES", "DATASET_MAX_MB"):
        monkeypatch.delenv(name, raising=False)
    s = Settings()
    assert (s.dataset_dir, s.dataset_max_files, s.dataset_max_mb) == ("auto", 50, 100)
    for name, bad in (("DATASET_MAX_FILES", "0"), ("DATASET_MAX_FILES", "1001"), ("DATASET_MAX_FILES", "x"),
                      ("DATASET_MAX_MB", "0"), ("DATASET_MAX_MB", "10001")):
        monkeypatch.setenv(name, bad)
        with pytest.raises(ValueError, match=name):
            Settings()
        monkeypatch.delenv(name)


def test_tests_run_with_the_store_off():
    assert os.environ.get("DATASET_DIR") == ""
    from config import settings
    assert settings.dataset_dir == ""


# ------------------------------------------------------------------ API
def test_same_dataset_gives_byte_identical_response_without_downloading(store, monkeypatch):
    with _client() as client:
        first = client.get("/api/backtest", params=BASE)
        assert first.status_code == 200
        sha = first.json()["assumptions"]["dataset_sha256"]
        assert DATASET_RE.fullmatch(sha)
        assert (store.root / f"{sha}.npz").is_file()
        spy = Spy()
        monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", spy)
        again = client.get("/api/backtest", params={**BASE, "dataset": sha.upper()})
        assert again.status_code == 200
        assert spy.calls == 0
        assert again.content == first.content
        assert again.json() == first.json()
        today = client.get("/api/backtest", params=BASE)
        assert spy.calls == 1
        assert today.json()["assumptions"]["dataset_sha256"] != sha


@pytest.mark.parametrize("path", ["/api/backtest/costs", *STUDY_PATHS.values()])
def test_studies_and_costs_with_dataset_repeat_the_first_answer(store, monkeypatch, path):
    extra = {"/api/backtest/grid": {"short_windows": "5,10", "long_windows": "30,50"},
             "/api/backtest/holdout": {"short_windows": "5,10", "long_windows": "30,50"},
             "/api/backtest/monte-carlo": {"n": "50"}}.get(path, {})
    q = {**BASE, **extra}
    with _client() as client:
        first = client.get(path, params=q)
        assert first.status_code == 200, first.text
        sha = dataset_sha256(_mock())
        assert (store.root / f"{sha}.npz").is_file()
        spy = Spy()
        monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", spy)
        again = client.get(path, params={**q, "dataset": sha})
        assert again.status_code == 200, again.text
        assert spy.calls == 0
        assert again.content == first.content


def _gone(sha, symbol="SPY", interval="1d", period="2y") -> str:
    return (f"Data with fingerprint {sha[:12]}… not available for {symbol} {interval} {period}: it is not among "
            "the saved ones and today's data are different (on the server saved data are lost on every "
            "update and the least used are removed beyond the limit; the serverless site only has "
            "today's snapshot). Re-run the backtest without dataset to use today's data.")


def test_store_off_same_data_works_and_changed_data_is_404(no_store, monkeypatch):
    with _client() as client:
        first = client.get("/api/backtest", params=BASE)
        sha = first.json()["assumptions"]["dataset_sha256"]
        same = client.get("/api/backtest", params={**BASE, "dataset": sha})
        assert same.status_code == 200 and same.content == first.content
        monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", Spy())
        for path in ("/api/backtest", "/api/backtest/costs", "/api/backtest/holdout"):
            gone = client.get(path, params={**BASE, "symbol": "spy", "dataset": sha})
            assert gone.status_code == 404, gone.text
            assert gone.json() == {"detail": _gone(sha)}


def test_dataset_of_another_symbol_is_never_used(store):
    with _client() as client:
        sha = client.get("/api/backtest", params=BASE).json()["assumptions"]["dataset_sha256"]
        r = client.get("/api/backtest", params={**BASE, "symbol": "QQQ", "dataset": sha})
    assert r.status_code == 404
    assert r.json()["detail"] == _gone(sha, "QQQ")


def test_a_failing_save_does_not_fail_the_request(store, monkeypatch, caplog):
    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(store, "save", broken)
    main._dataset_save_errors.clear()
    with caplog.at_level(logging.WARNING), _client() as client:
        for _ in range(3):
            assert client.get("/api/backtest", params=BASE).status_code == 200
    warnings = [r for r in caplog.records if r.levelname == "WARNING" and "OSError" in r.getMessage()]
    assert len(warnings) == 1


def test_bot_does_not_save_datasets_unasked(store):
    # Only backtest and study requests save: /api/data-health and the bot's cycle do not.
    with _client() as client:
        client.get("/api/data-health")
    assert list(store.root.glob("*.npz")) == []


# ------------------------------------------------------------------ Several symbols
MULTI_TEXT = "dataset does not apply with several symbols: each symbol has its own data; remove dataset."


def test_multi_rejects_a_valid_dataset_in_api_and_static_site(no_store):
    q = {"symbols": "SPY,QQQ", "period": "2y", "dataset": SHA_A}
    with _client() as client:
        r = client.get("/api/backtest/multi", params=q)
    assert r.status_code == 422 and r.json()["detail"] == MULTI_TEXT
    with pytest.raises(ValueError) as exc:
        studies.multi(q, None)
    assert str(exc.value) == MULTI_TEXT
    with pytest.raises(ValueError) as exc:
        studies.multi_symbols(q)
    assert str(exc.value) == MULTI_TEXT
    # Empty = absent: no error.
    with _client() as client:
        assert client.get("/api/backtest/multi", params={**q, "dataset": ""}).status_code == 200


def test_multi_malformed_dataset_is_a_format_error_in_both(no_store):
    q = {"symbols": "SPY,QQQ", "period": "2y", "dataset": "xyz"}
    with _client() as client:
        r = client.get("/api/backtest/multi", params=q)
    with pytest.raises(ValueError) as exc:
        studies.multi(q, None)
    assert r.status_code == 422 and r.json()["detail"] == str(exc.value)
    assert str(exc.value).startswith("dataset must be")


# ------------------------------------------------------------------ Parity and look-ahead
def test_static_site_parity_with_dataset(no_store):
    q = {**BASE}
    plain = static_api.backtest(q, None)
    sha = plain["assumptions"]["dataset_sha256"]
    fixed = static_api.backtest({**q, "dataset": sha}, None)
    assert _dump(fixed) == _dump(plain)
    with _client() as client:
        api = client.get("/api/backtest", params={**q, "dataset": sha})
    assert api.status_code == 200 and _dump(api.json()) == _dump(plain)
    for fn in (static_api.costs, studies.holdout, studies.monte_carlo, studies.signal_study, studies.grid):
        assert _dump(fn({**q, "dataset": sha}, None)) == _dump(fn(q, None))


@pytest.mark.parametrize("fn", [static_api.backtest, static_api.costs, studies.holdout, studies.monte_carlo,
                                studies.signal_study, studies.grid])
def test_static_site_wrong_dataset_has_the_api_404_text(no_store, fn):
    q = {**BASE, "symbol": "spy", "dataset": SHA_A}
    with pytest.raises(DatasetUnavailableError) as exc:
        fn(q, None)
    assert str(exc.value) == _gone(SHA_A) and exc.value.status_code == 404
    assert not isinstance(exc.value, ValueError)
    with _client() as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 404 and r.json()["detail"] == str(exc.value)


def test_check_dataset_text_and_absent_value():
    data = _mock()
    report.check_dataset(None, data, "SPY", "1d", "2y")
    report.check_dataset(dataset_sha256(data), data, "SPY", "1d", "2y")
    assert report.dataset_gone_text(SHA_A, "SPY", "1d", "2y") == _gone(SHA_A)
    with pytest.raises(DatasetUnavailableError):
        report.check_dataset(SHA_A, data, "SPY", "1d", "2y")


def test_reloaded_data_give_the_same_positions(tmp_path):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    for period, interval in (("2y", "1d"), ("60d", "5m")):
        data = _mock("BTC-USD", period, interval)
        sha = dataset_sha256(data)
        s.save(data, sha, _meta("BTC-USD", interval, period))
        back, _ = s.load(sha, "BTC-USD", interval, period)
        strat = MovingAverageCrossover(StrategyParams(short_window=10, long_window=30))
        pd.testing.assert_frame_equal(strat.generate_signals(back), strat.generate_signals(data), check_freq=False)
        a, b = strat.backtest(back), strat.backtest(data)
        pd.testing.assert_series_equal(a.equity_curve, b.equity_curve, check_freq=False)
        assert a.trades == b.trades if isinstance(a.trades, list) else a.trades.equals(b.trades)


def test_dataset_is_a_backtest_parameter():
    import inspect
    assert "dataset" in studies.BACKTEST_PARAMS
    # «request»: the request is needed to read the chosen strategy's fields.
    assert set(studies.BACKTEST_PARAMS) == set(inspect.signature(main.BacktestRequest.__init__).parameters) - {"self", "request"}


def test_dataset_store_is_server_only():
    sys.path.insert(0, str(main.Path(__file__).resolve().parent.parent))
    from tools import build_static_site as b
    assert "utils/dataset_store.py" not in b.PY_FILES


# ------------------------------------------------------------------ Fixes after QA and review
FOREIGN = ("note.npz", "A" * 64 + ".npz", "a" * 63 + ".npz", "a" * 64 + ".tmp", "x.tmp",
           "a" * 64 + ".0123456789ABCDEF.tmp", "a" * 64 + ".npz.bak", "readme.txt")


def _put_foreign(root, old_time):
    for name in FOREIGN:
        (root / name).write_bytes(b"stranger" * 4096)          # heavy: they would matter if the cleanup looked at them
        os.utime(root / name, (old_time, old_time))


def test_cleanup_only_touches_files_of_the_store(tmp_path):
    root = tmp_path / "ds"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    _put_foreign(root, 1_000_000.0 - 3 * 3600)
    mine = root / f"{SHA_A}.0123456789abcdef.tmp"
    mine.write_bytes(b"x")
    os.utime(mine, (1_000_000.0 - 3 * 3600, 1_000_000.0 - 3 * 3600))
    clock = iter(1_000_000.0 + 10 * i for i in range(1000))
    s = DatasetStore(root, max_files=1, max_bytes=1, clock=lambda: next(clock))
    assert s.enabled
    assert not mine.exists()                                       # the archive's stale .tmp goes away
    frames = _frames(3)
    for f in frames:
        assert s.save(f, dataset_sha256(f), _meta())
    left = {p.name for p in root.iterdir()}
    assert left == set(FOREIGN) | {f"{dataset_sha256(frames[-1])}.npz"}


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_existing_folder_with_wide_permissions_is_refused(tmp_path, caplog):
    root = tmp_path / "ds"
    root.mkdir()
    root.chmod(0o755)
    with caplog.at_level(logging.WARNING):
        s = DatasetStore(root, max_files=10, max_bytes=10 * 1024 * 1024)
    assert not s.enabled and "0755" in s.disabled_reason
    assert root.stat().st_mode & 0o777 == 0o755                    # does not change it: it is not his
    assert any(r.levelname == "WARNING" and "0755" in r.getMessage() for r in caplog.records)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_existing_private_folder_is_used_as_it_is(tmp_path):
    root = tmp_path / "ds"
    root.mkdir()
    root.chmod(0o700)
    assert DatasetStore(root, max_files=10, max_bytes=10 * 1024 * 1024).enabled


def test_a_folder_created_by_the_store_is_private(tmp_path):
    s = DatasetStore(tmp_path / "a" / "b" / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    assert s.enabled
    if os.name == "posix":
        assert (tmp_path / "a" / "b" / "ds").stat().st_mode & 0o777 == 0o700


def test_save_recreates_a_missing_folder(tmp_path):
    import shutil
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    shutil.rmtree(tmp_path / "ds")
    data = _mock()
    sha = dataset_sha256(data)
    assert s.save(data, sha, _meta())
    assert s.load(sha, "SPY", "1d", "2y") is not None
    if os.name == "posix":
        assert (tmp_path / "ds").stat().st_mode & 0o777 == 0o700


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_save_does_not_use_a_recreated_folder_with_wide_permissions(tmp_path):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    (tmp_path / "ds").rmdir()
    (tmp_path / "ds").mkdir()
    (tmp_path / "ds").chmod(0o777)                                 # redone by others, open to everyone
    data = _mock()
    assert s.save(data, dataset_sha256(data), _meta()) is False
    assert list((tmp_path / "ds").iterdir()) == []


def test_save_replaces_an_unreadable_file(tmp_path):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    data = _mock()
    sha = dataset_sha256(data)
    path = tmp_path / "ds" / f"{sha}.npz"
    path.write_bytes(b"damaged")
    assert s.save(data, sha, _meta())
    got = s.load(sha, "SPY", "1d", "2y")
    assert got is not None and dataset_sha256(got[0]) == sha


def test_save_logs_a_debug_line_for_data_it_cannot_keep(tmp_path, caplog):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    data = _mock()
    aware = data.tz_localize("UTC")
    with caplog.at_level(logging.DEBUG, logger="quant.datasets"):
        assert s.save(aware, dataset_sha256(aware), _meta()) is False
    assert any(r.levelname == "DEBUG" and r.name == "quant.datasets" for r in caplog.records)
    assert list((tmp_path / "ds").glob("*.npz")) == []


@pytest.mark.parametrize("source", [None, "", 3, ["yahoo"]])
def test_a_file_without_a_valid_data_source_is_dropped(tmp_path, source):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    data = _mock()
    sha = dataset_sha256(data)
    s.save(data, sha, _meta())
    path = tmp_path / "ds" / f"{sha}.npz"
    with np.load(path, allow_pickle=False) as z:
        arrays = {k: z[k] for k in z.files}
    meta = json.loads(str(arrays["meta"][()]))
    meta["data_source"] = source
    arrays["meta"] = np.array(json.dumps(meta))
    with open(path, "wb") as fh:
        np.savez_compressed(fh, **arrays)
    assert s.load(sha, "SPY", "1d", "2y") is None
    assert not path.exists()


def test_source_and_annualization_come_from_the_saved_metadata(store, monkeypatch):
    # Saved as «yahoo»; today the fetcher would give the fallback mock (with different data): it is not called.
    q = {**BASE, "period": "60d", "interval": "5m"}
    data = _mock("SPY", "60d", "5m")
    sha = dataset_sha256(data)
    assert store.save(data, sha, _meta("SPY", "5m", "60d", "yahoo"))

    def fallback(symbol, period="2y", interval="1d", use_cache=True):
        out, info = Spy()(symbol, period, interval, use_cache)
        info.requested_source = "yahoo"                             # mock as a fallback
        return out, info

    spy = Spy()
    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", lambda *a, **k: (spy(*a, **k), fallback(*a, **k))[1])
    with _client() as client:
        r = client.get("/api/backtest", params={**q, "dataset": sha})
    assert r.status_code == 200, r.text
    body = r.json()
    assert spy.calls == 0
    assert body["data_source"] == "yahoo"
    bpy = df_mod.backtest_bars_per_year("SPY", "5m", "yahoo")
    assert bpy is not None and df_mod.backtest_bars_per_year("SPY", "5m", "mock") is None
    assert body["assumptions"]["annualization"] == {"bars_per_year": bpy, "method": "market"}
    expected = report.backtest_response(
        MovingAverageCrossover(StrategyParams(short_window=10, long_window=30, initial_capital=10_000.0,
                                              fee_bps=main.settings.fee_bps, slippage_bps=main.settings.slippage_bps,
                                              position_size_pct=100.0)),
        data, bpy, {"symbol": "SPY", "interval": "5m", "period": "60d", "data_source": "yahoo"})
    assert body["assumptions"]["dataset_sha256"] == sha
    assert body["metrics"] == json.loads(_dump(expected["metrics"]))


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_refused_folder_warning_is_written_once_per_reason(tmp_path, caplog):
    root = tmp_path / "ds"
    s = DatasetStore(root, max_files=10, max_bytes=10 * 1024 * 1024)
    frames = _frames(4)
    root.chmod(0o777)                                              # open by others: every save refuses

    def warnings():
        return [r for r in caplog.records if r.levelname == "WARNING" and r.name == "quant.datasets"]

    with caplog.at_level(logging.WARNING, logger="quant.datasets"):
        for f in frames[:3]:
            assert s.save(f, dataset_sha256(f), _meta()) is False
        assert len(warnings()) == 1 and "0777" in warnings()[0].getMessage()
        root.chmod(0o750)                                          # different reason: it writes
        assert s.save(frames[0], dataset_sha256(frames[0]), _meta()) is False
        assert len(warnings()) == 2 and "0750" in warnings()[1].getMessage()
        root.chmod(0o700)                                          # succeeded: the reason is reset
        assert s.save(frames[3], dataset_sha256(frames[3]), _meta())
        root.chmod(0o750)                                          # same failure as before, after a success
        assert s.save(frames[1], dataset_sha256(frames[1]), _meta()) is False
        assert len(warnings()) == 3
    root.chmod(0o700)


@pytest.mark.parametrize("source", ["x" * 41, "yahoo\nfake ERROR", "<script>", "mock;rm", "yahoo/../x"])
def test_data_source_must_be_short_plain_text(tmp_path, source):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    data = _mock()
    sha = dataset_sha256(data)
    s.save(data, sha, _meta(source=source))
    assert s.load(sha, "SPY", "1d", "2y") is None
    assert not (tmp_path / "ds" / f"{sha}.npz").exists()


@pytest.mark.parametrize("source", ["yahoo", "mock", "mock (fallback)", "snapshot", "yahoo_v2.1-x", "x" * 40])
def test_data_source_plain_values_are_kept(tmp_path, source):
    s = DatasetStore(tmp_path / "ds", max_files=10, max_bytes=10 * 1024 * 1024)
    data = _mock()
    sha = dataset_sha256(data)
    s.save(data, sha, _meta(source=source))
    got = s.load(sha, "SPY", "1d", "2y")
    assert got is not None and got[1]["data_source"] == source
