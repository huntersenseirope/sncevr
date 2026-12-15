# free signals: https://194-242-56-10.sslip.io/m/gh
"""Indicator warm-up and Buy & Hold over the same period."""

import numpy as np
import pandas as pd
import pytest

from strategy.optimization import grid_search, sma_grid_vectorized
from strategy.quant_model import BaseStrategy, MovingAverageCrossover, StrategyParams
from strategy.rsi_macd import RsiMacdFuzzy, RsiMacdParams
from utils.data_fetcher import generate_mock_ohlcv


@pytest.fixture
def data() -> pd.DataFrame:
    return generate_mock_ohlcv("WARMUP", period="2y")


def test_benchmark_starts_with_strategy(data):
    res = MovingAverageCrossover(StrategyParams(short_window=20, long_window=50)).backtest(data, bars_per_year=252)
    first = data.index[49]                                  # first bar with the Long SMA defined
    assert res.equity_curve.index[0] == first and res.benchmark_curve.index[0] == first
    assert res.equity_curve.index.equals(res.benchmark_curve.index)
    assert res.equity_curve.iloc[0] == pytest.approx(10_000.0)
    assert res.benchmark_curve.iloc[0] == pytest.approx(10_000.0)
    point = res.to_dict()["equity_curve"][0]
    assert point == {"date": first.strftime("%Y-%m-%d"), "equity": 10_000.0, "benchmark": 10_000.0, "in_market": 0}
    assert res.to_dict()["equity_curve"][-1]["benchmark"] == round(float(res.benchmark_curve.iloc[-1]), 2)


@pytest.mark.parametrize("execution", ["next_open", "close"])
def test_benchmark_pays_entry_fee(data, execution):
    c = 25 / 10_000
    params = StrategyParams(short_window=20, long_window=50, fee_bps=25, execution=execution)
    res = MovingAverageCrossover(params).backtest(data, bars_per_year=252)
    # Buy & Hold buys on the bar after the start, with the same rule as the strategy, and does not sell.
    entry = data["open"].iloc[50] if execution == "next_open" else data["close"].iloc[49]
    expected = 10_000 * data["close"].iloc[-1] / entry * (1 - c)
    assert res.benchmark_curve.iloc[-1] == pytest.approx(expected)
    assert res.benchmark_curve.iloc[1] == pytest.approx(10_000 * data["close"].iloc[50] / entry * (1 - c))
    assert res.metrics["buy_and_hold_return_pct"] == pytest.approx((expected / 10_000 - 1) * 100, abs=0.006)
    free = MovingAverageCrossover(StrategyParams(short_window=20, long_window=50, fee_bps=0, execution=execution))
    assert free.backtest(data, bars_per_year=252).benchmark_curve.iloc[-1] == pytest.approx(expected / (1 - c))


def test_longer_flat_history_same_result_with_start():
    # Flat series through the whole warm-up, then it moves: lengthening the flat history changes nothing.
    rng = np.random.default_rng(3)
    move = 100 * np.exp(np.cumsum(rng.normal(0.001, 0.02, 200)))

    def frame(flat_bars: int) -> pd.DataFrame:
        close = np.r_[np.full(flat_bars, 100.0), move]
        idx = pd.date_range(end="2025-06-30", periods=len(close), freq="B")
        open_ = np.r_[100.0, close[:-1]] * 1.001
        return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) * 1.01,
                             "low": np.minimum(open_, close) * 0.99, "close": close, "volume": 1.0}, index=idx)

    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=10))
    short, long_ = frame(19), frame(150)
    start = short.index[19]
    a = strat.backtest(short, bars_per_year=252)
    b = strat.backtest(long_, bars_per_year=252, start=start)
    assert a.metrics["start"] == b.metrics["start"] == start.strftime("%Y-%m-%d")
    pd.testing.assert_series_equal(a.equity_curve, b.equity_curve)
    pd.testing.assert_series_equal(a.benchmark_curve, b.benchmark_curve)
    pd.testing.assert_frame_equal(a.trades, b.trades)
    skip = {"data_start", "params"}
    assert {k: v for k, v in a.metrics.items() if k not in skip} == {k: v for k, v in b.metrics.items() if k not in skip}
    assert a.metrics["num_trades"] > 0
    # Without `start` the longer history brings forward the start of the evaluation.
    assert strat.backtest(long_, bars_per_year=252).metrics["bars"] == len(long_) - 19
    # `start` before the warm-up: the warm-up counts; after the end of the data: error.
    assert strat.backtest(short, bars_per_year=252, start=short.index[0]).metrics["start"] == a.metrics["start"]
    with pytest.raises(ValueError):
        strat.backtest(short, start="2030-01-01")


