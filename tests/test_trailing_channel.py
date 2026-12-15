# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Channel trailing stop: the low of the last N bars as a stop that rises and does not fall."""

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from backtest.event_driven import run_event_backtest
from strategy.lookahead import assert_no_lookahead
from strategy.optimization import genetic_search, grid_search, sma_grid_vectorized
from strategy.quant_model import (
    CHANNEL_LIMITS,
    EXIT_REASONS,
    MovingAverageCrossover,
    StrategyParams,
    channel_floor,
    check_channel_bars,
    exit_levels,
    position_path,
)
from strategy.rsi_macd import RsiMacdParams
from tests.conftest import FixedSignal
from tests.test_jobs import api_jobs  # noqa: F401  (fixture)
from utils.data_fetcher import generate_mock_ohlcv

# Hand-built candles, N = 3. The signal is at bar 1: entry at the open of bar 2 (100, next_open).
#          open   high   low   close  sig        floor_t = min(low[t-3..t-1])
BARS = [(100.0, 101.0, 99.0, 100.0, 0),       # 0   -
        (100.0, 101.0, 98.0, 100.0, 1),       # 1   -
        (100.0, 102.0, 97.0, 101.0, 1),       # 2   -   (entry: channel not yet defined, t < N)
        (101.0, 104.0, 100.0, 103.0, 1),      # 3   min(99, 98, 97) = 97
        (103.0, 106.0, 101.0, 105.0, 1),      # 4   min(98, 97, 100) = 97
        (105.0, 108.0, 102.0, 107.0, 1),      # 5   min(97, 100, 101) = 97
        (107.0, 109.0, 103.0, 106.0, 1),      # 6   min(100, 101, 102) = 100
        (106.0, 107.0, 99.0, 100.0, 1),       # 7   min(101, 102, 103) = 101 → the low 99 touches it
        (100.0, 101.0, 98.0, 99.0, 0),
        (99.0, 100.0, 98.0, 99.0, 0)]
FLOORS = [np.nan, np.nan, np.nan, 97.0, 97.0, 97.0, 100.0, 101.0, 99.0, 98.0]


def _frame(rows=BARS) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(rows), freq="D")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close", "sig"], index=idx)


def _with(bar: int, candle, rows=BARS):
    rows = [list(r) for r in rows]
    rows[bar][:4] = candle
    return [tuple(r) for r in rows]


def _run(rows=BARS, **params):
    params.setdefault("fee_bps", 0)
    return FixedSignal(StrategyParams(short_window=1, long_window=2, **params)).backtest(_frame(rows),
                                                                                         bars_per_year=252)


def _trades(res) -> list[tuple]:
    return [(res.equity_curve.index.get_loc(ts), side, round(price, 6), reason)
            for ts, side, price, reason in zip(res.trades.index, res.trades["side"], res.trades["price"],
                                               res.trades["reason"])]


def _mock(period="2y"):
    return generate_mock_ohlcv("SPY", period, "1d")


# ------------------------------------------------------------------ a) by hand
def test_channel_levels_by_hand():
    frame = _frame()
    np.testing.assert_array_equal(channel_floor(frame["low"].to_numpy(), 3), np.array(FLOORS), strict=False)
    # Level: 97 (bar 3) → 97 → 97 → max(97, 100) = 100 (bar 6) → max(100, 101) = 101 (bar 7).
    # Bar 7 opens at 106 and falls to 99: it touches 101, the exit is at the level and the reason is the channel.
    res = _run(trailing_channel_bars=3)
    assert _trades(res) == [(2, "BUY", 100.0, "signal"), (7, "SELL", 101.0, "trailing_channel")]
    assert list(res.signals["in_market"]) == [0, 0, 1, 1, 1, 1, 1, 0, 0, 0]
    assert list(res.round_trips["exit_reason"]) == ["trailing_channel"]
    assert res.metrics["exit_reasons"] == {"signal": 0, "stop_loss": 0, "take_profit": 0, "trailing_stop": 0,
                                           "trailing_channel": 1}
    # A low of bar 6 below the level of the time (100) would make it exit one round earlier, at 100.
    early = _run(_with(6, (107.0, 109.0, 99.5, 106.0)), trailing_channel_bars=3)
    assert _trades(early)[1] == (6, "SELL", 100.0, "trailing_channel")
    # Gap: the bar opens below the level → exit at the open, not at the level.
    gap = _run(_with(7, (98.0, 99.0, 96.0, 97.0)), trailing_channel_bars=3)
    assert _trades(gap)[1] == (7, "SELL", 98.0, "trailing_channel")


