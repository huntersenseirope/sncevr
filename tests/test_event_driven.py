# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
Event-driven backtest with the same PaperBroker as the bot.

Parity with the vectorized one (`BaseStrategy.backtest`): same dates and sides of the trades, same prices,
equity equal after removing the known commission factor (the broker pays the commission on the
value w·E/(1 + c), the vectorized one on w·E: inside every trade the broker is worth
(1 − w) + w·G/(1 − c²) instead of (1 − w) + w·G). Fixed quantity on hand-built candles,
refusals for insufficient cash, prefixes against look-ahead and consistency with `TradingEngine.run_cycle`.

The `strict` mode (the strategy receives only data[:t+1]) is O(n²): here it runs once per set
of data; the rest uses `strict=False`, which the strict == fast test makes equivalent.
"""

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from backtest.event_driven import EventBacktestResult, expected_event_equity, parity_report, run_event_backtest
from config import Settings
from core.engine import TradingEngine
from core.pipeline import DataGuard, NoRisk, RiskDecision
from execution.broker import PaperBroker
from strategy.quant_model import BaseStrategy, MovingAverageCrossover, StrategyParams
from strategy.rsi_macd import RsiMacdFuzzy, RsiMacdParams
from strategy.volatility_breakout import VolatilityBreakout, VolatilityBreakoutParams
from tests.conftest import CLOSE, OPEN, SIGNAL, FixedSignal
from utils.data_fetcher import DataInfo, generate_mock_ohlcv

DATASETS = {"spy_2y_1d": ("SPY", "2y", "1d"), "btc_5d_5m": ("BTC-USD", "5d", "5m")}
_CACHE: dict[str, pd.DataFrame] = {}


def _data(name: str) -> pd.DataFrame:
    if name not in _CACHE:
        _CACHE[name] = generate_mock_ohlcv(*DATASETS[name])
    return _CACHE[name].copy()


def _ma(**params) -> MovingAverageCrossover:
    return MovingAverageCrossover(StrategyParams(**params))


def _hand(open_=OPEN, close=CLOSE, signal=SIGNAL) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(close), freq="D")
    return pd.DataFrame({"open": np.asarray(open_, dtype=float), "close": np.asarray(close, dtype=float),
                         "sig": signal}, index=idx)


def _fixed(**params) -> FixedSignal:
    params.setdefault("fee_bps", 0)
    return FixedSignal(StrategyParams(short_window=1, long_window=2, **params))


def _entries_so_far(vec) -> np.ndarray:
    """Entries executed up to every bar of the curve (from the vectorized one, independent of the module)."""
    held = vec.signals["in_market"].to_numpy()[-len(vec.equity_curve):]
    prev = np.concatenate(([0], held[:-1]))
    return np.cumsum((held > 0) & (prev == 0))


def _without_ids(trades: pd.DataFrame) -> pd.DataFrame:
    return trades.drop(columns=["order_id"])


# --------------------------------------------------------------- Parity
@pytest.mark.parametrize("slip", [0.0, 5.0])
@pytest.mark.parametrize("fee", [0.0, 5.0])
@pytest.mark.parametrize("execution", ["next_open", "close"])
@pytest.mark.parametrize("name", list(DATASETS))
def test_parity_with_vectorized(name, execution, fee, slip):
    data = _data(name)
    strat = _ma(fee_bps=fee, slippage_bps=slip, execution=execution)
    vec = strat.backtest(data)
    ev = run_event_backtest(strat, data, strict=False)
    assert isinstance(ev, EventBacktestResult)

    # Same trades: dates, sides and executed prices.
    assert len(vec.trades) >= 4
    assert list(ev.trades.index) == list(vec.trades.index)
    assert list(ev.trades["side"]) == list(vec.trades["side"])
    np.testing.assert_allclose(ev.trades["price"].to_numpy(), vec.trades["price"].to_numpy(), rtol=0, atol=1e-9)
    assert ev.metrics["pending_order"] == vec.metrics["pending_order"]
    assert list(ev.equity_curve.index) == list(vec.equity_curve.index)

    # Equity: the ratio is exactly the known factor (1 − c²)^−entries (w = 1), apart from
    # the rounding of the quantity to 6 decimals. Factor computed here, not from the module.
    c = fee / 10_000
    ratio = ev.equity_curve.to_numpy() / vec.equity_curve.to_numpy()
    factor = (1 - c * c) ** (-_entries_so_far(vec).astype(float))
    np.testing.assert_allclose(ratio / factor - 1, 0.0, rtol=0, atol=1e-7)
    if fee:
        # The factor is not noise: without removing it the gap exceeds the tolerance.
        assert np.abs(ratio - 1).max() > 1e-7
    else:
        np.testing.assert_allclose(ratio - 1, 0.0, rtol=0, atol=1e-7)

    rep = parity_report(strat, data, strict=False)
    assert rep["same_trades"] and rep["same_pending"]
    assert rep["max_price_diff"] <= 1e-9
    assert rep["max_equity_rel_diff"] <= 1e-9
    assert rep["entries"] == int(_entries_so_far(vec)[-1])
    assert rep["fee_factor_final"] == pytest.approx((1 - c * c) ** -rep["entries"], rel=1e-12)


@pytest.mark.parametrize("execution", ["next_open", "close"])
@pytest.mark.parametrize("name", list(DATASETS))
def test_parity_with_half_position_size(name, execution):
    data = _data(name)
    fee, slip, w = 5.0, 5.0, 0.5
    strat = _ma(fee_bps=fee, slippage_bps=slip, execution=execution, position_size_pct=50)
    vec = strat.backtest(data)
    ev = run_event_backtest(strat, data, strict=False)
    assert list(ev.trades.index) == list(vec.trades.index)
    assert list(ev.trades["side"]) == list(vec.trades["side"])
    # With w < 1 the factor lies between 1 and (1 − c²)^−entries (weighted mean of 1 and 1/(1 − c²)).
    c = fee / 10_000
    ratio = ev.equity_curve.to_numpy() / vec.equity_curve.to_numpy()
    upper = (1 - c * c) ** (-_entries_so_far(vec).astype(float))
    assert (ratio >= 1 - 1e-7).all() and (ratio <= upper * (1 + 1e-7)).all()
    # Exact value: inside every trade (1 − w) + w·G/(1 − c²) instead of (1 − w) + w·G.
    expected = expected_event_equity(vec.equity_curve, vec.signals["in_market"].to_numpy()[-len(ratio):],
                                     position_size_pct=50, fee_bps=fee, initial_capital=10_000.0)
    np.testing.assert_allclose(ev.equity_curve.to_numpy() / expected.to_numpy() - 1, 0.0, rtol=0, atol=1e-7)
    # parity_report with the share passed as an argument (the strategy stays at 100%).
    rep = parity_report(_ma(fee_bps=fee, slippage_bps=slip, execution=execution), data,
                        position_size_pct=50, strict=False)
    assert rep["position_size_pct"] == 50
    assert rep["same_trades"] and rep["same_pending"] and rep["max_price_diff"] <= 1e-9
    assert rep["max_equity_rel_diff"] <= 1e-9
    assert ev.metrics["sizing"] == "percent" and ev.metrics["position_size_pct"] == 50


def test_expected_equity_by_hand():
    # One trade: entry on bar 1, exit on bar 3. E0 = 1000, w = 0.5, c = 0.01.
    idx = pd.date_range("2024-01-01", periods=5, freq="D")
    eq = pd.Series([1000.0, 1100.0, 1200.0, 1150.0, 1150.0], index=idx)
    held = np.array([0, 1, 1, 0, 0])
    out = expected_event_equity(eq, held, position_size_pct=50, fee_bps=100, initial_capital=1000.0)
    k = 1 - 0.01 ** 2
    v = eq.to_numpy() / 1000.0                       # V = (1 − w) + w·G  ->  G = (V − 0.5) / 0.5
    vb = 0.5 + (v - 0.5) / k
    np.testing.assert_allclose(out.to_numpy(), [1000.0, *(1000.0 * vb[1:4]), 1000.0 * vb[3]], rtol=1e-15)
    # With the real quantity q = ρ·q* (q* = w·E/(P·(1 + c)), here P = 20): V_b = 1 − wρ + wρ·G/(1 − c²).
    q_star = 0.5 * 1000.0 / (20.0 * 1.01)
    rho = 24.75 / q_star
    out = expected_event_equity(eq, held, position_size_pct=50, fee_bps=100, initial_capital=1000.0,
                                entry_prices=[20.0], quantities=[24.75])
    g = (v - 0.5) / 0.5
    vb = 1 - 0.5 * rho + 0.5 * rho * g / k
    np.testing.assert_allclose(out.to_numpy(), [1000.0, *(1000.0 * vb[1:4]), 1000.0 * vb[3]], rtol=1e-15)


# ------------------------------------------------- Fixed quantity
def test_fixed_quantity_by_hand():
    # OPEN, CLOSE, SIGNAL of conftest: BUY at the open 11 (bar 3), SELL at the open 12 (bar 5),
    # BUY at the open 9.5 (bar 7). 2 units, commission 10 bps, capital 1000.
    data = _hand()
    ev = run_event_backtest(_fixed(fee_bps=10, initial_capital=1000.0), data, trade_quantity=2,
                            bars_per_year=252, strict=True)
    idx = data.index
    # Cash: 1000 − 2·11·1.001 = 977.978; + 2·12·0.999 = 1001.954; − 2·9.5·1.001 = 982.935.
    expected = [1000, 1000, 1000, 977.978 + 24, 977.978 + 25, 1001.954, 1001.954, 982.935 + 20]
    np.testing.assert_allclose(ev.equity_curve.to_numpy(), expected, rtol=0, atol=1e-9)
    assert list(ev.trades.index) == [idx[3], idx[5], idx[7]]
    assert list(ev.trades["side"]) == ["BUY", "SELL", "BUY"]
    assert list(ev.trades["quantity"]) == [2.0, 2.0, 2.0]
    np.testing.assert_allclose(ev.trades["fee"].to_numpy(), [0.022, 0.024, 0.019], rtol=0, atol=1e-12)
    assert ev.broker_state["cash"] == pytest.approx(982.935, abs=1e-9)
    assert ev.broker_state["positions"] == {"ASSET": 2.0}
    assert ev.metrics["sizing"] == "fixed" and ev.metrics["trade_quantity"] == 2.0
    assert ev.metrics["engine"] == "events" and ev.metrics["pending_order"] is None
    assert list(ev.positions.astype(int)) == [0, 0, 0, 1, 1, 0, 0, 1]
    # Round-trip from the real orders: 23.976 − 22.022 = 1.954 closed; 2·10 − 19.019 = 0.981 open.
    rt = ev.round_trips
    assert list(rt["status"]) == ["closed", "open"]
    np.testing.assert_allclose(rt["pnl"].to_numpy(), [1.954, 0.981], rtol=0, atol=1e-9)
    np.testing.assert_allclose(rt["fees"].to_numpy(), [0.046, 0.019], rtol=0, atol=1e-12)
    assert rt["pnl"].sum() == pytest.approx(ev.equity_curve.iloc[-1] - 1000.0, abs=1e-9)


@pytest.mark.parametrize("opens", [[10, 10, 10, 11, 11, 11, 11, 11], [10, 10, 10, 11, 12, 13, 14, 15]])
def test_insufficient_cash_is_rejected_and_not_repeated(opens):
    # 20 units at 11 cost 220 with 100 of cash: rejected. As in the bot (`Executor.repeated` of
    # core/pipeline) the same BUY repeats only if the price, the commission or the slippage falls, or if
    # side, quantity or cash change: here at a constant or rising price, with cash and costs still, it does not
    # repeat (the falling price is in test_rejected_buy_is_retried_when_the_price_falls_like_the_bot).
    data = _hand(open_=opens, close=opens, signal=[0, 0, 1, 1, 1, 1, 1, 1])
    ev = run_event_backtest(_fixed(initial_capital=100.0), data, trade_quantity=20, bars_per_year=252,
                            strict=False)
    idx = data.index
    assert ev.trades.empty and ev.metrics["num_trades"] == 0
    assert list(ev.rejected.index) == [idx[3]]
    assert ev.rejected["side"].tolist() == ["BUY"] and ev.rejected["quantity"].tolist() == [20.0]
    assert "Insufficient cash" in ev.rejected["reason"].iloc[0]
    assert list(ev.skipped.index) == list(idx[4:8])
    assert all("not repeated" in r for r in ev.skipped["reason"])
    assert ev.metrics["rejected_orders"] == 1 and ev.metrics["skipped_buys"] == 4
    assert ev.metrics["skipped_sells"] == 0
    assert ev.broker_state["rejected_count"] == 1
    assert ev.broker_state["rejected_orders"][0]["timestamp"] == idx[3].isoformat()
    np.testing.assert_allclose(ev.equity_curve.to_numpy(), 100.0)
    assert ev.metrics["pending_order"] == "BUY"         # signal 1, no position


def test_sum_of_round_trip_pnl_is_equity_change():
    data = _data("spy_2y_1d")
    for kw in ({}, {"trade_quantity": 7.5}, {"position_size_pct": 40}):
        ev = run_event_backtest(_ma(fee_bps=5, slippage_bps=5), data, strict=False, **kw)
        rt = ev.round_trips
        assert len(rt) >= 2
        assert rt["pnl"].sum() == pytest.approx(ev.equity_curve.iloc[-1] - 10_000.0, abs=1e-6)
        buys = ev.trades[ev.trades["side"] == "BUY"]
        np.testing.assert_array_equal(rt["quantity"].to_numpy(), buys["quantity"].to_numpy())


# ------------------------------------------------------------ Look-ahead
@pytest.mark.parametrize("name, execution", [("spy_2y_1d", "next_open"), ("btc_5d_5m", "close")])
def test_strict_matches_fast(name, execution):
    data = _data(name)
    strat = _ma(fee_bps=5, slippage_bps=5, execution=execution)
    strict = run_event_backtest(strat, data, strict=True)
    fast = run_event_backtest(strat, data, strict=False)
    pd.testing.assert_series_equal(strict.equity_curve, fast.equity_curve, check_exact=True)
    pd.testing.assert_frame_equal(_without_ids(strict.trades), _without_ids(fast.trades), check_exact=True)
    assert strict.metrics["strict"] is True and fast.metrics["strict"] is False
    same = {k: v for k, v in strict.metrics.items() if k != "strict"}
    assert same == {k: v for k, v in fast.metrics.items() if k != "strict"}


@pytest.mark.parametrize("execution", ["next_open", "close"])
def test_prefix_runs_match_start_of_full_run(execution):
    # run(data[:k]) must be the beginning of run(data): no bar uses data that will come later.
    data = _data("spy_2y_1d")
    strat = _ma(fee_bps=5, slippage_bps=5, execution=execution)
    full = run_event_backtest(strat, data, strict=False)
    t0 = strat.warmup_bars()
    for k in (t0 + 1, t0 + 2, 120, 251, 400, len(data) - 1):
        part = run_event_backtest(strat, data.iloc[:k], strict=False)
        pd.testing.assert_series_equal(part.equity_curve, full.equity_curve.iloc[: k - t0], check_exact=True)
        last = data.index[k - 1]
        if execution == "close":
            # At the close of the last bar the prefix does not execute: that trade is its pending order.
            cut = full.trades[full.trades.index < last]
            at_pending = full.trades[full.trades.index == last]
        else:
            cut = full.trades[full.trades.index <= last]
            at_pending = full.trades[full.trades.index == data.index[k]]
        pd.testing.assert_frame_equal(_without_ids(part.trades), _without_ids(cut), check_exact=True)
        expected = at_pending["side"].iloc[0] if len(at_pending) else None
        assert part.metrics["pending_order"] == expected


class _PeekTomorrow(BaseStrategy):
    """Deliberate look-ahead (tomorrow's close): only `strict` neutralizes it."""

    name = "test_peek_tomorrow"

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = data.copy()
        df["signal"] = (df["close"].shift(-1) > df["close"]).astype(int)
        df["position"] = df["signal"].diff().fillna(0).astype(int)
        return df


def test_strict_mode_hides_the_future():
    data = generate_mock_ohlcv("PEEK", "6mo", "1d")
    strat = _PeekTomorrow(StrategyParams(fee_bps=0))
    strict = run_event_backtest(strat, data, strict=True)
    fast = run_event_backtest(strat, data, strict=False)
    # With only the data up to t tomorrow's close is not there: no signal, no trade.
    assert strict.metrics["num_trades"] == 0
    assert fast.metrics["num_trades"] > 10
    assert fast.equity_curve.iloc[-1] > 1.5 * strict.equity_curve.iloc[-1]


def test_test_strategy_is_not_discovered_by_lookahead_suite():
    from tests.test_lookahead import _concrete_strategies

    assert _PeekTomorrow not in _concrete_strategies()


# Entry rules
def test_missing_open_uses_previous_close():
    opens = list(OPEN)
    opens[5] = float("nan")                    # SELL of bar 5: at the close of bar 4 (12.5)
    data = _hand(open_=opens)
    strat = _fixed(fee_bps=10)
    ev = run_event_backtest(strat, data, bars_per_year=252, strict=True)
    assert ev.trades["price"].tolist() == [11.0, 12.5, 9.5]
    assert ev.metrics["open_missing_bars"] == 1
    rep = parity_report(strat, data, bars_per_year=252, strict=False)
    assert rep["same_trades"] and rep["max_price_diff"] <= 1e-9 and rep["max_equity_rel_diff"] <= 1e-9


def test_pending_order_on_last_bar():
    data = _hand(signal=[0, 0, 1, 1, 0, 0, 1, 0])
    for execution, expected in (("next_open", "SELL"), ("close", "SELL")):
        strat = _fixed(execution=execution)
        ev = run_event_backtest(strat, data, bars_per_year=252, strict=False)
        assert ev.metrics["pending_order"] == expected == strat.backtest(data, 252).metrics["pending_order"]


def test_active_stops_are_modelled():
    # The stops are now in the event-driven backtest (tests/test_event_stops.py): no ValueError.
    ev = run_event_backtest(_ma(stop_loss_pct=2.0), _data("spy_2y_1d"), strict=False)
    assert ev.metrics["exit_reasons"]["stop_loss"] >= 1


def test_next_open_requires_open_column():
    data = _hand().drop(columns=["open"])
    with pytest.raises(ValueError, match="open"):
        run_event_backtest(_fixed(), data)
    assert run_event_backtest(_fixed(execution="close"), data, strict=False).metrics["num_trades"] == 3


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, "2", None])
def test_invalid_trade_quantity_raises(bad):
    with pytest.raises(ValueError, match="trade_quantity"):
        run_event_backtest(_fixed(), _hand(), trade_quantity=bad)