def test_start_begins_flat_even_if_signal_was_already_long(data):
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=0))
    sig = strat.generate_signals(data)
    i = int(np.flatnonzero((sig["signal"].to_numpy()[:-2] == 1) & (sig["signal"].to_numpy()[1:-1] == 1))[5]) + 1
    res = strat.backtest(data, bars_per_year=252, start=data.index[i])
    # Signal already long before the start: it starts without a position and buys at the open of the next bar.
    assert res.signals["in_market"].iloc[: i + 1].sum() == 0 and res.signals["in_market"].iloc[i + 1] == 1
    assert res.equity_curve.iloc[0] == pytest.approx(10_000.0)
    assert res.trades.index[0] == data.index[i + 1] and res.trades["price"].iloc[0] == data["open"].iloc[i + 1]
    assert res.equity_curve.iloc[1] == pytest.approx(res.benchmark_curve.iloc[1])


def test_warmup_bars_reported(data):
    class NoWarmup(BaseStrategy):
        name = "no_warmup"

        def generate_signals(self, d):
            df = d.copy()
            df["signal"] = 1
            df["position"] = 0
            return df

    assert NoWarmup().warmup_bars() == 0
    assert NoWarmup().backtest(data, bars_per_year=252).metrics["bars"] == len(data)
    sma = MovingAverageCrossover(StrategyParams(short_window=10, long_window=30))
    assert sma.warmup_bars() == 29
    m = sma.backtest(data, bars_per_year=252).metrics
    assert m["warmup_bars"] == 29 and m["bars"] == len(data) - 29
    assert m["data_start"] == data.index[0].strftime("%Y-%m-%d")
    assert m["start"] == data.index[29].strftime("%Y-%m-%d") and m["end"] == data.index[-1].strftime("%Y-%m-%d")
    fuzzy = RsiMacdFuzzy(RsiMacdParams())
    mf = fuzzy.backtest(data, bars_per_year=252).metrics
    assert mf["warmup_bars"] == fuzzy.warmup_bars() == 74
    assert mf["start"] == data.index[74].strftime("%Y-%m-%d") and mf["bars"] == len(data) - 74


def test_curve_excludes_warmup(data):
    res = MovingAverageCrossover(StrategyParams(short_window=20, long_window=50)).backtest(data, bars_per_year=252)
    out = res.to_dict()
    assert len(out["equity_curve"]) == len(data) - 49 == len(res.equity_curve)
    assert out["equity_curve"][0]["date"] == data.index[49].strftime("%Y-%m-%d")
    assert len(res.signals) == len(data)                     # the signals stay over the whole series
    assert res.signals["in_market"].iloc[:50].sum() == 0
    # CAGR over the evaluated period, not over the downloaded one.
    years = (len(data) - 49) / 252
    assert res.metrics["cagr_pct"] == pytest.approx(((res.equity_curve.iloc[-1] / 10_000) ** (1 / years) - 1) * 100,
                                                    abs=0.006)


def test_grid_with_common_start_uses_one_period(data):
    shorts, longs = [5, 10], [20, 60, 120]
    base = StrategyParams(fee_bps=7)
    start = data.index[150]
    loop = grid_search(MovingAverageCrossover, data, {"short_window": shorts, "long_window": longs},
                       base_params=base, bars_per_year=252, start=start)
    vec = sma_grid_vectorized(data, shorts, longs, base_params=base, bars_per_year=252, start=start)
    key = lambda r: (r["parameters"]["short_window"], r["parameters"]["long_window"])  # noqa: E731
    by_loop = {key(r): r for r in loop}
    assert len(vec) == len(loop) == 6
    for r in vec:
        for k, v in by_loop[key(r)]["metrics"].items():
            assert r["metrics"][k] == pytest.approx(v, abs=0.011), (key(r), k)
    # With the common start the 5/20 pair is evaluated from the same bar as the 10/120.
    direct = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=7))
    assert by_loop[(5, 20)]["metrics"]["total_return_pct"] == \
        direct.backtest(data, bars_per_year=252, start=start).metrics["total_return_pct"]
    assert direct.backtest(data, bars_per_year=252, start=start).metrics["bars"] == len(data) - 150
    with pytest.raises(ValueError):
        sma_grid_vectorized(data, shorts, longs, base_params=base, start="2100-01-01")