def test_channel_floor_is_a_pure_shifted_rolling_minimum():
    low = np.array([5.0, 3.0, 4.0, 6.0, 2.0, 7.0])
    np.testing.assert_array_equal(channel_floor(low, 2), [np.nan, np.nan, 3.0, 3.0, 4.0, 2.0], strict=False)
    assert channel_floor(low, 2).dtype == float and len(channel_floor(low, 6)) == 6
    assert np.isnan(channel_floor(low, 6)).all()
    assert list(channel_floor(low, 3)[3:]) == [3.0, 3.0, 2.0]


# ----------------------------------------------- b) the level never falls
def test_channel_level_never_goes_down():
    # With a channel that falls after the entry (ever lower lows) the level stays the highest seen:
    # here the already computed channel is passed, to isolate the «rises and does not fall» rule.
    rows = [(100.0, 101.0, 99.0, 100.0, 0), (100.0, 101.0, 99.0, 100.0, 1), (100.0, 102.0, 99.5, 101.0, 1),
            (101.0, 102.0, 99.2, 101.0, 1), (101.0, 102.0, 97.0, 100.0, 1), (100.0, 101.0, 97.5, 100.0, 1),
            (100.0, 101.0, 96.5, 100.0, 1), (100.0, 101.0, 96.0, 100.0, 1)]
    data = _frame(rows)
    held = data["sig"].shift(1).fillna(0).astype(float)
    # Falling channel: 99 (at the entry bar), then 98, 97, 96… The level stays 99: bar 3 (low 99.2)
    # does not touch it even with the channel at 98, bar 4 (low 97) does and it exits at 99, not at 97 or 98.
    falling = pd.Series([np.nan, np.nan, 99.0, 98.0, 97.0, 96.0, 95.0, 94.0], index=data.index)
    path = position_path(data["close"], data["open"], held, 0, high=data["high"], low=data["low"],
                         trailing_channel_bars=3, channel_floor=falling)
    assert path.exit_reason == {4: "trailing_channel"} and path.price.iloc[4] == 99.0
    # Higher than before afterwards: the level rises (98 → 99.5) and does not come back down.
    rising_then_down = pd.Series([np.nan, np.nan, 97.0, 98.0, 99.5, 97.0, 96.0, 95.0], index=data.index)
    rows2 = [(100.0, 101.0, 99.0, 100.0, 0), (100.0, 101.0, 99.0, 100.0, 1), (100.0, 102.0, 100.5, 101.0, 1),
             (101.0, 102.0, 100.4, 101.0, 1), (101.0, 102.0, 100.2, 100.0, 1), (100.0, 101.0, 99.2, 100.0, 1),
             (100.0, 101.0, 99.0, 100.0, 1), (100.0, 101.0, 98.0, 100.0, 1)]
    data2 = _frame(rows2)
    held2 = data2["sig"].shift(1).fillna(0).astype(float)
    path2 = position_path(data2["close"], data2["open"], held2, 0, high=data2["high"], low=data2["low"],
                          trailing_channel_bars=3, channel_floor=rising_then_down)
    # Level: 97, 98, 99.5 and then stays 99.5 even if the channel falls to 97: bar 5 (low 99.2) exits at 99.5.
    assert path2.exit_reason == {5: "trailing_channel"} and path2.price.iloc[5] == pytest.approx(99.5)
    # It resets at every entry: a second trade restarts from its own channel, not from the first one's level.
    rows3 = [(100.0, 101.0, 99.0, 100.0, 0), (100.0, 101.0, 99.0, 100.0, 1), (100.0, 102.0, 100.0, 101.0, 1),
             (101.0, 102.0, 98.0, 100.0, 1), (100.0, 101.0, 99.0, 100.0, 0), (100.0, 101.0, 99.0, 100.0, 1),
             (100.0, 101.0, 97.0, 100.0, 1), (100.0, 101.0, 96.5, 100.0, 1)]
    data3 = _frame(rows3)
    held3 = data3["sig"].shift(1).fillna(0).astype(float)
    floors3 = pd.Series([np.nan, np.nan, 99.0, 99.0, 99.0, 90.0, 90.0, 90.0], index=data3.index)
    path3 = position_path(data3["close"], data3["open"], held3, 0, high=data3["high"], low=data3["low"],
                          trailing_channel_bars=3, channel_floor=floors3)
    assert path3.exit_reason == {3: "trailing_channel"}               # first trade: 99, touches 98
    assert path3.held.iloc[6] == 1 and path3.held.iloc[7] == 1       # second: level 90, lows 97 and 96.5 do not touch it


