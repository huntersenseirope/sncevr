"""Research studies: costs × slippage and walk-forward (QTS integration 4)."""

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from strategy.quant_model import MovingAverageCrossover, StrategyParams
from strategy.research import (
    _degradation,
    cost_sensitivity,
    holdout_validation,
    jesse_score,
    walk_forward,
    window_returns,
)
from utils.data_fetcher import generate_mock_ohlcv


@pytest.fixture
def data() -> pd.DataFrame:
    return generate_mock_ohlcv("RESEARCH", period="5y")


CANDIDATES = [{"short_window": 5, "long_window": 20}, {"short_window": 10, "long_window": 50},
              {"short_window": 20, "long_window": 100}]


# --------------------------------------------------------- Costs × slippage
def test_cost_sensitivity_rows_and_order(data):
    strat = MovingAverageCrossover(StrategyParams(fee_bps=5))
    out = cost_sensitivity(strat, data, fee_multipliers=(1, 2, 3), slippage_bps=(0, 5), bars_per_year=252)
    rows = out["rows"]
    assert len(rows) == 6
    assert {(r["fee_multiplier"], r["slippage_bps"]) for r in rows} == {(m, s) for m in (1, 2, 3) for s in (0, 5)}
    by = {(r["fee_multiplier"], r["slippage_bps"]): r for r in rows}
    # More costs, lower return with the same trades (the positions do not change).
    assert by[(1, 0)]["total_return_pct"] > by[(2, 0)]["total_return_pct"] > by[(3, 0)]["total_return_pct"]
    assert by[(1, 0)]["total_return_pct"] > by[(1, 5)]["total_return_pct"]
    assert len({r["num_trades"] for r in rows}) == 1
    # The base case coincides with the normal backtest.
    base = strat.backtest(data, bars_per_year=252).metrics
    assert by[(1, 0)]["total_return_pct"] == base["total_return_pct"]
    assert by[(1, 0)]["effective_cost_bps"] == 5 and by[(3, 5)]["effective_cost_bps"] == 20
    assert out["ranking"][0] == "fee×1 + 0 bps"


def test_cost_sensitivity_break_even_bracket():
    # Series with a small gain: at high costs the return changes sign.
    idx = pd.date_range("2024-01-01", periods=300, freq="B")
    close = pd.Series(100 + np.sin(np.arange(300) / 6) * 3 + np.arange(300) * 0.02, index=idx)
    df = pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "volume": 1.0})
    strat = MovingAverageCrossover(StrategyParams(short_window=3, long_window=8, fee_bps=5))
    out = cost_sensitivity(strat, df, fee_multipliers=(0, 1, 5, 20, 60), slippage_bps=(0,), bars_per_year=252)
    returns = [r["total_return_pct"] for r in sorted(out["rows"], key=lambda r: r["fee_multiplier"])]
    assert returns[0] > 0 > returns[-1]
    assert out["break_even_brackets"] == [{"slippage_bps": 0, "fee_multiplier_interval": [20, 60]}]


# -------------------------------------------------------------- Windows
def test_window_starts_flat_and_liquidates(data):
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=10))
    r = window_returns(strat, data, 300, 400)
    assert len(r.returns) == 100 and r.returns.index[0] == data.index[300]
    assert r.positions.iloc[0] == 0          # starts without a position
    assert r.turnover.iloc[-1] == r.positions.iloc[-1]  # liquidates on the last bar
    assert (r.turnover >= 0).all()


def test_window_uses_no_data_after_its_end(data):
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20))
    a = window_returns(strat, data, 300, 400).returns
    changed = data.copy()
    changed.iloc[400:, :] *= 3.0             # data after the window: they must not count
    b = window_returns(strat, changed, 300, 400).returns
    pd.testing.assert_series_equal(a, b)


# ---------------------------------------------------------- Walk-forward
def test_walk_forward_structure(data):
    out = walk_forward(MovingAverageCrossover, data, CANDIDATES, train_bars=400, test_bars=150,
                       holdout_bars=150, max_folds=3, base_params=StrategyParams(fee_bps=5), bars_per_year=252)
    assert len(out["folds"]) == 3
    holdout_start = pd.Timestamp(out["holdout"]["test_start"])
    for fold in out["folds"]:
        assert pd.Timestamp(fold["training_end"]) < pd.Timestamp(fold["test_start"])
        assert pd.Timestamp(fold["test_end"]) < holdout_start   # the final never enters the folds
        assert fold["chosen"] in [c for c in CANDIDATES]
        assert fold["chosen"] == max(fold["training"], key=lambda t: t["score"])["parameters"]
    assert pd.Timestamp(out["holdout"]["training_end"]) < holdout_start
    assert out["oos"]["bars"] == 3 * 150
    assert out["mode"] == "locked"


def test_walk_forward_selection_ignores_test_data(data):
    kwargs = dict(train_bars=400, test_bars=150, holdout_bars=0, max_folds=1,
                  base_params=StrategyParams(fee_bps=5), bars_per_year=252)
    a = walk_forward(MovingAverageCrossover, data, CANDIDATES, **kwargs)
    changed = data.copy()
    changed.iloc[400:, :] = changed.iloc[400:, :].values[::-1]  # different test
    b = walk_forward(MovingAverageCrossover, changed, CANDIDATES, **kwargs)
    assert a["folds"][0]["chosen"] == b["folds"][0]["chosen"]
    assert a["folds"][0]["training"] == b["folds"][0]["training"]
    assert a["folds"][0]["test"] != b["folds"][0]["test"]


def test_walk_forward_rejects_short_data(data):
    with pytest.raises(ValueError):
        walk_forward(MovingAverageCrossover, data.head(300), CANDIDATES, train_bars=200, test_bars=100,
                     holdout_bars=50, base_params=StrategyParams())


def test_walk_forward_expanding_training(data):
    out = walk_forward(MovingAverageCrossover, data, CANDIDATES[:2], train_bars=300, test_bars=200,
                       holdout_bars=0, max_folds=2, training="expanding",
                       base_params=StrategyParams(), bars_per_year=252)
    assert out["folds"][1]["training_start"] == data.index[0].strftime("%Y-%m-%d")


@pytest.mark.parametrize("training", ["rolling", "expanding"])
def test_walk_forward_training_starts_after_longest_warmup(data, training):
    from strategy.research import _window_metrics

    # Longer warm-up: SMA 100 → bar 99. Every fold evaluates the candidates from max(start, 99).
    out = walk_forward(MovingAverageCrossover, data, CANDIDATES, train_bars=300, test_bars=150, holdout_bars=150,
                       max_folds=3, objective="sharpe", training=training,
                       base_params=StrategyParams(fee_bps=5), bars_per_year=252)
    for fold, boundary in zip(out["folds"] + [out["holdout"]], (300, 450, 600, len(data) - 150)):
        start = 0 if training == "expanding" else boundary - 300
        first = max(start, 99)
        assert fold["training_start"] == data.index[start].strftime("%Y-%m-%d")
        assert fold["training_evaluated_from"] == data.index[first].strftime("%Y-%m-%d")
        for row in fold["training"]:
            strat = MovingAverageCrossover(StrategyParams(fee_bps=5, **row["parameters"]))
            m, _ = _window_metrics(strat, data, first, boundary, 252)
            assert row["score"] == m["sharpe_ratio"]       # all on the same stretch, after the warm-up
    # The first «rolling» fold starts from bar 0 but is evaluated from 99; the third starts from 300.
    assert out["folds"][0]["training_evaluated_from"] == data.index[99].strftime("%Y-%m-%d")
    if training == "rolling":
        assert out["folds"][2]["training_evaluated_from"] == out["folds"][2]["training_start"]


def test_walk_forward_short_training_after_warmup_is_a_clear_error(data):
    # SMA 150: warm-up of 149 bars, the first training has 150 → 1 bar left to evaluate.
    with pytest.raises(ValueError, match=r"long_window.: 150.*warm-up of 149 bars, 1 left to evaluate"):
        walk_forward(MovingAverageCrossover, data, [{"short_window": 10, "long_window": 150}], train_bars=150,
                     test_bars=100, max_folds=2, base_params=StrategyParams())
    # With 2 evaluable bars it can be done (the warm-up is decided by the slowest candidate).
    out = walk_forward(MovingAverageCrossover, data, [{"short_window": 10, "long_window": 149}], train_bars=150,
                       test_bars=100, max_folds=1, base_params=StrategyParams())
    assert out["folds"][0]["training_evaluated_from"] == data.index[148].strftime("%Y-%m-%d")


