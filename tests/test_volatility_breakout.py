# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
Strategy `volatility_breakout`: Bollinger squeeze (absolute width or relative drop of the deviation), then a
close above the Donchian channel; exit below the middle band. Only mock or constructed data, no network.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from backtest.event_driven import parity_report
from strategy.lookahead import assert_no_lookahead
from strategy.optimization import genetic_search, grid_search
from strategy.quant_model import InsufficientDataError, make_strategy, strategy_from_params
from strategy.volatility_breakout import VolatilityBreakout, VolatilityBreakoutParams
from utils.data_fetcher import generate_mock_ohlcv

# Configurations that trade on the daily mock series used here (with the defaults the absolute squeeze never happens
# on SPY 2y).
ABSOLUTE = {"squeeze_pct": 20.0}
RELATIVE = {"squeeze_mode": "relative", "bb_window": 10, "squeeze_recent": 5, "squeeze_ref": 10,
            "squeeze_drop_pct": 20.0}
MODES = [ABSOLUTE, RELATIVE]
MODE_IDS = ["absolute", "relative"]


def tight(n: int) -> list[float]:
    return [100 + 0.2 * (i % 2) for i in range(n)]


def loud(n: int) -> list[float]:
    return [100.0 + 5 * (i % 2) for i in range(n)]


def bars(closes, wick: float = 0.1) -> pd.DataFrame:
    """Daily bars: open = previous close, high/low = the body plus `wick`."""
    close = np.asarray(closes, dtype=float)
    open_ = np.concatenate((close[:1], close[:-1]))
    return pd.DataFrame({"open": open_, "high": np.fmax(open_, close) + wick, "low": np.fmin(open_, close) - wick,
                         "close": close, "volume": 1000.0},
                        index=pd.date_range("2025-01-01", periods=len(close), freq="D"))


def strat(**fields) -> VolatilityBreakout:
    return VolatilityBreakout(VolatilityBreakoutParams(**fields))


def signals(data, **fields) -> list[int]:
    return strat(**fields).generate_signals(data)["signal"].tolist()


@pytest.fixture(scope="module")
def data() -> pd.DataFrame:
    return generate_mock_ohlcv("SPY", "2y", "1d")


# ------------------------------------------------------------------ Absolute squeeze
def test_breakout_after_a_squeeze_is_bought_at_the_next_open():
    d = bars(tight(40) + [104, 105, 106])
    res = strat().backtest(d)
    sig = res.signals
    assert sig["signal"].tolist() == [0] * 40 + [1, 1, 1]
    assert sig["in_market"].tolist() == [0] * 41 + [1, 1]
    assert res.trades["side"].tolist() == ["BUY"]
    assert res.trades.index[0] == d.index[41]
    assert res.trades["price"].iloc[0] == pytest.approx(d["open"].iloc[41])


def test_same_jump_without_a_squeeze_gives_no_signal():
    d = bars(loud(40) + [110, 111, 112])
    out = strat().generate_signals(d)
    assert (d["close"].iloc[40:] > out["channel_high"].iloc[40:]).all()
    assert out["signal"].tolist() == [0] * 43


def test_close_below_the_middle_band_exits():
    d = bars(tight(40) + [104, 105, 106, 90, 90])
    res = strat().backtest(d)
    assert res.signals["signal"].tolist()[40:] == [1, 1, 1, 0, 0]
    assert res.trades["side"].tolist() == ["BUY", "SELL"]
    assert res.trades.index[1] == d.index[44]


def test_output_columns_and_labels():
    d = bars(tight(60))
    absolute = strat().generate_signals(d)
    assert list(absolute.columns) == [*d.columns, "bb_middle", "channel_high", "squeeze_width", "signal", "position"]
    relative = strat(squeeze_mode="relative").generate_signals(d)
    assert list(relative.columns) == [*d.columns, "bb_middle", "channel_high", "sigma_recent", "sigma_ref", "signal",
                                      "position"]
    assert VolatilityBreakout.name == "volatility_breakout"
    assert VolatilityBreakout.label == "Breakout after a volatility squeeze"
    assert 0 < len(VolatilityBreakout.description) <= 300
    assert type(strategy_from_params(VolatilityBreakoutParams())) is VolatilityBreakout


# ------------------------------------------------------------------ Relative squeeze
def test_high_then_low_volatility_is_a_squeeze():
    d = bars(loud(60) + tight(35) + [104])
    assert signals(d, squeeze_mode="relative") == [0] * 95 + [1]


def test_a_quiet_reference_is_no_longer_a_squeeze():
    d = bars(loud(60) + tight(60) + [104])
    assert not any(signals(d, squeeze_mode="relative"))