# ------------------------------------------- c) no look-ahead, prefixes
@pytest.mark.parametrize("execution", ["next_open", "close"])
def test_channel_is_prefix_invariant(execution):
    data = _mock()
    p = StrategyParams(short_window=5, long_window=20, fee_bps=5, slippage_bps=2, execution=execution,
                       trailing_channel_bars=8)
    full = MovingAverageCrossover(p).backtest(data)
    reasons = set(full.trades["reason"])
    assert {"trailing_channel", "signal"} <= reasons, reasons
    for t in (40, 97, 160, 233, 301, 377, len(data) - 2):
        part = MovingAverageCrossover(p).backtest(data.iloc[: t + 1])
        np.testing.assert_allclose(part.equity_curve.to_numpy(), full.equity_curve.iloc[: len(part.equity_curve)]
                                   .to_numpy(), rtol=1e-12)
        last = data.index[t]
        pd.testing.assert_frame_equal(part.trades, full.trades[full.trades.index <= last])
        np.testing.assert_array_equal(part.signals["in_market"].to_numpy(),
                                      full.signals["in_market"].iloc[: t + 1].to_numpy())


def test_channel_strategy_has_no_lookahead():
    data = _mock()
    assert_no_lookahead(MovingAverageCrossover(StrategyParams(short_window=5, long_window=20,
                                                              trailing_channel_bars=8)), data)


# ----------------------------------------------------- d) off = as before
def test_empty_channel_changes_nothing():
    data = _mock()
    for extra in ({}, {"stop_loss_pct": 3, "take_profit_pct": 6, "trailing_pct": 5}):
        base = StrategyParams(short_window=5, long_window=20, fee_bps=5, slippage_bps=2, **extra)
        a = MovingAverageCrossover(base).backtest(data)
        b = MovingAverageCrossover(replace(base, trailing_channel_bars=None)).backtest(data)
        assert (a.equity_curve.to_numpy() == b.equity_curve.to_numpy()).all()
        pd.testing.assert_frame_equal(a.trades, b.trades)
        assert a.metrics == b.metrics
        if extra:
            # The reason keys are those from before: no new key when off.
            assert set(a.metrics["exit_reasons"]) == {"signal", "stop_loss", "take_profit", "trailing_stop"}
        else:
            assert "exit_reasons" not in a.metrics
        assert "trailing_channel_bars" not in exit_levels(base)
    on = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, trailing_channel_bars=8))
    assert set(on.backtest(data).metrics["exit_reasons"]) == set(EXIT_REASONS)


def test_params_echo_has_the_new_field_only_as_null():
    m = MovingAverageCrossover(StrategyParams()).backtest(_mock()).metrics
    assert m["params"]["trailing_channel_bars"] is None


# --------------------------------------------------- f) values out of the limits
@pytest.mark.parametrize("bad", [0, 1, 201, 2.5, True, "x", float("nan"), -5])
def test_channel_out_of_range_is_value_error(bad):
    with pytest.raises(ValueError, match="trailing_channel_bars"):
        StrategyParams(trailing_channel_bars=bad)
    with pytest.raises(ValueError, match="trailing_channel_bars"):
        RsiMacdParams(trailing_channel_bars=bad)
    with pytest.raises(ValueError, match="trailing_channel_bars"):
        check_channel_bars(bad)