def test_walk_forward_altered_test_bars_do_not_change_earlier_choices(data):
    kwargs = dict(train_bars=300, test_bars=150, holdout_bars=150, max_folds=4, objective="sharpe",
                  base_params=StrategyParams(fee_bps=5), bars_per_year=252)
    a = walk_forward(MovingAverageCrossover, data, CANDIDATES, **kwargs)
    changed = data.copy()
    changed.iloc[600:, :] = changed.iloc[600:, :].to_numpy()[::-1] * 0.6    # from the third fold's test onwards
    b = walk_forward(MovingAverageCrossover, changed, CANDIDATES, **kwargs)
    for i in (0, 1, 2):                      # the folds with training before bar 600: same choices and scores
        assert a["folds"][i]["chosen"] == b["folds"][i]["chosen"]
        assert a["folds"][i]["training"] == b["folds"][i]["training"]
    assert a["folds"][2]["test"] != b["folds"][2]["test"]


# ----------------------------------------------------------------- API
def test_costs_endpoint():
    import main

    with TestClient(main.app) as client:
        r = client.get("/api/backtest/costs", params={"symbol": "SPY", "short_window": 10, "long_window": 30,
                                                      "period": "2y"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert len(body["rows"]) == 6
        assert body["rows"][0]["bars_per_year"] == 252


def test_window_trade_prices_use_execution_bar_open(data):
    from strategy.research import _window_trades

    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20))
    w = window_returns(strat, data, 300, 400)
    trades = _window_trades(w)
    change = w.positions.diff().fillna(w.positions)
    first = change[change != 0].index[0]
    # The position changes on the bar after the signal: the order executes at its open.
    assert trades.loc[first, "price"] == data.loc[first, "open"]
    if w.positions.iloc[-1] > 0:
        assert trades.iloc[-1]["side"] == "SELL" and trades.iloc[-1]["price"] == w.close.iloc[-1]
    # With execution="close" the price goes back to the close of the signal bar (the one before).
    w_close = window_returns(MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, execution="close")),
                             data, 300, 400)
    i = w_close.close.index.get_loc(first)
    assert _window_trades(w_close).loc[first, "price"] == w_close.close.iloc[i - 1]


def test_walk_forward_oos_has_buy_and_hold(data):
    out = walk_forward(MovingAverageCrossover, data, CANDIDATES[:2], train_bars=400, test_bars=150,
                       max_folds=2, base_params=StrategyParams(), bars_per_year=252)
    # Buy & Hold of every window as in the backtest: it buys at the open of the second bar of the
    # window, pays the entry commission (5 bps) and does not sell.
    expected = 1.0
    for a, b in ((400, 550), (550, 700)):
        expected *= data["close"].iloc[b - 1] / data["open"].iloc[a + 1] * (1 - 5 / 10_000)
    assert out["oos"]["buy_and_hold_return_pct"] == pytest.approx((expected - 1) * 100, abs=0.01)


@pytest.mark.parametrize(("execution", "entry"), [("next_open", 13.0), ("close", 12.0)])
def test_window_buy_and_hold_by_hand(execution, entry):
    from strategy.research import _window_metrics
    from tests.conftest import CLOSE, OPEN, SIGNAL, FixedSignal

    # open  [10, 10, 10, 11, 13, 12, 9, 9.5], close [10, 10, 11, 12, 12.5, 10, 9, 10]; window = bars 3..7.
    idx = pd.date_range("2024-01-01", periods=8, freq="D")
    df = pd.DataFrame({"open": np.asarray(OPEN, dtype=float), "close": np.asarray(CLOSE, dtype=float), "sig": SIGNAL},
                      index=idx)
    c, s = 10 / 10_000, 20 / 10_000
    strat = FixedSignal(StrategyParams(short_window=1, long_window=2, fee_bps=10, slippage_bps=20, execution=execution))
    w = window_returns(strat, df, 3, 8)
    # Buy & Hold buys on the window's second bar (bar 4): at the open (13) with next_open,
    # at the close of bar 3 (12) with close; price plus slippage, entry commission, no sell.
    expected = 10.0 / (entry * (1 + s)) * (1 - c)
    assert w.asset_returns.iloc[0] == 0.0
    assert (1 + w.asset_returns).prod() == pytest.approx(expected)
    assert w.asset_returns.iloc[1] == pytest.approx(12.5 / (entry * (1 + s)) * (1 - c) - 1)
    assert w.asset_returns.iloc[2] == pytest.approx(10 / 12.5 - 1)
    m, _ = _window_metrics(strat, df, 3, 8, 252)
    assert m["buy_and_hold_return_pct"] == pytest.approx((expected - 1) * 100, abs=0.006)


# ------------------------------------------------- Out-of-sample validation
def test_jesse_score_formula():
    m = {"round_trips": 6, "sharpe_ratio": 1.0, "sortino_ratio": 3.0, "calmar_ratio": 2.0}
    trades_factor = np.log10(6) / np.log10(30)
    assert jesse_score(m, optimal_trades=30) == pytest.approx(trades_factor * (1.0 + 0.5) / 5.5)
    assert jesse_score(m, 30, "sortino") == pytest.approx(trades_factor * 3.5 / 15.5)
    assert jesse_score(m, 30, "calmar") == pytest.approx(trades_factor * 2.5 / 30.5)
    # Beyond the optimal trades the factor stays 1; the normalized ratio is not cut.
    assert jesse_score({**m, "round_trips": 100, "sharpe_ratio": 6.0}, 30) == pytest.approx(6.5 / 5.5)


@pytest.mark.parametrize("metrics", [
    {"round_trips": 5, "sharpe_ratio": 2.0},           # 5 trades or fewer: not usable
    {"round_trips": 40, "sharpe_ratio": -0.1},         # negative ratio
    {"round_trips": 40, "sharpe_ratio": None},
    {"round_trips": 40, "sharpe_ratio": float("nan")},
    {"round_trips": 40, "sharpe_ratio": 0.0},          # the Sharpe is rounded: 0 and −0.0 are not positive
    {"round_trips": 40, "sharpe_ratio": -0.0},
    {"round_trips": 40, "sharpe_ratio": float("inf")},
])
def test_jesse_score_unusable_is_floor(metrics):
    assert jesse_score(metrics, optimal_trades=30) == 0.0001


def test_jesse_score_rejects_bad_arguments():
    with pytest.raises(ValueError):
        jesse_score({"round_trips": 10, "sharpe_ratio": 1.0}, optimal_trades=1)
    with pytest.raises(ValueError):
        jesse_score({"round_trips": 10, "sharpe_ratio": 1.0}, optimal_trades=30, ratio="omega")


@pytest.mark.parametrize(("train", "test", "degraded", "reason"), [
    (2.0, 1.1, False, None),
    (2.0, 0.9, True, "below_threshold"),
    (1.0, -0.1, True, "sign_change"),
    (1.0, 0.0, True, "sign_change"),
    # Non-positive training: the choice is already weak, whatever the test (no unstable rules).
    (-1.0, -2.0, True, "training_not_positive"),
    (-1.0, -0.9, True, "training_not_positive"),
    (-0.001, -0.002, True, "training_not_positive"),
    (-0.002, -0.001, True, "training_not_positive"),
    (0.0, 0.5, True, "training_not_positive"),
    (None, 0.5, True, "training_not_positive"),
    (1.0, float("nan"), True, "test_not_available"),
    (1.0, None, True, "test_not_available"),
])
def test_degradation_rule(train, test, degraded, reason):
    assert _degradation(train, test, 0.5) == (degraded, reason)


@pytest.mark.parametrize("objective", ["jesse", "sharpe", "total_return"])
def test_holdout_validation_structure(data, objective):
    out = holdout_validation(MovingAverageCrossover, data, CANDIDATES, train_frac=0.7, objective=objective,
                             base_params=StrategyParams(fee_bps=5), bars_per_year=252)
    split = round(len(data) * 0.7)
    assert out["split"]["train_bars"] == split and out["split"]["test_bars"] == len(data) - split
    assert out["split"]["train_end"] == data.index[split - 1].strftime("%Y-%m-%d")
    assert out["split"]["test_start"] == data.index[split].strftime("%Y-%m-%d")
    scores = [c["score"] for c in out["candidates"]]
    assert out["chosen_index"] == scores.index(max(scores))
    assert out["chosen"] == CANDIDATES[out["chosen_index"]]
    assert out["training"] == out["candidates"][out["chosen_index"]]["training"]
    for key in ("sharpe_ratio", "total_return_pct", "round_trips", "buy_and_hold_return_pct"):
        assert key in out["test"] and key in out["training"]
    assert out["degraded"] == _degradation(out["training"]["sharpe_ratio"], out["test"]["sharpe_ratio"], 0.5)[0]


def test_holdout_test_bars_do_not_change_choice_or_training(data):
    kwargs = {"train_frac": 0.7, "objective": "jesse", "base_params": StrategyParams(fee_bps=5), "bars_per_year": 252}
    a = holdout_validation(MovingAverageCrossover, data, CANDIDATES, **kwargs)
    changed = data.copy()
    split = a["split"]["train_bars"]
    changed.iloc[split:, :] = changed.iloc[split:, :].to_numpy()[::-1] * 0.7    # only the test changes
    b = holdout_validation(MovingAverageCrossover, changed, CANDIDATES, **kwargs)
    assert a["chosen"] == b["chosen"] and a["candidates"] == b["candidates"]
    assert a["test"] != b["test"]