# ------------------------------------- Common start in the optimizers
def test_optimizers_use_longest_warmup_as_common_start(data):
    from strategy.optimization import genetic_search

    shorts, longs = [5, 10], [20, 60, 120]
    base = StrategyParams(fee_bps=7)
    common = data.index[119]                                   # longer warm-up: SMA 120
    loop = grid_search(MovingAverageCrossover, data, {"short_window": shorts, "long_window": longs},
                       base_params=base, bars_per_year=252)
    vec = sma_grid_vectorized(data, shorts, longs, base_params=base, bars_per_year=252)
    key = lambda r: (r["parameters"]["short_window"], r["parameters"]["long_window"])  # noqa: E731
    by_vec = {key(r): r for r in vec}
    assert len(loop) == len(vec) == 6
    for r in loop:
        s, l = key(r)
        direct = MovingAverageCrossover(StrategyParams(short_window=s, long_window=l, fee_bps=7)).backtest(
            data, bars_per_year=252, start=common).metrics
        assert direct["bars"] == len(data) - 119               # all the pairs over the same period
        for k, v in r["metrics"].items():
            assert v == direct[k], (key(r), k)
            assert by_vec[key(r)]["metrics"][k] == pytest.approx(v, abs=0.011), (key(r), k)
    # Alone the 5/20 would start 100 bars earlier: a different result from the one in the grid.
    alone = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=7)).backtest(
        data, bars_per_year=252).metrics
    assert alone["bars"] == len(data) - 19
    # An explicit `start` before the longer warm-up does not break the common start.
    early = grid_search(MovingAverageCrossover, data, {"short_window": shorts, "long_window": longs},
                        base_params=base, bars_per_year=252, start=data.index[30])
    assert early == loop
    assert sma_grid_vectorized(data, shorts, longs, base_params=base, bars_per_year=252, start=data.index[30]) == vec

    # Genetic: common start = the space's longer warm-up (long_window up to 90 -> bar 89).
    space = {"short_window": (3, 15), "long_window": (20, 90)}
    kw = dict(base_params=base, population=8, generations=3, seed=2, bars_per_year=252)
    ga = genetic_search(MovingAverageCrossover, data, space, **kw)
    p = ga["best"]["parameters"]
    direct = MovingAverageCrossover(StrategyParams(fee_bps=7, **p)).backtest(
        data, bars_per_year=252, start=data.index[89]).metrics
    assert ga["best"]["metrics"] == {k: direct[k] for k in ga["best"]["metrics"]}
    assert ga["start"] == data.index[89].strftime("%Y-%m-%d")
    # Explicit `start` also in the genetic.
    late = genetic_search(MovingAverageCrossover, data, space, start=data.index[200], **kw)
    q = late["best"]["parameters"]
    direct_late = MovingAverageCrossover(StrategyParams(fee_bps=7, **q)).backtest(
        data, bars_per_year=252, start=data.index[200]).metrics
    assert late["best"]["metrics"] == {k: direct_late[k] for k in late["best"]["metrics"]}
    assert late["start"] == data.index[200].strftime("%Y-%m-%d")


def test_start_with_timezone_raises_clear_error(data):
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20))
    aware = pd.Timestamp(data.index[100]).tz_localize("UTC")
    with pytest.raises(ValueError, match="start"):
        strat.backtest(data, start=aware)
    with pytest.raises(ValueError, match="start"):
        sma_grid_vectorized(data, [5], [20], base_params=StrategyParams(), start=aware)
    with pytest.raises(ValueError, match="start"):
        grid_search(MovingAverageCrossover, data, {"short_window": [5], "long_window": [20]},
                    base_params=StrategyParams(), start=aware)
    with pytest.raises(ValueError, match="start"):
        strat.backtest(data, start="not a date")
    # Index with a time zone and start with the same time zone: it works.
    tz = data.copy()
    tz.index = tz.index.tz_localize("UTC")
    assert strat.backtest(tz, start=aware).metrics["bars"] == len(data) - 100


# ------------------------------------------- Warm-up ratio
# to_dict()["warmup"] = {"indicators": {name: {"nan_bars", "first_valid", "first_valid_time"}}, "ready_bar"}:
#   nan_bars         bars with the indicator NaN over the whole series (warm-up included);
# first_valid      position of the first bar with the indicator defined (None if never);
# first_valid_time its date, written like the curve's dates (None if never);
# ready_bar        first bar with all the indicators defined (None if never; 0 without indicators).
# Only Python types (dict, str, int, None): the JSON of the API and of the site without a server is the same.
import json  # noqa: E402

from backtest.event_driven import run_event_backtest  # noqa: E402