def test_channel_limits_are_accepted():
    assert CHANNEL_LIMITS == (2, 200)
    for ok in (2, 20, 200, np.int64(7)):
        assert StrategyParams(trailing_channel_bars=ok).trailing_channel_bars == ok
        assert RsiMacdParams(trailing_channel_bars=ok).trailing_channel_bars == ok
    assert check_channel_bars(None) is None and check_channel_bars(5) == 5
    assert StrategyParams().trailing_channel_bars is None and RsiMacdParams().trailing_channel_bars is None
    assert exit_levels(StrategyParams(trailing_channel_bars=12)) == {"trailing_channel_bars": 12}
    assert isinstance(exit_levels(StrategyParams(trailing_channel_bars=np.int64(12)))["trailing_channel_bars"], int)


def test_channel_needs_high_and_low():
    data = _frame()[["open", "close", "sig"]]
    with pytest.raises(ValueError, match="channel"):
        FixedSignal(StrategyParams(short_window=1, long_window=2, trailing_channel_bars=3)).backtest(data)
    held = data["sig"].shift(1).fillna(0).astype(float)
    with pytest.raises(ValueError, match="channel"):
        position_path(data["close"], data["open"], held, 0, trailing_channel_bars=3)


# ------------------------------------------------------ required rules
def test_highest_stop_wins_with_reason():
    # Bar 7 as in BARS: the channel is 101. A lower fixed stop (4% of 100 = 96) loses: the channel wins.
    low_fixed = _run(trailing_channel_bars=3, stop_loss_pct=4)
    assert _trades(low_fixed)[1] == (7, "SELL", 101.0, "trailing_channel")
    # If bar 7 opens below both it exits at the open with the reason of the higher level (the channel).
    gap = _run(_with(7, (98.0, 99.0, 96.0, 97.0)), trailing_channel_bars=3, stop_loss_pct=4)
    assert _trades(gap)[1] == (7, "SELL", 98.0, "trailing_channel")
    # Entry at 100 with low 99.5 on the entry bar; bar 3: channel min(99, 98, 99.5) = 98.
    rows = [(100.0, 101.0, 99.0, 100.0, 0), (100.0, 101.0, 98.0, 100.0, 1), (100.0, 102.0, 99.5, 101.0, 1),
            (101.0, 104.0, 98.2, 103.0, 1), (103.0, 106.0, 101.0, 105.0, 1), (105.0, 106.0, 101.0, 105.0, 1)]
    # Fixed stop at 1.5% = 98.5 above the channel (98): the fixed stop wins, reason stop_loss.
    fixed_wins = _run(rows, trailing_channel_bars=3, stop_loss_pct=1.5)
    assert _trades(fixed_wins)[1] == (3, "SELL", 98.5, "stop_loss")
    # Fixed stop at 3% = 97 below the channel: the channel wins, which the low 98.2 does not touch... it touches it only at 97.9.
    assert _trades(_run(rows, trailing_channel_bars=3, stop_loss_pct=3))[-1][3] == "signal"
    touch = _run(_with(3, (101.0, 104.0, 97.9, 103.0), rows), trailing_channel_bars=3, stop_loss_pct=3)
    assert _trades(touch)[1] == (3, "SELL", 98.0, "trailing_channel")
    # Exact tie (fixed stop at 2% = 98 = channel): the fixed stop wins, the first in order of precedence.
    tie = _run(_with(3, (101.0, 104.0, 97.9, 103.0), rows), trailing_channel_bars=3, stop_loss_pct=2)
    assert _trades(tie)[1] == (3, "SELL", 98.0, "stop_loss")
    # With the percentage trailing: peak 102 (bar 2) → 5% = 96.9 below the channel (98): the channel wins; at 1%
    # (100,98) the percentage trailing wins.
    assert _trades(_run(_with(3, (101.0, 104.0, 97.9, 103.0), rows), trailing_channel_bars=3,
                        trailing_pct=5))[1][3] == "trailing_channel"
    assert _trades(_run(_with(3, (101.0, 104.0, 97.9, 103.0), rows), trailing_channel_bars=3,
                        trailing_pct=1))[1][3] == "trailing_stop"