@pytest.mark.parametrize("off", [0, 0.0, -1.0, -5])
def test_non_positive_trade_quantity_means_percent(off):
    # Like sizer_from_settings: TRADE_QUANTITY <= 0 means «use the cash share».
    ev = run_event_backtest(_fixed(), _hand(), trade_quantity=off, strict=False)
    assert ev.metrics["sizing"] == "percent" and ev.metrics["trade_quantity"] == 0.0
    assert ev.metrics["position_size_pct"] == 100.0


def test_numpy_numbers_are_accepted():
    ev = run_event_backtest(_fixed(), _hand(), trade_quantity=np.int64(2), strict=False)
    assert ev.metrics["sizing"] == "fixed" and ev.metrics["trade_quantity"] == 2.0
    assert isinstance(ev.metrics["trade_quantity"], float)
    assert ev.trades["quantity"].tolist() == [2.0, 2.0, 2.0]
    ev = run_event_backtest(_fixed(), _hand(), position_size_pct=np.float64(50), strict=False)
    assert ev.metrics["position_size_pct"] == 50.0 and isinstance(ev.metrics["position_size_pct"], float)
    ev = run_event_backtest(_fixed(), _hand(), position_size_pct=np.int64(40), strict=False)
    assert ev.metrics["position_size_pct"] == 40.0