def test_holdout_tie_goes_to_first_candidate(data):
    same = [{"short_window": 5, "long_window": 20}, {"short_window": 5, "long_window": 20}]   # Sharpe > 0
    out = holdout_validation(MovingAverageCrossover, data, same, objective="sharpe", base_params=StrategyParams(),
                             bars_per_year=252)
    assert out["candidates"][0]["score"] == out["candidates"][1]["score"]
    assert out["chosen_index"] == 0
    assert out["usable"] and out["chosen_reason"] == "tie_first_by_order"
    # Tied but not usable (Sharpe < 0): the first by order wins, and the result says so.
    weak = [{"short_window": 10, "long_window": 50}, {"short_window": 10, "long_window": 50}]
    out = holdout_validation(MovingAverageCrossover, data, weak, objective="sharpe", base_params=StrategyParams(),
                             bars_per_year=252)
    assert out["candidates"][0]["score"] < 0
    assert out["usable"] is False and out["chosen_index"] == 0 and out["chosen_reason"] == "first_by_order"


def test_holdout_best_score_reason(data):
    out = holdout_validation(MovingAverageCrossover, data, CANDIDATES, base_params=StrategyParams(fee_bps=5),
                             bars_per_year=252)
    assert out["usable"] and out["usable_candidates"] >= 1
    assert out["chosen_reason"] == "best_score"


def test_holdout_without_usable_candidate_says_so():
    # 2 years and slow averages: in the training (353 bars) 2 trades or fewer, Jesse's score at the minimum.
    data = generate_mock_ohlcv("SPY", period="2y")
    slow = [{"short_window": 20, "long_window": 100}, {"short_window": 50, "long_window": 200}]
    out = holdout_validation(MovingAverageCrossover, data, slow, base_params=StrategyParams(), bars_per_year=252)
    assert {c["score"] for c in out["candidates"]} == {0.0001}
    assert out["usable"] is False and out["usable_candidates"] == 0
    assert out["chosen_index"] == 0 and out["chosen_reason"] == "first_by_order"


def test_holdout_short_training_error_names_training_and_candidate(data):
    with pytest.raises(ValueError, match=r"candidate.*long_window.: 300.*training \(200 bars"):
        holdout_validation(MovingAverageCrossover, data.head(400), [{"short_window": 10, "long_window": 300}],
                           train_frac=0.5, base_params=StrategyParams())


def test_holdout_rejects_bad_arguments(data):
    for kwargs in ({"train_frac": 0.0}, {"train_frac": 1.0}, {"objective": "calmar"},
                   {"degrade_threshold": -0.1}, {"degrade_threshold": 1.5}):
        with pytest.raises(ValueError):
            holdout_validation(MovingAverageCrossover, data, CANDIDATES, base_params=StrategyParams(), **kwargs)
    with pytest.raises(ValueError):
        holdout_validation(MovingAverageCrossover, data, [], base_params=StrategyParams())
    with pytest.raises(ValueError):
        holdout_validation(MovingAverageCrossover, data, [{"short_window": 60, "long_window": 50}])


# ------------------------- Usable candidates per objective and training after the warm-up
SLOW = [{"short_window": 10, "long_window": 50}, {"short_window": 20, "long_window": 100}]


@pytest.mark.parametrize("objective", ["sharpe", "total_return"])
def test_holdout_usable_follows_objective_when_all_negative(data, objective):
    # On the 5-year RESEARCH data both candidates lose on the training: none is usable,
    # even if one of the two still has the better score.
    out = holdout_validation(MovingAverageCrossover, data, SLOW, objective=objective,
                             base_params=StrategyParams(fee_bps=5), bars_per_year=252)
    assert all(c["training"]["sharpe_ratio"] < 0 and c["training"]["total_return_pct"] < 0
               for c in out["candidates"])
    assert [c["usable"] for c in out["candidates"]] == [False, False]
    assert out["usable"] is False and out["usable_candidates"] == 0
    assert out["chosen_reason"] == "best_score"           # single choice, but not to be used


@pytest.mark.parametrize("objective", ["jesse", "sharpe", "total_return"])
def test_holdout_usable_rule_per_candidate(data, objective):
    out = holdout_validation(MovingAverageCrossover, data, CANDIDATES, objective=objective,
                             base_params=StrategyParams(fee_bps=5), bars_per_year=252)
    for c in out["candidates"]:
        t = c["training"]
        expected = {"jesse": c["score"] > 0.0001,
                    "sharpe": t["sharpe_ratio"] > 0,
                    "total_return": t["total_return_pct"] > 0 and t["round_trips"] >= 1}[objective]
        assert c["usable"] is expected
    assert out["usable_candidates"] == sum(c["usable"] for c in out["candidates"])
    assert out["usable"] is out["candidates"][out["chosen_index"]]["usable"]


def test_holdout_training_starts_after_longest_warmup(data):
    from strategy.research import _window_metrics

    kwargs = {"objective": "sharpe", "base_params": StrategyParams(fee_bps=5), "bars_per_year": 252}
    out = holdout_validation(MovingAverageCrossover, data, CANDIDATES, **kwargs)
    split, start = out["split"]["train_bars"], 99            # longer warm-up: SMA 100
    assert out["split"]["training_evaluated_from"] == data.index[start].strftime("%Y-%m-%d")
    assert out["split"]["training_evaluated_bars"] == split - start
    for c in out["candidates"]:
        # All on the same stretch, also the SMA 20 that would be ready from bar 19.
        assert c["training"]["bars"] == split - start
        strat = MovingAverageCrossover(StrategyParams(fee_bps=5, **c["parameters"]))
        m, _ = _window_metrics(strat, data, start, split, 252)
        assert c["score"] == m["sharpe_ratio"]
    # The out-of-sample test does not change: same window and same frozen parameters.
    chosen = MovingAverageCrossover(StrategyParams(fee_bps=5, **out["chosen"]))
    test_m, _ = _window_metrics(chosen, data, split, len(data), 252)
    assert out["test"]["sharpe_ratio"] == test_m["sharpe_ratio"]
    assert out["test"]["bars"] == len(data) - split


def test_holdout_warmup_changes_only_training_not_test(data):
    # With a single candidate the out-of-sample test is the same when adding a slower candidate.
    base = {"objective": "sharpe", "base_params": StrategyParams(fee_bps=5), "bars_per_year": 252}
    alone = holdout_validation(MovingAverageCrossover, data, [CANDIDATES[0]], **base)
    both = holdout_validation(MovingAverageCrossover, data, [CANDIDATES[0], {"short_window": 50, "long_window": 200}],
                              **base)
    assert alone["split"]["training_evaluated_from"] != both["split"]["training_evaluated_from"]
    if both["chosen_index"] == 0:
        assert both["test"] == alone["test"]


# ------------------------------- Genetic search inside holdout_validation
SPACE = {"short_window": (5, 50), "long_window": (60, 200)}
GA = {"method": "genetic", "space": SPACE, "seed": 11, "population": 8, "generations": 4,
      "base_params": StrategyParams(fee_bps=5), "bars_per_year": 252}


def _ga(data, candidates=None, **kwargs):
    return holdout_validation(MovingAverageCrossover, data, candidates, **{**GA, **kwargs})


def test_holdout_grid_says_its_method():
    data = generate_mock_ohlcv("RESEARCH", period="5y")
    out = holdout_validation(MovingAverageCrossover, data, CANDIDATES, base_params=StrategyParams(), bars_per_year=252)
    assert out["method"] == "grid" and out["genetic"] is None
    assert out == {**holdout_validation(MovingAverageCrossover, data, CANDIDATES, base_params=StrategyParams(),
                                        bars_per_year=252, method="grid", seed=99, population=4, shown=1)}


def test_holdout_genetic_test_bars_do_not_change_the_search(data):
    a = _ga(data)
    changed = data.copy()
    split = a["split"]["train_bars"]
    changed.iloc[split:, :] = changed.iloc[split:, :].to_numpy()[::-1] * 0.7    # only the test changes
    b = _ga(changed)
    assert a["chosen"] == b["chosen"] and a["candidates"] == b["candidates"]
    for key in ("history", "evaluations", "valid"):
        assert a["genetic"][key] == b["genetic"][key]
    assert a["test"] != b["test"]


def test_holdout_genetic_never_reads_past_the_split_before_the_test(data, monkeypatch):
    lengths = []
    original = MovingAverageCrossover.generate_signals

    def spy(self, frame):
        lengths.append(len(frame))
        return original(self, frame)

    monkeypatch.setattr(MovingAverageCrossover, "generate_signals", spy)
    out = _ga(data)
    split = out["split"]["train_bars"]
    assert len(lengths) == out["genetic"]["valid"] + 1                  # one per valid combination, then the test
    assert all(n <= split for n in lengths[:-1]) and lengths[-1] == len(data)