@pytest.mark.parametrize("closes", [loud(80) + [112], tight(80) + [104], [100.0] * 80 + [104]],
                         ids=["loud", "quiet", "constant"])
def test_constant_volatility_is_never_a_relative_squeeze(closes):
    assert not any(signals(bars(closes), squeeze_mode="relative"))


def test_constant_prices_are_an_absolute_squeeze():
    assert signals(bars([100.0] * 40 + [104]))[-1] == 1


# ------------------------------------------------------------------ Definition, signal by signal
def nan_max(values) -> float:
    """The builtin `max` depends on the position of a NaN: here one NaN makes the whole window missing."""
    return math.nan if any(math.isnan(v) for v in values) else max(values)


def brute_force(data: pd.DataFrame, p: VolatilityBreakoutParams) -> list[int]:
    """The rule written bar by bar, independently of the strategy."""
    close, high = data["close"].tolist(), data["high"].tolist()
    n, w = len(close), p.bb_window
    middle, sigma = [math.nan] * n, [math.nan] * n
    for j in range(w - 1, n):
        window = close[j - w + 1:j + 1]
        middle[j] = sum(window) / w
        sigma[j] = math.sqrt(sum((x - middle[j]) ** 2 for x in window) / w)
    state, out = 0, []
    for t in range(n):
        if p.squeeze_mode == "absolute":
            first = t - p.squeeze_bars
            squeeze = first >= w - 1 and t >= w + p.squeeze_bars and nan_max(
                [2 * p.bb_k * sigma[j] / middle[j] * 100 for j in range(first, t)]) <= p.squeeze_pct
        else:
            r, ref_bars = p.squeeze_recent, p.squeeze_ref
            squeeze = False
            if t >= w + r + ref_bars:
                recent = nan_max(sigma[t - r:t])
                ref = nan_max(sigma[t - r - ref_bars:t - r])
                squeeze = ref > 0 and recent <= (100 - p.squeeze_drop_pct) / 100 * ref
        entry = squeeze and t >= p.channel and close[t] > nan_max(high[t - p.channel:t])
        leave = close[t] < middle[t]
        if leave:
            state = 0
        elif entry:
            state = 1
        out.append(state)
    return out


SMALL = {"bb_window": 5, "squeeze_bars": 3, "channel": 4, "squeeze_recent": 2, "squeeze_ref": 3}


@pytest.mark.parametrize("fields", [{**SMALL, "squeeze_pct": 4.0},
                                    {**SMALL, "squeeze_mode": "relative", "squeeze_drop_pct": 20.0},
                                    ABSOLUTE, RELATIVE],
                         ids=["absolute-small", "relative-small", "absolute", "relative"])
def test_signals_match_the_definition(data, fields):
    got = signals(data, **fields)
    assert got == brute_force(data, VolatilityBreakoutParams(**fields))
    assert 0 in got and 1 in got


@pytest.mark.parametrize("fields", [{**SMALL, "squeeze_pct": 4.0},
                                    {**SMALL, "squeeze_mode": "relative", "squeeze_drop_pct": 20.0}],
                         ids=MODE_IDS)
def test_holes_in_the_data_match_the_definition_and_the_bot_path(data, fields):
    holed = data.copy()
    for offset, column in enumerate(("close", "high", "low")):
        holed.iloc[20 + offset::37, holed.columns.get_loc(column)] = np.nan
    s = strat(**fields)
    want = brute_force(holed, s.params)
    assert signals(holed, **fields) == want and 1 in want
    # The bot reads the last bar of what it has loaded (`latest_signal`), one more closed bar at a time.
    ends = range(s.warmup_bars() + 1, 200)
    assert [s.latest_signal(holed.iloc[:end])["signal"] for end in ends] == [want[end - 1] for end in ends]


@pytest.mark.parametrize(("base", "inactive"), [
    (ABSOLUTE, {"squeeze_recent": 2, "squeeze_ref": 200, "squeeze_drop_pct": 95.0}),
    (RELATIVE, {"bb_k": 7.0, "squeeze_bars": 200, "squeeze_pct": 0.5}),
], ids=MODE_IDS)
def test_parameters_of_the_other_mode_change_nothing(data, base, inactive):
    a, b = strat(**base), strat(**base, **inactive)
    assert a.warmup_bars() == b.warmup_bars()
    pd.testing.assert_frame_equal(a.generate_signals(data), b.generate_signals(data), check_exact=True)
    pd.testing.assert_series_equal(a.backtest(data).equity_curve, b.backtest(data).equity_curve, check_exact=True)


