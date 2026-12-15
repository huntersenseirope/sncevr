"""
Anomalous candle (integration): `utils.candle_checks.suspicious_bars`, the
`suspicious_bars` field of `validate_ohlcv` and the bot's behavior. Candles built by hand or mock, no network.
"""

from __future__ import annotations

import logging
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main
from config import Settings
from core.engine import QUALITY_BLOCK_REASONS, TradingEngine
from core.pipeline import NoRisk
from execution.broker import STATUS_FILLED, PaperBroker
from strategy.lookahead import assert_no_lookahead
from strategy.quant_model import BaseStrategy, StrategyParams
from tests.conftest import FixedSignal
from tests.test_event_driven import _ReplayFetcher
from utils import candle_checks
from utils import data_fetcher as df_mod
from utils.candle_checks import REPORT_KEYS, report_skeleton, suspicious_bars, validate_ohlcv
from utils.data_fetcher import generate_mock_ohlcv
from web import static_api

SPIKE = 1.15


# ------------------------------------------------------------------ Helpers
def _frame(close, start="2025-01-06", freq="5min") -> pd.DataFrame:
    close = np.asarray(close, dtype=float)
    idx = pd.date_range(start, periods=len(close), freq=freq)
    open_ = np.concatenate([[close[0]], close[:-1]])
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) + 0.01, "low": np.minimum(open_, close) - 0.01,
                         "close": close, "volume": 1_000.0}, index=idx)


def _wave(n=60) -> np.ndarray:
    """Close at 100 with an oscillation of ±0.05 (MAD below the 0.1% minimum)."""
    return 100.0 + 0.05 * np.sin(np.arange(n))


def _spiked(i=40, factor=SPIKE, n=60, stay=False) -> pd.DataFrame:
    close = _wave(n)
    if stay:
        close[i:] *= factor
    else:
        close[i] *= factor
    return _frame(close)


# ------------------------------------------------------------------ a) the mask and the report
def test_mock_5m_series_with_one_spike_flags_only_that_bar():
    data = generate_mock_ohlcv("BTC-USD", "5d", "5m")
    assert not suspicious_bars(data).any()
    i = len(data) - 30
    data.iloc[i, data.columns.get_loc("close")] *= SPIKE
    mask = suspicious_bars(data)
    assert mask.dtype == bool and np.flatnonzero(mask).tolist() == [i]
    report = validate_ohlcv(data, "5m", "crypto", symbol="BTC-USD")
    assert report["suspicious_bars"] == 1 and report["last_suspicious_bar"] == data.index[i].isoformat()
    assert any("1 anomalous candle" in w and data.index[i].isoformat() in w for w in report["warnings"])
    assert report["ok"] is True and report["errors"] == []


def test_report_keys_and_skeleton_carry_the_new_fields():
    assert "suspicious_bars" in REPORT_KEYS and "last_suspicious_bar" in REPORT_KEYS
    sk = report_skeleton("5m", "crypto")
    assert sk["suspicious_bars"] is None and sk["last_suspicious_bar"] is None
    assert set(REPORT_KEYS) == set(validate_ohlcv(_frame(_wave()), "5m", "crypto"))


def test_default_symbols_have_no_suspicious_bars_in_5m_and_1h_mock():
    for symbol in ("SPY", "BTC-USD", "EURUSD=X", "QQQ", "AAPL"):
        for interval, period in (("5m", "60d"), ("1h", "2y")):
            data = generate_mock_ohlcv(symbol, period, interval)
            assert not suspicious_bars(data).any(), (symbol, interval)


# ------------------------------------------------------------------ b) a real jump that stays
def test_a_level_that_stays_flags_only_the_first_bar():
    mask = suspicious_bars(_spiked(40, stay=True))
    assert np.flatnonzero(mask).tolist() == [40]


# ------------------------------------------------------------------ c) flat series
def test_flat_series_and_the_minimum_mad():
    flat = _frame(np.full(60, 100.0))
    assert not suspicious_bars(flat).any()
    step = np.full(60, 100.0)
    step[40] = 100.5                                    # +0.5%: below 8 × 0.1%
    assert not suspicious_bars(_frame(step)).any()
    step[40] = 101.0                                    # +1%: above the minimum threshold
    assert np.flatnonzero(suspicious_bars(_frame(step))).tolist() == [40]


def test_first_bars_and_non_finite_closes_are_never_flagged():
    close = _wave()
    close[5] = 150.0                                    # within the first 20 candles
    close[30] = np.nan
    mask = suspicious_bars(_frame(close))
    assert not mask[:20].any() and not mask[30]


# ------------------------------------------------------------------ d) daily and longer
@pytest.mark.parametrize("interval, freq", [("1d", "D"), ("1wk", "W")])
def test_daily_and_longer_candles_are_not_checked(interval, freq):
    close = _wave()
    close[40] *= SPIKE
    report = validate_ohlcv(_frame(close, freq=freq), interval, "stocks")
    assert report["suspicious_bars"] is None and report["last_suspicious_bar"] is None
    assert not any("anomal" in w for w in report["warnings"])


