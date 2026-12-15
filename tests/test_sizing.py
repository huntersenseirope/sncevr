"""Partial position sizing in the backtest, like the bot's `_buy_quantity`."""

import math
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

import utils.data_fetcher as df_mod
from config import Settings
from core.engine import TradingEngine
from execution.broker import PaperBroker
from strategy.optimization import grid_search, sma_grid_vectorized
from strategy.quant_model import (
    MovingAverageCrossover,
    StrategyParams,
    position_returns,
    scale_exposure,
)
from strategy.research import window_returns
from strategy.rsi_macd import RsiMacdParams
from tests.conftest import CLOSE, OPEN, SIGNAL, FixedSignal
from utils.data_fetcher import MarketDataFetcher, generate_mock_ohlcv


def _frame(open_=OPEN, close=CLOSE, signal=SIGNAL) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(close), freq="D")
    return pd.DataFrame({"open": np.asarray(open_, dtype=float), "close": np.asarray(close, dtype=float),
                         "sig": signal}, index=idx)


def _run(data=None, **params):
    params.setdefault("fee_bps", 0)
    data = _frame() if data is None else data
    return FixedSignal(StrategyParams(short_window=1, long_window=2, **params)).backtest(data, bars_per_year=252)


def _mock(period="2y"):
    return generate_mock_ohlcv("SPY", period, "1d")


# ------------------------------------------------------------ Check by hand
def test_half_size_halves_entry_bar_return_and_trade_pnl():
    full, half = _run(), _run(position_size_pct=50)
    r_full = full.equity_curve.pct_change()
    r_half = half.equity_curve.pct_change()
    # Entry bar (3): all the cash against half the cash.
    assert r_full.iloc[3] == pytest.approx(12 / 11 - 1)
    assert r_half.iloc[3] == pytest.approx((12 / 11 - 1) / 2)
    # First trade: same return on the invested capital, half the quantity, half the PnL.
    a, b = full.round_trips.iloc[0], half.round_trips.iloc[0]
    assert b["net_pct"] == a["net_pct"] and b["gross_pct"] == a["gross_pct"]
    assert b["quantity"] == pytest.approx(a["quantity"] / 2)
    assert b["pnl"] == pytest.approx(a["pnl"] / 2)
    assert b["fees"] == pytest.approx(a["fees"] / 2)


def test_partial_size_matches_hand_computed_equity():
    res = _run(position_size_pct=50)
    # Trade 1: entry at 11 (bar 3), exit at 12 (bar 5). Trade 2: entry at 9.5 (bar 7).
    after_first = 10_000 * (0.5 + 0.5 * 12 / 11)
    expected = [10_000, 10_000, 10_000,
                10_000 * (0.5 + 0.5 * 12 / 11),
                10_000 * (0.5 + 0.5 * 12.5 / 11),
                after_first, after_first,
                after_first * (0.5 + 0.5 * 10 / 9.5)]
    np.testing.assert_allclose(res.equity_curve.to_numpy(), expected, rtol=1e-12)
    # No rebalancing: on the trade's second bar the invested share is no longer 50%.
    r = res.equity_curve.pct_change()
    assert r.iloc[4] != pytest.approx(0.5 * (12.5 / 12 - 1))
    assert res.metrics["params"]["position_size_pct"] == 50
    # Buy & Hold stays at 100% of the capital.
    np.testing.assert_array_equal(res.benchmark_curve.to_numpy(), _run().benchmark_curve.to_numpy())


def test_scale_exposure_by_hand():
    r = np.array([0.0, 0.10, -0.05, 0.0, 0.20, 0.0])
    entry = np.array([False, True, False, False, True, False])
    out = scale_exposure(r, entry, 0.25)
    level = np.cumprod(1 + out)
    first = 0.75 + 0.25 * 1.10 * 0.95
    np.testing.assert_allclose(level, [1, 0.75 + 0.25 * 1.10, first, first, first * (0.75 + 0.25 * 1.20),
                                       first * (0.75 + 0.25 * 1.20)], rtol=1e-12)
    np.testing.assert_allclose(scale_exposure(r, entry, 1.0), r, rtol=1e-12)
    for bad in (0.0, -0.1, 1.5, float("nan")):
        with pytest.raises(ValueError):
            scale_exposure(r, entry, bad)


