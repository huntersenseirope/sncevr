# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
Volatility sizing: `VolatilitySizer` of core/pipeline.py,
used by the bot (`TradingEngine`, SIZER=volatility) and by the event-driven backtest (`volatility=`), with Wilder's ATR
of the signal candle (never of the forming one or of the execution one).
"""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backtest.event_driven import parity_report, run_event_backtest
from config import Settings
from core.engine import TradingEngine
from core.pipeline import (
    AccountView,
    FixedQuantitySizer,
    MarketView,
    NoRisk,
    OrderIntent,
    PercentOfCashSizer,
    Sizing,
    Target,
    VolatilitySizer,
    fit_quantity,
    sizer_from_settings,
)
from execution.broker import PaperBroker
from strategy.indicators import atr
from strategy.quant_model import BaseStrategy, MovingAverageCrossover, StrategyParams
from utils.data_fetcher import DataInfo, generate_mock_ohlcv
from web import static_api
from web.report import SIZER_CHOICES, check_sizing


def _account(cash=10_000.0, fee=0.0, slip=0.0) -> AccountView:
    return AccountView(cash=cash, position=0.0, fee_bps=fee, slippage_bps=slip)


def _sizer(risk=1.0, mult=2.0, window=14, cap=100.0) -> VolatilitySizer:
    return VolatilitySizer(risk, mult, window, cap)


def _qty(sizing: Sizing) -> float:
    assert sizing.intent is not None, sizing.skipped
    return sizing.intent.quantity


# ------------------------------------------------------------------ 1. Calculations by hand
@pytest.mark.parametrize("atr_value, expected", [(50.0, 1.0), (100.0, 0.5), (25.0, 2.0)])
def test_quantity_by_hand(atr_value, expected):
    # cash 10,000, risk 1% = 100; stop at 2 × ATR: 100 / (2 × ATR) units.
    got = _sizer().size(Target("X", 1.0), 100.0, _account(), MarketView(atr=atr_value, bar="2026-01-02T00:00:00"))
    assert got == Sizing(OrderIntent("X", "BUY", expected, 100.0, "signal"))


def test_fee_does_not_change_the_risk_quantity_below_the_cap():
    got = _sizer().size(Target("X", 1.0), 100.0, _account(fee=5.0), MarketView(atr=50.0))
    assert _qty(got) == 1.0


def test_quantity_is_rounded_down_to_six_decimals():
    # 100 / (3 × 7) = 4.7619047…: rounded down, never up.
    got = _sizer(mult=3.0).size(Target("X", 1.0), 100.0, _account(), MarketView(atr=7.0))
    assert _qty(got) == 4.761904


def test_target_weight_scales_the_risk():
    got = _sizer().size(Target("X", 0.5), 100.0, _account(), MarketView(atr=50.0))
    assert _qty(got) == 0.5


# ------------------------------------------------------------------ 2. Share cap
@pytest.mark.parametrize("atr_value", [0.01, 0.0])
@pytest.mark.parametrize("cap", [100.0, 40.0])
@pytest.mark.parametrize("fee, slip", [(0.0, 0.0), (5.0, 3.0), (17.0, 11.0)])
def test_cap_equals_percent_of_cash_sizer(atr_value, cap, fee, slip):
    # Tiny or zero ATR: the cap decides, identical to the share-based sizing with the same percentage.
    # With ATR 0.01 the risk (5000 units) decides below a price of ~2: the tiny price only with ATR 0.
    for price in (100.0, 61_234.5, 3.3) + ((0.123456,) if atr_value == 0 else ()):
        account = _account(cash=10_000.0, fee=fee, slip=slip)
        got = _sizer(cap=cap).size(Target("X", 1.0), price, account, MarketView(atr=atr_value))
        want = PercentOfCashSizer(cap).size(Target("X", 1.0), price, account)
        assert got == want
        q, fill = _qty(got), price * (1 + slip / 10_000)
        assert q * fill * (1 + fee / 10_000) <= 10_000.0 * cap / 100 + 1e-9


def test_cap_is_limited_like_the_percent_sizer():
    account = _account()
    assert _sizer(cap=150.0).size(Target("X", 1.0), 100.0, account, MarketView(atr=0.0)) == \
        PercentOfCashSizer(100.0).size(Target("X", 1.0), 100.0, account)


def test_fit_keeps_the_order_inside_the_budget():
    calls = []

    def fit(qty, fill, fee_bps, budget):
        calls.append((qty, fill, fee_bps, budget))
        return fit_quantity(qty, fill, fee_bps, budget)

    sizer = VolatilitySizer(1.0, 2.0, 14, 30.0, fit=fit)
    got = sizer.size(Target("X", 1.0), 100.0, _account(fee=5.0, slip=5.0), MarketView(atr=0.001))
    qty, fill, fee_bps, budget = calls[-1]
    assert fill == 100.0 * (1 + 5 / 10_000) and fee_bps == 5.0 and budget == 3_000.0
    assert _qty(got) == qty and qty * fill * (1 + fee_bps / 10_000) <= budget


def test_fit_returning_zero_gives_the_percent_text():
    sizer = VolatilitySizer(1.0, 2.0, 14, 100.0, fit=lambda *a: 0.0)
    got = sizer.size(Target("X", 1.0), 100.0, _account(), MarketView(atr=50.0))
    assert got.intent is None and got.skipped.startswith("BUY cannot be sized: the quantity 1.0 of X")


# ------------------------------------------------------------------ 3. Skip reasons and parameters
@pytest.mark.parametrize("market", [None, MarketView(), MarketView(atr=float("nan")), MarketView(atr=-1.0),
                                    MarketView(atr=float("inf"))])
def test_missing_atr_skips_the_buy(market):
    got = _sizer(window=10).size(Target("BTC-USD", 1.0), 100.0, _account(), market)
    assert got == Sizing(None, "BUY skipped: ATR(10) of BTC-USD not available on the signal candle "
                               "(at least 10 candles with high, low and close are needed)")


def test_no_cash_skips_with_the_percent_text():
    got = _sizer().size(Target("X", 1.0), 100.0, _account(cash=None), MarketView(atr=1.0))
    assert got == Sizing(None, "BUY skipped: the broker does not expose the available cash")


def test_tiny_quantity_skips_with_the_risk_text():
    got = _sizer(risk=0.5, mult=3.0).size(Target("ETH", 1.0), 100.0, _account(cash=10.0), MarketView(atr=1e9))
    assert got == Sizing(None, "BUY skipped: with risk 0.5% and stop at 3 × ATR 1000000000.0 the quantity of ETH "
                               "is below 0.000001")


def test_tiny_cap_skips_with_the_cash_text():
    # The cap (the cash) and not the risk makes the quantity null: same reason as the share-based sizing.
    got = _sizer().size(Target("X", 1.0), 100.0, _account(cash=1e-5), MarketView(atr=1e-12))
    assert got == PercentOfCashSizer(100.0).size(Target("X", 1.0), 100.0, _account(cash=1e-5))
    assert got.skipped.startswith("Insufficient cash to buy X")


@pytest.mark.parametrize("name", ["risk_pct", "atr_mult"])
@pytest.mark.parametrize("value", [0, -1, 101, float("nan"), float("inf"), True, "1", None])
def test_invalid_numbers_are_rejected_with_the_name(name, value):
    kw = {"risk_pct": 1.0, "atr_mult": 2.0, "atr_window": 14, "cap_pct": 100.0, name: value}
    with pytest.raises(ValueError) as err:
        VolatilitySizer(**kw)
    assert str(err.value) == f"{name} must be a finite number greater than 0 and at most 100, received {value!r}"


@pytest.mark.parametrize("value", [0, 501, 2.5, 14.0, True, "14", None, -3])
def test_invalid_window_is_rejected(value):
    with pytest.raises(ValueError) as err:
        VolatilitySizer(1.0, 2.0, value, 100.0)
    assert str(err.value) == f"atr_window must be an integer between 1 and 500, received {value!r}"


@pytest.mark.parametrize("value", [float("nan"), float("inf"), True, "50"])
def test_invalid_cap_is_rejected(value):
    with pytest.raises(ValueError, match="cap_pct"):
        VolatilitySizer(1.0, 2.0, 14, value)


def test_limits_are_inclusive_and_numpy_numbers_work():
    sizer = VolatilitySizer(np.float64(100.0), 100, np.int64(500), -5)
    assert (sizer.risk_pct, sizer.atr_mult, sizer.atr_window, sizer.cap_pct) == (100.0, 100.0, 500, 0.0)
    assert sizer.needs_cash is True
    assert VolatilitySizer(1e-9, 1e-9, 1, 0.0).atr_window == 1


# ------------------------------------------------------------------ ATR of the signal candle
def _frame(n=40, seed=3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 + np.cumsum(rng.normal(0, 1, n))
    high = close + rng.uniform(0.1, 2, n)
    low = close - rng.uniform(0.1, 2, n)
    idx = pd.date_range("2026-01-01", periods=n, freq="D")
    return pd.DataFrame({"open": close, "high": high, "low": low, "close": close, "volume": 1.0}, index=idx)


def test_atr_series_is_wilder_atr():
    data = _frame()
    pd.testing.assert_series_equal(_sizer(window=5).atr_series(data), atr(data["high"], data["low"], data["close"], 5))


def test_atr_series_needs_high_low_close():
    with pytest.raises(ValueError) as err:
        _sizer().atr_series(_frame().drop(columns=["low"]))
    assert str(err.value) == "Volatility sizing requires the columns 'high', 'low' and 'close'."


def test_market_view_is_the_last_closed_bar():
    data = _frame()
    view = _sizer(window=5).market_view(data)
    assert view == MarketView(atr=float(atr(data["high"], data["low"], data["close"], 5).iloc[-1]),
                              bar=data.index[-1].isoformat())
    short = _sizer(window=14).market_view(data.iloc[:13])            # 13 candles: ATR(14) is not there
    assert short.atr is None and short.bar == data.index[12].isoformat()
    assert _sizer().market_view(data.iloc[:0]) == MarketView(None, None)


def test_atr_is_prefix_invariant():
    # Wilder is causal: the ATR at row t does not depend on the bars after t (same value on the same series).
    data = _frame(80)
    full = _sizer(window=7).atr_series(data).to_numpy()
    for t in range(6, 80, 5):
        assert _sizer(window=7).market_view(data.iloc[: t + 1]).atr == full[t]


def test_other_sizers_accept_and_ignore_the_market():
    account = _account()
    assert PercentOfCashSizer(50).size(Target("X", 1.0), 10.0, account, MarketView(atr=1.0)) == \
        PercentOfCashSizer(50).size(Target("X", 1.0), 10.0, account)
    assert FixedQuantitySizer(2).size(Target("X", 1.0), 10.0, account, market=None).intent.quantity == 2
    assert not hasattr(PercentOfCashSizer(50), "market_view") and not hasattr(FixedQuantitySizer(1), "market_view")


def test_zero_atr_has_no_risk_limit():
    # ATR = 0 (flat prices): the risk does not limit (infinite quantity), the cap decides.
    got = _sizer(cap=10.0).size(Target("X", 1.0), 100.0, _account(), MarketView(atr=0.0))
    assert _qty(got) == 10.0 and math.isfinite(_qty(got))


# ------------------------------------------------------------------ 7. Configuration (SIZER*)

_SIZER_ENV = ("SIZER", "SIZER_RISK_PCT", "SIZER_ATR_MULT", "SIZER_ATR_WINDOW", "TRADE_QUANTITY", "POSITION_SIZE_PCT")


@pytest.fixture
def clean_env(monkeypatch):
    for name in _SIZER_ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_settings_defaults_keep_todays_bot(clean_env):
    cfg = Settings()
    assert (cfg.sizer, cfg.sizer_risk_pct, cfg.sizer_atr_mult, cfg.sizer_atr_window) == ("auto", 1.0, 2.0, 14)
    sizer = sizer_from_settings(cfg)
    assert type(sizer) is PercentOfCashSizer and sizer.pct == 100.0
    clean_env.setenv("TRADE_QUANTITY", "3")
    assert type(sizer_from_settings(Settings())) is FixedQuantitySizer


@pytest.mark.parametrize("raw, value", [("", "auto"), ("  ", "auto"), (" Volatility ", "volatility"),
                                        ("percent", "percent"), ("AUTO", "auto")])
def test_settings_sizer_names(clean_env, raw, value):
    clean_env.setenv("SIZER", raw)
    assert Settings().sizer == value


def test_settings_volatility_builds_the_sizer(clean_env):
    for name, raw in (("SIZER", "volatility"), ("SIZER_RISK_PCT", "0.5"), ("SIZER_ATR_MULT", "3"),
                      ("SIZER_ATR_WINDOW", " 10 "), ("POSITION_SIZE_PCT", "40")):
        clean_env.setenv(name, raw)
    sizer = sizer_from_settings(Settings(), fit=fit_quantity)
    assert type(sizer) is VolatilitySizer
    assert (sizer.risk_pct, sizer.atr_mult, sizer.atr_window, sizer.cap_pct) == (0.5, 3.0, 10, 40.0)
    clean_env.setenv("SIZER", "fixed")
    clean_env.setenv("TRADE_QUANTITY", "2")
    assert type(sizer_from_settings(Settings())) is FixedQuantitySizer
    clean_env.setenv("SIZER", "percent")
    clean_env.setenv("TRADE_QUANTITY", "0")
    assert type(sizer_from_settings(Settings())) is PercentOfCashSizer


@pytest.mark.parametrize("env, text", [
    ({"SIZER": "x"}, "SIZER must be auto, percent, fixed or volatility (empty = auto), received 'x'"),
    ({"SIZER_RISK_PCT": "0"}, "SIZER_RISK_PCT must be a finite number greater than 0 and at most 100, "
                              "received 0.0"),
    ({"SIZER_RISK_PCT": "101"}, "SIZER_RISK_PCT must be a finite number greater than 0 and at most 100, "
                                "received 101.0"),
    ({"SIZER_RISK_PCT": "nan"}, "SIZER_RISK_PCT must be a finite number greater than 0 and at most 100, "
                                "received nan"),
    ({"SIZER_RISK_PCT": "one"}, "SIZER_RISK_PCT must be a number, received 'one'"),
    ({"SIZER_ATR_MULT": "-2"}, "SIZER_ATR_MULT must be a finite number greater than 0 and at most 100, "
                               "received -2.0"),
    ({"SIZER_ATR_MULT": "inf"}, "SIZER_ATR_MULT must be a finite number greater than 0 and at most 100, "
                                "received inf"),
    ({"SIZER_ATR_WINDOW": "0"}, "SIZER_ATR_WINDOW must be an integer between 1 and 500, received 0"),
    ({"SIZER_ATR_WINDOW": "501"}, "SIZER_ATR_WINDOW must be an integer between 1 and 500, received 501"),
    ({"SIZER_ATR_WINDOW": "2.5"}, "SIZER_ATR_WINDOW must be an integer, received '2.5'"),
    ({"SIZER": "fixed"}, "SIZER=fixed requires TRADE_QUANTITY > 0"),
    ({"SIZER": "volatility", "TRADE_QUANTITY": "2"},
     "TRADE_QUANTITY > 0 only applies with SIZER=auto or fixed, received SIZER=volatility"),
    ({"SIZER": "percent", "TRADE_QUANTITY": "2"},
     "TRADE_QUANTITY > 0 only applies with SIZER=auto or fixed, received SIZER=percent"),
    # Always validated, even with another sizing: a typo does not wait for the day it is turned on.
    ({"SIZER": "auto", "SIZER_ATR_WINDOW": "0"}, "SIZER_ATR_WINDOW must be an integer between 1 and 500, received 0"),
])
def test_settings_errors(clean_env, env, text):
    for name, raw in env.items():
        clean_env.setenv(name, raw)
    with pytest.raises(ValueError) as err:
        Settings()
    assert str(err.value) == text


def test_settings_empty_numbers_are_defaults(clean_env):
    for name in ("SIZER_RISK_PCT", "SIZER_ATR_MULT", "SIZER_ATR_WINDOW"):
        clean_env.setenv(name, " ")
    cfg = Settings()
    assert (cfg.sizer_risk_pct, cfg.sizer_atr_mult, cfg.sizer_atr_window) == (1.0, 2.0, 14)
    with pytest.raises(ValueError, match="SIZER_RISK_PCT"):
        replace(cfg, sizer_risk_pct=True)


# ------------------------------------------------------------------ 4. Bot: signal candle, no look-ahead


class _Always(BaseStrategy):
    """Fixed signal (1 normally, or `script[i]` on bar i): to isolate the sizing."""

    name = "test_always_long"

    def __init__(self, params=None, script=None):
        super().__init__(params or StrategyParams(fee_bps=0))
        self.script = script

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = data.copy()
        sig = np.ones(len(df)) if self.script is None else np.asarray(self.script[: len(df)], dtype=float)
        df["signal"] = sig
        df["position"] = pd.Series(sig, index=df.index).diff().fillna(0)
        return df


class _Fetcher:
    last_source_used = "mock"

    def __init__(self, data, clock):
        self.data, self.clock = data, clock

    def pin(self, *a):
        pass

    def get_ohlcv_with_info(self, symbol, period, interval):
        df = self.data.copy()
        fetched = (self.clock() - pd.Timestamp(0)).total_seconds()
        return df, DataInfo(symbol=symbol, interval=interval, requested_source="mock", source="mock",
                            rows=len(df), last_bar=df.index[-1].isoformat(), fetched_at=fetched)


def _flat(n=40, spread=2.0, freq="h") -> pd.DataFrame:
    """Close 100 flat, H − L = `spread` without gaps: true range = spread, so ATR = exactly spread."""
    idx = pd.date_range("2026-03-02", periods=n, freq=freq)
    close = np.full(n, 100.0)
    return pd.DataFrame({"open": close, "high": close + spread / 2, "low": close - spread / 2, "close": close,
                         "volume": 1.0}, index=idx)


def _bot(data, **cfg_changes):
    cfg = replace(Settings(), data_source="mock", symbol="X", data_interval="1h", data_period="60d", fee_bps=0.0,
                  slippage_bps=0.0, sizer="volatility", sizer_risk_pct=1.0, sizer_atr_mult=2.0,
                  sizer_atr_window=14, position_size_pct=100.0, trade_quantity=0.0, **cfg_changes)
    clock = {"now": data.index[-1] + pd.Timedelta(minutes=30)}           # last candle forming
    eng = TradingEngine(cfg, strategy=_Always(), fetcher=_Fetcher(data, lambda: clock["now"]),
                        broker=PaperBroker(initial_cash=10_000.0, fee_bps=0.0), risk=NoRisk(),
                        clock=lambda: clock["now"])
    return eng


@pytest.mark.parametrize("last_range", [2.0, 1_000.0])
def test_bot_uses_the_atr_of_the_last_closed_candle(last_range):
    data = _flat()
    data.iloc[-1, data.columns.get_loc("high")] = 100 + last_range / 2     # forming candle: huge range
    data.iloc[-1, data.columns.get_loc("low")] = 100 - last_range / 2
    eng = _bot(data)
    assert type(eng.sizer) is VolatilitySizer
    signal = eng.run_cycle()
    # 10,000 × 1% / (2 × ATR 2) = 25 units, whatever the forming candle.
    assert signal["action"] == "BUY" and signal["order"]["quantity"] == 25.0, signal
    closed = data.iloc[:-1]
    assert eng.sizer.market_view(closed).atr == float(atr(closed["high"], closed["low"], closed["close"], 14).iloc[-1])


def test_bot_skips_the_buy_without_enough_candles_for_the_atr():
    eng = _bot(_flat(10))                      # 9 closed candles, ATR(14) is not there
    signal = eng.run_cycle()
    assert signal["action"] == "HOLD" and signal["orders_blocked"] is None
    assert signal["skipped"] == ("BUY skipped: ATR(14) of X not available on the signal candle "
                                 "(at least 14 candles with high, low and close are needed)")


def test_buy_quantity_without_market_skips_with_the_atr_reason():
    eng = _bot(_flat())
    assert eng._buy_quantity(100.0) == 0.0 and eng._buy_skip_reason.startswith("BUY skipped: ATR(14) of X")


def test_three_argument_sizers_still_work():
    class _Old:
        needs_cash = False

        def size(self, target, price, account):
            return Sizing(OrderIntent(target.symbol, "BUY", 0.5, price, target.reason))

    data = _flat()
    eng = _bot(data)
    eng.sizer = _Old()
    assert eng.run_cycle()["order"]["quantity"] == 0.5


@pytest.mark.parametrize("changes, shown", [
    ({}, {"sizer": "percent", "risk_pct": 1.0, "atr_mult": 2.0, "atr_window": 14}),
    ({"trade_quantity": 3.0}, {"sizer": "fixed", "risk_pct": 1.0, "atr_mult": 2.0, "atr_window": 14}),
    ({"sizer": "volatility", "sizer_risk_pct": 0.5, "sizer_atr_mult": 3.0, "sizer_atr_window": 10},
     {"sizer": "volatility", "risk_pct": 0.5, "atr_mult": 3.0, "atr_window": 10}),
])
def test_status_params_say_the_sizer(clean_env, changes, shown):
    from utils.data_fetcher import MarketDataFetcher

    cfg = replace(Settings(), data_source="mock", **changes)
    params = TradingEngine(cfg, fetcher=MarketDataFetcher(source="mock")).status()["params"]
    assert {k: params[k] for k in shown} == shown


# ------------------------------------------------------------------ 5. Event-driven backtest: signal candle

_VOL = {"risk_pct": 1.0, "atr_mult": 2.0, "atr_window": 14}
_SCRIPT = [0] * 20 + [1] * 20          # BUY decided at bar 20


def _event(data, execution="next_open", volatility=None, cap=100.0, **kw):
    strat = _Always(StrategyParams(fee_bps=0, execution=execution), script=_SCRIPT)
    return run_event_backtest(strat, data, volatility=volatility or _VOL, position_size_pct=cap, **kw)


@pytest.mark.parametrize("execution", ["next_open", "close"])
@pytest.mark.parametrize("spread, qty", [(2.0, 25.0), (4.0, 12.5)])
def test_event_backtest_quantity_from_the_signal_bar(execution, spread, qty):
    ev = _event(_flat(freq="D", spread=spread), execution)
    buy = ev.trades.iloc[0]
    assert buy["side"] == "BUY" and buy["quantity"] == qty
    # next_open: decided at the close of bar 20, executed at the open of 21; close: at the close of 20.
    assert ev.trades.index[0] == _flat(freq="D").index[21 if execution == "next_open" else 20]
    assert ev.metrics["sizing"] == "volatility" and ev.metrics["position_size_pct"] == 100.0
    assert ev.metrics["volatility_sizing"] == _VOL and ev.metrics["trade_quantity"] == 0.0


def test_execution_bar_range_does_not_change_the_quantity_with_next_open():
    one = {**_VOL, "atr_window": 1}                       # ATR(1) = the bar's true range
    calm = _flat(freq="D")
    wild = calm.copy()
    wild.iloc[21, wild.columns.get_loc("high")] = 600.0   # execution bar: huge range
    wild.iloc[21, wild.columns.get_loc("low")] = 1.0
    assert _event(wild, volatility=one).trades["quantity"].iloc[0] == \
        _event(calm, volatility=one).trades["quantity"].iloc[0] == 25.0
    doubled = calm.copy()                                 # signal bar with range 4: ATR(1) = 4
    doubled.iloc[20, doubled.columns.get_loc("high")] = 102.0
    doubled.iloc[20, doubled.columns.get_loc("low")] = 98.0
    assert _event(doubled, volatility=one).trades["quantity"].iloc[0] == 12.5
    assert _event(doubled, "close", volatility=one).trades["quantity"].iloc[0] == 12.5


def test_event_backtest_skips_without_atr():
    strat = _Always(StrategyParams(fee_bps=0))            # signal 1 from the first bar: ATR(14) still absent
    ev = run_event_backtest(strat, _flat(30, freq="D"), volatility=_VOL)
    first = ev.skipped.iloc[0]
    assert first["side"] == "BUY" and first["reason"] == (
        "BUY skipped: ATR(14) of ASSET not available on the signal candle "
        "(at least 14 candles with high, low and close are needed)")
    # The first BUY goes out when the signal candle has 14 candles: bar 13, executed at the open of 14.
    assert ev.trades.index[0] == _flat(30, freq="D").index[14] and ev.metrics["skipped_buys"] == 13


def test_event_backtest_volatility_errors():
    with pytest.raises(ValueError) as err:
        _event(_flat(freq="D"), trade_quantity=2.0)
    assert str(err.value) == "trade_quantity > 0 and volatility sizing are mutually exclusive"
    with pytest.raises(ValueError) as err:
        _event(_flat(freq="D").drop(columns=["high"]))
    assert str(err.value) == "Volatility sizing requires the columns 'high', 'low' and 'close'."
    with pytest.raises(ValueError, match="atr_window must be an integer"):
        _event(_flat(freq="D"), volatility={**_VOL, "atr_window": 0})
    with pytest.raises(ValueError) as err:
        parity_report(MovingAverageCrossover(StrategyParams(short_window=5, long_window=20)),
                      generate_mock_ohlcv("SPY", "1y", "1d"), volatility=_VOL)
    assert str(err.value) == ("sizer=volatility: the vectorized engine does not model quantity based on volatility, "
                              "no comparison.")


def test_event_backtest_without_volatility_is_unchanged():
    data = generate_mock_ohlcv("SPY", "1y", "1d")
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=5, slippage_bps=5))
    ev = run_event_backtest(strat, data, volatility=None)
    assert ev.metrics["sizing"] == "percent" and "volatility_sizing" not in ev.metrics


# ------------------------------------------------------------------ 11. Consistency of the calculations
@pytest.mark.parametrize("execution", ["next_open", "close"])
@pytest.mark.parametrize("cap", [100.0, 25.0])
def test_round_trip_pnl_adds_up_to_the_equity_change(execution, cap):
    data = generate_mock_ohlcv("SPY", "2y", "1d")
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=7, slippage_bps=4,
                                                  execution=execution))
    ev = run_event_backtest(strat, data, volatility={"risk_pct": 0.8, "atr_mult": 1.5, "atr_window": 10},
                            position_size_pct=cap)
    assert ev.metrics["num_trades"] >= 4 and ev.metrics["rejected_orders"] == 0
    total = float(ev.round_trips["pnl"].sum())
    assert total == pytest.approx(float(ev.equity_curve.iloc[-1]) - 10_000.0, abs=1e-6)
    # Every BUY (commission included) stays below the cash cap there was before the order (= equity, from a
    # null position): with next_open the equity of the previous bar, with close that of the bar recorded before.
    buys = ev.trades[ev.trades["side"] == "BUY"]
    before = ev.equity_curve.shift(1) if execution == "next_open" else ev.equity_curve
    spent = buys["quantity"] * buys["price"] + buys["fee"]
    assert (spent <= before.loc[buys.index] * cap / 100 + 1e-6).all()
    assert (spent < before.loc[buys.index] * cap / 100 * 0.999).any()          # the risk, not only the cap
    assert ev.metrics["buy_and_hold_return_pct"] == run_event_backtest(strat, data).metrics["buy_and_hold_return_pct"]


# ------------------------------------------------------------------ 8. Request: check_sizing, API and site without a server

_Q = {"symbol": "SPY", "short_window": "10", "long_window": "30", "period": "2y"}
_VOL_Q = {"sizer": "volatility", "risk_pct": "0.5", "atr_mult": "3", "atr_window": "10"}
_RULE = ("quantity = cash × risk_pct / 100 / (atr_mult × Wilder ATR of the signal candle), at most "
         "position_size_pct% of cash, rounded down to 6 decimals")


def test_check_sizing_resolves_the_engine():
    assert SIZER_CHOICES == ("auto", "percent", "fixed", "volatility")
    assert check_sizing("auto", 0.0) == ("vectorized", {"sizer": "percent", "trade_quantity": 0.0, "volatility": None})
    assert check_sizing("auto", 2.0) == ("events", {"sizer": "fixed", "trade_quantity": 2.0, "volatility": None})
    assert check_sizing("auto", 2, "fixed") == ("events", {"sizer": "fixed", "trade_quantity": 2.0, "volatility": None})
    assert check_sizing("events", 0.0, "percent")[1]["sizer"] == "percent"
    assert check_sizing("auto", 0.0, "volatility", 0.5, 3, 10) == (
        "events", {"sizer": "volatility", "trade_quantity": 0.0,
                   "volatility": {"risk_pct": 0.5, "atr_mult": 3.0, "atr_window": 10}})
    assert check_sizing("events", 0, "volatility")[1]["volatility"] == {"risk_pct": 1.0, "atr_mult": 2.0,
                                                                         "atr_window": 14}


@pytest.mark.parametrize("args, text", [
    (("rocket", 0.0), "engine must be one of ['auto', 'vectorized', 'events'], received 'rocket'"),
    (("vectorized", 2.0), "trade_quantity > 0 requires engine=events: the vectorized backtest does not model "
                          "a fixed quantity"),
    (("auto", 0.0, "x"), "sizer must be one of ['auto', 'percent', 'fixed', 'volatility'], received 'x'"),
    (("auto", 0.0, "auto", 0.0), "risk_pct must be a finite number greater than 0 and at most 100, received 0.0"),
    (("auto", 0.0, "auto", 101.0), "risk_pct must be a finite number greater than 0 and at most 100, "
                                   "received 101.0"),
    (("auto", 0.0, "auto", float("nan")), "risk_pct must be a finite number greater than 0 and at most 100, "
                                          "received nan"),
    (("auto", 0.0, "auto", 1.0, -2.0), "atr_mult must be a finite number greater than 0 and at most 100, "
                                       "received -2.0"),
    (("auto", 0.0, "auto", 1.0, 2.0, 0), "atr_window must be an integer between 1 and 500, received 0"),
    (("auto", 0.0, "auto", 1.0, 2.0, 501), "atr_window must be an integer between 1 and 500, received 501"),
    (("auto", 0.0, "fixed"), "sizer=fixed requires trade_quantity > 0"),
    (("events", 2.0, "volatility"), "trade_quantity > 0 only applies with sizer=auto or fixed, received sizer=volatility"),
    (("events", 2.0, "percent"), "trade_quantity > 0 only applies with sizer=auto or fixed, received sizer=percent"),
    (("vectorized", 0.0, "volatility"), "sizer=volatility requires engine=events: the vectorized backtest does not "
                                        "model volatility-based quantity"),
    # Order of the checks: the sizing's name before the numbers, the numbers before the combinations.
    (("vectorized", 0.0, "x", 0.0), "sizer must be one of ['auto', 'percent', 'fixed', 'volatility'], "
                                    "received 'x'"),
    (("vectorized", 0.0, "volatility", 1.0, 2.0, 0), "atr_window must be an integer between 1 and 500, received 0"),
])
def test_check_sizing_errors(args, text):
    with pytest.raises(ValueError) as err:
        check_sizing(*args)
    assert str(err.value) == text


@pytest.mark.parametrize("engine", [None, "events"])
def test_static_volatility_backtest_matches_the_api(engine):
    import main

    q = {**_Q, **_VOL_Q, **({"engine": engine} if engine else {})}
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 200, r.text
    api = r.json()
    mine = static_api.backtest(q, None)
    assert mine == api
    assert api["assumptions"]["engine"] == "events" and api["metrics"]["sizing"] == "volatility"
    assert api["assumptions"]["sizing"] == {"sizer": "volatility", "position_size_pct": 100.0, "trade_quantity": 0.0,
                                            "trade_quantity_modeled": True, "risk_pct": 0.5, "atr_mult": 3.0,
                                            "atr_window": 10, "rule": _RULE}
    # Risk 0.5% with stop at 3 × ATR(10): every BUY spends less than the cash (the risk decides, not the cap).
    assert api["trades"] and all(t["quantity"] * t["price"] < 9_000 for t in api["trades"] if t["side"] == "BUY")


def test_volatility_costs_breakdown_uses_the_same_sizer():
    import main

    q = {**_Q, **_VOL_Q, "costs_breakdown": "true", "slippage_bps": "5"}
    with TestClient(main.app) as client:
        api = client.get("/api/backtest", params=q).json()
    assert static_api.backtest(q, None) == api
    c = api["costs_breakdown"]
    assert c["gross_pnl"] - c["fees"] - c["slippage"] == pytest.approx(c["net_pnl"], abs=1e-6)
    assert c["fees"] > 0 and c["slippage"] > 0


@pytest.mark.parametrize("bad", [
    {"risk_pct": "0"}, {"risk_pct": "101"}, {"risk_pct": "nan"}, {"atr_mult": "0"}, {"atr_mult": "inf"},
    {"atr_window": "0"}, {"atr_window": "501"}, {"sizer": "x"}, {"sizer": "fixed"},
    {"sizer": "volatility", "engine": "vectorized"}, {"sizer": "volatility", "trade_quantity": "2"},
    {"sizer": "percent", "trade_quantity": "2"}, {"sizer": " volatility"},
])
def test_same_422_text_from_api_and_static(bad):
    import main

    q = {**_Q, **bad}
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 422, r.text
    with pytest.raises(ValueError) as err:
        static_api.backtest(q, None)
    assert r.json()["detail"] == str(err.value)


@pytest.mark.parametrize("bad, text", [({"risk_pct": "one"}, "risk_pct must be a number"),
                                       ({"atr_mult": "x"}, "atr_mult must be a number"),
                                       ({"atr_window": "2.5"}, "atr_window must be an integer, received '2.5'"),
                                       ({"atr_window": "x"}, "atr_window must be an integer, received 'x'")])
def test_non_numeric_text_is_422_on_both_sides(bad, text):
    import main

    q = {**_Q, **bad}
    with TestClient(main.app) as client:
        assert client.get("/api/backtest", params=q).status_code == 422
    with pytest.raises(ValueError) as err:
        static_api.backtest(q, None)
    assert str(err.value) == text


def test_static_window_parsing_follows_the_api():
    import main

    q = {**_Q, "sizer": "volatility", "atr_window": "10.0"}
    with TestClient(main.app) as client:
        api = client.get("/api/backtest", params=q).json()
    assert static_api.backtest(q, None) == api and api["assumptions"]["sizing"]["atr_window"] == 10


def test_static_defaults_match_settings(clean_env):
    cfg = Settings()
    assert (static_api.DEFAULT_SIZER, static_api.DEFAULT_RISK_PCT, static_api.DEFAULT_ATR_MULT,
            static_api.DEFAULT_ATR_WINDOW) == (cfg.sizer, cfg.sizer_risk_pct, cfg.sizer_atr_mult, cfg.sizer_atr_window)


# ------------------------------------------------------------------ 10. Defaults: usual response plus `sizer`
@pytest.mark.parametrize("extra, sizing", [
    ({}, {"sizer": "percent", "position_size_pct": 100.0, "trade_quantity_modeled": False}),
    ({"engine": "events"}, {"sizer": "percent", "position_size_pct": 100.0, "trade_quantity": 0.0,
                            "trade_quantity_modeled": True}),
    ({"trade_quantity": "2"}, {"sizer": "fixed", "position_size_pct": None, "trade_quantity": 2.0,
                               "trade_quantity_modeled": True}),
    ({"sizer": "percent", "engine": "events", "position_size_pct": "30"},
     {"sizer": "percent", "position_size_pct": 30.0, "trade_quantity": 0.0, "trade_quantity_modeled": True}),
])
def test_assumptions_always_say_the_sizer(extra, sizing):
    import main

    q = {**_Q, **extra}
    with TestClient(main.app) as client:
        api = client.get("/api/backtest", params=q).json()
    assert api["assumptions"]["sizing"] == sizing
    assert static_api.backtest(q, None) == api


def test_api_defaults_follow_a_volatility_bot(monkeypatch):
    import main

    bot = replace(main.settings, symbol="SPY", data_interval="1d", data_period="2y", sizer="volatility",
                  sizer_risk_pct=0.5, sizer_atr_mult=3.0, sizer_atr_window=10, trade_quantity=0.0)
    monkeypatch.setattr(main, "settings", bot)
    with TestClient(main.app) as client:
        own = client.get("/api/backtest", params={**_Q, "engine": "events"}).json()
        auto = client.get("/api/backtest", params=_Q).json()
        other = client.get("/api/backtest", params={**_Q, "symbol": "QQQ", "engine": "events"}).json()
        asked = client.get("/api/backtest", params={**_Q, "sizer": "volatility"}).json()
    # The bot's symbol and candles with engine=events: the bot's sizing, with its SIZER_*.
    assert own["assumptions"]["sizing"]["sizer"] == "volatility"
    assert {k: own["assumptions"]["sizing"][k] for k in ("risk_pct", "atr_mult", "atr_window")} == \
        {"risk_pct": 0.5, "atr_mult": 3.0, "atr_window": 10}
    assert auto["assumptions"]["sizing"]["sizer"] == "percent" and auto["assumptions"]["engine"] == "vectorized"
    assert other["assumptions"]["sizing"]["sizer"] == "percent"
    # sizer=volatility without numbers: the bot's (in the site without a server Settings' defaults).
    assert asked["assumptions"]["sizing"]["risk_pct"] == 0.5 and asked["assumptions"]["engine"] == "events"


def test_explicit_sizer_does_not_take_the_bot_quantity(monkeypatch):
    import main

    bot = replace(main.settings, symbol="SPY", data_interval="1d", data_period="2y", trade_quantity=3.0)
    monkeypatch.setattr(main, "settings", bot)
    with TestClient(main.app) as client:
        fixed = client.get("/api/backtest", params={**_Q, "engine": "events"}).json()
        vol = client.get("/api/backtest", params={**_Q, "engine": "events", "sizer": "volatility"})
        pct = client.get("/api/backtest", params={**_Q, "engine": "events", "sizer": "percent"})
    assert fixed["assumptions"]["sizing"]["sizer"] == "fixed" and fixed["assumptions"]["sizing"]["trade_quantity"] == 3
    assert vol.status_code == 200 and vol.json()["assumptions"]["sizing"]["sizer"] == "volatility"
    assert pct.status_code == 200 and pct.json()["assumptions"]["sizing"]["sizer"] == "percent"


def test_status_params_of_a_volatility_bot_are_a_valid_backtest_query():
    import main

    cfg = replace(main.settings, symbol="SPY", data_interval="1d", data_period="2y", sizer="volatility",
                  sizer_risk_pct=0.5, sizer_atr_mult=3.0, sizer_atr_window=10)
    params = TradingEngine(cfg, fetcher=main.engine.fetcher).status()["params"]
    q = {"symbol": "SPY", **{k: str(v) for k, v in params.items()}}
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 200, r.text
    assert r.json()["assumptions"]["sizing"]["sizer"] == "volatility" and r.json()["assumptions"]["engine"] == "events"
    assert static_api.backtest(q, None) == r.json()


# ------------------------------------------------------------------ Numbers in the site without a server like pydantic
@pytest.mark.parametrize("bad", [
    {"atr_window": "10."}, {"atr_window": "١٠"}, {"atr_window": "１０"}, {"atr_window": "10.0000000000000001"},
    {"atr_window": "10.0_0"}, {"atr_window": "1e1"}, {"atr_window": "10.5"},
    {"risk_pct": "١"}, {"risk_pct": "１"}, {"atr_mult": "٣.٥"}, {"atr_mult": "２"},
    {"trade_quantity": "٢"}, {"trade_quantity": "２"},
])
def test_non_ascii_and_odd_numbers_fail_on_both_sides(bad):
    import main

    q = {**_Q, "sizer": "auto", **bad}
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 422, r.text
    with pytest.raises(ValueError):
        static_api.backtest(q, None)


@pytest.mark.parametrize("good", [
    {"atr_window": " 10 "}, {"atr_window": "10.0"}, {"atr_window": "10.00"}, {"atr_window": "+1_0"},
    {"atr_window": "1_0.0"}, {"atr_window": "0010"}, {"risk_pct": "1."}, {"risk_pct": " .5"}, {"atr_mult": "2e0"},
    {"atr_mult": "1_0.5"}, {"trade_quantity": "0."},
])
def test_number_forms_pydantic_accepts_give_the_same_answer(good):
    import main

    q = {**_Q, "sizer": "volatility", **good} if "trade_quantity" not in good else {**_Q, **good}
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 200, r.text
    assert static_api.backtest(q, None) == r.json()


def test_atr_from_a_later_start_converges_by_w_minus_one_over_w():
    # As written in the README and in run_event_backtest: with windows that start from different bars the difference
    # of the ATR shrinks by (w−1)/w at every bar (from when both have the seed).
    data, w, start = _frame(200), 14, 30
    full = _sizer(window=w).atr_series(data).to_numpy()
    late = _sizer(window=w).atr_series(data.iloc[start:]).to_numpy()
    diff = np.abs(full[start:] - late)
    first = w - 1                                       # first bar with the seed in the series that starts later
    assert diff[first] > 0
    for i in range(first + 1, len(diff)):
        assert diff[i] == pytest.approx(diff[i - 1] * (w - 1) / w, rel=1e-6, abs=1e-15)