# ------------------------------------------------------------------ f) no look-ahead
def test_truncation_gives_the_same_mask_and_the_check_passes():
    data = generate_mock_ohlcv("BTC-USD", "5d", "5m").iloc[-400:]
    data.iloc[100, data.columns.get_loc("close")] *= SPIKE
    data.iloc[120, data.columns.get_loc("close")] *= 0.8
    full = suspicious_bars(data)
    assert full.sum() == 2
    for t in range(len(data)):
        assert suspicious_bars(data.iloc[: t + 1])[-1] == full[t], t

    class MaskSignal(BaseStrategy):
        name = "suspicious_mask"

        def generate_signals(self, d: pd.DataFrame) -> pd.DataFrame:
            df = d.copy()
            df["signal"] = suspicious_bars(d).astype(int)
            df["position"] = df["signal"].diff().fillna(0).astype(int)
            return df

    assert_no_lookahead(MaskSignal(StrategyParams()), data.iloc[:150], samples=20)


# ------------------------------------------------------------------ The bot
class Bot:
    """Engine on 5-minute candles: `cycle(t)` = cycle right after the close of candle t."""

    def __init__(self, close, sig, *, low=None, **cfg_changes):
        data = _frame(close)
        if low is not None:
            data["low"] = np.minimum(data["low"], low)
        data["sig"] = np.asarray(sig, dtype=int)
        base = dict(symbol="BTC-USD", data_source="mock", data_interval="5m", data_period="5d",
                    initial_capital=10_000.0, fee_bps=0.0, slippage_bps=0.0, position_size_pct=100.0,
                    trade_quantity=0.0)
        self.cfg = replace(Settings(), **{**base, **cfg_changes})
        self.data = data
        self.now = {"t": data.index[0]}
        self.fetcher = _ReplayFetcher(data, clock=lambda: self.now["t"])
        self.broker = PaperBroker(initial_cash=10_000.0, fee_bps=0.0, slippage_bps=0.0)
        params = StrategyParams(short_window=1, long_window=2, fee_bps=0.0, slippage_bps=0.0,
                                stop_loss_pct=self.cfg.stop_loss_pct)
        self.engine = TradingEngine(self.cfg, strategy=FixedSignal(params), fetcher=self.fetcher, broker=self.broker,
                                    risk=None if self.cfg.risk_stop_loss_pct else NoRisk(),
                                    clock=lambda: self.now["t"])

    def cycle(self, t):
        self.fetcher.t = t
        self.now["t"] = self.data.index[t] + pd.Timedelta(minutes=7)
        return self.engine.run_cycle()

    @property
    def sells(self):
        return [o for o in self.broker.orders if o.side == "SELL" and o.status == STATUS_FILLED]

    @property
    def buys(self):
        return [o for o in self.broker.orders if o.side == "BUY" and o.status == STATUS_FILLED]


def test_a_suspicious_last_bar_blocks_the_new_buy_for_that_cycle_only(caplog):
    close = _wave()
    close[40] *= SPIKE
    sig = [0] * 40 + [1] * 20
    bot = Bot(close, sig)
    for t in range(30, 40):
        assert bot.cycle(t)["orders_blocked"] is None
    with caplog.at_level(logging.WARNING, logger="core.engine"):
        signal = bot.cycle(40)
        bot.cycle(40)                                   # same candle: the warning does not repeat
    assert not bot.buys and signal["action"] == "HOLD"
    assert "anomalous candle 2025-01-06T03:20:00" in signal["orders_blocked"]
    assert "DATA_QUALITY_BLOCK" not in signal["orders_blocked"]
    quality = bot.engine.status()["data"]["quality"]
    assert quality["block_reasons"] == ["suspicious_bar"] and quality["window"]["suspicious_bar"] == "2025-01-06T03:20:00"
    assert "suspicious_bar" in QUALITY_BLOCK_REASONS
    warned = [r for r in caplog.records if r.levelno == logging.WARNING and r.getMessage().startswith("Anomalous candle")]
    assert len(warned) == 1
    assert bot.cycle(41)["orders_blocked"] is None and len(bot.buys) == 1


def test_with_the_block_on_the_text_says_that_exits_wait():
    close = _wave()
    close[40] *= SPIKE
    bot = Bot(close, [0] * 40 + [1] * 20, data_quality_block=True)
    text = bot.cycle(40)["orders_blocked"]
    assert "anomalous candle" in text and "DATA_QUALITY_BLOCK" in text and "exits" in text
    assert TradingEngine.exits_wait(bot.engine.status()["data"]["quality"]) is True


def _held(close, sig, **cfg):
    """Bot with a position open at candle 35 (signal 1 from there)."""
    bot = Bot(close, sig, **cfg)
    for t in range(30, 36):
        bot.cycle(t)
    assert len(bot.buys) == 1
    return bot


def test_signal_exit_on_a_suspicious_bar_waits_one_cycle_only_with_the_block_on():
    close = _wave()
    close[40] *= SPIKE
    sig = [0] * 35 + [1] * 5 + [0] * 20
    on = _held(close, sig, data_quality_block=True)
    for t in range(36, 40):
        on.cycle(t)
    signal = on.cycle(40)
    assert not on.sells and "anomalous candle" in signal["skipped"]
    on.cycle(41)
    assert len(on.sells) == 1
    off = _held(close, sig)
    for t in range(36, 41):
        off.cycle(t)
    assert len(off.sells) == 1