def test_holdout_genetic_scores_are_jesse_on_the_training_only(data):
    from strategy.research import _HOLDOUT_KEYS, _window_metrics

    out = _ga(data, shown=1000)
    split, warmup = out["split"]["train_bars"], 199                    # warm-up from the long 200
    assert out["objective"] == "jesse"
    assert out["split"]["training_evaluated_from"] == data.index[warmup].strftime("%Y-%m-%d")
    assert len(out["candidates"]) == out["genetic"]["valid"] == out["genetic"]["shown"]
    for row in out["candidates"]:
        assert row["training"]["bars"] == split - warmup
        m, _ = _window_metrics(MovingAverageCrossover(StrategyParams(fee_bps=5, **row["parameters"])),
                               data, warmup, split, 252)
        assert row["score"] == jesse_score(m) and row["training"] == {k: m.get(k) for k in _HOLDOUT_KEYS}
        assert row["usable"] is (row["score"] > 0.0001)
        lo_hi = [SPACE["short_window"], SPACE["long_window"]]
        assert all(lo <= v <= hi and type(v) is int for v, (lo, hi) in zip(row["parameters"].values(), lo_hi))
        assert list(row["parameters"]) == ["short_window", "long_window"]


def test_holdout_genetic_test_uses_frozen_parameters_and_buy_and_hold(data):
    from strategy.research import _HOLDOUT_KEYS, _window_metrics

    out = _ga(data)
    split = out["split"]["train_bars"]
    chosen = MovingAverageCrossover(StrategyParams(fee_bps=5, **out["chosen"]))
    m, _ = _window_metrics(chosen, data, split, len(data), 252)
    assert out["test"] == {k: m.get(k) for k in _HOLDOUT_KEYS}
    assert out["test"]["buy_and_hold_return_pct"] == m["buy_and_hold_return_pct"] is not None
    assert out["test"]["bars"] == len(data) - split
    assert out["degraded"] == _degradation(out["training"]["sharpe_ratio"], out["test"]["sharpe_ratio"], 0.5)[0]


def test_holdout_genetic_rows_choice_first_then_by_score(data):
    full = _ga(data, shown=1000)
    rows = full["candidates"]
    assert full["chosen_index"] == 0 and rows[0]["parameters"] == full["chosen"]
    assert full["training"] == rows[0]["training"]
    assert rows[0]["score"] == max(r["score"] for r in rows)
    assert [r["score"] for r in rows[1:]] == sorted((r["score"] for r in rows[1:]), reverse=True)
    assert len({tuple(r["parameters"].values()) for r in rows}) == len(rows)
    g = full["genetic"]
    assert g["history"] == sorted(g["history"]) and g["history"][-1] == rows[0]["score"]
    assert g["valid"] <= g["evaluations"] <= 8 * (4 + 1)
    assert full["usable_candidates"] == sum(r["usable"] for r in rows)
    assert full["usable"] is rows[0]["usable"]
    ties = sum(r["score"] == rows[0]["score"] for r in rows)
    assert full["chosen_reason"] == ("best_score" if ties == 1 else
                                     "tie_first_by_order" if rows[0]["usable"] else "first_by_order")
    # With a smaller `shown` the rows are the first ones, the counts stay on all the valid ones.
    few = _ga(data, shown=3)
    assert few["candidates"] == rows[:3] and few["genetic"]["shown"] == 3
    for key in ("usable_candidates", "chosen_reason", "chosen", "test"):
        assert few[key] == full[key]
    assert {k: v for k, v in few["genetic"].items() if k != "shown"} == \
        {k: v for k, v in g.items() if k != "shown"}


def test_holdout_genetic_block_and_reproducibility(data):
    import json

    a, b, c = _ga(data), _ga(data), _ga(data, seed=12)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    assert a["candidates"] != c["candidates"]
    g = a["genetic"]
    assert {k: g[k] for k in ("seed", "population", "generations", "elite", "tournament", "mutation_rate")} == \
        {"seed": 11, "population": 8, "generations": 4, "elite": 2, "tournament": 3, "mutation_rate": 0.2}
    assert g["space"] == {"short_window": [5, 50], "long_window": [60, 200]}
    assert len(g["history"]) == 4 and g["evaluations"] <= 8 * 5
    assert a["method"] == "genetic" and a["base_params"]["fee_bps"] == 5


def test_holdout_genetic_fees_are_applied(data):
    free = _ga(data, base_params=StrategyParams(fee_bps=0), shown=1000)
    dear = _ga(data, base_params=StrategyParams(fee_bps=50), shown=1000)
    by_free = {tuple(r["parameters"].values()): r["training"] for r in free["candidates"]}
    common = [(by_free[k], r["training"]) for r in dear["candidates"]
              if (k := tuple(r["parameters"].values())) in by_free]
    assert common                                       # same seed: the first population coincides
    for t0, t50 in common:
        if t0["num_trades"]:
            assert t50["total_return_pct"] < t0["total_return_pct"]
    assert free["base_params"]["fee_bps"] == 0 and dear["base_params"]["fee_bps"] == 50


def test_holdout_genetic_rejects_bad_arguments(data):
    with pytest.raises(ValueError, match="method"):
        holdout_validation(MovingAverageCrossover, data, CANDIDATES, method="random")
    with pytest.raises(ValueError, match="space"):
        _ga(data, space=None)
    with pytest.raises(ValueError, match="candidat"):
        _ga(data, CANDIDATES)
    with pytest.raises(ValueError) as exc:
        _ga(data, space={"short_window": (100, 120), "long_window": (60, 100)})
    assert str(exc.value) == ("No combination: with method=genetic the minimum short < maximum long is required "
                              "(short_windows and long_windows).")
    with pytest.raises(ValueError, match=r"^The corner of the space .*'long_window': 300.*training \(200 bars"):
        _ga(data.head(400), space={"short_window": (5, 10), "long_window": (50, 300)}, train_frac=0.5)
    with pytest.raises(ValueError, match="unknown parameters"):
        _ga(data, space={"short_windw": (5, 10), "long_window": (50, 100)})
    with pytest.raises(ValueError, match="shown"):
        _ga(data, shown=0)
    assert _ga(data, [])["method"] == "genetic"                         # empty list allowed
    one = _ga(data, space={"short_window": (60, 70), "long_window": (60, 70)})   # a single valid corner (60, 70)
    assert one["split"]["training_evaluated_from"] == data.index[69].strftime("%Y-%m-%d")


# ------------------------- Space valid only in part (revision)
SKEWED = {"short_window": (5, 400), "long_window": (6, 7)}               # almost all short >= long


def test_holdout_genetic_history_is_null_until_the_first_valid_generation(data):
    # Seed 0: in the first 3 generations no valid combination. `history` has no −∞ (it is not JSON):
    # null until the first generation with a valid one, then the best score, which does not fall.
    out = _ga(data, space=SKEWED, seed=0)
    h = out["genetic"]["history"]
    assert len(h) == GA["generations"]
    assert h[:3] == [None, None, None] and h[3] == out["candidates"][0]["score"] == 0.0001
    first = next(i for i, v in enumerate(h) if v is not None)
    assert all(v is not None and np.isfinite(v) for v in h[first:]) and h[first:] == sorted(h[first:])


def test_holdout_genetic_without_any_valid_combination_says_which_lists(data):
    from strategy.research import NO_GENETIC_VALID

    with pytest.raises(ValueError) as exc:
        _ga(data, space=SKEWED, seed=1)                                 # no short < long in 40 trials
    assert str(exc.value) == NO_GENETIC_VALID
    assert "short_windows" in NO_GENETIC_VALID and "long_windows" in NO_GENETIC_VALID


def test_holdout_genetic_passes_the_reported_constants_to_the_search(data, monkeypatch):
    # elite, tournament and mutation_rate of the `genetic` block are those really passed to the search,
    # not the defaults of genetic_search (which might change).
    from strategy import optimization

    real, seen = optimization.genetic_search, {}

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(optimization, "genetic_search", spy)
    g = _ga(data)["genetic"]
    for key in ("elite", "tournament", "mutation_rate", "population", "generations", "seed"):
        assert seen[key] == g[key], key


@pytest.mark.parametrize(("value", "reason"), [(0.5, "tie_first_by_order"), (0.0001, "first_by_order")])
def test_holdout_genetic_tie_goes_to_the_first_evaluated_combination(data, monkeypatch, value, reason):
    # Equal score for all: the first combination evaluated wins, the others follow in the order of
    # evaluation; chosen_reason says the tie (usable with 0.5, at Jesse's minimum with 0.0001).
    import strategy.research as research
    from strategy import optimization

    real, order = optimization.genetic_search, []

    def spy(*args, evaluate, **kwargs):
        def recording(params):
            row = evaluate(params)
            if row is not None:
                order.append(row["parameters"])
            return row
        return real(*args, evaluate=recording, **kwargs)

    monkeypatch.setattr(optimization, "genetic_search", spy)
    monkeypatch.setattr(research, "jesse_score", lambda *args, **kwargs: value)
    out = _ga(data, shown=1000)
    assert out["chosen"] == order[0] and out["chosen_index"] == 0
    assert [r["parameters"] for r in out["candidates"]] == order
    assert out["chosen_reason"] == reason