def test_sum_of_pnl_equals_equity_change_with_partial_size():
    data = _mock()
    for size, fee, slip in ((40, 7, 0), (65, 5, 5), (100, 5, 5)):
        p = StrategyParams(short_window=5, long_window=20, fee_bps=fee, slippage_bps=slip, position_size_pct=size)
        res = MovingAverageCrossover(p).backtest(data)
        rt = res.round_trips
        assert len(rt) >= 5
        assert rt["pnl"].sum() == pytest.approx(res.equity_curve.iloc[-1] - p.initial_capital, rel=1e-9)
        # Quantity × entry price + commission = invested share of the cash before the entry.
        cash = p.initial_capital + rt["pnl"].cumsum().shift(1, fill_value=0.0)
        c = fee / 10_000
        np.testing.assert_allclose(rt["quantity"] * rt["entry_price"] / (1 - c), cash * size / 100, rtol=1e-9)


def test_full_size_is_bit_identical(monkeypatch):
    # The mock series ends «now»: clock frozen, so the reference values do not depend on the day.
    monkeypatch.setattr(df_mod, "utc_now", lambda: pd.Timestamp("2026-11-27 13:37:11"))
    data = _mock()
    for execution in ("next_open", "close"):
        base = StrategyParams(short_window=10, long_window=30, fee_bps=5, slippage_bps=3, execution=execution)
        a = MovingAverageCrossover(base).backtest(data)
        b = MovingAverageCrossover(replace(base, position_size_pct=100.0)).backtest(data)
        assert (a.equity_curve.to_numpy() == b.equity_curve.to_numpy()).all()
        assert a.metrics == b.metrics
        assert a.round_trips.equals(b.round_trips) and a.trades.equals(b.trades)
    # Reference values taken before the change (commit 8ce7446). Bit-for-bit applies only to the
    # comparison of a against b above, in the same process; these hand-written numbers must be
    # compared within relative 1e-12, because the last digit depends on the machine (CPU and NumPy
    # sums: in CI one run on 3.10 gave ...713 instead of ...7135). A real change of the
    # backtest moves the equity well beyond 1e-8 on ~11,000.
    ref = MovingAverageCrossover(StrategyParams(short_window=10, long_window=30)).backtest(data)
    assert ref.metrics["params"]["position_size_pct"] == 100.0
    assert math.isclose(float(ref.equity_curve.iloc[-1]), REFERENCE_FINAL_EQUITY, rel_tol=1e-12, abs_tol=0.0)
    assert math.isclose(float(ref.round_trips["pnl"].sum()), REFERENCE_PNL_SUM, rel_tol=1e-12, abs_tol=0.0)


# Computed on commit 8ce7446 (before this change) with the same code as the test above.
REFERENCE_FINAL_EQUITY = 10982.278173597135
REFERENCE_PNL_SUM = 982.2781735971325


# ---------------------------------------------------------------- Like the bot
@pytest.mark.parametrize("size,fee,slip", [(50, 5, 0), (40, 10, 5), (100, 25, 10), (12.5, 0, 0)])
def test_partial_size_matches_bot_quantity(size, fee, slip):
    res = _run(position_size_pct=size, fee_bps=fee, slippage_bps=slip, initial_capital=10_000)
    quantity = res.round_trips["quantity"].iloc[0]
    # The bot buys at the reference price of the same bar (open 11) with the same cash.
    cfg = replace(Settings(), data_source="mock", position_size_pct=float(size), trade_quantity=0.0,
                  fee_bps=float(fee), slippage_bps=float(slip))
    broker = PaperBroker(initial_cash=10_000, fee_bps=fee, slippage_bps=slip)
    engine = TradingEngine(cfg, fetcher=MarketDataFetcher(source="mock"), broker=broker)
    bot = engine._buy_quantity(11.0)
    c = fee / 10_000
    # The backtest removes the commission from the value (1 − c), the bot divides by (1 + c): difference c².
    assert abs(quantity - bot) <= bot * c ** 2 + 1e-6 + 1e-9
    assert quantity == pytest.approx(10_000 * size / 100 * (1 - c) / (11.0 * (1 + slip / 10_000)))
    broker.submit_order("X", "BUY", bot, 11.0)
    # Cash left: the share not invested (plus the small change of the 6-decimal rounding).
    assert broker.cash == pytest.approx(10_000 * (1 - size / 100), abs=0.01)