@pytest.mark.parametrize("bad", [0, -5, 150, 100.5, float("nan"), True])
def test_invalid_position_size_raises(bad):
    # Like the vectorized one and /api/backtest: 0 < share <= 100. Above 100 the bot would cap at 100;
    # here it is a clear error (for the bot's share: resolve_position_size).
    with pytest.raises(ValueError, match="position_size_pct"):
        run_event_backtest(_fixed(), _hand(), position_size_pct=bad)


def test_start_after_last_bar_raises():
    with pytest.raises(ValueError, match="No bar to evaluate"):
        run_event_backtest(_fixed(), _hand(), start="2030-01-01")


def test_start_is_like_vectorized():
    data = _data("spy_2y_1d")
    strat = _ma(fee_bps=0)
    start = data.index[200]
    vec = strat.backtest(data, start=start)
    ev = run_event_backtest(strat, data, start=start, strict=False)
    assert ev.equity_curve.index[0] == start == vec.equity_curve.index[0]
    assert list(ev.trades.index) == list(vec.trades.index)
    np.testing.assert_allclose(ev.equity_curve.to_numpy(), vec.equity_curve.to_numpy(), rtol=1e-7)


def test_rejected_buy_is_retried_when_the_price_falls_like_the_bot():
    # Cash 100, quantity 10: at 11 the BUY costs 110 and is rejected; at 8 it costs 80 and goes out, both in the
    # event-driven backtest and with the bot's Executor (same rule: price fell → retry).
    from core.pipeline import Executor, OrderIntent

    opens = [10, 10, 10, 11, 8, 8, 8, 8]
    data = _hand(open_=opens, close=opens, signal=[0, 0, 1, 1, 1, 1, 1, 1])
    ev = run_event_backtest(_fixed(initial_capital=100.0), data, trade_quantity=10, bars_per_year=252,
                            strict=False)
    idx = data.index
    assert list(ev.rejected.index) == [idx[3]] and ev.rejected["price"].tolist() == [11.0]
    assert ev.trades["side"].tolist() == ["BUY"] and list(ev.trades.index) == [idx[4]]
    assert ev.trades["price"].tolist() == [8.0] and ev.trades["quantity"].tolist() == [10.0]
    assert ev.skipped.empty and ev.metrics["skipped_buys"] == 0 and ev.metrics["rejected_orders"] == 1
    assert ev.broker_state["positions"] == {"ASSET": 10.0}

    broker = PaperBroker(initial_cash=100.0, fee_bps=0, slippage_bps=0)
    bot = Executor(broker)
    first = bot.execute(OrderIntent(symbol="ASSET", side="BUY", quantity=10.0, reference_price=11.0))
    same = OrderIntent(symbol="ASSET", side="BUY", quantity=10.0, reference_price=11.0)
    lower = OrderIntent(symbol="ASSET", side="BUY", quantity=10.0, reference_price=8.0)
    assert first.status == "rejected" and bot.repeated(same) is not None and bot.repeated(lower) is None
    assert bot.execute(lower).status == "filled"