def test_holdout_genetic_search_receives_only_the_training(data, monkeypatch):
    # The search receives only the training bars: with `evaluate` the data serve only for the column
    # checks, so without this test passing all the data would not show.
    from strategy import optimization

    real, frames = optimization.genetic_search, []

    def spy(strategy_cls, frame, *args, **kwargs):
        frames.append(frame)
        return real(strategy_cls, frame, *args, **kwargs)

    monkeypatch.setattr(optimization, "genetic_search", spy)
    out = _ga(data)
    split = out["split"]["train_bars"]
    assert len(frames) == 1 and len(frames[0]) == split
    assert frames[0].index.equals(data.index[:split])


def test_holdout_genetic_type_error_in_parameters_means_invalid(data, monkeypatch):
    # A combination that the parameters refuse with TypeError (not only ValueError) is invalid, as
    # in the corners of the space: no study error, no row for it.
    import strategy.research as research

    real = research.replace

    def picky(obj, **changes):
        if changes.get("short_window", 0) % 2 == 1:                     # odd short windows
            raise TypeError("short_window rejected")
        return real(obj, **changes)

    monkeypatch.setattr(research, "replace", picky)
    out = _ga(data, shown=1000)
    assert out["candidates"] and all(r["parameters"]["short_window"] % 2 == 0 for r in out["candidates"])
    assert out["genetic"]["evaluations"] > out["genetic"]["valid"]


# ================================================== Minimum closed trades
def _synthetic() -> pd.DataFrame:
    """Up, down, up with a 9-bar ripple: (2,60) makes few trades and returns more than (2,4)."""
    t = np.arange(600)
    trend = np.concatenate([np.linspace(0, np.log(2), 200), np.log(2) + np.linspace(0, np.log(0.6), 100),
                            np.log(2) + np.log(0.6) + np.linspace(0, np.log(2), 300)])
    close = 100 * np.exp(trend) * (1 + 0.02 * np.sin(2 * np.pi * t / 9))
    open_ = np.concatenate([[close[0]], close[:-1]])
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) * 1.001,
                         "low": np.minimum(open_, close) * 0.999, "close": close, "volume": 1e6},
                        index=pd.bdate_range("2020-01-01", periods=600))


FEW, MANY = {"short_window": 2, "long_window": 60}, {"short_window": 2, "long_window": 4}
SYN_CANDIDATES = [MANY, FEW]
SYN_WF = dict(train_bars=250, test_bars=100, max_folds=2, objective="total_return", base_params=StrategyParams())


def test_88_4_walk_forward_rows_have_round_trips_and_sample_warning():
    out = walk_forward(MovingAverageCrossover, _synthetic(), SYN_CANDIDATES, **SYN_WF)
    for fold in out["folds"]:
        for row in fold["training"]:
            assert row["sample_warning"] is (row["metrics"]["round_trips"] < 30)
            assert "excluded" not in row
        assert "min_round_trips" not in out


def test_88_4_walk_forward_chooses_only_among_combinations_with_enough_trades():
    data = _synthetic()
    free = walk_forward(MovingAverageCrossover, data, SYN_CANDIDATES, **SYN_WF)
    assert [f["chosen"] for f in free["folds"]] == [FEW, FEW]
    out = walk_forward(MovingAverageCrossover, data, SYN_CANDIDATES, min_round_trips=10, **SYN_WF)
    assert [f["chosen"] for f in out["folds"]] == [MANY, MANY]
    for fold in out["folds"]:
        by = {tuple(r["parameters"].values()): r for r in fold["training"]}
        few, many = by[(2, 60)], by[(2, 4)]
        assert few["excluded"] is True and few["excluded_reason"] == f"excluded: {few['metrics']['round_trips']} closed trades"
        assert many["excluded"] is False and "excluded_reason" not in many
        assert few["score"] > many["score"]                              # the score does not change
        assert len(fold["training"]) == 2                                # the excluded row stays in the list


def test_88_4_walk_forward_zero_is_identical_to_no_option():
    data = _synthetic()
    assert walk_forward(MovingAverageCrossover, data, SYN_CANDIDATES, min_round_trips=0, **SYN_WF) == \
        walk_forward(MovingAverageCrossover, data, SYN_CANDIDATES, **SYN_WF)


def test_88_4_walk_forward_stops_when_a_fold_has_no_combination_with_enough_trades():
    from strategy.optimization import NotEnoughTrades

    with pytest.raises(NotEnoughTrades) as exc:
        walk_forward(MovingAverageCrossover, _synthetic(), SYN_CANDIDATES, min_round_trips=200, **SYN_WF)
    assert str(exc.value) == "No combination has at least 200 closed trades in the training"


def test_88_4_walk_forward_choice_with_threshold_ignores_test_bars():
    data = _synthetic()
    kw = dict(train_bars=250, test_bars=100, max_folds=3, objective="total_return", base_params=StrategyParams(),
              min_round_trips=10)
    a = walk_forward(MovingAverageCrossover, data, SYN_CANDIDATES, **kw)
    changed = data.copy()
    changed.iloc[250:, :] = changed.iloc[250:, :].to_numpy()[::-1] * 0.6      # from the first fold's test onwards
    b = walk_forward(MovingAverageCrossover, changed, SYN_CANDIDATES, **kw)
    assert a["folds"][0]["chosen"] == b["folds"][0]["chosen"]
    assert a["folds"][0]["training"] == b["folds"][0]["training"]
    assert a["folds"][0]["test"] != b["folds"][0]["test"]


def test_88_4_walk_forward_rejects_a_bad_threshold():
    for bad in (-1, 501, 2.5, "x"):
        with pytest.raises(ValueError, match="min_round_trips must be an integer between 0 and 500"):
            walk_forward(MovingAverageCrossover, _synthetic(), SYN_CANDIDATES, min_round_trips=bad, **SYN_WF)


def test_88_5_walk_forward_golden_default_choices_are_unchanged(data):
    cands = [{"short_window": s, "long_window": lg} for s in (5, 10, 20) for lg in (30, 60, 100)]
    out = walk_forward(MovingAverageCrossover, data, cands, 400, 150, holdout_bars=100, max_folds=3,
                       base_params=StrategyParams(fee_bps=5))
    assert [f["chosen"] for f in out["folds"]] == [{"short_window": 5, "long_window": 30},
                                                   {"short_window": 5, "long_window": 60},
                                                   {"short_window": 5, "long_window": 60}]
    assert [r["score"] for r in out["folds"][0]["training"]] == [0.051, -0.315, -1.255, -0.505, -1.165, -1.215,
                                                                 -0.629, -0.696, -0.629]
    assert [f["test"]["total_return_pct"] for f in out["folds"]] == [-15.7, 4.78, 1.31]
    assert out["holdout"]["chosen"] == {"short_window": 10, "long_window": 30}
    assert out["oos"]["total_return_pct"] == -10.52


HOLD = dict(objective="total_return", base_params=StrategyParams())


def test_88_5_holdout_grid_chooses_among_enough_trades_and_marks_the_others():
    data = _synthetic()
    free = holdout_validation(MovingAverageCrossover, data, SYN_CANDIDATES, **HOLD)
    assert free["chosen"] == FEW and all("excluded" not in r for r in free["candidates"])
    assert all(r["sample_warning"] is (r["training"]["round_trips"] < 30) for r in free["candidates"])
    out = holdout_validation(MovingAverageCrossover, data, SYN_CANDIDATES, min_round_trips=10, **HOLD)
    assert out["chosen"] == MANY and out["chosen_index"] == 0 and out["min_round_trips"] == 10
    assert out["candidates"][0]["excluded"] is False and out["candidates"][1]["excluded"] is True
    assert out["candidates"][1]["excluded_reason"].startswith("excluded: ")
    assert out["usable_candidates"] == 1 and out["chosen_reason"] == "best_score"
    assert out["training"]["round_trips"] >= 10
    assert "min_round_trips" not in free


def test_88_5_holdout_zero_is_identical_to_no_option(data):
    cands = [{"short_window": s, "long_window": lg} for s in (5, 10, 20) for lg in (30, 60, 100)]
    a = holdout_validation(MovingAverageCrossover, data, cands, base_params=StrategyParams(fee_bps=5))
    assert holdout_validation(MovingAverageCrossover, data, cands, base_params=StrategyParams(fee_bps=5),
                              min_round_trips=0) == a
    assert (a["chosen"], a["chosen_index"], a["chosen_reason"], a["test"]["total_return_pct"], a["usable"]) == \
        ({"short_window": 5, "long_window": 30}, 0, "first_by_order", -24.78, False)
    assert {r["score"] for r in a["candidates"]} == {0.0001}