# --------------------------------------------------------------- Look-ahead
def test_partial_size_has_no_lookahead():
    data = _mock()
    p = StrategyParams(short_window=5, long_window=20, fee_bps=5, slippage_bps=2, position_size_pct=35)
    full = MovingAverageCrossover(p).backtest(data).equity_curve
    for t in (60, 137, 250, len(data) - 2):
        part = MovingAverageCrossover(p).backtest(data.iloc[: t + 1]).equity_curve
        np.testing.assert_allclose(part.to_numpy(), full.iloc[: len(part)].to_numpy(), rtol=1e-12)
    # Always-rising series: the signal bar (before the entry) earns nothing.
    up = pd.DataFrame({"open": np.linspace(10, 20, 11), "close": np.linspace(10.5, 20.5, 11),
                       "sig": [0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1]},
                      index=pd.date_range("2024-01-01", periods=11, freq="D"))
    eq = _run(up, position_size_pct=50).equity_curve
    assert eq.iloc[2] == 10_000 and eq.iloc[3] > 10_000


# -------------------------------------------------------------------- Costs
def test_fee_lowers_return_with_partial_size():
    data = _mock()
    free = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=0,
                                                 position_size_pct=50)).backtest(data)
    paid = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=20,
                                                 position_size_pct=50)).backtest(data)
    assert paid.metrics["num_trades"] == free.metrics["num_trades"] > 4
    assert paid.equity_curve.iloc[-1] < free.equity_curve.iloc[-1]
    # The entry commission is paid on the invested share: w · E · c.
    res = _run(position_size_pct=50, fee_bps=100)
    c = 0.01
    assert res.equity_curve.iloc[3] == pytest.approx(10_000 * (0.5 + 0.5 * 12 / 11 * (1 - c)))
    assert res.round_trips["fees"].iloc[0] == pytest.approx(5_000 * c + 5_000 * (1 - c) / 11 * 12 * c)


# ---------------------------------------------------------------- Parameters
@pytest.mark.parametrize("bad", [0, -1, 101, float("nan"), float("inf")])
def test_invalid_position_size_raises(bad):
    with pytest.raises(ValueError):
        StrategyParams(position_size_pct=bad)
    with pytest.raises(ValueError):
        RsiMacdParams(position_size_pct=bad)


def test_valid_position_sizes_are_accepted():
    for ok in (0.01, 1, 50, 100, 100.0):
        assert StrategyParams(position_size_pct=ok).position_size_pct == ok
        assert RsiMacdParams(position_size_pct=ok).position_size_pct == ok
    assert StrategyParams().position_size_pct == 100.0 and RsiMacdParams().position_size_pct == 100.0


