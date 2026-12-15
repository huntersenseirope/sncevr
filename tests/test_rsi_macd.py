# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""RSI/MACD/stochastic strategy with fuzzy rules and optimization (QTS 9 integration)."""

import numpy as np
import pandas as pd
import pytest

from strategy.indicators import macd_histogram, rsi, stochastic_k
from strategy.optimization import genetic_search, grid_search
from strategy.quant_model import MovingAverageCrossover, StrategyParams
from strategy.rsi_macd import RsiMacdFuzzy, RsiMacdParams, gauss
from utils.data_fetcher import generate_mock_ohlcv


@pytest.fixture
def data() -> pd.DataFrame:
    return generate_mock_ohlcv("FUZZY", period="2y")


def _frame(close) -> pd.DataFrame:
    close = pd.Series(close, index=pd.date_range("2024-01-01", periods=len(close), freq="B"), dtype=float)
    return pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.99, "close": close, "volume": 1.0})


# ------------------------------------------------------------ Indicators
def test_rsi_by_hand():
    close = pd.Series([1.0, 2.0, 1.0, 2.0, 3.0])
    # Wilder (α = 1/n), n = 2: gains 1,0,1,1; losses 0,1,0,0.
    r = rsi(close, 2)
    gain = [np.nan, 1.0]
    loss = [np.nan, 0.0]
    for g, l in [(0.0, 1.0), (1.0, 0.0), (1.0, 0.0)]:
        gain.append(gain[-1] * 0.5 + g * 0.5)
        loss.append(loss[-1] * 0.5 + l * 0.5)
    expected = 100 - 100 / (1 + np.array(gain[2:]) / np.array(loss[2:]))
    np.testing.assert_allclose(r.iloc[2:], expected)
    assert rsi(pd.Series(np.arange(1.0, 30.0)), 14).dropna().eq(100).all()   # only rises


def test_macd_histogram_definition():
    close = pd.Series(np.linspace(100, 120, 80) + np.sin(np.arange(80)))
    h = macd_histogram(close, 12, 26, 9)
    ema = lambda s, n: s.ewm(span=n, adjust=False).mean()
    line = ema(close, 12) - ema(close, 26)
    np.testing.assert_allclose(h.dropna(), (line - ema(line, 9)).iloc[25:])


def test_stochastic_k_bounds_and_definition():
    d = _frame(np.r_[np.linspace(10, 20, 20), np.linspace(20, 15, 10)])
    k = stochastic_k(d["high"], d["low"], d["close"], 14, 3)
    assert k.dropna().between(0, 100).all()
    raw = 100 * (d["close"] - d["low"].rolling(14).min()) / (d["high"].rolling(14).max() - d["low"].rolling(14).min())
    np.testing.assert_allclose(k.dropna(), raw.rolling(3).mean().dropna())


def test_gauss_membership():
    assert gauss(50, 50, 10) == pytest.approx(1.0)
    assert gauss(60, 50, 10) == pytest.approx(np.exp(-0.5))


# -------------------------------------------------------------- Strategy
def test_signals_follow_rules_by_construction(data):
    strat = RsiMacdFuzzy(RsiMacdParams())
    sig = strat.generate_signals(data)
    assert {"rsi", "macd_z", "sto", "buy_strength", "sell_strength", "signal", "position"} <= set(sig.columns)
    assert set(sig["signal"].unique()) <= {0, 1}
    assert set(sig["position"].unique()) <= {-1, 0, 1}
    th = strat.params.threshold
    entries = sig.index[sig["position"] == 1]
    exits = sig.index[sig["position"] == -1]
    assert len(entries) > 0 and len(exits) > 0
    # It enters only when Buy exceeds Sell beyond the threshold, it exits only in the opposite case.
    assert ((sig.loc[entries, "buy_strength"] - sig.loc[entries, "sell_strength"]) > th).all()
    assert ((sig.loc[exits, "sell_strength"] - sig.loc[exits, "buy_strength"]) > th).all()
    # No signal before all the indicators are defined.
    warm = strat.warmup_bars()
    assert (sig["signal"].iloc[:warm] == 0).all()


def test_no_lookahead_rising_series():
    close = np.r_[np.linspace(100, 80, 60), np.linspace(80, 140, 120)]
    d = _frame(close)
    res = RsiMacdFuzzy(RsiMacdParams(fee_bps=0)).backtest(d, bars_per_year=252)
    longs = res.signals.index[res.signals["signal"] == 1]
    if len(longs):
        first = longs[0]
        i = res.signals.index.get_loc(first)
        assert res.equity_curve.iloc[i] == pytest.approx(res.equity_curve.iloc[i - 1])