def test_fixed_quantity_has_no_vectorized_twin():
    with pytest.raises(ValueError, match="trade_quantity"):
        parity_report(_fixed(), _hand(), trade_quantity=2)


def test_metrics_and_benchmark_like_vectorized():
    data = _data("spy_2y_1d")
    strat = _ma(fee_bps=5, slippage_bps=5)
    vec = strat.backtest(data)
    ev = run_event_backtest(strat, data, strict=False)
    pd.testing.assert_series_equal(ev.benchmark_curve, vec.benchmark_curve)
    for key in ("bars", "bars_per_year", "num_trades", "buy_and_hold_return_pct", "warmup_bars", "data_start",
                "strategy", "params", "win_rate_pct", "exposure_pct"):
        assert ev.metrics[key] == vec.metrics[key], key
    assert ev.metrics["engine"] == "events" and ev.metrics["rejected_orders"] == 0 and ev.metrics["skipped_buys"] == 0
    assert ev.metrics["final_equity"] == pytest.approx(vec.metrics["final_equity"], rel=1e-5)


# ------------------------------------------------------ Consistency with the bot
class _ReplayFetcher:
    """
    Fake fetcher: gives the engine the data up to bar `t` (daily data in the past),
    downloaded «now» for the engine's `clock` (like `_FixedFetcher` of test_pipeline):
    with the download time known and after the close, the last candle counts as closed.
    """

    def __init__(self, data: pd.DataFrame, clock) -> None:
        self.data = data
        self.t = 0
        self.clock = clock
        self.last_source_used = None

    def get_ohlcv_with_info(self, symbol, period, interval):
        df = self.data.iloc[: self.t + 1].copy()
        fetched_at = (self.clock() - pd.Timestamp(0)).total_seconds()
        info = DataInfo(symbol=symbol, interval=interval, requested_source="mock", source="mock",
                        rows=len(df), last_bar=df.index[-1].isoformat(), fetched_at=fetched_at)
        self.last_source_used = "mock"
        return df, info


