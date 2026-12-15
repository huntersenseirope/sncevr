# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
Lens on ambiguous bars («lens» option).

A bar is ambiguous when, without an opening gap, it touches in the same candle the stop (fixed or
trailing) and the target: without other information the cautious rule applies (stop). With `lens` (finer candles,
for example 5-minute) the subcandles with index in [start of bar t, start of bar
t+1) are checked in order: the first that touches a level decides; if one touches two the stop applies.
Missing, inconsistent or incomplete subcandles (that do not reproduce the bar's high and low) ->
cautious rule, and the bar is counted in `unresolved`; also a subcandle that touches both levels
(stop, but it is not a lens decision) and, with the trailing, a subcandle before the deciding one
that exceeds the start-of-bar peak. Levels and trailing peak stay those of the start of the bar; the
opening gap stays at the open. Window of bar t: [start t, min(start t+1, start t + duration)),
with the duration from `lens_interval`; without `lens_interval` the last bar does not use the lens.
"""

import numpy as np
import pandas as pd
import pytest

from strategy.quant_model import MovingAverageCrossover, StrategyParams, position_path
from tests.conftest import FixedSignal
from tests.test_exits import _frame, _run, _trades, _with
from utils.data_fetcher import generate_mock_ohlcv

DAY = pd.Timestamp("2024-01-04")          # bar 3 of the base candles (entry at the open of bar 2)
AMBIGUOUS = (101.0, 106.0, 94.0, 100.0)    # stop 5% (95) and target 5% (105) both touched


def _lens(rows) -> pd.DataFrame:
    """Subcandles (time, high, low) of the day of bar 3, or (Timestamp, high, low)."""
    idx = [r[0] if isinstance(r[0], pd.Timestamp) else DAY + pd.Timedelta(r[0]) for r in rows]
    return pd.DataFrame({"high": [float(r[1]) for r in rows], "low": [float(r[2]) for r in rows]}, index=idx)


def _run_lens(lens, rows=None, lens_interval=None, **params):
    params.setdefault("fee_bps", 0)
    strat = FixedSignal(StrategyParams(short_window=1, long_window=2, **params))
    return strat.backtest(_frame(rows or _with(3, AMBIGUOUS)), bars_per_year=252, lens=lens,
                          lens_interval=lens_interval)


TARGET_FIRST = [("0min", 103, 100), ("5min", 106, 101), ("10min", 102, 94)]
STOP_FIRST = [("0min", 103, 94), ("5min", 106, 101)]


# Rules on the built candles
def test_without_lens_the_ambiguous_bar_takes_the_stop():
    res = _run(_with(3, AMBIGUOUS), stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", 95.0, "stop_loss")
    assert "lens" not in res.metrics                     # without a lens no new key


def test_lens_with_target_first_takes_the_target():
    res = _run_lens(_lens(TARGET_FIRST), stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res) == [(2, "BUY", 100.0, "signal"), (3, "SELL", 105.0, "take_profit")]
    assert res.metrics["lens"] == {"used": True, "ambiguous_bars": 1, "resolved": 1, "unresolved": 0}
    assert res.metrics["exit_reasons"]["take_profit"] == 1
    np.testing.assert_allclose(res.equity_curve.to_numpy(), [10_000, 10_000, 10_100, 10_500, 10_500, 10_500])


def test_lens_with_stop_first_takes_the_stop():
    res = _run_lens(_lens(STOP_FIRST), stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", 95.0, "stop_loss")
    assert res.metrics["lens"] == {"used": True, "ambiguous_bars": 1, "resolved": 1, "unresolved": 0}


def test_subcandle_touching_both_takes_the_stop_unresolved():
    # A subcandle that touches stop and target decided nothing: stop by the cautious rule, unresolved.
    res = _run_lens(_lens([("0min", 103, 100), ("5min", 106, 94)]), stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", 95.0, "stop_loss")
    assert res.metrics["lens"] == {"used": True, "ambiguous_bars": 1, "resolved": 0, "unresolved": 1}


@pytest.mark.parametrize("rows", [
    [("0min", 106, 101)],                              # the bar's low (94) is missing: the stop is not seen
    [("0min", 106, 101), ("5min", 102, 96)],           # minimum 96, not 94
    [("0min", 103, 94), ("5min", 104, 100)],           # high 104, not 106: the target is not seen
])
def test_incomplete_lens_is_not_optimistic(rows):
    # QA case: without the stop touch in the data the lens cannot say «target first».
    res = _run_lens(_lens(rows), stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", 95.0, "stop_loss")
    assert res.metrics["lens"] == {"used": True, "ambiguous_bars": 1, "resolved": 0, "unresolved": 1}


def test_subcandle_with_high_below_low_is_incoherent():
    res = _run_lens(_lens([("0min", 106, 101), ("5min", 94, 100), ("10min", 102, 94)]), stop_loss_pct=5,
                    take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", 95.0, "stop_loss")
    assert res.metrics["lens"]["unresolved"] == 1


def test_subcandles_outside_the_bar_are_ignored():
    # A row on the boundary of bar 4 (2024-01-05 00:00) and one from the last hour of bar 2: if
    # they got in, bar 3 would be inconsistent (maximum 200, minimum 50) and the stop would apply.
    rows = [(pd.Timestamp("2024-01-03 23:55"), 101, 50)] + TARGET_FIRST + [(pd.Timestamp("2024-01-05"), 200, 101)]
    res = _run_lens(_lens(rows), stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", 105.0, "take_profit")
    assert res.metrics["lens"]["resolved"] == 1 and res.metrics["lens"]["unresolved"] == 0


def test_subcandle_of_the_next_bar_alone_is_not_used():
    # Only the row on the boundary (start of bar 4) and none from bar 3: missing -> stop.
    res = _run_lens(_lens([(pd.Timestamp("2024-01-05"), 106, 101)]), stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", 95.0, "stop_loss")
    assert res.metrics["lens"] == {"used": True, "ambiguous_bars": 1, "resolved": 0, "unresolved": 1}


@pytest.mark.parametrize("rows", [
    [("0min", 107, 100), ("5min", 102, 94)],          # high above the bar's
    [("0min", 106, 93), ("5min", 102, 99)],           # low below the bar's
    [("0min", np.nan, 100), ("5min", 106, 94)],       # missing value
    [("0min", 104, 96), ("5min", 103, 97)],           # consistent but none touches a level
])
def test_incoherent_or_useless_subcandles_fall_back_to_the_stop(rows):
    res = _run_lens(_lens(rows), stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", 95.0, "stop_loss")
    assert res.metrics["lens"] == {"used": True, "ambiguous_bars": 1, "resolved": 0, "unresolved": 1}


def test_tiny_rounding_differences_are_tolerated():
    rows = [("0min", 106 * (1 + 1e-9), 100), ("5min", 102, 94 * (1 - 1e-9))]
    res = _run_lens(_lens(rows), stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", 105.0, "take_profit") and res.metrics["lens"]["resolved"] == 1


def test_gap_at_the_open_stays_at_the_open():
    rows = _with(3, (90.0, 106.0, 89.0, 100.0))
    res = _run_lens(_lens([("0min", 106, 101), ("5min", 102, 89)]), rows=rows, stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", 90.0, "stop_loss")
    assert res.metrics["lens"]["ambiguous_bars"] == 0


def test_lens_only_touches_ambiguous_bars():
    # Bar 3 that touches only the stop: the lens (which would say «target») does not count.
    rows = _with(3, (101.0, 104.0, 94.0, 100.0))
    res = _run_lens(_lens([("0min", 104, 101), ("5min", 102, 94)]), rows=rows, stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", 95.0, "stop_loss")
    assert res.metrics["lens"] == {"used": True, "ambiguous_bars": 0, "resolved": 0, "unresolved": 0}


def test_trailing_with_a_new_high_before_the_deciding_subcandle_is_unresolved():
    # Start-of-bar peak 102 (high of bar 2) -> trailing 3% at 98.94; target 5% at 105.
    # The first subcandle makes a new high (104): with the updated peak the trailing would rise to
    # 100.88 and the second (low 99.5) would exit there. The rule is per bar (peak from the highs of the
    # previous bars) and is not changed only on ambiguous bars: the lens does not decide, the cautious rule applies.
    rows = _with(3, (101.0, 106.0, 98.0, 100.0))
    lens = _lens([("0min", 104, 100.5), ("5min", 101, 99.5), ("10min", 106, 102), ("15min", 103, 98)])
    res = _run_lens(lens, rows=rows, trailing_pct=3, take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", round(102 * 0.97, 6), "trailing_stop")
    assert res.metrics["lens"] == {"used": True, "ambiguous_bars": 1, "resolved": 0, "unresolved": 1}


def test_trailing_without_a_new_high_before_the_target_is_resolved():
    # The subcandles before the deciding one stay below the peak (102): the lens decides the target.
    rows = _with(3, (101.0, 106.0, 98.0, 100.0))
    lens = _lens([("0min", 101.5, 100.5), ("5min", 102, 99.5), ("10min", 106, 101), ("15min", 103, 98)])
    res = _run_lens(lens, rows=rows, trailing_pct=3, take_profit_pct=5)
    assert _trades(res)[-1] == (3, "SELL", 105.0, "take_profit")
    assert res.metrics["lens"]["resolved"] == 1


def test_entry_bar_with_next_open_keeps_the_open_cap():
    # Entry bar 2 (open 100) ambiguous; the lens says stop first: exit at min(level, open).
    rows = _with(2, (100.0, 106.0, 94.0, 100.0))
    lens = _lens([(pd.Timestamp("2024-01-03 00:00"), 101, 94), (pd.Timestamp("2024-01-03 00:05"), 106, 100)])
    res = _run_lens(lens, rows=rows, stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res) == [(2, "BUY", 100.0, "signal"), (2, "SELL", 95.0, "stop_loss")]
    lens = _lens([(pd.Timestamp("2024-01-03 00:00"), 106, 100), (pd.Timestamp("2024-01-03 00:05"), 101, 94)])
    res = _run_lens(lens, rows=rows, stop_loss_pct=5, take_profit_pct=5)
    assert _trades(res) == [(2, "BUY", 100.0, "signal"), (2, "SELL", 105.0, "take_profit")]


def test_close_execution_uses_the_lens_on_the_first_held_bar():
    # With `close` it buys at the close of bar 1 (100) and bar 2 is entirely in position.
    rows = _with(2, (100.0, 106.0, 94.0, 100.0))
    lens = _lens([(pd.Timestamp("2024-01-03 00:00"), 106, 100), (pd.Timestamp("2024-01-03 00:05"), 101, 94)])
    res = _run_lens(lens, rows=rows, stop_loss_pct=5, take_profit_pct=5, execution="close")
    assert _trades(res) == [(1, "BUY", 100.0, "signal"), (2, "SELL", 105.0, "take_profit")]


def test_lens_without_stops_changes_nothing():
    plain = _run(_with(3, AMBIGUOUS))
    res = _run_lens(_lens(TARGET_FIRST))
    pd.testing.assert_series_equal(res.equity_curve, plain.equity_curve, check_exact=True)
    assert res.metrics["lens"] == {"used": False, "ambiguous_bars": 0, "resolved": 0, "unresolved": 0}


def test_position_path_reports_lens_counts():
    data = _frame(_with(3, AMBIGUOUS))
    held = data["sig"].shift(1).fillna(0)
    path = position_path(data["close"], data["open"], held, 0, high=data["high"], low=data["low"],
                         stop_loss_pct=5, take_profit_pct=5, lens=_lens(TARGET_FIRST))
    assert path.exit_reason == {3: "take_profit"}
    assert path.lens == {"used": True, "ambiguous_bars": 1, "resolved": 1, "unresolved": 0}
    assert position_path(data["close"], data["open"], held, 0, high=data["high"], low=data["low"],
                         stop_loss_pct=5, take_profit_pct=5).lens is None


# --------------------------------------------------------------- Bar window
def _bars(idx, ambiguous: int, high=106.0, low=94.0) -> tuple[pd.DataFrame, pd.Series]:
    n = len(idx)
    df = pd.DataFrame({"open": [100.0] * n, "high": [101.0] * n, "low": [99.0] * n, "close": [100.0] * n},
                      index=idx)
    df.iloc[ambiguous, df.columns.get_loc("high")] = high
    df.iloc[ambiguous, df.columns.get_loc("low")] = low
    held = pd.Series([0.0] + [1.0] * (n - 1), index=idx)
    return df, held


def _exits(df, held, lens, lens_interval=None):
    path = position_path(df["close"], df["open"], held, 0.0, high=df["high"], low=df["low"], stop_loss_pct=5,
                         take_profit_pct=5, lens=lens, lens_interval=lens_interval)
    return {df.index[t]: r for t, r in path.exit_reason.items()}, path.lens


def test_last_bar_window_does_not_take_the_next_bar():
    # QA case (a): bars of January 1, 3, 5, 6 and 7. The bar of the 5th is ambiguous and its subcandles do not
    # decide; the subcandle of the 6th (next bar) would say «target». In the prefix ending on the 5th the
    # minimum step of the index was 2 days and the window also covered the 6th.
    idx = pd.DatetimeIndex(["2024-01-01", "2024-01-03", "2024-01-05", "2024-01-06", "2024-01-07"])
    df, held = _bars(idx, 2)
    lens = pd.DataFrame({"high": [102.0, 106.0, 106.0], "low": [94.0, 99.0, 101.0]},
                        index=pd.DatetimeIndex(["2024-01-05 10:00", "2024-01-05 12:00", "2024-01-06 10:00"]))
    for interval in (None, "1d"):
        full = _exits(df, held, lens, interval)
        assert full[0] == {idx[2]: "stop_loss"}
        part = _exits(df.iloc[:3], held.iloc[:3], lens, interval)
        assert part[0] == full[0]


def test_bar_outcome_does_not_depend_on_future_bars_or_start():
    # Ambiguous bar decided by the lens («target first»): same outcome with or without the bars after (with the
    # declared duration) and with any start of the evaluation.
    idx = pd.date_range("2024-01-01", periods=6, freq="D")
    df, held = _bars(idx, 3)
    lens = pd.DataFrame({"high": [106.0, 102.0, 200.0], "low": [101.0, 94.0, 1.0]},
                        index=pd.DatetimeIndex(["2024-01-04 09:00", "2024-01-04 15:00", "2024-01-05 00:00"]))
    full = _exits(df, held, lens, "1d")
    assert full == ({idx[3]: "take_profit"}, {"used": True, "ambiguous_bars": 1, "resolved": 1, "unresolved": 0})
    for k in (4, 5):
        assert _exits(df.iloc[:k], held.iloc[:k], lens, "1d") == full
    for first in (1, 2):                               # evaluation that starts later: same window for bar 3
        sub_held = held.iloc[first:].copy()
        sub_held.iloc[0] = 0.0
        assert _exits(df.iloc[first:], sub_held, lens, "1d")[0] == full[0]
    # Real strategy: a different start does not change the bar's outcome (same window).
    strat = FixedSignal(StrategyParams(short_window=1, long_window=2, fee_bps=0, stop_loss_pct=5, take_profit_pct=5))
    data = df.assign(sig=[1, 1, 1, 1, 1, 1])
    a = strat.backtest(data, bars_per_year=252, lens=lens, lens_interval="1d")
    b = strat.backtest(data, bars_per_year=252, start=idx[2], lens=lens, lens_interval="1d")
    assert a.trades.loc[a.trades["side"] == "SELL", "reason"].tolist() == ["take_profit"]
    assert b.trades.loc[b.trades["side"] == "SELL", "reason"].tolist() == ["take_profit"]


def test_last_bar_without_lens_interval_is_unresolved_and_with_it_resolved():
    idx = pd.date_range("2024-01-01", periods=4, freq="D")
    df, held = _bars(idx, 3)
    lens = pd.DataFrame({"high": [106.0, 102.0], "low": [101.0, 94.0]},
                        index=pd.DatetimeIndex(["2024-01-04 09:00", "2024-01-04 15:00"]))
    assert _exits(df, held, lens) == ({idx[3]: "stop_loss"},
                                      {"used": True, "ambiguous_bars": 1, "resolved": 0, "unresolved": 1})
    assert _exits(df, held, lens, "1d")[0] == {idx[3]: "take_profit"}
    # Duration of 12 hours: the 15:00 subcandle (the one with the low) stays out, the lens is incomplete.
    assert _exits(df, held, lens, pd.Timedelta(hours=12)) == ({idx[3]: "stop_loss"},
                                                              {"used": True, "ambiguous_bars": 1, "resolved": 0,
                                                               "unresolved": 1})


def test_daylight_saving_days_keep_their_subcandles():
    # QA case (b): daily Europe/Rome bars; March 31, 2024 lasts 23 hours. With the index's
    # minimum step (23 h) the last hour of every 24 h day was discarded.
    idx = pd.date_range("2024-03-26", "2024-04-02", freq="D", tz="Europe/Rome")
    df, held = _bars(idx, 2)
    sub = pd.date_range(idx[2], periods=24, freq="h")
    # Target in the first hour; the bar's low (94) only in the last hour (23:00): discarding it the lens
    # would be incomplete and the stop would apply.
    lens = pd.DataFrame({"high": [106.0] + [101.0] * 22 + [102.0], "low": [101.0] + [99.0] * 22 + [94.0]},
                        index=sub)
    assert _exits(df, held, lens, "1d")[0] == {idx[2]: "take_profit"}
    assert _exits(df.iloc[:5], held.iloc[:5], lens, "1d")[0] == {idx[2]: "take_profit"}
    # Last bar = the 23-hour day (March 31): the window is the calendar day, not 24 h.
    df, held = _bars(idx[:6], 5)
    sub = pd.date_range(idx[5], periods=23, freq="h")
    lens = pd.DataFrame({"high": [106.0] + [101.0] * 22, "low": [101.0] + [99.0] * 21 + [94.0]}, index=sub)
    nxt = pd.DataFrame({"high": [300.0], "low": [1.0]}, index=[idx[6]])        # April 1, 00:00: bar after
    assert _exits(df, held, pd.concat([lens, nxt]), "1d")[0] == {idx[5]: "take_profit"}


@pytest.mark.parametrize("bad", ["2d", "abc", 5, pd.Timedelta(0), pd.Timedelta(hours=-1)])
def test_invalid_lens_interval_raises(bad):
    with pytest.raises(ValueError, match="lens_interval"):
        _run_lens(_lens(TARGET_FIRST), lens_interval=bad, stop_loss_pct=5, take_profit_pct=5)


@pytest.mark.parametrize("bad, match", [
    (pd.DataFrame({"high": [1.0]}, index=[DAY]), "low"),
    (pd.DataFrame({"high": [1.0, 2.0], "low": [1.0, 1.0]}, index=[DAY + pd.Timedelta("5min"), DAY]), "increasing"),
    (pd.DataFrame({"high": [1.0], "low": [1.0]}, index=[DAY.tz_localize("UTC")]), "lens"),
    ([1, 2, 3], "DataFrame"),
])
def test_invalid_lens_raises(bad, match):
    with pytest.raises(ValueError, match=match):
        _run_lens(bad, stop_loss_pct=5, take_profit_pct=5)


# ---------------------------------------------------------- Mock data with subcandles
def _synthetic_lens(data: pd.DataFrame, seed: int = 0) -> tuple[pd.DataFrame, np.ndarray]:
    """
    Four 6-hour subcandles per bar, consistent with the bar: O -> H -> L -> C or O -> L -> H -> C
    (at random). Returns the lens and, per bar, True if the high comes before the low.
    """
    rng = np.random.default_rng(seed)
    high_first = rng.random(len(data)) < 0.5
    offsets = [pd.Timedelta(hours=6 * k) for k in range(4)]
    idx, hs, ls = [], [], []
    for t, (ts, o, h, l, c) in enumerate(zip(data.index, data["open"], data["high"], data["low"], data["close"])):
        path = [o, h, l, c] if high_first[t] else [o, l, h, c]
        for k in range(4):
            a, b = path[k], path[min(k + 1, 3)]
            idx.append(ts + offsets[k])
            hs.append(max(a, b))
            ls.append(min(a, b))
    return pd.DataFrame({"high": hs, "low": ls}, index=idx), high_first


def _ma(**kw) -> MovingAverageCrossover:
    return MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, **kw))


@pytest.mark.parametrize("execution", ["next_open", "close"])
def test_lens_on_mock_data_follows_the_order_of_the_extremes(execution):
    data = generate_mock_ohlcv("VOL", "2y", "1d", sigma=1.0, seed=7)
    lens, high_first = _synthetic_lens(data)
    kw = dict(stop_loss_pct=1, take_profit_pct=1, fee_bps=5, slippage_bps=5, execution=execution)
    res = _ma(**kw).backtest(data, bars_per_year=252, lens=lens, lens_interval="1d")
    stats = res.metrics["lens"]
    assert stats["ambiguous_bars"] >= 5 and stats["resolved"] == stats["ambiguous_bars"] and stats["unresolved"] == 0
    # Exact subcandles: in an ambiguous bar (without a gap) it exits at the target if the high comes before
    # the low, at the stop otherwise.
    seen = {"take_profit": 0, "stop_loss": 0}
    for row in res.round_trips[res.round_trips["status"] == "closed"].to_dict("records"):
        if row["exit_reason"] not in seen:
            continue
        t = data.index.get_loc(row["exit_time"])
        stop, target = row["entry_price"] * 0.99, row["entry_price"] * 1.01
        o, h, l = data[["open", "high", "low"]].iloc[t]
        same_bar = execution == "next_open" and row["entry_time"] == row["exit_time"]
        if l <= stop and h >= target and (same_bar or stop < o < target):
            seen[row["exit_reason"]] += 1
            assert high_first[t] == (row["exit_reason"] == "take_profit"), row
    assert seen["take_profit"] >= 1 and seen["stop_loss"] >= 1
    assert sum(seen.values()) == stats["ambiguous_bars"]


@pytest.mark.parametrize("execution", ["next_open", "close"])
def test_lens_is_prefix_invariant(execution):
    data = generate_mock_ohlcv("VOL", "2y", "1d", sigma=1.0, seed=7)
    lens, _ = _synthetic_lens(data)
    strat = _ma(stop_loss_pct=1, take_profit_pct=1, trailing_pct=1.5, execution=execution)
    full = strat.backtest(data, bars_per_year=252, lens=lens, lens_interval="1d")
    for k in (40, 41, 120, 300, len(data) - 1):
        part = strat.backtest(data.iloc[:k], bars_per_year=252, lens=lens, lens_interval="1d")
        pd.testing.assert_series_equal(part.equity_curve, full.equity_curve.iloc[: len(part.equity_curve)],
                                       check_exact=True)


def test_empty_lens_gives_the_prudent_result_bit_for_bit():
    data = generate_mock_ohlcv("VOL", "2y", "1d", sigma=1.0, seed=7)
    kw = dict(stop_loss_pct=1, take_profit_pct=1, fee_bps=5)
    plain = _ma(**kw).backtest(data, bars_per_year=252)
    empty = pd.DataFrame({"high": [], "low": []}, index=pd.DatetimeIndex([]))
    res = _ma(**kw).backtest(data, bars_per_year=252, lens=empty)
    pd.testing.assert_series_equal(res.equity_curve, plain.equity_curve, check_exact=True)
    pd.testing.assert_frame_equal(res.trades, plain.trades, check_exact=True)
    assert res.metrics["lens"]["resolved"] == 0
    assert res.metrics["lens"]["unresolved"] == res.metrics["lens"]["ambiguous_bars"] > 0