def test_88_5_holdout_genetic_golden_default_is_unchanged(data):
    out = holdout_validation(MovingAverageCrossover, data, None, base_params=StrategyParams(fee_bps=5),
                             method="genetic", space={"short_window": (5, 30), "long_window": (40, 150)},
                             population=8, generations=4, seed=3)
    assert (out["chosen"], out["chosen_reason"], out["test"]["total_return_pct"], out["genetic"]["evaluations"]) == \
        ({"short_window": 7, "long_window": 66}, "first_by_order", -22.74, 20)


def test_88_5_holdout_genetic_with_threshold():
    data = _synthetic()
    kw = dict(method="genetic", space={"short_window": (2, 3), "long_window": (4, 60)}, population=10,
              generations=5, seed=4, min_round_trips=30, **HOLD)
    out = holdout_validation(MovingAverageCrossover, data, None, **kw)
    assert out["training"]["round_trips"] >= 30 and out["candidates"][0]["excluded"] is False
    assert out["min_round_trips"] == 30
    flags = [r["excluded"] for r in out["candidates"]]
    assert flags == sorted(flags)                                    # excluded rows after the others
    assert out == holdout_validation(MovingAverageCrossover, data, None, **kw)


def test_88_5_holdout_threshold_choice_ignores_test_bars():
    data = _synthetic()
    changed = data.copy()
    changed.iloc[420:, :] = changed.iloc[420:, :].to_numpy()[::-1] * 0.6      # split = 420
    for method in ("grid", "genetic"):
        kw = (dict(candidates=SYN_CANDIDATES) if method == "grid" else
              dict(candidates=None, method="genetic", space={"short_window": (2, 3), "long_window": (4, 60)},
                   population=8, generations=3, seed=2))
        a = holdout_validation(MovingAverageCrossover, data, min_round_trips=10, **kw, **HOLD)
        b = holdout_validation(MovingAverageCrossover, changed, min_round_trips=10, **kw, **HOLD)
        assert a["chosen"] == b["chosen"] and a["candidates"] == b["candidates"] and a["training"] == b["training"]
        assert a["test"] != b["test"]


def test_88_5_holdout_with_no_combination_reaching_the_threshold_is_a_value_error():
    for method_kw in (dict(), dict(method="genetic", space={"short_window": (2, 3), "long_window": (4, 60)},
                                   population=6, generations=2)):
        cands = SYN_CANDIDATES if not method_kw else None
        with pytest.raises(ValueError, match="No combination has at least 300 closed trades in the training"):
            holdout_validation(MovingAverageCrossover, _synthetic(), cands, min_round_trips=300, **method_kw, **HOLD)


# ============================================ Choosing the strategy too
def _ma(**kw):
    return {"strategy": "moving_average_crossover", **kw}


def _rsi(**kw):
    return {"strategy": "rsi_macd_fuzzy", **kw}


NO_TRADES = {"threshold": 0.999999}                     # buy − sell never exceeds the threshold: no entry


def test_76_1_helper_without_strategy_key_is_what_it_was():
    from strategy.research import _candidate_strategy

    base = StrategyParams(fee_bps=5)
    s = _candidate_strategy(MovingAverageCrossover, base, {"short_window": 7, "long_window": 40})
    assert type(s) is MovingAverageCrossover and s.params == StrategyParams(short_window=7, long_window=40, fee_bps=5)
    none = _candidate_strategy(None, base, {"short_window": 7, "long_window": 40})
    assert type(none) is MovingAverageCrossover and none.params == s.params       # class from the base parameters


def test_76_1_helper_with_strategy_key_builds_the_named_strategy_with_the_common_fields():
    from strategy.research import _candidate_strategy
    from strategy.rsi_macd import RsiMacdFuzzy, RsiMacdParams

    base = StrategyParams(fee_bps=12, initial_capital=5000, execution="close", stop_loss_pct=4.0)
    ma = _candidate_strategy(None, base, _ma(short_window=7, long_window=40))
    assert type(ma) is MovingAverageCrossover and ma.params == StrategyParams(
        short_window=7, long_window=40, fee_bps=12, initial_capital=5000, execution="close", stop_loss_pct=4.0)
    rsi = _candidate_strategy(None, base, _rsi(threshold=0.2))
    assert type(rsi) is RsiMacdFuzzy and rsi.params == RsiMacdParams(
        threshold=0.2, fee_bps=12, initial_capital=5000, execution="close", stop_loss_pct=4.0)
    with pytest.raises(ValueError, match="strategy must be one of"):
        _candidate_strategy(None, base, {"strategy": "unknown"})


def test_76_1_candidate_never_takes_the_specific_params_of_the_base():
    # With `strategy` in the candidate its own parameters are the defaults, never the base's.
    from strategy.research import _candidate_strategy
    from strategy.rsi_macd import RsiMacdParams

    base = RsiMacdParams(rsi_window=7, fee_bps=12, initial_capital=5000)
    s = _candidate_strategy(None, base, _rsi())
    assert s.params == RsiMacdParams(fee_bps=12, initial_capital=5000) and s.params.rsi_window == 14
    s = _candidate_strategy(None, base, _rsi(threshold=0.2))
    assert s.params.rsi_window == 14 and s.params.threshold == 0.2 and s.params.fee_bps == 12
    ma = _candidate_strategy(None, StrategyParams(short_window=3, long_window=9, fee_bps=4), _ma())
    assert ma.params.fee_bps == 4 and ma.params.short_window == StrategyParams().short_window


def test_76_1_strategy_cls_none_gives_the_same_studies_as_the_moving_average_class(data):
    kw = dict(train_bars=400, test_bars=150, holdout_bars=100, max_folds=2, base_params=StrategyParams(fee_bps=5))
    assert walk_forward(None, data, CANDIDATES, **kw) == walk_forward(MovingAverageCrossover, data, CANDIDATES, **kw)
    assert holdout_validation(None, data, CANDIDATES, base_params=StrategyParams(fee_bps=5)) == \
        holdout_validation(MovingAverageCrossover, data, CANDIDATES, base_params=StrategyParams(fee_bps=5))


def test_76_1_without_the_strategy_key_nothing_new_in_the_output(data):
    wf = walk_forward(MovingAverageCrossover, data, CANDIDATES, train_bars=400, test_bars=150, max_folds=2)
    ho = holdout_validation(MovingAverageCrossover, data, CANDIDATES)
    for out in (wf, ho):
        assert not {"chosen_strategy", "strategy_counts", "candidates_count", "selection_note"} & set(out)
    assert all("chosen_strategy" not in f for f in wf["folds"])


def test_76_2_holdout_never_picks_a_strategy_that_does_not_trade_when_another_scores_above_zero():
    cands = [_rsi(**NO_TRADES), _ma(short_window=2, long_window=60), _ma(short_window=2, long_window=4)]
    out = holdout_validation(None, _synthetic(), cands, objective="total_return", base_params=StrategyParams())
    assert out["chosen"] == _ma(short_window=2, long_window=60) and out["chosen_strategy"] == "moving_average_crossover"
    rsi = out["candidates"][0]
    assert rsi["score"] == 0.0 and rsi["training"]["round_trips"] == 0
    assert out["strategy_counts"] == {"rsi_macd_fuzzy": 0, "moving_average_crossover": 1}
    assert out["selection_note"] == "More candidates make the training score more optimistic: only the test counts"
    assert out["test"]["bars"] == 180 and out["chosen_reason"] == "best_score"


def test_76_2_walk_forward_has_chosen_strategy_counts_and_the_note():
    cands = [_rsi(**NO_TRADES), _ma(short_window=2, long_window=60)]
    out = walk_forward(None, _synthetic(), cands, **SYN_WF)
    assert [f["chosen_strategy"] for f in out["folds"]] == ["moving_average_crossover"] * 2
    assert out["strategy_counts"] == {"rsi_macd_fuzzy": 0, "moving_average_crossover": 2}
    assert out["candidates_count"] == 2 and out["selection_note"].startswith("More candidates")


def test_76_2_a_tie_between_strategies_goes_to_the_first_candidate():
    flat = _synthetic().assign(open=100.0, high=100.0, low=100.0, close=100.0)     # no trade: all at 0
    cands = [_ma(short_window=2, long_window=4), _rsi()]
    out = holdout_validation(None, flat, cands, objective="total_return", base_params=StrategyParams())
    assert out["candidates"][0]["score"] == out["candidates"][1]["score"] == 0.0
    assert out["chosen_index"] == 0 and out["chosen_strategy"] == "moving_average_crossover"
    assert out["chosen_reason"] == "first_by_order"
    swapped = holdout_validation(None, flat, cands[::-1], objective="total_return", base_params=StrategyParams())
    assert swapped["chosen_index"] == 0 and swapped["chosen_strategy"] == "rsi_macd_fuzzy"
    wf = walk_forward(None, flat, cands, **SYN_WF)
    assert [f["chosen_strategy"] for f in wf["folds"]] == ["moving_average_crossover"] * 2