# (10, 30): signal 0 on the first evaluated bar; (5, 20) and (8, 21): signal 1 already on the first bar,
# where bot and backtest must buy together (same minimum of bars: warmup_bars() + 1).
WINDOWS = {(10, 30): 0, (5, 20): 1, (8, 21): 1}


@pytest.mark.parametrize("windows", list(WINDOWS))
@pytest.mark.parametrize("sizing", [{"position_size_pct": 100.0, "trade_quantity": 0.0},
                                    {"position_size_pct": 60.0, "trade_quantity": 0.0},
                                    {"position_size_pct": 100.0, "trade_quantity": 30.0},
                                    # Fixed risk per trade: ATR of the signal candle,
                                    # with the cap at 100% and at 30% of the cash.
                                    {"sizer": "volatility", "sizer_risk_pct": 1.0, "sizer_atr_mult": 2.0,
                                     "sizer_atr_window": 14, "position_size_pct": 100.0, "trade_quantity": 0.0},
                                    {"sizer": "volatility", "sizer_risk_pct": 1.0, "sizer_atr_mult": 2.0,
                                     "sizer_atr_window": 14, "position_size_pct": 30.0, "trade_quantity": 0.0}])
def test_matches_trading_engine_run_cycle(sizing, windows):
    # The bot on daily data executes at the close of the last bar with the signal up to there:
    # it is the event-driven backtest with execution="close" and strict=True, bar by bar.
    data = generate_mock_ohlcv("SPY", "1y", "1d")
    short, long = windows
    params = StrategyParams(short_window=short, long_window=long, fee_bps=5, slippage_bps=5, execution="close")
    strat = MovingAverageCrossover(params)
    assert int(strat.generate_signals(data)["signal"].iloc[strat.warmup_bars()]) == WINDOWS[windows]
    cfg = replace(Settings(), symbol="SPY", data_source="mock", data_interval="1d", data_period="1y",
                  initial_capital=10_000.0, fee_bps=5.0, slippage_bps=5.0, **sizing)
    # Engine clock: cycle t runs right after the close of bar t (daily: start
    # + 1 day + the one-minute margin), and the data are downloaded at that moment.
    now = {"t": data.index[0]}
    fetcher = _ReplayFetcher(data, clock=lambda: now["t"])
    broker = PaperBroker(initial_cash=10_000.0, fee_bps=5, slippage_bps=5)
    engine = TradingEngine(cfg, strategy=strat, fetcher=fetcher, broker=broker, risk=NoRisk(),
                           clock=lambda: now["t"])
    volatility = ({"risk_pct": sizing["sizer_risk_pct"], "atr_mult": sizing["sizer_atr_mult"],
                   "atr_window": sizing["sizer_atr_window"]} if sizing.get("sizer") == "volatility" else None)
    ev = run_event_backtest(strat, data, symbol="SPY", strict=True, position_size_pct=sizing["position_size_pct"],
                            trade_quantity=sizing["trade_quantity"], volatility=volatility)
    assert ev.metrics["sizing"] == ("volatility" if volatility else "fixed" if sizing["trade_quantity"] else "percent")
    t0 = strat.warmup_bars()
    assert engine.bars_needed == t0 + 1 == ev.metrics["signal_min_bars"]
    bot_equity, bot_bars = [], []
    for t in range(t0, len(data)):
        # Equity before cycle t: state after cycle t−1, valued at the close of t.
        bot_equity.append(broker.cash + broker.get_position("SPY") * float(data["close"].iloc[t]))
        fetcher.t = t
        now["t"] = data.index[t] + pd.Timedelta(days=1, minutes=2)
        sent = len(broker.orders)
        signal = engine.run_cycle()
        bot_bars += [data.index[t]] * (len(broker.orders) - sent)
        # The engine evaluates bar t (closed), not the one before: no bar of delay, and already on the
        # first evaluated bar (t0, with warmup_bars() + 1 closed candles) there is a signal, like the backtest.
        assert signal["timestamp"] == data.index[t].isoformat() and signal["orders_blocked"] is None, signal
        assert signal["signal"] in (0, 1), signal
    np.testing.assert_allclose(ev.equity_curve.to_numpy(), bot_equity, rtol=0, atol=1e-9)
    last = data.index[-1].isoformat()
    bot = [o for o in broker.orders]
    # The bot also executes on the last bar; the backtest leaves it as a pending order.
    executed_last = len(bot) > len(ev.trades)
    assert ev.metrics["pending_order"] == (bot[-1].side if executed_last else None)
    bot = bot[:len(ev.trades)]
    assert len(bot) >= 4
    # Order by order, with the bar in which the bot sent it: the first BUY already at t0 when the
    # signal starts from 1.
    assert bot_bars[:len(bot)] == list(ev.trades.index), (bot_bars[:4], list(ev.trades.index[:4]))
    assert (bot_bars[0] == data.index[t0]) == bool(WINDOWS[windows])
    assert [o.side for o in bot] == ev.trades["side"].tolist()
    assert [o.price for o in bot] == ev.trades["price"].tolist()
    assert [o.quantity for o in bot] == ev.trades["quantity"].tolist()
    assert all(ts < last for ts in ev.trades.index.map(lambda d: d.isoformat()))