def test_gap_below_channel_sells_at_open():
    res = _run(_with(4, (95.0, 96.0, 94.0, 95.5)), trailing_channel_bars=3)
    assert _trades(res)[1] == (4, "SELL", 95.0, "trailing_channel")
    assert res.equity_curve.iloc[4] == pytest.approx(9_500)


def test_channel_with_slippage_and_fees_pays_them():
    res = _run(trailing_channel_bars=3, fee_bps=10, slippage_bps=20)
    s = 0.002
    assert res.trades["price"].iloc[1] == pytest.approx(101.0 * (1 - s))


def test_grid_and_genetic_accept_channel():
    data = _mock()
    grid = {"short_window": [5, 10], "long_window": [20, 50], "trailing_channel_bars": [None, 5, 20]}
    out = grid_search(MovingAverageCrossover, data, grid, StrategyParams())
    assert len(out) == 12 and {r["parameters"]["trailing_channel_bars"] for r in out} == {None, 5, 20}
    best = genetic_search(MovingAverageCrossover, data, {"short_window": (5, 10), "trailing_channel_bars": (3, 30)},
                          StrategyParams(long_window=30), population=6, generations=2)
    got = best["best"]["parameters"]["trailing_channel_bars"]
    assert isinstance(got, int) and 3 <= got <= 30
    # Also from the block grid: with the channel it goes through the slow branch and gives the same results.
    base = StrategyParams(trailing_channel_bars=8)
    fast = sma_grid_vectorized(data, [5, 10], [20, 50], base)
    slow = grid_search(MovingAverageCrossover, data, {"short_window": [5, 10], "long_window": [20, 50]}, base)
    assert [(r["parameters"], r["score"]) for r in fast] == [(r["parameters"], r["score"]) for r in slow]


def test_channel_needs_high_low_in_searches():
    data = _mock()[["open", "close"]]
    grid = {"short_window": [5, 10], "long_window": [20, 50]}
    with pytest.raises(ValueError, match="high"):
        grid_search(MovingAverageCrossover, data, {**grid, "trailing_channel_bars": [None, 5]}, StrategyParams())
    with pytest.raises(ValueError, match="high"):
        grid_search(MovingAverageCrossover, data, grid, StrategyParams(trailing_channel_bars=5))
    with pytest.raises(ValueError, match="high"):
        genetic_search(MovingAverageCrossover, data, {"short_window": (5, 10), "trailing_channel_bars": (3, 9)},
                       StrategyParams(), population=4, generations=1)


def test_rsi_macd_strategy_accepts_the_channel():
    from strategy.rsi_macd import RsiMacdFuzzy

    data = _mock()
    res = RsiMacdFuzzy(RsiMacdParams(trailing_channel_bars=6)).backtest(data)
    assert "trailing_channel" in res.metrics["exit_reasons"]


def test_window_returns_uses_the_channel():
    from strategy.research import window_returns

    data = _mock()
    p = StrategyParams(short_window=5, long_window=20, trailing_channel_bars=6)
    strat = MovingAverageCrossover(p)
    win = window_returns(strat, data, 100, len(data))
    assert "trailing_channel" in set(win.exit_reason.values())


# ----------------------------------------- e) the event-driven backtest = the vectorized one
def _event(rows=BARS, **params):
    params.setdefault("fee_bps", 0)
    strat = FixedSignal(StrategyParams(short_window=1, long_window=2, **params))
    return run_event_backtest(strat, _frame(rows), bars_per_year=252, strict=False)