def test_76_2_the_longest_warmup_is_the_maximum_across_strategies():
    from strategy.research import _longest_warmup
    from strategy.rsi_macd import RsiMacdFuzzy

    base = StrategyParams()
    cands = [_ma(short_window=2, long_window=4), _rsi(), _ma(short_window=5, long_window=30)]
    warmup, slowest = _longest_warmup(None, base, cands)
    assert warmup == max(MovingAverageCrossover(StrategyParams(short_window=5, long_window=30)).warmup_bars(),
                         RsiMacdFuzzy(RsiMacdFuzzy.params_class()).warmup_bars())
    assert slowest in cands


def test_76_2_choice_ignores_the_test_bars_with_two_strategies():
    data = _synthetic()
    changed = data.copy()
    changed.iloc[420:, :] = changed.iloc[420:, :].to_numpy()[::-1] * 0.6
    cands = [_rsi(), _ma(short_window=2, long_window=60), _ma(short_window=2, long_window=4)]
    a = holdout_validation(None, data, cands, objective="total_return", base_params=StrategyParams())
    b = holdout_validation(None, changed, cands, objective="total_return", base_params=StrategyParams())
    assert a["chosen"] == b["chosen"] and a["candidates"] == b["candidates"] and a["test"] != b["test"]
    wf_a = walk_forward(None, data, cands, **SYN_WF)
    wf_b = walk_forward(None, changed.assign(), cands, **{**SYN_WF, "max_folds": 1})
    assert wf_a["folds"][0]["training"] == wf_b["folds"][0]["training"]


def test_76_2_unknown_strategy_name_is_an_error_before_any_calculation(data):
    with pytest.raises(ValueError, match="strategy must be one of"):
        walk_forward(None, data, [{"strategy": "x"}], train_bars=400, test_bars=150)
    with pytest.raises(ValueError, match="strategy must be one of"):
        holdout_validation(None, data, [{"strategy": "x"}])


def test_76_2_min_round_trips_works_across_strategies():
    cands = [_rsi(**NO_TRADES), _ma(short_window=2, long_window=60), _ma(short_window=2, long_window=4)]
    out = holdout_validation(None, _synthetic(), cands, objective="total_return", base_params=StrategyParams(),
                             min_round_trips=10)
    assert out["chosen"] == _ma(short_window=2, long_window=4) and out["chosen_strategy"] == "moving_average_crossover"
    assert [r["excluded"] for r in out["candidates"]] == [True, True, False]


# ================================================ Empirical Bayes (choice of the best)
EB_NOTE_TEXT = "Nearby candidates are correlated: the correction is an indication, it is not exact"
EB_BLOCK_KEYS = {"m_pct", "tau2", "pool", "chosen_raw_pct", "chosen_shrunk_pct", "chosen_reduction_pct",
                 "test_avg_trade_pct", "note"}


def _grid_candidates():
    return [{"short_window": s, "long_window": lg} for s in (5, 10, 20, 30) for lg in (40, 60, 100, 150)]


def test_95_eb_helpers_are_importable_from_research():
    from strategy import research

    assert research.eb_shrink and research.EB_NOTE == EB_NOTE_TEXT


def test_95_4_walk_forward_select_score_is_what_it_was(data):
    kw = dict(train_bars=400, test_bars=150, max_folds=2, base_params=StrategyParams(fee_bps=5))
    default = walk_forward(MovingAverageCrossover, data, _grid_candidates(), **kw)
    assert walk_forward(MovingAverageCrossover, data, _grid_candidates(), select="score", **kw) == default
    assert "select" not in default and all("eb" not in f and "eb" not in r for f in default["folds"] for r in f["training"])


def test_95_4_walk_forward_eb_chooses_the_highest_corrected_value_and_reports_the_block(data):
    from strategy.metrics import round_trip_rows
    from strategy.research import _window_trades, window_returns

    kw = dict(train_bars=400, test_bars=150, max_folds=2, base_params=StrategyParams(fee_bps=5))
    out = walk_forward(MovingAverageCrossover, data, _grid_candidates(), select="eb", **kw)
    assert out["select"] == "eb"
    for fold in out["folds"]:
        pool = [r for r in fold["training"] if r["eb"] is not None]
        assert len(pool) >= 2 and fold["eb"]["pool"] == len(pool)
        best = max(pool, key=lambda r: r["eb"]["shrunk_pct"])
        assert fold["chosen"] == best["parameters"]                      # the first wins on ties
        e = fold["eb"]
        assert set(e) == EB_BLOCK_KEYS and e["note"] == EB_NOTE_TEXT
        assert e["chosen_raw_pct"] == best["eb"]["raw_pct"] and e["chosen_shrunk_pct"] == best["eb"]["shrunk_pct"]
        assert e["chosen_reduction_pct"] == pytest.approx(e["chosen_raw_pct"] - e["chosen_shrunk_pct"])
        assert abs(e["chosen_shrunk_pct"] - e["m_pct"]) <= abs(e["chosen_raw_pct"] - e["m_pct"]) + 1e-12
        # The test's average return per trade, computed separately from the closed trades of the test window.
        i = int(pd.Index(data.index.strftime("%Y-%m-%d")).get_loc(fold["test_start"]))
        j = int(pd.Index(data.index.strftime("%Y-%m-%d")).get_loc(fold["test_end"])) + 1
        w = window_returns(MovingAverageCrossover(StrategyParams(fee_bps=5, **fold["chosen"])), data, i, j)
        closed = [r["net_pct"] for r in round_trip_rows(_window_trades(w), None, 5) if r["status"] == "closed"]
        assert e["test_avg_trade_pct"] == (pytest.approx(sum(closed) / len(closed)) if closed else None)
        for r in fold["training"]:                                       # score and metrics stay the usual ones
            assert r["metrics"]["round_trips"] >= 0 and "score" in r


def test_95_4_walk_forward_eb_choice_ignores_the_test_bars(data):
    kw = dict(train_bars=400, test_bars=150, max_folds=1, base_params=StrategyParams(fee_bps=5), select="eb")
    a = walk_forward(MovingAverageCrossover, data, _grid_candidates(), **kw)
    changed = data.copy()
    changed.iloc[400:, :] = changed.iloc[400:, :].to_numpy()[::-1] * 0.6
    b = walk_forward(MovingAverageCrossover, changed, _grid_candidates(), **kw)
    assert a["folds"][0]["chosen"] == b["folds"][0]["chosen"] and a["folds"][0]["training"] == b["folds"][0]["training"]
    assert {k: v for k, v in a["folds"][0]["eb"].items() if k != "test_avg_trade_pct"} == \
        {k: v for k, v in b["folds"][0]["eb"].items() if k != "test_avg_trade_pct"}
    assert a["folds"][0]["test"] != b["folds"][0]["test"]


def test_95_4_walk_forward_eb_with_min_round_trips_and_errors(data):
    from strategy.optimization import NotEnoughTrades

    kw = dict(train_bars=250, test_bars=100, max_folds=2, objective="total_return", base_params=StrategyParams())
    out = walk_forward(MovingAverageCrossover, _synthetic(), [MANY, FEW, {"short_window": 3, "long_window": 4}], select="eb",
                       min_round_trips=10, **kw)
    for fold in out["folds"]:
        by = {tuple(r["parameters"].values()): r for r in fold["training"]}
        assert by[(2, 60)]["excluded"] is True and (by[(2, 60)]["eb"] or {"shrunk_pct": None})["shrunk_pct"] is None
        assert fold["chosen"] in (MANY, {"short_window": 3, "long_window": 4})
    flat = _synthetic().assign(open=100.0, high=100.0, low=100.0, close=100.0)
    with pytest.raises(NotEnoughTrades, match="at least 2 closed trades"):
        walk_forward(MovingAverageCrossover, flat, SYN_CANDIDATES, select="eb", **kw)
    with pytest.raises(ValueError, match="select must be one of score, eb, received 'bayes'"):
        walk_forward(MovingAverageCrossover, data, CANDIDATES, train_bars=400, test_bars=150, select="bayes")


def test_95_4_holdout_eb_grid_block_reason_and_unchanged_score_default(data):
    cands = _grid_candidates()
    base = StrategyParams(fee_bps=5)
    default = holdout_validation(MovingAverageCrossover, data, cands, base_params=base)
    assert holdout_validation(MovingAverageCrossover, data, cands, base_params=base, select="score") == default
    assert "select" not in default and "eb" not in default and all("eb" not in r for r in default["candidates"])
    out = holdout_validation(MovingAverageCrossover, data, cands, base_params=base, select="eb")
    assert out["select"] == "eb" and set(out["eb"]) == EB_BLOCK_KEYS and out["eb"]["note"] == EB_NOTE_TEXT
    pool = [r for r in out["candidates"] if r["eb"] is not None]
    best = max(range(len(out["candidates"])), key=lambda i: (out["candidates"][i]["eb"] or {"shrunk_pct": -1e99})["shrunk_pct"])
    assert out["chosen_index"] == best and out["chosen"] == cands[best] and out["eb"]["pool"] == len(pool)
    assert out["chosen_reason"] in ("eb_best", "eb_tie_first_by_order")
    row = out["candidates"][best]
    assert out["eb"]["chosen_raw_pct"] == row["eb"]["raw_pct"] and out["eb"]["chosen_shrunk_pct"] == row["eb"]["shrunk_pct"]
    assert out["eb"]["test_avg_trade_pct"] is None or isinstance(out["eb"]["test_avg_trade_pct"], float)
    # usable, degraded and the rest are those of the chosen candidate, as always.
    assert out["usable"] == row["usable"] and out["training"] == row["training"]