# ------------------------------------------------- All the strategies in strategy/
def _strategies() -> dict:
    """Every strategy in `strategy/` (discovered as in test_lookahead), plus tuned RSI/MACD."""
    from tests.test_lookahead import _concrete_strategies

    found = {cls.__name__: cls for cls in _concrete_strategies()}
    assert {"MovingAverageCrossover", "RsiMacdFuzzy"} <= set(found)
    out = {name: (lambda cls=cls, **kw: cls(replace(cls().params, **kw))) for name, cls in found.items()}
    tuned = RsiMacdParams(rsi_window=7, macd_fast=5, macd_slow=13, macd_signal=5, sto_k=9, sto_smooth=2,
                          norm_window=20, sigma=1.3, threshold=0.05)
    out["RsiMacdFuzzy_tuned"] = lambda **kw: RsiMacdFuzzy(replace(tuned, **kw))
    # With its defaults the breakout never trades on the daily series used here (SPY 2y; on 5-minute candles it does):
    # a wider squeeze, and the relative mode.
    breakout = VolatilityBreakoutParams(squeeze_pct=20)
    out["VolatilityBreakout"] = lambda **kw: VolatilityBreakout(replace(breakout, **kw))
    relative = VolatilityBreakoutParams(squeeze_mode="relative", bb_window=10, squeeze_recent=5, squeeze_ref=10,
                                        squeeze_drop_pct=20)
    out["VolatilityBreakout_relative"] = lambda **kw: VolatilityBreakout(replace(relative, **kw))
    return out