def _python_only(value) -> bool:
    if value is None or type(value) in (int, str):
        return True
    if type(value) is dict:
        return all(type(k) is str and _python_only(v) for k, v in value.items())
    return False


def test_warmup_report_of_sma_50(data):
    strat = MovingAverageCrossover(StrategyParams(short_window=20, long_window=50))
    rep = strat.warmup_report(data)
    assert rep == {
        "indicators": {
            "sma_short": {"nan_bars": 19, "first_valid": 19, "first_valid_time": data.index[19].strftime("%Y-%m-%d")},
            "sma_long": {"nan_bars": 49, "first_valid": 49, "first_valid_time": data.index[49].strftime("%Y-%m-%d")},
        },
        "ready_bar": 49,
    }
    assert rep["ready_bar"] == strat.warmup_bars()
    assert _python_only(rep)


def test_backtest_to_dict_carries_the_warmup(data):
    strat = MovingAverageCrossover(StrategyParams(short_window=10, long_window=30))
    res = strat.backtest(data, bars_per_year=252)
    out = res.to_dict()
    assert out["warmup"] == res.warmup == strat.warmup_report(data)
    assert out["warmup"]["ready_bar"] == res.metrics["warmup_bars"] == 29
    assert _python_only(out["warmup"])
    assert json.loads(json.dumps(out["warmup"])) == out["warmup"]
    out["warmup"]["ready_bar"] = -1                          # the returned dictionary is a copy
    assert res.to_dict()["warmup"]["ready_bar"] == 29
    assert res.to_dict(tail=5)["warmup"] == res.warmup       # the curve's tail does not change it


def test_rsi_macd_reports_its_three_indicators(data):
    strat = RsiMacdFuzzy(RsiMacdParams())
    rep = strat.warmup_report(data)
    assert list(rep["indicators"]) == ["rsi", "macd_z", "sto"]
    assert rep["indicators"]["rsi"]["first_valid"] == 14
    assert rep["indicators"]["sto"]["first_valid"] == 14 + 2 - 1          # sto_k − 1 + sto_smooth − 1
    assert rep["indicators"]["macd_z"]["first_valid"] == 26 + 50 - 2       # macd_slow − 1 + norm_window − 1
    assert rep["ready_bar"] == strat.warmup_bars() == 74


def test_no_indicators_and_never_valid_indicator(data):
    class NoWarmup(BaseStrategy):
        name = "no_warmup_report"

        def generate_signals(self, d):
            df = d.copy()
            df["signal"] = 1
            df["position"] = 0
            return df

    assert NoWarmup().warmup_report(data) == {"indicators": {}, "ready_bar": 0}
    assert NoWarmup().backtest(data, bars_per_year=252).to_dict()["warmup"] == {"indicators": {}, "ready_bar": 0}

    class NeverReady(NoWarmup):
        name = "never_ready_report"

        def generate_signals(self, d):
            df = super().generate_signals(d)
            df["signal"] = 0
            df["ghost"] = np.nan
            df["note"] = "text"                              # non-numeric columns: they are not indicators
            return df

    rep = NeverReady().warmup_report(data)
    assert rep == {"indicators": {"ghost": {"nan_bars": len(data), "first_valid": None, "first_valid_time": None}},
                   "ready_bar": None}


def test_intraday_first_valid_time_has_the_hour():
    data = generate_mock_ohlcv("BTC-USD", period="5d", interval="5m")
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20))
    rep = strat.backtest(data).to_dict()["warmup"]
    assert rep["indicators"]["sma_long"]["first_valid_time"] == data.index[19].isoformat()
    assert rep["ready_bar"] == 19


def _all_cases() -> dict:
    from tests.test_strategy_contract import CASES

    return CASES


@pytest.mark.parametrize("name", list(_all_cases()))
def test_ready_bar_is_the_warmup_and_no_long_signal_during_warmup(name, data):
    # On clean data (without NaN) ready_bar = warmup_bars(). The guarantee «no signal 1 with an indicator
    # NaN» holds in the warm-up, before ready_bar; mid-series RsiMacdFuzzy keeps the state
    # (test_rsi_macd_holds_state_while_an_indicator_is_missing).
    strat = _all_cases()[name]()
    sig = strat.generate_signals(data)
    rep = strat.warmup_report(data, sig)
    assert rep == strat.warmup_report(data)                  # with the signals already computed: same ratio
    assert rep["indicators"], "no indicator: the check would prove nothing"
    assert rep["ready_bar"] == strat.warmup_bars()
    cols = list(rep["indicators"])
    warm = sig.iloc[: rep["ready_bar"]]
    assert warm[cols].isna().any(axis=1).all()               # in the warm-up at least one indicator is always missing
    assert (warm["signal"] == 0).all()
    for c in cols:
        first = rep["indicators"][c]["first_valid"]
        assert sig[c].iloc[:first].isna().all() and pd.notna(sig[c].iloc[first])
        assert rep["indicators"][c]["nan_bars"] == int(sig[c].isna().sum())