def test_95_4_holdout_eb_ties_are_won_by_the_first_candidate():
    # Two identical candidates: same estimate, τ² = 0, same corrected value: the first of the list wins.
    other = {"short_window": 3, "long_window": 4}
    out = holdout_validation(MovingAverageCrossover, _synthetic(), [other, MANY], objective="total_return",
                             base_params=StrategyParams(), select="eb")
    assert out["chosen_reason"] == "eb_best"                                 # a single maximum
    tie = holdout_validation(MovingAverageCrossover, _synthetic(), [MANY, MANY], objective="total_return",
                             base_params=StrategyParams(), select="eb")
    assert tie["eb"]["tau2"] == 0.0 and tie["chosen_reason"] == "eb_tie_first_by_order" and tie["chosen_index"] == 0


def test_95_4_holdout_eb_choice_ignores_the_test_bars():
    data = _synthetic()
    changed = data.copy()
    changed.iloc[420:, :] = changed.iloc[420:, :].to_numpy()[::-1] * 0.6
    cands = [MANY, FEW, {"short_window": 3, "long_window": 4}, {"short_window": 3, "long_window": 5}]
    a = holdout_validation(MovingAverageCrossover, data, cands, objective="total_return", base_params=StrategyParams(), select="eb")
    b = holdout_validation(MovingAverageCrossover, changed, cands, objective="total_return", base_params=StrategyParams(), select="eb")
    assert a["chosen"] == b["chosen"] and a["candidates"] == b["candidates"] and a["training"] == b["training"]
    drop = lambda o: {k: v for k, v in o["eb"].items() if k != "test_avg_trade_pct"}
    assert drop(a) == drop(b) and a["test"] != b["test"]


def test_95_5_holdout_genetic_eb_and_errors(data):
    from strategy.optimization import NotEnoughTrades

    kw = dict(method="genetic", space={"short_window": (5, 30), "long_window": (40, 150)}, population=8, generations=4,
              seed=3, base_params=StrategyParams(fee_bps=5))
    default = holdout_validation(MovingAverageCrossover, data, None, **kw)
    out = holdout_validation(MovingAverageCrossover, data, None, select="eb", **kw)
    assert out["select"] == "eb" and out["genetic"]["evaluations"] == default["genetic"]["evaluations"]   # same search
    assert out["genetic"]["history"] == default["genetic"]["history"]
    assert out["chosen_index"] == 0 and out["candidates"][0]["parameters"] == out["chosen"]
    shr = [r["eb"]["shrunk_pct"] for r in out["candidates"] if r["eb"] and r["eb"]["shrunk_pct"] is not None]
    assert shr == sorted(shr, reverse=True) and out["eb"]["chosen_shrunk_pct"] == shr[0]
    assert out["eb"]["pool"] >= 2 and out == holdout_validation(MovingAverageCrossover, data, None, select="eb", **kw)
    flat = _synthetic().assign(open=100.0, high=100.0, low=100.0, close=100.0)
    with pytest.raises(NotEnoughTrades, match="at least 2 closed trades"):
        holdout_validation(MovingAverageCrossover, flat, None, select="eb", method="genetic", objective="total_return",
                           space={"short_window": (2, 3), "long_window": (4, 60)}, population=6, generations=2,
                           base_params=StrategyParams())


def test_95_4_holdout_eb_with_two_strategies_and_threshold():
    cands = [_rsi(), _ma(short_window=2, long_window=4), _ma(short_window=3, long_window=4), _ma(short_window=2, long_window=60)]
    out = holdout_validation(None, _synthetic(), cands, objective="total_return", base_params=StrategyParams(),
                             select="eb", min_round_trips=10)
    assert out["chosen_strategy"] in ("moving_average_crossover", "rsi_macd_fuzzy") and out["min_round_trips"] == 10
    assert out["candidates"][out["chosen_index"]]["excluded"] is False and out["candidates"][3]["excluded"] is True


# ============================================ Equal trades and candidate fields, interactions
def _equal_trades() -> pd.DataFrame:
    """Every closed trade of the short averages has exactly the same return (the cuts fall while flat)."""
    close = np.tile(100 + 10 * np.cos(2 * np.pi * np.arange(12) / 12), 50)          # 600 bars, period 12
    open_ = np.concatenate([[close[-1]], close[:-1]])
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close), "low": np.minimum(open_, close),
                         "close": close, "volume": 1e6}, index=pd.bdate_range("2020-01-01", periods=600))


EQ_CANDIDATES = [{"short_window": s, "long_window": lg} for s in (2, 3) for lg in (4, 5)]


def test_eb_with_identical_trades_is_no_spread_in_walk_forward_and_holdout():
    from strategy.optimization import NoTradeSpread, NotEnoughTrades

    data = _equal_trades()
    studies = [
        lambda **kw: holdout_validation(MovingAverageCrossover, data, EQ_CANDIDATES, train_frac=412 / 600, **HOLD,
                                        select="eb", **kw),
        lambda **kw: holdout_validation(MovingAverageCrossover, data, None, train_frac=412 / 600, method="genetic",
                                        space={"short_window": (2, 3), "long_window": (4, 5)}, population=4,
                                        generations=1, **HOLD, select="eb", **kw),
        lambda **kw: walk_forward(MovingAverageCrossover, data, EQ_CANDIDATES, train_bars=100, test_bars=60,
                                  max_folds=1, objective="total_return", select="eb", **kw),
    ]
    for study in studies:
        with pytest.raises(NoTradeSpread) as exc:
            study()
        text = str(exc.value)
        assert "standard error about 0" in text and "No combination has" not in text
        with pytest.raises(NotEnoughTrades):
            study(min_round_trips=400)


@pytest.mark.parametrize("bad", [{"strategy": "rsi_macd_fuzzy", "fee_bps": 5},
                                 {"strategy": "rsi_macd_fuzzy", "short_window": 5},
                                 {"strategy": "moving_average_crossover", "foo": 1}, {"foo": 1}])
def test_76_a_candidate_with_a_field_that_is_not_its_own_is_a_value_error(data, bad):
    from strategy.research import _candidate_strategy

    for call in (lambda: _candidate_strategy(MovingAverageCrossover, StrategyParams(), bad),
                 lambda: walk_forward(None, data, [bad], train_bars=400, test_bars=150),
                 lambda: holdout_validation(None, data, [bad])):
        with pytest.raises(ValueError, match="candidate"):
            call()


def test_76_common_fields_without_the_strategy_key_stay_allowed():
    from strategy.research import _candidate_strategy

    s = _candidate_strategy(None, StrategyParams(), {"stop_loss_pct": 3.0})
    assert s.params.stop_loss_pct == 3.0


def test_89_75_common_fields_of_the_base_reach_every_candidate():
    from strategy.research import _candidate_strategy

    base = StrategyParams(trailing_channel_bars=8, rating_filter="buy")
    for candidate in (_ma(short_window=7, long_window=40), _rsi()):
        p = _candidate_strategy(None, base, candidate).params
        assert p.trailing_channel_bars == 8 and p.rating_filter == "buy"


def test_89_eb_with_the_channel_uses_the_trades_of_the_training_row(data):
    cands = [_ma(short_window=5, long_window=30), _ma(short_window=10, long_window=50), _rsi()]
    out = holdout_validation(None, data, cands, base_params=StrategyParams(trailing_channel_bars=8),
                             objective="total_return", select="eb")
    assert all(r["eb"] is None or r["eb"]["n"] == r["training"]["round_trips"] for r in out["candidates"])
    assert any(r["eb"] for r in out["candidates"])


def test_89_no_lookahead_in_the_eb_choice_with_the_channel():
    data = _synthetic()
    changed = data.copy()
    changed.iloc[420:, :] = changed.iloc[420:, :].to_numpy()[::-1] * 0.6
    cands = [MANY, FEW, {"short_window": 3, "long_window": 4}, _rsi()]
    kw = dict(objective="total_return", base_params=StrategyParams(trailing_channel_bars=8), select="eb",
              min_round_trips=2)
    a = holdout_validation(None, data, [{"strategy": "moving_average_crossover", **c} if "strategy" not in c else c
                                        for c in cands], **kw)
    b = holdout_validation(None, changed, [{"strategy": "moving_average_crossover", **c} if "strategy" not in c else c
                                           for c in cands], **kw)
    assert a["chosen"] == b["chosen"] and a["candidates"] == b["candidates"] and a["test"] != b["test"]
