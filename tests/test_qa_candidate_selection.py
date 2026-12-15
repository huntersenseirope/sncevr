# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""QA: invalid options in the background job, select=eb in background, the request's RSI
parameters kept out of the candidates of strategies=, relative threshold of the EB standard error, combinations of
options (genetic + eb + threshold, several strategies in the walk-forward). No network."""

from __future__ import annotations

import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

import main
from strategy import research
from strategy.optimization import EB_SE_REL_TOL, eb_raw, eb_shrink
from strategy.quant_model import StrategyParams
from tests.test_datasets import BASE, frozen_now, no_store, store  # noqa: F401 (fixture)
from tests.test_jobs import api_jobs, poll_done, post_job  # noqa: F401 (fixture)
from utils.data_fetcher import generate_mock_ohlcv

H = {**BASE, "short_windows": "5,10", "long_windows": "30,50"}
BAD_OPTIONS = [{"min_round_trips": "501"}, {"min_round_trips": "-1"}, {"min_round_trips": "abc"}, {"select": "x"},
               {"strategies": ""}, {"strategies": "moving_average_crossover,moving_average_crossover"},
               {"strategies": "nope"}, {"strategies": "genetic"},
               {"strategies": "a,b,c,d,e"},
               {"strategies": "moving_average_crossover,rsi_macd_fuzzy", "method": "genetic", "seed": "3"}]


@pytest.mark.parametrize("extra", BAD_OPTIONS)
def test_bad_new_options_give_the_same_422_in_the_job_as_in_the_get(extra, api_jobs):
    api_jobs()
    with TestClient(main.app) as client:
        get = client.get("/api/backtest/holdout", params={**H, **extra})
        r = post_job(client, "holdout", {**H, **extra})
    assert get.status_code == 422, get.text
    assert r.status_code == 422 and r.json()["detail"] == get.json()["detail"]


def test_select_eb_job_equals_the_get(store, api_jobs):
    api_jobs()
    params = {**H, "select": "eb"}
    with TestClient(main.app) as client:
        get = client.get("/api/backtest/holdout", params=params)
        job = poll_done(client, post_job(client, "holdout", params).json()["id"])
    assert job["status"] == "done" and get.status_code == 200
    assert json.dumps(job["result"], sort_keys=True) == json.dumps(get.json(), sort_keys=True)
    assert job["result"]["select"] == "eb"


def test_strategies_candidates_are_the_same_with_or_without_request_rsi_params(store):
    q = {"symbol": "SPY", "period": "2y", "interval": "1d", "strategies": "rsi_macd_fuzzy"}
    with TestClient(main.app) as client:
        plain = client.get("/api/backtest/holdout", params=q)
        asked = client.get("/api/backtest/holdout", params={"symbol": "SPY", "period": "2y", "interval": "1d", "strategies": "rsi_macd_fuzzy",
                                                              "strategy": "rsi_macd_fuzzy", "rsi_window": "7"})
    assert plain.status_code == asked.status_code == 200, (plain.text, asked.text)
    assert [c["training"] for c in plain.json()["candidates"]] == [c["training"] for c in asked.json()["candidates"]]
    assert plain.json()["chosen_index"] == asked.json()["chosen_index"]


@pytest.mark.parametrize("n", [2, 3])
@pytest.mark.parametrize("se", [0.0, 5.5e-17, 1e-12, 9e-10])
def test_eb_raw_float_noise_is_out_of_the_pool_for_any_small_n(n, se):
    assert eb_raw((n, 0.3, se)) is None


def test_eb_raw_threshold_is_relative_to_the_mean():
    assert eb_raw((2, 1e6, 1e-4)) is None                       # 1e-4 < 1e-9 * 1e6 = 1e-3
    assert eb_raw((2, 0.0, 10 * EB_SE_REL_TOL)) is not None
    assert eb_raw((1, 0.3, 1.0)) is None


@pytest.mark.parametrize("x,s", [([1.0, 2.0], [1e-200, 1e-200]), ([1e300, -1e300], [1.0, 1.0])])
def test_eb_shrink_non_finite_result_is_a_value_error(x, s):
    with pytest.raises(ValueError):
        eb_shrink(x, s)


MA, RSI = "moving_average_crossover", "rsi_macd_fuzzy"
SPACE = {"short_window": (5, 20), "long_window": (30, 80)}


def _tail_changed(data, first_bar):
    d = data.copy()
    n = len(d) - first_bar
    for col in ("open", "high", "low", "close"):
        if col in d:
            d.iloc[first_bar:, d.columns.get_loc(col)] *= np.linspace(1.0, 1.8, n)
    return d


@pytest.fixture(scope="module")
def data():
    return generate_mock_ohlcv("QA", "5y", seed=11)


def _holdout(d, **kw):
    return research.holdout_validation(None, d, None, base_params=StrategyParams(), method="genetic", seed=5,
                                       space=SPACE, population=8, generations=4, **kw)


@pytest.mark.parametrize("extra", [{"select": "eb"}, {"select": "eb", "min_round_trips": 3},
                                   {"min_round_trips": 3}])
def test_qa_genetic_same_seed_same_result_and_test_bars_do_not_change_choice(data, extra):
    first = _holdout(data, **extra)
    again = _holdout(data, **extra)
    assert first["chosen"] == again["chosen"] and first["candidates"] == again["candidates"]
    other = _holdout(_tail_changed(data, round(len(data) * 0.7)), **extra)
    assert other["chosen"] == first["chosen"]
    assert [r["score"] for r in other["candidates"]] == [r["score"] for r in first["candidates"]]


@pytest.mark.parametrize("select,min_trades", [("score", 0), ("eb", 0), ("eb", 2)])
def test_qa_walk_forward_two_strategies_choice_ignores_test_bars(data, select, min_trades):
    cands = [{"strategy": MA, "short_window": 10, "long_window": 40}, {"strategy": RSI}]
    kw = dict(train_bars=400, test_bars=150, base_params=StrategyParams(), select=select, min_round_trips=min_trades)
    a = research.walk_forward(None, data, cands, **kw)
    changed = _tail_changed(data, len(data) - 150)
    b = research.walk_forward(None, changed, cands, **kw)
    assert a["folds"][0]["chosen"] == b["folds"][0]["chosen"]
    assert a["folds"][0]["chosen_strategy"] == b["folds"][0]["chosen_strategy"]
    assert sum(a["strategy_counts"].values()) == len(a["folds"])