def test_event_backtest_by_hand():
    ev = _event(trailing_channel_bars=3)
    assert [(side, round(price, 6), reason) for side, price, reason in
            zip(ev.trades["side"], ev.trades["price"], ev.trades["reason"])] == [
        ("BUY", 100.0, "signal"), ("SELL", 101.0, "trailing_channel")]
    assert ev.metrics["exit_reasons"] == {"signal": 0, "stop_loss": 0, "take_profit": 0, "trailing_stop": 0,
                                          "trailing_channel": 1, "risk_stop_loss": 0}
    # Off: the reason keys are those from before, none new.
    off = _event(stop_loss_pct=4)
    assert set(off.metrics["exit_reasons"]) == {"signal", "stop_loss", "take_profit", "trailing_stop",
                                                "risk_stop_loss"}
    gap = _event(_with(7, (98.0, 99.0, 96.0, 97.0)), trailing_channel_bars=3)
    assert (gap.trades["price"].iloc[1], gap.trades["reason"].iloc[1]) == (98.0, "trailing_channel")


@pytest.mark.parametrize("execution", ["next_open", "close"])
@pytest.mark.parametrize("extra", [{}, {"stop_loss_pct": 3, "take_profit_pct": 8, "trailing_pct": 4}],
                         ids=["channel", "channel_with_stop"])
def test_event_backtest_matches_vectorized_with_channel(execution, extra):
    from backtest.event_driven import parity_report

    data = _mock()
    reasons = set()
    for bars in (4, 12):
        for fee, slip, pct in ((0.0, 0.0, 100.0), (5.0, 5.0, 100.0), (50.0, 20.0, 30.0)):
            strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=fee,
                                                          slippage_bps=slip, execution=execution,
                                                          trailing_channel_bars=bars, **extra))
            rep = parity_report(strat, data, position_size_pct=pct, bars_per_year=252, strict=False)
            case = (bars, fee, slip, pct)
            assert rep["trades"]["vectorized"] >= 4, case
            assert rep["same_trades"] and rep["same_reasons"] and rep["same_pending"], case
            assert rep["max_price_diff"] == 0.0, case
            assert rep["max_equity_rel_diff"] <= 1e-9, (case, rep["max_equity_rel_diff"])
            reasons |= {r for r, k in rep["exit_reasons"].items() if k}
    assert "trailing_channel" in reasons


def test_event_channel_prefixes_and_strict_match():
    data = _mock()
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=5, trailing_channel_bars=6))
    fast = run_event_backtest(strat, data, strict=False)
    strict = run_event_backtest(strat, data.iloc[:200], strict=True)
    pd.testing.assert_series_equal(strict.equity_curve, fast.equity_curve.iloc[: len(strict.equity_curve)],
                                   check_exact=True)
    for k in (60, 160, 300):
        part = run_event_backtest(strat, data.iloc[:k], strict=False)
        pd.testing.assert_series_equal(part.equity_curve, fast.equity_curve.iloc[: len(part.equity_curve)],
                                       check_exact=True)


def test_event_channel_needs_high_and_low():
    data = _frame()[["open", "close", "sig"]]
    strat = FixedSignal(StrategyParams(short_window=1, long_window=2, trailing_channel_bars=3))
    with pytest.raises(ValueError, match="channel"):
        run_event_backtest(strat, data, bars_per_year=252, strict=False)


# ----------------------------------------------------- API, site without a server, studies, jobs
API_BASE = {"symbol": "SPY", "period": "2y", "short_window": "5", "long_window": "20", "trailing_channel_bars": "8"}


def _client():
    import main
    from fastapi.testclient import TestClient

    return TestClient(main.app)