STRATEGIES = _strategies()


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_every_strategy_strict_matches_fast_and_vectorized(name):
    # A single strict run per strategy (O(n²)); the rest in fast mode.
    data = _data("spy_2y_1d")
    strat = STRATEGIES[name](fee_bps=5, slippage_bps=5)
    strict = run_event_backtest(strat, data, strict=True)
    fast = run_event_backtest(strat, data, strict=False)
    pd.testing.assert_series_equal(strict.equity_curve, fast.equity_curve, check_exact=True)
    pd.testing.assert_frame_equal(_without_ids(strict.trades), _without_ids(fast.trades), check_exact=True)
    assert strict.metrics["num_trades"] >= 2
    for execution in ("next_open", "close"):
        for dataset in DATASETS:
            rep = parity_report(STRATEGIES[name](fee_bps=5, slippage_bps=5, execution=execution), _data(dataset),
                                strict=False)
            assert rep["same_trades"] and rep["same_pending"], (execution, dataset)
            assert rep["max_price_diff"] <= 1e-9 and rep["max_equity_rel_diff"] <= 1e-9, (execution, dataset)


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_every_strategy_prefix_runs(name):
    data = _data("spy_2y_1d")
    strat = STRATEGIES[name](fee_bps=5)
    full = run_event_backtest(strat, data, strict=False)
    t0 = data.index.get_loc(full.equity_curve.index[0])
    for k in (t0 + 1, t0 + 2, t0 + 40, 300, len(data) - 1):
        part = run_event_backtest(strat, data.iloc[:k], strict=False)
        pd.testing.assert_series_equal(part.equity_curve, full.equity_curve.iloc[: k - t0], check_exact=True)
        cut = full.trades[full.trades.index <= data.index[k - 1]]
        pd.testing.assert_frame_equal(_without_ids(part.trades), _without_ids(cut), check_exact=True)


def test_rsi_macd_starts_where_the_signal_can_be_computed():
    # RsiMacdFuzzy has warmup_bars() = 74 and generate_signals accepts 75 bars (warmup_bars() + 1, the
    # contract of tests/test_strategy_contract.py): with only the data up to t the first signal is on
    # bar 74, the same from which the vectorized one starts. Before that the strategy rejects the data.
    data = _data("spy_2y_1d")
    strat = RsiMacdFuzzy(RsiMacdParams(fee_bps=5))
    ev = run_event_backtest(strat, data.iloc[:150], strict=True)      # strict default
    assert strat.warmup_bars() == 74 and ev.metrics["warmup_bars"] == 74
    assert ev.metrics["signal_min_bars"] == 75
    assert ev.equity_curve.index[0] == data.index[74]
    assert strat.backtest(data).equity_curve.index[0] == data.index[74]
    rep = parity_report(strat, data, strict=False)
    assert rep["start"] == data.index[74].isoformat()
    assert rep["same_trades"] and rep["max_equity_rel_diff"] <= 1e-9
    # With an explicit later start that one applies.
    late = run_event_backtest(strat, data, start=data.index[100], strict=False)
    assert late.equity_curve.index[0] == data.index[100]


# ------------------------------------- Parity at any price and with high costs
@pytest.mark.parametrize("scale", [1.0, 1e3, 1e5])
@pytest.mark.parametrize("fee, slip", [(5.0, 5.0), (100.0, 20.0), (500.0, 20.0)])
@pytest.mark.parametrize("pct", [100, 50, 30])
def test_parity_at_any_price_and_high_costs(scale, fee, slip, pct):
    # The expected equity uses the real quantities (rounded to 6 decimals): the parity stays tight even
    # with high prices, where the rounding weighs (with ×1e5 and w = 30 without correction it would be ~1e-3).
    data = _data("btc_5d_5m")
    data[["open", "high", "low", "close"]] *= scale
    execution = "close" if (scale == 1e5 and pct == 30) else "next_open"
    strat = _ma(fee_bps=fee, slippage_bps=slip, execution=execution)
    rep = parity_report(strat, data, position_size_pct=pct, strict=False)
    assert rep["trades"]["vectorized"] >= 20
    assert rep["same_trades"] and rep["same_pending"]
    assert rep["max_price_diff"] <= 1e-12 * scale
    assert rep["max_equity_rel_diff"] <= 1e-9
    # The quantities are the ideal w·E/(P·(1 + c)) rounded down to the millionth.
    assert 0.0 <= rep["max_quantity_gap"] <= 2e-6
    if fee >= 100:
        # Here the commission factor is large (4 orders above the tolerance): the formula for
        # w < 1 does not pass by chance.
        assert rep["max_equity_rel_diff_raw"] > 1e-5


# ---------------------------------------------------- Order dates in the broker
@pytest.mark.parametrize("execution, bars", [("next_open", [3, 5, 7]), ("close", [2, 4, 6])])
def test_order_timestamps_are_bar_dates(execution, bars):
    data = _hand()
    ev = run_event_backtest(_fixed(fee_bps=10, execution=execution), data, bars_per_year=252, strict=False)
    stamps = [o["timestamp"] for o in ev.broker_state["orders"]]
    assert stamps == [data.index[b].isoformat() for b in bars]
    assert list(ev.trades.index) == [data.index[b] for b in bars]
    assert [o["id"] for o in ev.broker_state["orders"]] == ev.trades["order_id"].tolist()