def _glitch(bot, i=40):
    """The wrong tick stays in the close of candle i, but the next candle opens at the normal price."""
    d, row = bot.data, i + 1
    open_ = d["close"].iloc[i - 1]
    d.iloc[row, d.columns.get_loc("open")] = open_
    d.iloc[row, d.columns.get_loc("high")] = max(open_, d["close"].iloc[row]) + 0.01
    d.iloc[row, d.columns.get_loc("low")] = min(open_, d["close"].iloc[row]) - 0.01


def test_strategy_stop_skips_the_suspicious_bar_and_the_protection_stop_does_not():
    close = _wave()
    close[40] *= 0.85                                   # wrong tick downward, then the price comes back
    sig = [0] * 35 + [1] * 25
    on = _held(close, sig, data_quality_block=True, stop_loss_pct=5.0)
    _glitch(on)
    for t in range(36, 40):
        on.cycle(t)
    on.cycle(40)
    assert not on.sells
    on.cycle(41)
    on.cycle(42)
    assert not on.sells                                 # the anomalous candle does not trigger the stop, not even afterwards
    assert on.engine.exits.trade["checked_through"] == on.data.index[42].isoformat()
    # If the price stays low, the stop triggers at candle 41, on candle 41.
    low = _wave()
    low[40:] *= 0.85
    stay = _held(low, sig, data_quality_block=True, stop_loss_pct=5.0)
    for t in range(36, 41):
        stay.cycle(t)
    assert not stay.sells
    stay.cycle(41)
    (sell,) = stay.sells
    assert sell.reason == "stop_loss"
    assert stay.engine.exits.last_exit["bar"] == stay.data.index[41].isoformat()
    # Protections' stop: always passes, even on the suspicious candle.
    prot = _held(close, sig, data_quality_block=True, risk_stop_loss_pct=3.0)
    for t in range(36, 40):
        prot.cycle(t)
    assert not prot.sells
    prot.cycle(40)
    (sell,) = prot.sells
    assert sell.reason == "risk_stop_loss"
    # Block off: the strategy's stop passes at once.
    off = _held(close, sig, stop_loss_pct=5.0)
    for t in range(36, 41):
        off.cycle(t)
    assert [o.reason for o in off.sells] == ["stop_loss"]


class _FakeRisk:
    """Protection that always emits an exit with the given reason (like the daily limits of PR #16)."""

    def __init__(self, reason):
        self.reason = reason

    def review(self, target, context):
        from core.pipeline import RiskDecision, Target
        return RiskDecision(Target(target.symbol, 0.0, self.reason) if target is not None else None, None)


@pytest.mark.parametrize("reason", ["risk_daily_loss", "risk_daily_profit", "fake_reason", "risk_stop_loss"])
def test_an_exit_with_any_risk_reason_is_never_postponed(reason):
    close = _wave()
    close[40] *= SPIKE
    bot = _held(close, [0] * 35 + [1] * 25, data_quality_block=True)
    for t in range(36, 40):
        bot.cycle(t)
    assert not bot.sells
    bot.engine.risk = _FakeRisk(reason)
    bot.cycle(40)
    assert len(bot.sells) == 1                          # sold at once, on the anomalous candle


# ------------------------------------------------------------------ g) backtest and site without a server
@pytest.fixture
def spiked_mock(monkeypatch):
    now = pd.Timestamp("2026-11-27 13:37:11")
    monkeypatch.setattr(df_mod, "utc_now", lambda: now)
    real = df_mod.generate_mock_ohlcv

    def fake(*args, **kwargs):
        data = real(*args, **kwargs)
        if len(data) > 400:
            data.iloc[len(data) - 200, data.columns.get_loc("close")] *= SPIKE
        return data

    monkeypatch.setattr(df_mod, "generate_mock_ohlcv", fake)
    monkeypatch.setattr(static_api, "generate_mock_ohlcv", fake, raising=False)
    main.engine.fetcher.clear_cache()
    yield
    main.engine.fetcher.clear_cache()


def test_backtest_reports_the_count_and_keeps_the_results(spiked_mock, monkeypatch):
    q = {"symbol": "BTC-USD", "interval": "5m", "period": "5d", "short_window": 10, "long_window": 30}
    with TestClient(main.app) as client:
        api = client.get("/api/backtest", params=q).json()
        site = static_api.backtest(q, None)
        quality = api["assumptions"]["candle_quality"]
        assert quality["suspicious_bars"] == 1 and quality["last_suspicious_bar"]
        assert site["assumptions"]["candle_quality"] == quality
        monkeypatch.setattr(candle_checks, "suspicious_bars", lambda d, *a, **k: np.zeros(len(d), dtype=bool))
        off = client.get("/api/backtest", params=q).json()
    assert off["assumptions"]["candle_quality"]["suspicious_bars"] == 0
    for key in ("metrics", "equity_curve", "trades", "round_trips"):
        assert api[key] == off[key]