# ------------------------------------------------------------------ Boundaries
def alternating(half: float, n: int) -> list[float]:
    """Closes around 100 whose deviation over an even window is exactly `half`."""
    return [100 + (half if i % 2 else -half) for i in range(n)]


# Small windows: the squeeze seen by the last bar is made only of quiet windows, the reference of loud ones.
TIE = {"bb_window": 4, "squeeze_bars": 3, "channel": 3, "squeeze_mode": "relative", "squeeze_recent": 3,
       "squeeze_ref": 5}


def test_width_equal_to_the_threshold_is_a_squeeze():
    d = bars(alternating(1.25, 40) + [110])
    out = strat().generate_signals(d)
    assert out["squeeze_width"].iloc[-1] == 5.0
    assert out["signal"].iloc[-1] == 1
    assert not any(signals(d, squeeze_pct=4.999))


@pytest.mark.parametrize("drop", range(10, 100, 10))
def test_deviation_drop_equal_to_the_threshold_is_a_squeeze(drop):
    quiet = 5 * (100 - drop) / 100
    d = bars(alternating(5.0, 30) + alternating(quiet, 6) + [120])
    out = strat(**TIE, squeeze_drop_pct=float(drop)).generate_signals(d)
    assert (out["sigma_recent"].iloc[-1], out["sigma_ref"].iloc[-1]) == (quiet, 5.0)
    assert out["signal"].iloc[-1] == 1
    if drop < 95:
        assert not any(signals(d, **TIE, squeeze_drop_pct=drop + 0.001))


def test_the_high_of_the_current_bar_does_not_count():
    d = bars(tight(40) + [104])
    d.loc[d.index[40], "high"] = 200.0
    assert signals(d)[-1] == 1


def test_close_equal_to_the_channel_high_does_not_enter():
    d = bars(tight(60), wick=0.0)
    out = strat().generate_signals(d)
    assert (d["close"].iloc[40:] == out["channel_high"].iloc[40:]).any()
    assert not out["signal"].any()


def test_close_equal_to_the_middle_band_does_not_exit():
    d = bars([100.0] * 10 + [104, 104, 104, 103])
    out = strat(bb_window=2, squeeze_bars=2, channel=3).generate_signals(d)
    assert (out["bb_middle"].iloc[11:13] == d["close"].iloc[11:13]).all()
    assert out["signal"].tolist() == [0] * 10 + [1, 1, 1, 0]


def test_entry_and_exit_on_the_same_bar_stay_flat():
    d = bars([200.0] * 60 + [100.0] * 10 + [110.0])
    out = strat(bb_window=50, channel=2, squeeze_bars=1, squeeze_pct=100.0).generate_signals(d)
    last = out.iloc[-1]
    assert last["squeeze_width"] <= 100 and last["channel_high"] < last["close"] < last["bb_middle"]
    assert last["signal"] == 0


@pytest.mark.parametrize(("fields", "warm"), [
    ({}, 40), ({"squeeze_mode": "relative"}, 50), ({"channel": 200}, 200),
    ({"squeeze_mode": "relative", "channel": 200}, 200),
])
def test_warmup_and_minimum_bars(fields, warm):
    s = strat(**fields)
    assert s.warmup_bars() == warm
    s.generate_signals(bars(tight(warm + 1)))
    with pytest.raises(InsufficientDataError, match=f"need at least {warm + 1} bars, received {warm}"):
        s.generate_signals(bars(tight(warm)))


def test_nan_close_keeps_the_state():
    d = bars(tight(40) + [104, 105, 106, np.nan, 90, 90])
    out = strat().generate_signals(d)
    assert out["bb_middle"].iloc[43:].isna().all()
    assert out["signal"].tolist()[40:] == [1] * 6


def test_nan_high_blocks_the_entry():
    d = bars(tight(40) + [104, 105, 106])
    d.loc[d.index[35], "high"] = np.nan
    assert not any(signals(d))


def test_missing_middle_blocks_the_exit_only():
    # One NaN close blanks `bb_window` bars of the middle band: no exit while it is missing, then the exit.
    d = bars(tight(40) + [104, np.nan] + [90 - 0.1 * i for i in range(25)])
    got = signals(d)
    assert got[40:61] == [1] * 21            # middle missing on bars 41-60: no exit, although the price fell
    assert got[61:] == [0] * 6


@pytest.mark.parametrize("column", ["high", "low", "close"])
def test_missing_column(column):
    with pytest.raises(ValueError, match=column):
        strat().generate_signals(bars(tight(60)).drop(columns=column))