@pytest.mark.parametrize("name", list(_all_cases()))
def test_warmup_report_survives_truncation(name, data):
    # The ratio on data[:t+1] is that of the whole series restricted to the first t+1 bars: no look-ahead.
    strat = _all_cases()[name]()
    full_sig = strat.generate_signals(data)
    full = strat.warmup_report(data, full_sig)
    ready = full["ready_bar"]
    for t in (ready, ready + 1, ready + 37, len(data) - 2):
        part = strat.warmup_report(data.iloc[: t + 1])
        assert part["ready_bar"] == ready
        for c, info in full["indicators"].items():
            assert part["indicators"][c]["first_valid"] == info["first_valid"]
            assert part["indicators"][c]["first_valid_time"] == info["first_valid_time"]
            assert part["indicators"][c]["nan_bars"] == int(full_sig[c].iloc[: t + 1].isna().sum())


@pytest.mark.parametrize("name", list(_all_cases()))
@pytest.mark.parametrize("execution", ["next_open", "close"])
def test_event_engine_reports_the_same_warmup(name, execution, data):
    strat = _all_cases()[name]()
    strat.params.execution = execution
    vec = strat.backtest(data, bars_per_year=252).to_dict()["warmup"]
    ev = run_event_backtest(strat, data, bars_per_year=252, strict=False)
    assert ev.warmup == vec
    assert _python_only(ev.warmup)
    assert run_event_backtest(strat, data.iloc[: vec["ready_bar"] + 30], strict=False).warmup["ready_bar"] == \
        vec["ready_bar"]


def test_rsi_macd_holds_state_while_an_indicator_is_missing(data):
    # Behavior fixed (not an output guarantee): without all the indicators valid RsiMacdFuzzy
    # keeps the state. Long before the gap -> signal 1 stays for all the bars without stochastic, and
    # no new entry while the indicator is missing. The backtest's stops stay active.
    strat = RsiMacdFuzzy(RsiMacdParams())
    clean = strat.generate_signals(data)
    sig_clean = clean["signal"].to_numpy()
    w = strat.warmup_bars()
    k = next(t for t in range(w + 1, len(data) - 40) if sig_clean[t - 1] == 1 and sig_clean[t] == 1)
    holed = data.copy()
    holed.iloc[k, holed.columns.get_loc("high")] = np.nan
    sig = strat.generate_signals(holed)
    missing = sig[["rsi", "macd_z", "sto"]].isna().any(axis=1).to_numpy()
    gap = np.flatnonzero(missing[w:]) + w
    p = strat.params
    assert gap.tolist() == list(range(k, k + p.sto_k + p.sto_smooth - 1))   # the NaN high stays in the window
    assert (sig["signal"].to_numpy()[gap] == 1).all()                      # state kept: still long
    assert (sig["position"].to_numpy()[gap] != 1).all()                    # no entry in the gap
    assert sig["signal"].iloc[:k].tolist() == clean["signal"].iloc[:k].tolist()
    rep = strat.warmup_report(holed, sig)
    # nan_bars > first_valid reveals the NaNs after the warm-up.
    assert rep["indicators"]["sto"]["nan_bars"] > rep["indicators"]["sto"]["first_valid"]
    assert rep["indicators"]["rsi"]["nan_bars"] == rep["indicators"]["rsi"]["first_valid"]
    # A gap while flat: no entry while it is missing.
    j = next(t for t in range(w + 1, len(data) - 40) if sig_clean[t - 1] == 0 and sig_clean[t] == 0)
    flat = data.copy()
    flat.iloc[j, flat.columns.get_loc("high")] = np.nan
    sig2 = strat.generate_signals(flat)
    gap2 = np.arange(j, j + p.sto_k + p.sto_smooth - 1)
    assert (sig2["signal"].to_numpy()[gap2] == 0).all()


def test_unknown_indicator_column_is_an_error(data):
    class Wrong(MovingAverageCrossover):
        name = "wrong_indicator_columns"
        indicator_columns = ("sma_long", "does_not_exist")

    with pytest.raises(ValueError, match="does_not_exist"):
        Wrong(StrategyParams(short_window=5, long_window=20)).warmup_report(data)