def test_signal_does_not_change_when_future_changes(data):
    strat = RsiMacdFuzzy(RsiMacdParams())
    a = strat.generate_signals(data)["signal"].iloc[:300]
    changed = data.copy()
    changed.iloc[300:, :] *= 0.5
    b = strat.generate_signals(changed)["signal"].iloc[:300]
    pd.testing.assert_series_equal(a, b)


def test_fees_reduce_return(data):
    r0 = RsiMacdFuzzy(RsiMacdParams(fee_bps=0)).backtest(data).metrics["total_return_pct"]
    r50 = RsiMacdFuzzy(RsiMacdParams(fee_bps=50)).backtest(data).metrics["total_return_pct"]
    assert r50 < r0


@pytest.mark.parametrize("bad", [
    dict(rsi_window=1), dict(macd_fast=26, macd_slow=12), dict(threshold=-0.1), dict(threshold=1.0),
    dict(sto_k=1), dict(fee_bps=-1), dict(rsi_low=60, rsi_med=50), dict(sigma=0),
])
def test_invalid_params(bad):
    with pytest.raises(ValueError):
        RsiMacdParams(**bad)


def test_insufficient_data(data):
    with pytest.raises(ValueError):
        RsiMacdFuzzy(RsiMacdParams()).generate_signals(data.head(30))
    with pytest.raises(ValueError):
        RsiMacdFuzzy(RsiMacdParams()).generate_signals(data.drop(columns=["high"]))


def test_latest_signal_and_name(data):
    out = RsiMacdFuzzy().latest_signal(data)
    assert out["action"] in {"BUY", "SELL", "HOLD"}
    assert RsiMacdFuzzy.name != MovingAverageCrossover.name


# ---------------------------------------------------------- Optimization
def test_grid_search_ranks_by_objective(data):
    out = grid_search(MovingAverageCrossover, data, {"short_window": [5, 10, 20], "long_window": [30, 60]},
                      base_params=StrategyParams(fee_bps=5), bars_per_year=252)
    scores = [r["score"] for r in out]
    assert scores == sorted(scores, reverse=True) and len(out) == 6


def test_grid_search_skips_invalid_combinations(data):
    out = grid_search(MovingAverageCrossover, data, {"short_window": [10, 40], "long_window": [20, 50]},
                      base_params=StrategyParams(), bars_per_year=252)
    assert {(r["parameters"]["short_window"], r["parameters"]["long_window"]) for r in out} == {(10, 20), (10, 50), (40, 50)}


def test_genetic_search_close_to_grid_optimum(data):
    space = {"short_window": (3, 30), "long_window": (31, 120)}
    # Same start for grid and genetic: the longest warm-up of the space (long_window 120),
    # otherwise the grid (long_window up to 111) would start 9 bars earlier.
    start = data.index[119]
    grid = grid_search(MovingAverageCrossover, data,
                       {"short_window": list(range(3, 31, 3)), "long_window": list(range(31, 121, 10))},
                       base_params=StrategyParams(fee_bps=5), bars_per_year=252, start=start)
    ga = genetic_search(MovingAverageCrossover, data, space, base_params=StrategyParams(fee_bps=5),
                        population=24, generations=15, seed=7, bars_per_year=252)
    assert ga["start"] == start.strftime("%Y-%m-%d")
    best_grid = grid[0]["score"]
    assert ga["best"]["score"] >= best_grid - 0.15 * abs(best_grid)
    s, l = ga["best"]["parameters"]["short_window"], ga["best"]["parameters"]["long_window"]
    assert 3 <= s <= 30 and 31 <= l <= 120 and isinstance(s, int)
    assert len(ga["history"]) == 15
    assert ga["history"] == sorted(ga["history"])            # elitism: the best does not get worse


def test_genetic_search_is_reproducible(data):
    kw = dict(base_params=StrategyParams(), population=10, generations=4, bars_per_year=252)
    space = {"short_window": (3, 20), "long_window": (25, 80)}
    a = genetic_search(MovingAverageCrossover, data, space, seed=1, **kw)
    b = genetic_search(MovingAverageCrossover, data, space, seed=1, **kw)
    assert a["best"] == b["best"]