def test_api_static_same_with_channel():
    from web import static_api, studies

    with _client() as client:
        for extra in ({}, {"engine": "events"}, {"stop_loss_pct": "3", "take_profit_pct": "6"},
                      {"execution": "close", "costs_breakdown": "true"}):
            q = {**API_BASE, **extra}
            api = client.get("/api/backtest", params=q)
            assert api.status_code == 200, api.text
            body = api.json()
            assert body == static_api.backtest(q, None)
            assert body["metrics"]["params"]["trailing_channel_bars"] == 8
            assert body["assumptions"]["stops"]["trailing_channel_bars"] == 8
            assert body["metrics"]["exit_reasons"]["trailing_channel"] >= 0
        costs = client.get("/api/backtest/costs", params=API_BASE)
        assert costs.status_code == 200 and costs.json() == static_api.costs(API_BASE, None)
        plain = client.get("/api/backtest", params={k: v for k, v in API_BASE.items() if k != "trailing_channel_bars"})
        assert "trailing_channel_bars" not in plain.json()["assumptions"]["stops"]
        assert "trailing_channel" not in plain.json()["metrics"].get("exit_reasons", {})
        # Studies: same response from the API and the site, the parameters echo has the key only if set.
        g = {**API_BASE, "short_windows": "5,10", "long_windows": "30,50"}
        grid = client.get("/api/backtest/grid", params=g)
        assert grid.status_code == 200 and grid.json() == studies.grid(g, None)
        assert grid.json()["params"]["trailing_channel_bars"] == 8
        sig = client.get("/api/backtest/signal-study", params=API_BASE)
        assert sig.status_code == 200 and sig.json() == studies.signal_study(API_BASE, None)
        mc = client.get("/api/backtest/monte-carlo", params={**API_BASE, "n": "100"})
        assert mc.status_code == 200 and mc.json() == studies.monte_carlo({**API_BASE, "n": "100"}, None)
        off = client.get("/api/backtest/grid", params={k: v for k, v in g.items() if k != "trailing_channel_bars"})
        assert "trailing_channel_bars" not in off.json()["params"]


@pytest.mark.parametrize("value", ["1", "201", "2.5", "x", "0", "-4", ""])
def test_api_and_static_reject_the_same_channel_values(value):
    from web import static_api

    q = {**API_BASE, "trailing_channel_bars": value}
    with _client() as client:
        for path in ("/api/backtest", "/api/backtest/costs", "/api/backtest/grid"):
            assert client.get(path, params=q).status_code == 422, (path, value)
    with pytest.raises(ValueError):
        static_api.backtest(q, None)
    with pytest.raises(ValueError):
        static_api.costs(q, None)
    for ok in ("2", "200"):
        good = {**API_BASE, "trailing_channel_bars": ok}
        with _client() as client:
            r = client.get("/api/backtest", params=good)
        assert r.status_code == 200 and static_api.backtest(good, None) == r.json()


def test_channel_with_other_strategy_and_lens_ambiguity():
    from web import static_api
    from web.report import check_lens_request, lens_levels

    q = {"symbol": "SPY", "period": "2y", "strategy": "rsi_macd_fuzzy", "trailing_channel_bars": "6"}
    with _client() as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 200 and r.json() == static_api.backtest(q, None)
    assert r.json()["metrics"]["params"]["trailing_channel_bars"] == 6
    # The channel is a stop for the lens's ambiguity: with the take profit the lens can be used.
    assert check_lens_request("5m", "1d", {"take_profit_pct": 5.0, "trailing_channel_bars": 10}) == ("5m", None)
    assert check_lens_request("5m", "1d", {"take_profit_pct": 5.0})[0] is None
    assert lens_levels(StrategyParams(take_profit_pct=4.0, trailing_channel_bars=9))["trailing_channel_bars"] == 9
    assert "trailing_channel_bars" not in lens_levels(StrategyParams(take_profit_pct=4.0))


def test_jobs_accept_the_channel(api_jobs):
    import main
    from fastapi.testclient import TestClient
    from tests.test_jobs import BASE as JOB_BASE, poll_done, post_job

    api_jobs()
    q = {**JOB_BASE, "trailing_channel_bars": "8"}
    with TestClient(main.app) as client:
        for kind, path in (("backtest", "/api/backtest"), ("signal-study", "/api/backtest/signal-study")):
            r = post_job(client, kind, q)
            assert r.status_code == 202, r.text
            st = poll_done(client, r.json()["id"])
            get = client.get(path, params=q)
            assert st["status"] == "done" and st["result"] == get.json()
        assert post_job(client, "backtest", {**q, "trailing_channel_bars": "1"}).status_code == 422


# ------------------------------------------------------------------ Cases that fix the rules
# The level at the entry is the low of the N bars before: it can be ABOVE the price paid, and then the trade exits
# at once (at the open, which is below the level). Rule to the letter, the same in the three engines.
ABOVE_ENTRY = [(100.0, 101.0, 99.0, 100.0, 0), (100.0, 101.0, 99.0, 100.0, 0), (100.0, 101.0, 99.0, 100.0, 1),
               (98.0, 99.0, 97.0, 98.5, 1), (98.5, 99.5, 98.0, 99.0, 1), (99.0, 100.0, 98.5, 99.5, 1)]


