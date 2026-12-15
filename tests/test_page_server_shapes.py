# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
Shapes shared between server and page: the JSON that the dashboard reads.

* /api/status["standby"] (only on the backup server) with gate_skips and last_gate_at; /health["standby"]
  stays {active, primary_ok} because the sentinel reads it.
* GET /api/bot/equity?limit= → {"symbol", "initial_capital", "source", "rows": [...]}; source is
  "memory", "state_db" or "state_db+memory" (archive with failed writes completed from memory).
* utils.candle_checks.validate_ohlcv(data, interval, market) → dictionary of the candle quality;
  in /api/status["data"]["quality"] with block and window in addition (and error if the check failed).
"""

from __future__ import annotations

import ast
import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from config import Settings
from core.engine import EQUITY_ROW_FIELDS, TradingEngine
from core.standby import StandbyOptions, StandbyRelay
from utils.candle_checks import validate_ohlcv
from utils.data_fetcher import DataInfo, generate_mock_ohlcv

ROOT = Path(__file__).resolve().parent.parent

RELAY_KEYS = {
    # main's keys
    "active", "checks", "takes", "releases", "primary_ok", "last_error", "check_seconds", "down_seconds",
    "up_seconds",
    # the relay's times are on a monotonic clock (*_mono, seconds useful only as
    # differences) and in ISO UTC (*_at); last_check, last_ok, fail_since and ok_since are no longer there
    "last_check_mono", "last_ok_mono", "fail_since_mono", "ok_since_mono",
    "last_check_at", "last_ok_at", "fail_since_at", "ok_since_at",
    "gate_skips", "last_gate_at", "manual_stop", "probe_error", "take_in_seconds", "release_in_seconds",
}
BOT_EQUITY_KEYS = {"symbol", "initial_capital", "source", "rows"}
QUALITY_KEYS = {"ok", "bars", "interval", "market", "gaps", "nonpositive_prices", "high_below_low", "zero_volume",
            "last_bad_bar", "errors", "warnings"}


class _Engine:
    is_running = False

    async def start(self):
        self.is_running = True

    async def stop(self):
        self.is_running = False


# ------------------------------------------------------------------ Relay status
def test_relay_status_shape():
    relay = StandbyRelay("https://vm.example/health", _Engine(), StandbyOptions(), probe=lambda u, t: False)
    st = relay.status()
    assert set(st) == RELAY_KEYS
    assert st["gate_skips"] == 0 and st["last_gate_at"] is None and st["manual_stop"] is False
    json.dumps(st)


def test_relay_status_times_iso_and_monotonic():
    import asyncio

    answers = iter([False, False, True])
    now = [100.0]
    relay = StandbyRelay("https://vm.example/health", _Engine(), StandbyOptions(down_seconds=3600),
                         probe=lambda u, t: next(answers), clock=lambda: now[0])
    st = relay.status()
    assert st["last_check_at"] is None and st["last_check_mono"] is None
    asyncio.run(relay.check_once())
    now[0] += 60
    asyncio.run(relay.check_once())
    st = relay.status()
    assert st["fail_since_mono"] == 100.0 and st["last_check_mono"] == 160.0 and st["last_ok_mono"] is None
    first_fail = st["fail_since_at"]
    assert pd.Timestamp(first_fail) <= pd.Timestamp(st["last_check_at"])
    assert st["ok_since_at"] is None and st["last_ok_at"] is None
    now[0] += 60
    asyncio.run(relay.check_once())                      # VM up
    st = relay.status()
    assert st["fail_since_at"] is None and st["fail_since_mono"] is None
    assert st["ok_since_at"] == st["last_ok_at"] == st["last_check_at"] and st["ok_since_mono"] == 220.0


def test_relay_status_gate_counts_skips_and_time():
    relay = StandbyRelay("https://vm.example/health", _Engine(), StandbyOptions(), probe=lambda u, t: True)
    assert relay.gate() == "VM active: orders only on the VM"
    st = relay.status()
    assert st["gate_skips"] == 1 and isinstance(st["last_gate_at"], str)
    pd.Timestamp(st["last_gate_at"])          # readable ISO
    down = StandbyRelay("https://vm.example/health", _Engine(), StandbyOptions(), probe=lambda u, t: False)
    assert down.gate() is None and down.status()["gate_skips"] == 0


def test_health_standby_unchanged_for_the_sentinel(monkeypatch):
    """The sentinel (sentinel.yml) reads /health["standby"]: it must stay {active, primary_ok}."""
    import main

    fake = StandbyRelay("https://vm.example/health", main.engine,
                        StandbyOptions(check_seconds=3600, down_seconds=3600, up_seconds=3600, timeout_seconds=1),
                        probe=lambda u, t: True)
    monkeypatch.setattr(main, "relay", fake)
    with TestClient(main.app) as client:
        h = client.get("/health").json()
        assert set(h["standby"]) == {"active", "primary_ok"}
        assert set(client.get("/api/status").json()["standby"]) == RELAY_KEYS


# ------------------------------------------------------------------ Bot equity history
class _Reveal:
    last_source_used = "mock"

    def __init__(self, full, k):
        self.full, self.k = full, k

    def pin(self, *a):
        pass

    def now(self):
        return self.full.index[self.k - 1] + pd.Timedelta(minutes=30)

    def get_ohlcv_with_info(self, symbol, period, interval):
        df = self.full.iloc[: self.k].copy()
        fetched = (self.now() - pd.Timestamp(0)).total_seconds()
        return df, DataInfo(symbol=symbol, interval=interval, requested_source="mock", source="mock",
                            rows=len(df), last_bar=df.index[-1].isoformat(), fetched_at=fetched)


def test_bot_equity_shape_two_cycles_two_rows():
    full = generate_mock_ohlcv("X", "60d", "1h")
    cfg = replace(Settings(), symbol="X", data_interval="1h", data_period="60d", broker="paper", state_db_path="")
    fetcher = _Reveal(full, 80)
    eng = TradingEngine(cfg, fetcher=fetcher, clock=fetcher.now)
    for _ in range(2):
        eng.run_cycle()
        fetcher.k += 1
    out = eng.equity(500)
    assert set(out) == BOT_EQUITY_KEYS and out["source"] == "memory" and out["symbol"] == "X"
    assert out["initial_capital"] == cfg.initial_capital
    assert len(out["rows"]) == 2 and all(set(r) == set(EQUITY_ROW_FIELDS) for r in out["rows"])
    assert out["rows"][-1]["equity"] == eng.broker.get_account()["equity"]
    assert eng.equity(1)["rows"] == out["rows"][-1:]
    json.dumps(out)


def test_bot_equity_endpoint(monkeypatch):
    import main

    with TestClient(main.app) as client:
        r = client.get("/api/bot/equity", params={"limit": 3})
        assert r.status_code == 200 and set(r.json()) == BOT_EQUITY_KEYS
        assert client.get("/api/bot/equity", params={"limit": 0}).status_code == 422


# ------------------------------------------------------------------ Candle quality
def test_quality_shape_clean_series():
    data = generate_mock_ohlcv("BTC-USD", "5d", "5m")
    q = validate_ohlcv(data, "5m", "crypto")
    assert set(q) == QUALITY_KEYS | {"calendar", "suspicious_bars", "last_suspicious_bar"}                   # the calendar is added too
    assert q["ok"] is True and q["bars"] == len(data) and q["errors"] == []
    json.dumps(q)


def test_quality_errors_and_warnings():
    data = generate_mock_ohlcv("BTC-USD", "5d", "1h").iloc[:50].copy()
    data.iloc[10, data.columns.get_loc("close")] = 0.0
    data.iloc[20, data.columns.get_loc("high")] = data["low"].iloc[20] - 1
    data.iloc[30, data.columns.get_loc("volume")] = 0
    data = data.drop(data.index[40])
    q = validate_ohlcv(data, "1h", "crypto")
    assert q["ok"] is False
    assert (q["nonpositive_prices"], q["high_below_low"], q["zero_volume"], q["gaps"]) == (1, 1, 1, 1)
    assert len(q["errors"]) == 2 and len(q["warnings"]) == 2
    assert q["last_bad_bar"] == data.index[20].isoformat()


def test_quality_is_pure_module():
    """It ends up in the static site (Pyodide): no network, config or FastAPI at module level."""
    tree = ast.parse((ROOT / "utils" / "candle_checks.py").read_text(encoding="utf-8"))
    names = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or "").split(".")[0])
    assert names <= {"__future__", "re", "numpy", "pandas"}, names


def test_quality_in_status_with_block_and_window(monkeypatch):
    """/api/status["data"]["quality"]: quality keys plus block (DATA_QUALITY_BLOCK) and window (candles that decide
    the orders: {bars, ok, errors}); if the check fails, empty quality dictionary with ok None plus error."""
    full = generate_mock_ohlcv("X", "60d", "1h")
    cfg = replace(Settings(), symbol="X", data_interval="1h", data_period="60d", broker="paper", state_db_path="")
    fetcher = _Reveal(full, 80)
    eng = TradingEngine(cfg, fetcher=fetcher, clock=fetcher.now)
    eng.run_cycle()
    q = eng.status()["data"]["quality"]
    # calendar, block_reasons, blocked_since and window.recent_gaps in addition
    assert set(q) == QUALITY_KEYS | {"calendar", "suspicious_bars", "last_suspicious_bar", "block", "window", "block_reasons", "blocked_since"}
    assert set(q["window"]) == {"bars", "ok", "errors", "recent_gaps", "suspicious_bar"}
    import core.engine as ce

    monkeypatch.setattr(ce, "validate_ohlcv", lambda *a: 1 / 0)
    fetcher.k += 1
    eng.run_cycle()
    q = eng.status()["data"]["quality"]
    assert set(q) == QUALITY_KEYS | {"calendar", "suspicious_bars", "last_suspicious_bar", "block", "window", "error", "block_reasons", "blocked_since"}
    assert q["ok"] is None and q["block_reasons"] == [] and q["window"]["recent_gaps"] is None


@pytest.mark.parametrize("bad", ["crypt", None])
def test_quality_unknown_market(bad):
    with pytest.raises(ValueError):
        validate_ohlcv(pd.DataFrame({"close": [1.0]}, index=pd.DatetimeIndex(["2024-01-01"])), "1d", bad)


def test_quality_nan_counts_as_bad_price():
    idx = pd.date_range("2024-01-01", periods=3, freq="D")
    df = pd.DataFrame({"open": [1, np.nan, 1], "high": [2, 2, 2], "low": [1, 1, 1], "close": [1, 1, 1],
                       "volume": [5, 5, 5]}, index=idx)
    q = validate_ohlcv(df, "1d", "crypto")
    assert q["ok"] is False and q["nonpositive_prices"] == 1