def test_genetic_search_on_fuzzy_strategy(data):
    space = {"threshold": (0.0, 0.5), "rsi_low": (20.0, 40.0), "sto_low": (10.0, 30.0)}
    out = genetic_search(RsiMacdFuzzy, data, space, base_params=RsiMacdParams(), population=8,
                         generations=3, seed=3, objective="thesis", bars_per_year=252)
    p = out["best"]["parameters"]
    assert 0.0 <= p["threshold"] <= 0.5 and 20 <= p["rsi_low"] <= 40
    assert np.isfinite(out["best"]["score"])


# --------------------------------- genetic_search with and without `evaluate`
# Results of the three seeds above (7, 1, 3) recorded before adding `evaluate`, equal with
# pandas 2.3/NumPy 2.5, pandas 3.0.2 and NumPy 2.4: without `evaluate` nothing must change, not even
# the order of the calls to the random generator. `start` is the date of the indicated bar (the mock
# ends today).
_MA = MovingAverageCrossover
GA_RECORDED = [
    (dict(strategy_cls=_MA, space={"short_window": (3, 30), "long_window": (31, 120)},
          base_params=StrategyParams(fee_bps=5), population=24, generations=15, seed=7), 119,
     {"best": {"metrics": {"cagr_pct": 4.07, "max_drawdown_pct": -8.56, "num_trades": 9, "round_trips": 4,
                           "sharpe_ratio": 0.377, "total_return_pct": 6.29},
               "parameters": {"short_window": 6, "long_window": 51}, "score": 0.377, "sample_warning": True},
      "evaluations": 111, "history": [0.174] * 4 + [0.377] * 11, "objective": "sharpe"}),
    (dict(strategy_cls=_MA, space={"short_window": (3, 20), "long_window": (25, 80)},
          base_params=StrategyParams(), population=10, generations=4, seed=1), 79,
     {"best": {"metrics": {"cagr_pct": -0.04, "max_drawdown_pct": -8.56, "num_trades": 11, "round_trips": 5,
                           "sharpe_ratio": 0.06, "total_return_pct": -0.07},
               "parameters": {"short_window": 6, "long_window": 51}, "score": 0.06, "sample_warning": True},
      "evaluations": 20, "history": [0.06] * 4, "objective": "sharpe"}),
    (dict(strategy_cls=RsiMacdFuzzy, space={"threshold": (0.0, 0.5), "rsi_low": (20.0, 40.0), "sto_low": (10.0, 30.0)},
          base_params=RsiMacdParams(), population=8, generations=3, seed=3, objective="thesis"), 74,
     {"best": {"metrics": {"cagr_pct": -2.35, "max_drawdown_pct": -25.35, "num_trades": 16, "round_trips": 8,
                           "sharpe_ratio": -0.034, "total_return_pct": -3.97},
               "parameters": {"threshold": 0.028824, "rsi_low": 27.46265, "sto_low": 20.334804}, "score": -0.03799,
               "sample_warning": True},
      "evaluations": 23, "history": [-0.04179, -0.04179, -0.03799], "objective": "thesis"}),
]


@pytest.mark.parametrize(("kwargs", "start", "expected"), GA_RECORDED)
def test_genetic_search_without_evaluate_is_unchanged(data, kwargs, start, expected):
    out = genetic_search(data=data, bars_per_year=252, **kwargs)
    assert out.pop("start") == data.index[start].strftime("%Y-%m-%d")
    assert out == expected
    assert list(out["best"]["parameters"]) == list(kwargs["space"])      # order of the space's keys


def test_space_extremes_are_the_decoded_corners():
    from strategy.optimization import space_extremes

    corners = space_extremes({"short_window": (5.4, 30), "long_window": (40, 150)}, StrategyParams())
    assert corners == [{"short_window": 5, "long_window": 40}, {"short_window": 5, "long_window": 150},
                       {"short_window": 30, "long_window": 40}, {"short_window": 30, "long_window": 150}]
    assert all(type(v) is int for c in corners for v in c.values())
    # Decimal parameters: rounded to 6 digits as in the genetic search.
    assert space_extremes({"threshold": (0.1234567, 0.5)}, RsiMacdParams()) == [{"threshold": 0.123457},
                                                                                 {"threshold": 0.5}]