# ------------------------------------------------------- Grid and windows
def test_grid_with_partial_size_matches_loop():
    data = _mock()
    base = StrategyParams(fee_bps=5, slippage_bps=5, position_size_pct=30)
    shorts, longs = [5, 10, 20], [20, 50, 100]
    fast = sma_grid_vectorized(data, shorts, longs, base, bars_per_year=252)
    slow = grid_search(MovingAverageCrossover, data, {"short_window": shorts, "long_window": longs}, base,
                       bars_per_year=252)
    assert len(fast) == len(slow) == 8
    assert [r["parameters"] for r in fast] == [r["parameters"] for r in slow]
    assert [r["metrics"] for r in fast] == [r["metrics"] for r in slow]
    # And the sizing really counts: at 100% the results are different.
    whole = sma_grid_vectorized(data, shorts, longs, replace(base, position_size_pct=100.0), bars_per_year=252)
    by_pair = {tuple(r["parameters"].values()): r["metrics"]["total_return_pct"] for r in whole}
    assert any(by_pair[tuple(r["parameters"].values())] != r["metrics"]["total_return_pct"] for r in fast)
    start = str(data.index[150].date())
    assert sma_grid_vectorized(data, shorts, longs, base, start=start) == grid_search(
        MovingAverageCrossover, data, {"short_window": shorts, "long_window": longs}, base, start=start)


def test_window_returns_scales_with_size():
    data = _mock()
    full_p = StrategyParams(short_window=5, long_window=20, fee_bps=5, slippage_bps=5)
    full = window_returns(MovingAverageCrossover(full_p), data, 100, 300)
    half = window_returns(MovingAverageCrossover(replace(full_p, position_size_pct=50)), data, 100, 300)
    assert (half.positions == full.positions).all() and (half.turnover == full.turnover).all()
    entries = np.flatnonzero((full.positions.diff().fillna(full.positions) > 0).to_numpy())
    assert len(entries) >= 2
    # Same formula as the backtest: half the cash at every entry, final liquidation included.
    expected = scale_exposure(full.returns.to_numpy(), (full.positions.diff().fillna(full.positions) > 0).to_numpy(),
                              0.5)
    np.testing.assert_allclose(half.returns.to_numpy(), expected, rtol=1e-12)
    first = entries[0]
    assert half.returns.iloc[first] == pytest.approx(full.returns.iloc[first] / 2)
    assert 0 < abs((1 + half.returns).prod() - 1) < abs((1 + full.returns).prod() - 1)
    # At 100% the window is the same as before, to the bit.
    again = window_returns(MovingAverageCrossover(replace(full_p, position_size_pct=100.0)), data, 100, 300)
    assert (again.returns.to_numpy() == full.returns.to_numpy()).all()


def test_scale_exposure_keeps_precision_with_extreme_costs():
    # QA case: 20,000 bars, SMA 2/3, fee and slippage 500 bps, share 1%. The product of the returns at
    # 100% over the whole series falls below 1e-308; the per-stretch computation must not lose precision.
    data = generate_mock_ohlcv("UF", period="5y", interval="1h")
    p = StrategyParams(short_window=2, long_window=3, fee_bps=500, slippage_bps=500, position_size_pct=1)
    res = MovingAverageCrossover(p).backtest(data)
    # Returns at 100% from the formula (not from `pct_change` of the 100% curve, which goes below 1e-308).
    t0 = len(data) - len(res.equity_curve)
    held = res.signals["in_market"].astype(float).iloc[t0:]
    r = position_returns(data["close"].iloc[t0:], data["open"].iloc[t0:], held, 500, "next_open", 500)[0].to_numpy()
    entries = (held.diff().fillna(held) > 0).to_numpy()
    assert np.sum(np.log10(1 + r)) < -308                    # at 100% the capital goes below the minimum float
    # Reference with a loop: at every entry 1% of the cash is invested, without rebalancing.
    level, before, growth, started, out = 1.0, 1.0, 1.0, False, []
    for ri, e in zip(r, entries):
        if e:                                                # new trade: restart from the current cash
            before, growth, started = level, 1.0, True
        if started:                                          # out of position r = 0: the level stays still
            growth *= 1 + ri
            level = before * (0.99 + 0.01 * growth)
        out.append(level)
    np.testing.assert_allclose(res.equity_curve.to_numpy() / p.initial_capital, out, rtol=1e-9)
    assert res.round_trips["pnl"].sum() == pytest.approx(res.equity_curve.iloc[-1] - p.initial_capital, rel=1e-9)