# Signals and risk
class _NanAt(BaseStrategy):
    """NaN signal on bar 5 (then 1): the bot would error out."""

    name = "test_nan_signal"

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = data.copy()
        sig = pd.Series(1.0, index=df.index)
        sig.iloc[:3] = 0.0
        if len(sig) > 5:
            sig.iloc[5] = np.nan
        df["signal"] = sig
        df["position"] = sig.diff().fillna(0)
        return df


@pytest.mark.parametrize("strict", [True, False])
def test_nan_signal_raises_in_both_modes(strict):
    with pytest.raises(ValueError, match="Invalid signal at bar"):
        run_event_backtest(_NanAt(StrategyParams(fee_bps=0)), _hand(), strict=strict)


def test_data_guard_is_refused_clearly():
    with pytest.raises(ValueError, match="DataGuard"):
        run_event_backtest(_fixed(), _hand(), risk=DataGuard(lambda info: None))


class _NoSellWhileLong:
    """Test risk: stops orders when there is an open position (so the SELLs)."""

    def review(self, target, context):
        held = context.account is not None and (context.account.position or 0) > 0
        return RiskDecision(target, "sales suspended" if held else None)


def test_blocked_sells_are_counted():
    # BUY at the open of bar 3; the SELLs due from the decisions of bars 4 and 5 are stopped
    # (one entry per bar), then the signal goes back to 1 and the position stays open.
    data = _hand()
    ev = run_event_backtest(_fixed(), data, risk=_NoSellWhileLong(), bars_per_year=252, strict=False)
    assert ev.trades["side"].tolist() == ["BUY"]
    assert list(ev.skipped.index) == [data.index[4], data.index[5]]
    assert ev.skipped["side"].tolist() == ["SELL", "SELL"]
    assert (ev.skipped["reason"] == "sales suspended").all()
    assert ev.metrics["skipped_sells"] == 2 and ev.metrics["skipped_buys"] == 0


# -------------------------------------- Full RiskContext and notes
class _Recorder(NoRisk):
    """Records the RiskContexts received; with `pause` removes the BUYs and leaves a note (not a block)."""

    def __init__(self, pause: bool = False) -> None:
        self.contexts = []
        self.pause = pause

    def review(self, target, context):
        self.contexts.append(context)
        if self.pause and target is not None and target.weight > 0:
            return RiskDecision(target=None, note="pause after the loss")
        return RiskDecision(target=target)


@pytest.mark.parametrize("execution", ["next_open", "close"])
def test_risk_context_has_bar_equity_and_entry_price(execution):
    data = _data("spy_2y_1d")
    risk = _Recorder()
    ev = run_event_backtest(_ma(fee_bps=5, slippage_bps=5, execution=execution), data, risk=risk, strict=False)
    eval_index = ev.equity_curve.index
    assert [c.bar for c in risk.contexts] == [ts.isoformat() for ts in eval_index]
    # equity = cash + position × close with the broker's exact values: the same as the curve's.
    np.testing.assert_array_equal([c.equity for c in risk.contexts], ev.equity_curve.to_numpy())
    # entry_price: executed price of the last BUY if the position is open when deciding, otherwise None.
    buys = ev.trades[ev.trades["side"] == "BUY"]
    open_entry = None
    trades = list(zip(ev.trades.index, ev.trades["side"], ev.trades["price"]))
    k = 0
    for ts, ctx in zip(eval_index, risk.contexts):
        while k < len(trades) and trades[k][0] <= ts and (execution == "next_open" or trades[k][0] < ts):
            open_entry = trades[k][2] if trades[k][1] == "BUY" else None
            k += 1
        assert ctx.entry_price == open_entry, ts
    assert len(buys) >= 2 and any(c.entry_price is not None for c in risk.contexts)


def test_risk_note_skips_the_due_buy_without_blocking():
    data = _hand()
    risk = _Recorder(pause=True)
    ev = run_event_backtest(_fixed(), data, risk=risk, bars_per_year=252, strict=False)
    assert ev.trades.empty and ev.rejected.empty
    # One BUY due for every bar with signal 1 and no position: one entry with the note, BUY side.
    due = [t for t in range(len(data)) if SIGNAL[t] == 1]
    assert list(ev.skipped.index) == [data.index[t] for t in due]
    assert set(ev.skipped["reason"]) == {"pause after the loss"} and set(ev.skipped["side"]) == {"BUY"}
    assert ev.metrics["skipped_buys"] == len(due) and ev.metrics["skipped_sells"] == 0
    assert ev.metrics["pending_order"] is None


def test_risk_note_with_a_target_is_not_a_skip():
    class NoteOnly(NoRisk):
        def review(self, target, context):
            return RiskDecision(target=target, note="information only")

    ev = run_event_backtest(_fixed(), _hand(), risk=NoteOnly(), bars_per_year=252, strict=False)
    plain = run_event_backtest(_fixed(), _hand(), bars_per_year=252, strict=False)
    pd.testing.assert_frame_equal(_without_ids(ev.trades), _without_ids(plain.trades))
    assert ev.skipped.empty