def test_genetic_search_with_evaluate_replaces_only_the_fitness(data):
    # With an `evaluate` that does what the internal function does from the same start, the result is
    # the recorded one: `evaluate` replaces only the evaluation, not the search.
    from strategy.optimization import _evaluate

    kwargs, start, expected = GA_RECORDED[0]
    seen = []

    def evaluate(params):
        seen.append(dict(params))
        return _evaluate(_MA, kwargs["base_params"], data, params, "sharpe", 252, data.index[start])

    out = genetic_search(data=data, bars_per_year=252, evaluate=evaluate, **kwargs)
    assert out["start"] is None
    assert {k: out[k] for k in ("best", "history", "evaluations")} == \
        {k: expected[k] for k in ("best", "history", "evaluations")}
    keys = [tuple(p.values()) for p in seen]
    assert len(keys) == len(set(keys)) == out["evaluations"]             # one call per combination
    assert out["evaluations"] <= kwargs["population"] * (kwargs["generations"] + 1)


def test_genetic_search_evaluate_none_means_invalid_and_best_is_its_dict(data):
    calls = []

    def evaluate(params):
        calls.append(dict(params))
        if params["short_window"] >= params["long_window"]:
            return None                                                  # not valid: −∞
        return {"parameters": dict(params), "score": -abs(params["short_window"] - 9) - abs(params["long_window"] - 33),
                "extra": "data from evaluate"}

    out = genetic_search(_MA, data, {"short_window": (3, 60), "long_window": (20, 80)}, StrategyParams(),
                         population=12, generations=6, seed=5, evaluate=evaluate)
    valid = [c for c in calls if c["short_window"] < c["long_window"]]
    assert out["best"]["extra"] == "data from evaluate" and out["start"] is None
    assert out["best"]["score"] == max(-abs(c["short_window"] - 9) - abs(c["long_window"] - 33) for c in valid)
    assert out["history"] == sorted(out["history"]) and out["history"][-1] == out["best"]["score"]
    assert len(calls) == out["evaluations"] == len({tuple(c.values()) for c in calls})
    with pytest.raises(ValueError, match="No valid combination"):
        genetic_search(_MA, data, {"short_window": (3, 60), "long_window": (20, 80)}, StrategyParams(),
                       population=4, generations=1, evaluate=lambda p: None)


@pytest.mark.parametrize("seed", [0, 1, 2, 3])
@pytest.mark.parametrize("rule", ["constant", "ties"])
def test_genetic_search_tie_goes_to_the_first_evaluated_combination(data, seed, rule):
    # On a tie of the score the first evaluated combination wins: with a constant score the first
    # overall, with many ties the first evaluated among those with the maximum score.
    calls = []

    def score(params):
        return 1.0 if rule == "constant" else float(params["short_window"] % 3 == 0) + params["long_window"] // 25

    def evaluate(params):
        calls.append(dict(params))
        return {"parameters": dict(params), "score": score(params)}

    out = genetic_search(_MA, data, {"short_window": (3, 30), "long_window": (31, 120)}, StrategyParams(),
                         population=10, generations=5, seed=seed, evaluate=evaluate)
    first = next(c for c in calls if score(c) == out["best"]["score"])
    assert out["best"]["parameters"] == first
    if rule == "constant":
        assert first == calls[0]


# ----------------------------------------------- Vectorized SMA grid
@pytest.mark.parametrize("bpy", [252, None])
def test_vectorized_sma_grid_matches_loop(data, bpy):
    from strategy.optimization import sma_grid_vectorized

    shorts, longs = list(range(3, 31, 3)), list(range(10, 121, 10))
    base = StrategyParams(fee_bps=7, initial_capital=25_000)
    loop = grid_search(MovingAverageCrossover, data, {"short_window": shorts, "long_window": longs},
                       base_params=base, bars_per_year=bpy)
    vec = sma_grid_vectorized(data, shorts, longs, base_params=base, bars_per_year=bpy)
    key = lambda r: (r["parameters"]["short_window"], r["parameters"]["long_window"])  # noqa: E731
    assert sorted(map(key, loop)) == sorted(map(key, vec))
    by_loop = {key(r): r for r in loop}
    for r in vec:
        expected = by_loop[key(r)]
        assert r["score"] == pytest.approx(expected["score"], abs=1e-3)
        for k, v in expected["metrics"].items():
            assert r["metrics"][k] == pytest.approx(v, abs=0.011), (key(r), k)
    assert key(vec[0]) == key(loop[0])


def test_vectorized_sma_grid_objectives(data):
    from strategy.optimization import sma_grid_vectorized

    out = sma_grid_vectorized(data, [5, 10], [20, 40], base_params=StrategyParams(), objective="total_return",
                              bars_per_year=252)
    assert [r["score"] for r in out] == sorted((r["metrics"]["total_return_pct"] for r in out), reverse=True)
    with pytest.raises(ValueError):
        sma_grid_vectorized(data, [5], [20], base_params=StrategyParams(), objective="nope")