def test_level_above_the_entry_price_exits_at_once_on_the_entry_bar():
    # Signal at bar 2, entry at the open of bar 3 (98) with the level at min(99, 99) = 99: exit at the open.
    res = _run(ABOVE_ENTRY, trailing_channel_bars=2)
    assert _trades(res)[:2] == [(3, "BUY", 98.0, "signal"), (3, "SELL", 98.0, "trailing_channel")]
    ev = _event(ABOVE_ENTRY, trailing_channel_bars=2)
    assert [(side, round(price, 6), reason) for side, price, reason in
            zip(ev.trades["side"], ev.trades["price"], ev.trades["reason"])][:2] == [
        ("BUY", 98.0, "signal"), ("SELL", 98.0, "trailing_channel")]
    assert ev.metrics["exit_reasons"]["trailing_channel"] == 1


# With `close` the entry is at the close of bar 2 and the level starts from the channel of the first checked bar (3):
# 90, because the low of the entry bar (90) counts for the N bars before. None of the bars after touches it.
FALLING_FLOOR = [(100.0, 101.0, 100.0, 100.5, 0), (100.0, 101.0, 100.0, 100.5, 0), (100.0, 101.0, 90.0, 100.0, 1),
                 (100.0, 101.0, 99.5, 100.0, 1), (100.0, 101.0, 99.0, 100.0, 1)]


def test_first_level_is_the_floor_of_the_first_checked_bar_vectorized_and_events():
    res = _run(FALLING_FLOOR, trailing_channel_bars=2, execution="close")
    assert _trades(res) == [(2, "BUY", 100.0, "signal")]
    ev = _event(FALLING_FLOOR, trailing_channel_bars=2, execution="close")
    assert list(ev.trades["side"]) == ["BUY"]


# The channel is computed from the whole series (from bar 0), not from the stretch that starts at t0: with the entry in the first N
# bars after t0 the low of the bars before t0 counts.
FROM_BAR_ZERO = [(100.0, 101.0, 99.0, 100.0, 0)] * 6 + [(100.0, 101.0, 99.5, 100.0, 1), (100.0, 100.5, 98.5, 99.0, 1),
                                                         (99.0, 100.0, 98.0, 99.0, 1)]


def test_floor_comes_from_the_whole_series_with_an_entry_in_the_first_bars_after_t0():
    data = _frame(FROM_BAR_ZERO)
    start = data.index[5]                         # t0 = 5: entry at bar 7, within the first N = 3 after t0
    strat = FixedSignal(StrategyParams(short_window=1, long_window=2, fee_bps=0, trailing_channel_bars=3))
    vec = strat.backtest(data, start=start)
    assert _trades(vec)[:2] == [(2, "BUY", 100.0, "signal"), (2, "SELL", 99.0, "trailing_channel")]
    ev = run_event_backtest(strat, data, bars_per_year=252, strict=False, start=start)
    assert [(side, round(p, 6), why) for side, p, why in zip(ev.trades["side"], ev.trades["price"], ev.trades["reason"])][:2] == [
        ("BUY", 100.0, "signal"), ("SELL", 99.0, "trailing_channel")]
    # From the stretch starting at t0 alone the channel at bar 7 (two bars after t0, N = 3) would be empty: no exit there.
    assert ev.trades.index[0] == ev.trades.index[1] == data.index[7]


@pytest.mark.parametrize("value", ["2.0", "3.00", " 3", "+3", "03", "1_0", "٣", "５", "2.50", "3.", "3e0", "²"])
def test_api_and_static_agree_on_integer_looking_channel_values(value):
    from web import static_api

    q = {**API_BASE, "trailing_channel_bars": value}
    with _client() as client:
        api = client.get("/api/backtest", params=q)
    try:
        body = static_api.backtest(q, None)
        site = 200
    except ValueError:
        body, site = None, 422
    assert api.status_code == site, (value, api.status_code, site)
    if site == 200:
        assert body == api.json()