@pytest.mark.parametrize("fields", MODES, ids=MODE_IDS)
def test_costs_reduce_the_return(data, fields):
    free = strat(**fields, fee_bps=0.0).backtest(data).metrics
    paid = strat(**fields, fee_bps=50.0).backtest(data).metrics
    assert free["num_trades"] > 0
    assert paid["total_return_pct"] < free["total_return_pct"]


# ------------------------------------------------------------------ No look-ahead and parity
@pytest.mark.parametrize("fields", [{}, {"squeeze_mode": "relative"}, *MODES],
                         ids=["default", "default-relative", *MODE_IDS])
def test_no_lookahead(data, fields):
    assert_no_lookahead(strat(**fields), data, samples=len(data))


@pytest.mark.parametrize("fields", MODES, ids=MODE_IDS)
@pytest.mark.parametrize(("execution", "strict"), [("next_open", True), ("close", False)])
def test_vectorized_matches_event_driven(data, fields, execution, strict):
    s = strat(**fields, execution=execution, slippage_bps=5.0)
    rep = parity_report(s, data, strict=strict)
    assert rep["trades"]["events"] > 0
    assert rep["same_trades"] and rep["same_pending"]
    assert rep["max_price_diff"] <= 1e-9 and rep["max_equity_rel_diff"] <= 1e-9


# ------------------------------------------------------------------ Parameters
LIMITS = [  # field, minimum, maximum, below, above
    ("bb_window", 2, 200, 1, 201), ("bb_k", 0.001, 10, 0, 10.001), ("squeeze_bars", 1, 200, 0, 201),
    ("squeeze_pct", 0.001, 100, 0, 100.001), ("channel", 2, 200, 1, 201), ("squeeze_recent", 2, 100, 1, 101),
    ("squeeze_ref", 2, 200, 1, 201), ("squeeze_drop_pct", 5, 95, 4.999, 95.001),
]


@pytest.mark.parametrize(("name", "lo", "hi", "below", "above"), LIMITS, ids=[row[0] for row in LIMITS])
def test_parameter_limits(name, lo, hi, below, above):
    for ok in (lo, hi):
        assert getattr(make_strategy("volatility_breakout", {name: ok}).params, name) == ok
    for bad in (below, above, float("nan"), float("inf"), True, "20", None):
        with pytest.raises(ValueError, match=f"^{name} must be"):
            VolatilityBreakoutParams(**{name: bad})


def test_parameter_types_and_modes():
    for name in ("bb_window", "squeeze_bars", "channel", "squeeze_recent", "squeeze_ref"):
        with pytest.raises(ValueError, match=f"^{name} must be an integer, received 20.5$"):
            VolatilityBreakoutParams(**{name: 20.5})
    p = VolatilityBreakoutParams(bb_window=np.int64(10), bb_k=2, squeeze_pct=5)
    assert (type(p.bb_window), type(p.bb_k), type(p.squeeze_pct)) == (int, float, float)
    for bad in ("bogus", "Relative", "", None, 1):
        with pytest.raises(ValueError, match=r"^squeeze_mode must be one of \['absolute', 'relative'\], received"):
            VolatilityBreakoutParams(squeeze_mode=bad)
    for bad in ({"fee_bps": -1}, {"initial_capital": 0}, {"execution": "x"}, {"stop_loss_pct": -1}):
        with pytest.raises(ValueError):
            VolatilityBreakoutParams(**bad)


# ------------------------------------------------------------------ Grid and genetic search
def test_grid_search_over_both_modes_drops_invalid_values(data):
    rows = grid_search(VolatilityBreakout, data,
                       {"squeeze_mode": ["absolute", "relative", "other"], "squeeze_pct": [20.0, 500.0]},
                       VolatilityBreakoutParams())
    assert sorted(r["parameters"]["squeeze_mode"] for r in rows) == ["absolute", "relative"]
    assert all(r["parameters"]["squeeze_pct"] == 20.0 for r in rows)


@pytest.mark.parametrize("bounds", [("absolute", "relative"), (0, 1)])
def test_genetic_search_refuses_a_choice_in_the_space(data, bounds):
    with pytest.raises(ValueError, match="^squeeze_mode is a choice, not a number: fix it in base_params or use "
                                         "grid_search.$"):
        genetic_search(VolatilityBreakout, data, {"squeeze_mode": bounds}, VolatilityBreakoutParams())


def test_genetic_search_over_numbers(data):
    best = genetic_search(VolatilityBreakout, data, {"channel": (5, 40), "squeeze_pct": (10.0, 30.0)},
                          VolatilityBreakoutParams(squeeze_mode="absolute"), population=6, generations=2)["best"]
    assert type(best["parameters"]["channel"]) is int and 5 <= best["parameters"]["channel"] <= 40
