# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""QA: edge cases not covered by the main tests (no network)."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import config
from config import BOT_RULE_KEYS, Settings
from strategy.research import gap_study

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in BOT_RULE_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BOT_RULES_FILE", "off")


def _vals(s):
    return {k: v["value"] for k, v in s.rules_status()["values"].items()}


def _write(tmp_path, content, raw=None):
    p = tmp_path / "r.json"
    p.write_bytes(raw if raw is not None else (content if isinstance(content, str) else json.dumps(content)).encode())
    return p


# ------------------------------------------------------------------
def test_repo_file_gives_the_same_configuration_as_no_file(monkeypatch):
    off = _vals(Settings())
    monkeypatch.delenv("BOT_RULES_FILE")          # the repo's default file
    s = Settings()
    assert _vals(s) == off
    assert s.rules_status()["file"] == "config/bot.json"
    assert set(s.rules_status()["values"][k]["source"] for k in BOT_RULE_KEYS) == {"file"}
    assert s.rules_status()["sha256"] == hashlib.sha256((ROOT / "config" / "bot.json").read_bytes()).hexdigest()


def test_empty_bot_rules_file_means_the_default_file(monkeypatch):
    monkeypatch.setenv("BOT_RULES_FILE", "  ")
    assert Settings().rules_status()["file"] == "config/bot.json"


def test_bom_file_loads_and_sha_is_of_the_raw_bytes(monkeypatch, tmp_path):
    raw = b"\xef\xbb\xbf" + json.dumps({"FEE_BPS": 9}).encode()
    monkeypatch.setenv("BOT_RULES_FILE", str(_write(tmp_path, None, raw)))
    s = Settings()
    assert s.fee_bps == 9.0
    assert s.rules_status()["sha256"] == hashlib.sha256(raw).hexdigest()


def test_file_changed_in_place_is_reread(monkeypatch, tmp_path):
    p = _write(tmp_path, {"FEE_BPS": 9})
    monkeypatch.setenv("BOT_RULES_FILE", str(p))
    assert Settings().fee_bps == 9.0
    p.write_text(json.dumps({"FEE_BPS": 11}))
    assert Settings().fee_bps == 11.0


@pytest.mark.parametrize("content", [{"SHORT_WINDOW": True}, {"FEE_BPS": True}, {"FEE_BPS": None},
                                     {"SYMBOL": None}, {"STRATEGY_PARAMS": []}, {"STOP_LOSS_PCT": "5"},
                                     {"SHORT_WINDOW": 20.5}])
def test_odd_types_are_rejected_with_the_key_name(monkeypatch, tmp_path, content):
    monkeypatch.setenv("BOT_RULES_FILE", str(_write(tmp_path, content)))
    with pytest.raises(ValueError) as e:
        Settings()
    assert next(iter(content)) in str(e.value)


@pytest.mark.parametrize("raw", [b"", b"\xff\xfe\x00bad", b"[" * 100000, b'{"FEE_BPS": -Infinity}'])
def test_garbage_files_give_a_clear_error_not_a_crash(monkeypatch, tmp_path, raw):
    monkeypatch.setenv("BOT_RULES_FILE", str(_write(tmp_path, None, raw)))
    with pytest.raises(ValueError):
        Settings()


def test_unreadable_path_that_is_a_directory_is_an_error(monkeypatch, tmp_path):
    monkeypatch.setenv("BOT_RULES_FILE", str(tmp_path))
    with pytest.raises(ValueError):
        Settings()


def test_env_wins_even_when_file_value_is_invalid_for_the_same_key_order(monkeypatch, tmp_path):
    monkeypatch.setenv("BOT_RULES_FILE", str(_write(tmp_path, {"FEE_BPS": 9, "LONG_WINDOW": 100})))
    monkeypatch.setenv("FEE_BPS", "3")
    s = Settings()
    assert s.fee_bps == 3.0 and s.long_window == 100
    src = {k: v["source"] for k, v in s.rules_status()["values"].items()}
    assert src["FEE_BPS"] == "environment" and src["LONG_WINDOW"] == "file" and src["SYMBOL"] == "default"


def test_import_config_loads_config_py_and_repo_file_is_valid_in_a_subprocess():
    assert config.__file__.endswith("config.py")
    env = {k: v for k, v in os.environ.items() if k not in BOT_RULE_KEYS}
    env.pop("BOT_RULES_FILE", None)
    r = subprocess.run([sys.executable, "-c", "import config; print(config.Settings().rules_status()['file'])"],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "config/bot.json"


def test_no_api_keys_in_the_rules_file():
    text = (ROOT / "config" / "bot.json").read_text()
    assert not any(w in text.upper() for w in ("KEY", "SECRET", "TOKEN", "PASSWORD"))


# ------------------------------------------------------------------
def _df(open_, close):
    idx = pd.date_range("2024-01-01", periods=len(close), freq="D")
    o, c = np.asarray(open_, float), np.asarray(close, float)
    return pd.DataFrame({"open": o, "high": np.maximum(o, c), "low": np.minimum(o, c), "close": c, "volume": 1.0}, index=idx)


def _g(df, **kw):
    return gap_study(df, fee_bps=kw.get("fee", 0.0), slippage_bps=kw.get("slip", 0.0))


@pytest.mark.parametrize("n", [1, 2])
def test_short_series_do_not_crash(n):
    out = _g(_df([100.0] * n, [100.0] * n))
    assert all(r["events"] == 0 for r in out["rows"])
    assert all(r["sample_warning"] for r in out["rows"])
    assert out["days"] <= 1


def test_empty_frame_does_not_crash():
    out = _g(_df([], []))
    assert out["days"] == 0 and out["start"] is None and out["events"] == []


def test_gap_exactly_on_the_threshold_counts_and_just_below_does_not():
    out = _g(_df([100, 98, 100, 98.01], [100, 100, 100, 100]))
    # t=1: exactly -2% gap (event); t=3: -1.99% gap (no)
    row = next(r for r in out["rows"] if r["threshold"] == 2 and r["direction"] == "down")
    assert row["events"] == 1


def test_zero_or_nan_open_days_are_skipped_not_errors():
    out = _g(_df([100, 0.0, np.nan, 95.0], [100, 100, 100, 100]))
    assert out["days"] == 1
    assert sum(r["events"] for r in out["rows"]) == 2  # only the -5% at t=3 counts for the thresholds 2 and 4


@pytest.mark.xfail(strict=True, reason="minor flaw: for NaN/Infinity in the file the message does not report the key's name")
def test_nan_in_the_file_names_the_key(monkeypatch, tmp_path):
    monkeypatch.setenv("BOT_RULES_FILE", str(_write(tmp_path, '{"FEE_BPS": NaN}')))
    with pytest.raises(ValueError, match="FEE_BPS"):
        Settings()
