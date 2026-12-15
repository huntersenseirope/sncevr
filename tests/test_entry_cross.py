"""
ENTRY_AFTER_NEW_CROSS: after a start no BUY until the signal goes from 0 to 1.

* the 0 that «arms» the cross counts only on real data and with orders not suspended;
* in the VM-less bot (tools/bot_once.py) every run is a new process: the wait goes through status.json
  (`entry_await_cross`) and, in an older state without the field, it is deduced from the last saved signal.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pandas as pd
import pytest

import core.engine as engine_mod
from config import Settings
from core.engine import TradingEngine
from tools import bot_once
from utils.data_fetcher import DataInfo, generate_mock_ohlcv

FULL = generate_mock_ohlcv("X", "60d", "1h")


class _Reveal:
    last_source_used = "mock"

    def __init__(self, k=80):
        self.k, self.requested = k, "mock"

    def pin(self, *a):
        pass

    def now(self):
        return FULL.index[self.k - 1] + pd.Timedelta(minutes=30)

    def get_ohlcv_with_info(self, symbol, period, interval):
        df = FULL.iloc[: self.k].copy()
        self.k += 1
        fetched = (self.now() - pd.Timestamp(0)).total_seconds()
        return df, DataInfo(symbol=symbol, interval=interval, requested_source=self.requested, source="mock",
                            rows=len(df), last_bar=df.index[-1].isoformat(), fetched_at=fetched)


def _engine(monkeypatch, signals, **changes):
    cfg = replace(Settings(), data_source="mock", symbol="X", data_interval="1h", data_period="60d",
                  broker="paper", state_db_path="", entry_after_new_cross=True, **changes)
    fetcher = _Reveal()
    eng = TradingEngine(cfg, fetcher=fetcher, clock=fetcher.now)
    seq = list(signals)
    monkeypatch.setattr(eng.strategy, "latest_signal", lambda data: {
        "timestamp": data.index[-1].isoformat(), "close": float(data["close"].iloc[-1]),
        "signal": seq[min(eng.cycles, len(seq) - 1)], "action": "HOLD"})
    return eng, fetcher


def test_zero_on_fallback_data_does_not_arm(monkeypatch):
    eng, fetcher = _engine(monkeypatch, [0, 1])
    fetcher.requested = "yahoo"                       # fallback mock series: orders suspended
    sig = eng.run_cycle()
    assert sig["orders_blocked"] and eng._await_cross is True
    fetcher.requested = "mock"
    sig = eng.run_cycle()
    assert sig["action"] == "HOLD" and "new cross" in sig["skipped"]


def test_zero_with_orders_blocked_does_not_arm(monkeypatch):
    from core.pipeline import RiskDecision

    eng, _ = _engine(monkeypatch, [0, 1])
    real = eng.risk.review
    calls = {"n": 0}

    def review(target, ctx):
        calls["n"] += 1
        d = real(target, ctx)
        return RiskDecision(d.target, "stopped for test", d.note) if calls["n"] == 1 else d

    eng.risk.review = review
    assert eng.run_cycle()["orders_blocked"] == "stopped for test"
    assert eng._await_cross is True
    assert eng.run_cycle()["action"] == "HOLD"


def test_zero_on_good_data_arms(monkeypatch):
    eng, _ = _engine(monkeypatch, [0, 1])
    eng.run_cycle()
    assert eng._await_cross is False
    assert eng.run_cycle()["action"] == "BUY"


# ------------------------------------------------------------- bot without a VM
@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_SOURCE", "mock")
    monkeypatch.setenv("SYMBOL", "BTC-USD")
    monkeypatch.setenv("DATA_INTERVAL", "1h")
    monkeypatch.setenv("DATA_PERIOD", "60d")
    monkeypatch.setenv("INITIAL_CAPITAL", "10000")
    monkeypatch.setenv("ENTRY_AFTER_NEW_CROSS", "true")
    return tmp_path / "state"


def _signals(monkeypatch, seq):
    """Signal of run n = seq[n]: read from the saved cycle count (every run is a new process)."""
    it = iter(seq)

    def latest(self, data):
        return {"timestamp": data.index[-1].isoformat(), "close": float(data["close"].iloc[-1]),
                "signal": next(it), "action": "HOLD"}

    monkeypatch.setattr(engine_mod.MovingAverageCrossover, "latest_signal", latest)
    # always-new key: every run evaluates the signal again
    monkeypatch.setattr(TradingEngine, "_signal_key", lambda self, closed, info: {"n": next(counter)})


counter = iter(range(10**6))


def _status(env):
    return json.loads((env / "status.json").read_text())


def test_bot_once_carries_the_wait_between_runs(env, monkeypatch):
    _signals(monkeypatch, [1, 1, 0, 1])
    actions = []
    for _ in range(4):
        assert bot_once.main(["--state-dir", str(env)]) == 0
        st = _status(env)
        actions.append((st["last_signal"]["action"], st["entry_await_cross"]))
    assert actions == [("HOLD", True), ("HOLD", True), ("HOLD", False), ("BUY", False)]


def test_bot_once_old_state_deduces_the_wait_from_the_saved_signal(env, monkeypatch):
    _signals(monkeypatch, [0, 1])
    assert bot_once.main(["--state-dir", str(env)]) == 0
    st = _status(env)
    st.pop("entry_await_cross")                         # state of an older version
    assert st["last_signal"]["signal"] == 0 and not st["last_signal"]["orders_blocked"]
    (env / "status.json").write_text(json.dumps(st))
    assert bot_once.main(["--state-dir", str(env)]) == 0
    assert _status(env)["last_signal"]["action"] == "BUY"


def test_bot_once_old_state_with_signal_1_keeps_waiting(env, monkeypatch):
    _signals(monkeypatch, [1, 1])
    assert bot_once.main(["--state-dir", str(env)]) == 0
    st = _status(env)
    st.pop("entry_await_cross")
    (env / "status.json").write_text(json.dumps(st))
    assert bot_once.main(["--state-dir", str(env)]) == 0
    assert _status(env)["last_signal"]["action"] == "HOLD"


def test_bot_once_without_the_option_writes_nothing(env, monkeypatch):
    monkeypatch.setenv("ENTRY_AFTER_NEW_CROSS", "")
    assert bot_once.main(["--state-dir", str(env)]) == 0
    assert "entry_await_cross" not in _status(env)
