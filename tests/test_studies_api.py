# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Out-of-sample studies via API and in the site without a server."""

import ast
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from strategy.quant_model import MovingAverageCrossover, StrategyParams
from web import static_api, studies

BASE = {"symbol": "SPY", "period": "5y", "short_window": "10", "long_window": "30"}
ENDPOINTS = {"holdout": "/api/backtest/holdout", "monte_carlo": "/api/backtest/monte-carlo",
             "signal_study": "/api/backtest/signal-study", "grid": "/api/backtest/grid",
             "multi": "/api/backtest/multi"}


def _dump(obj) -> str:
    return json.dumps(obj, sort_keys=True, allow_nan=False)


def _api(path: str, params: dict):
    import main

    with TestClient(main.app) as client:
        return client.get(path, params=params)


def _python_types_only(obj) -> None:
    if isinstance(obj, dict):
        assert all(type(k) is str for k in obj)
        for v in obj.values():
            _python_types_only(v)
    elif isinstance(obj, list):
        for v in obj:
            _python_types_only(v)
    else:
        assert obj is None or type(obj) in (bool, int, float, str), (type(obj), obj)


# ------------------------------------------------------- Parity API = static site
PARITY = [
    ("holdout", {}),
    ("holdout", {"objective": "sharpe", "train_frac": "0.6", "short_windows": "5,20", "long_windows": "50,100",
                 "degrade_threshold": "0.3"}),
    ("holdout", {"objective": "total_return", "position_size_pct": "50", "execution": "close"}),
    ("holdout", {"method": "genetic"}),
    ("holdout", {"method": "genetic", "seed": "7", "objective": "sharpe", "train_frac": "0.6",
                 "short_windows": "5,30", "long_windows": "40,150"}),
    ("holdout", {"min_round_trips": "10"}),
    ("holdout", {"method": "genetic", "min_round_trips": "5"}),
    ("holdout", {"strategies": "moving_average_crossover,rsi_macd_fuzzy"}),
    ("holdout", {"strategies": "rsi_macd_fuzzy", "min_round_trips": "3", "objective": "sharpe"}),
    ("holdout", {"select": "eb"}),
    ("holdout", {"select": "score"}),
    ("holdout", {"select": "eb", "method": "genetic", "seed": "7"}),
    ("holdout", {"select": "eb", "min_round_trips": "5", "strategies": "moving_average_crossover,rsi_macd_fuzzy"}),
    ("holdout", {"trailing_channel_bars": "8", "strategies": "moving_average_crossover,rsi_macd_fuzzy",
                 "select": "eb"}),
    ("monte_carlo", {}),
    ("monte_carlo", {"n": "300", "seed": "7", "method": "bootstrap"}),
    ("monte_carlo", {"bands": "false", "position_size_pct": "40", "fee_bps": "10"}),
    ("signal_study", {}),
    ("signal_study", {"horizons": "2,10,250", "entry": "close"}),
    ("signal_study", {"execution": "close", "period": "2y", "symbol": "BTC-USD"}),
]


@pytest.mark.parametrize(("study", "extra"), PARITY)
def test_api_and_static_give_byte_identical_json(study, extra):
    q = {**BASE, **extra}
    r = _api(ENDPOINTS[study], q)
    assert r.status_code == 200, r.text
    mine = getattr(studies, study)(q, None)
    assert _dump(r.json()) == _dump(mine)
    assert mine["data_source"] == "mock" and mine["symbol"] == q["symbol"]
    _python_types_only(mine)


BAD = [
    ("holdout", {"train_frac": "0.95"}),
    ("holdout", {"train_frac": "0.4"}),
    ("holdout", {"train_frac": "x"}),
    ("holdout", {"train_frac": "nan"}),
    ("holdout", {"objective": "calmar"}),
    ("holdout", {"degrade_threshold": "1.5"}),
    ("holdout", {"short_windows": "5,5"}),
    ("holdout", {"short_windows": ""}),
    ("holdout", {"short_windows": "5,,10"}),
    ("holdout", {"long_windows": "a,100"}),
    ("holdout", {"long_windows": "1000"}),
    ("holdout", {"short_windows": "100", "long_windows": "50"}),                         # no short < long
    ("holdout", {"short_windows": ",".join(map(str, range(1, 11))), "long_windows": "11,12,13,14,15"}),  # 50
    ("holdout", {"short_windows": "10", "long_windows": "500", "period": "1y"}),        # training too short
    ("holdout", {"method": "random"}),
    ("holdout", {"method": "genetic", "seed": "-1"}),
    ("holdout", {"method": "genetic", "seed": str(2**32)}),
    ("holdout", {"method": "genetic", "short_windows": "100", "long_windows": "50"}),
    ("holdout", {"method": "genetic", "short_windows": "10", "long_windows": "500", "period": "1y"}),
    ("holdout", {"min_round_trips": "501"}),
    ("holdout", {"min_round_trips": "-1"}),
    ("holdout", {"min_round_trips": "x"}),
    ("holdout", {"min_round_trips": "2.5"}),
    ("holdout", {"min_round_trips": "500"}),                      # no combination reaches it: 422, never 500
    ("holdout", {"method": "genetic", "min_round_trips": "500"}),
    ("holdout", {"strategies": "a,b,c,d,e"}),
    ("holdout", {"strategies": "moving_average_crossover,moving_average_crossover"}),
    ("holdout", {"strategies": "unknown_one"}),
    ("holdout", {"strategies": ""}),
    ("holdout", {"strategies": "moving_average_crossover", "method": "genetic"}),
    ("holdout", {"strategies": "moving_average_crossover,rsi_macd_fuzzy", "min_round_trips": "500"}),
    ("holdout", {"strategy": "rsi_macd_fuzzy"}),                                          # without strategies: as before
    ("holdout", {"select": "bayes"}),
    ("holdout", {"select": ""}),
    ("holdout", {"select": "eb", "min_round_trips": "500"}),
    ("monte_carlo", {"n": "0"}),
    ("monte_carlo", {"n": "2001"}),
    ("monte_carlo", {"n": "1.5"}),
    ("monte_carlo", {"n": "5_0"}),
    ("monte_carlo", {"seed": "-1"}),
    ("monte_carlo", {"seed": str(2**32)}),
    ("monte_carlo", {"method": "permute"}),
    ("monte_carlo", {"bands": "maybe"}),
    ("signal_study", {"horizons": "1,2,3,4,5,6"}),
    ("signal_study", {"horizons": "251"}),
    ("signal_study", {"horizons": "0,5"}),
    ("signal_study", {"horizons": "5,5"}),
    ("signal_study", {"entry": "open"}),
]


@pytest.mark.parametrize(("study", "extra"), BAD)
def test_api_and_static_reject_with_the_same_text(study, extra):
    q = {**BASE, **extra}
    r = _api(ENDPOINTS[study], q)
    assert r.status_code == 422, r.text
    with pytest.raises(ValueError) as exc:
        getattr(studies, study)(q, None)
    assert r.json()["detail"] == str(exc.value)


def test_backtest_parameters_are_checked_first_as_in_the_api():
    # Backtest parameter and study option both wrong: the error is the backtest's.
    q = {**BASE, "execution": "vwap", "n": "0"}
    assert _api(ENDPOINTS["monte_carlo"], q).status_code == 422
    with pytest.raises(ValueError, match="execution"):
        studies.monte_carlo(q, None)


# ------------------------------------------------------------------ Content
def test_holdout_defaults_count_and_note():
    out = studies.holdout(BASE, None)
    # 5 short × 4 long, 50/50 removed: 19 candidates in the order of the lists.
    assert out["candidates_count"] == 19 == len(out["candidates"])
    assert out["candidates"][0]["parameters"] == {"short_window": 5, "long_window": 50}
    assert out["objective"] == "jesse" and out["split"]["train_bars"] == round(len_mock() * 0.7)
    assert "amounts to choosing on the test" in out["note"]
    assert out["degrade_threshold"] == 0.5


def len_mock() -> int:
    from utils.data_fetcher import generate_mock_ohlcv

    return len(generate_mock_ohlcv("SPY", "5y", "1d"))


def test_holdout_choice_ignores_altered_test_bars():
    # Same choice and same training scores if only the test bars change.
    from strategy.quant_model import StrategyParams
    from utils.data_fetcher import generate_mock_ohlcv

    data = generate_mock_ohlcv("SPY", "5y", "1d")
    opts = studies.parse_holdout_options({})
    a = studies.run_holdout(StrategyParams(fee_bps=5), data, 252, opts)
    changed = data.copy()
    split = a["split"]["train_bars"]
    changed.iloc[split:, :] = changed.iloc[split:, :].to_numpy()[::-1] * 0.5
    b = studies.run_holdout(StrategyParams(fee_bps=5), changed, 252, opts)
    assert a["chosen"] == b["chosen"] and a["candidates"] == b["candidates"]
    assert a["test"] != b["test"]


def test_monte_carlo_same_seed_same_numbers_and_shuffle_median_is_actual():
    q = {**BASE, "n": "500", "seed": "3"}
    first, second = _api(ENDPOINTS["monte_carlo"], q).json(), _api(ENDPOINTS["monte_carlo"], q).json()
    assert first == second
    assert first["method"] == "shuffle" and first["simulations"] == 500 and first["seed"] == 3
    b = first["bands"]
    assert first["bands_note"] is None and b["step"][0] == 0 and b["step"][-1] == first["trades"]
    # With the shuffle the last step is the real return for every percentile.
    assert b["p50"][-1] == b["actual"][-1] == first["actual"]["final_return_pct"]
    for i in range(len(b["step"])):
        assert b["p5"][i] <= b["p25"][i] <= b["p50"][i] <= b["p75"][i] <= b["p95"][i]
    other = _api(ENDPOINTS["monte_carlo"], {**q, "seed": "4", "method": "bootstrap"}).json()
    assert other["final_return_pct"] != first["final_return_pct"]


def test_monte_carlo_exposure_is_position_size():
    out = studies.monte_carlo({**BASE, "position_size_pct": "50", "bands": "0"}, None)
    assert out["exposure"] == 0.5 and "bands" not in out


def test_signal_study_entry_defaults_to_execution():
    assert studies.signal_study(BASE, None)["entry"] == "next_open"
    assert studies.signal_study({**BASE, "execution": "close"}, None)["entry"] == "close"
    assert studies.signal_study({**BASE, "execution": "close", "entry": "next_open"}, None)["entry"] == "next_open"
    out = studies.signal_study({**BASE, "horizons": "3,1"}, None)
    assert [h["horizon"] for h in out["horizons"]] == [3, 1]


def test_signal_study_confusion_api_matches_static():
    # The 2×2 table is in the signal study's response, the same in the site without a server;
    # the threshold comes from the request's commission (fee_bps), not from a study option.
    q = {**BASE, "horizons": "1,5", "fee_bps": "10"}
    api = _api(ENDPOINTS["signal_study"], q).json()
    site = studies.signal_study(q, None)
    assert api["confusion"] == site["confusion"] and _dump(api) == _dump(site)
    conf = api["confusion"]
    assert conf["fee_bps"] == 10.0 and conf["threshold_pct"] == 0.2
    assert [c["horizon"] for c in conf["horizons"]] == [1, 5]
    for c in conf["horizons"]:
        assert c["hits"] + c["false_alarms"] + c["misses"] + c["correct_flat"] == c["bars"]
    assert studies.signal_study({**q, "fee_bps": "0"}, None)["confusion"]["threshold_pct"] == 0.0
    _python_types_only(api)


# ------------------------------------------------------- One study at a time
def test_busy_study_gets_503_and_options_are_still_checked_first():
    import main

    assert main._STUDY_GATE.acquire(blocking=False)
    try:
        with TestClient(main.app) as client:
            r = client.get(ENDPOINTS["signal_study"], params=BASE)
            assert r.status_code == 503 and r.json()["detail"] == main.STUDY_BUSY_DETAIL
            assert r.headers["retry-after"] == "5"
            assert client.get(ENDPOINTS["holdout"], params={**BASE, "objective": "x"}).status_code == 422
            assert client.get("/api/backtest", params=BASE).status_code == 200   # the normal backtest does not wait
    finally:
        main._STUDY_GATE.release()
    assert _api(ENDPOINTS["signal_study"], BASE).status_code == 200


def test_gate_is_released_after_an_error():
    import main

    q = {**BASE, "short_windows": "10", "long_windows": "500", "period": "1y"}
    assert _api(ENDPOINTS["holdout"], q).status_code == 422          # error inside the study
    assert not main._STUDY_GATE.locked()


# ---------------------------------------------------------------- JSON and Pyodide
@pytest.mark.parametrize("study", ["holdout", "monte_carlo", "signal_study"])
def test_output_is_plain_json_without_default(study):
    out = getattr(studies, study)({**BASE, "period": "2y"}, None)
    text = json.dumps(out)                    # without default: with pandas 3.0.2 no numpy type
    assert json.loads(text) == out
    _python_types_only(out)


def test_plain_converts_numpy_and_non_finite():
    raw = {"a": np.int64(3), "b": np.float64(1.5), "c": np.bool_(True), "d": (1, np.float32(0.5)),
           "e": float("nan"), "f": np.float64("inf"), "g": pd.Timestamp("2024-01-02"), 4: None}
    out = studies.plain(raw)
    assert out == {"a": 3, "b": 1.5, "c": True, "d": [1, 0.5], "e": None, "f": None,
                   "g": "2024-01-02T00:00:00", "4": None}
    _python_types_only(out)
    with pytest.raises(TypeError):
        studies.plain({"x": object()})


def test_parsers_accept_numbers_from_the_browser():
    assert studies.parse_mc_options({"n": 10, "seed": 0, "bands": False}) == \
        {"n": 10, "seed": 0, "method": "shuffle", "bands": False}
    assert studies.parse_signal_options({"horizons": "1, 5"}) == {"horizons": (1, 5), "entry": None}
    opts = studies.parse_holdout_options({"train_frac": 0.8, "short_windows": 5, "long_windows": "20, 30"})
    assert opts["train_frac"] == 0.8
    assert opts["candidates"] == [{"short_window": 5, "long_window": 20}, {"short_window": 5, "long_window": 30}]


# ------------------------------------------- Repeated, unknown, too long parameters
def _both_reject(study: str, api_params, static_params) -> str:
    r = _api(ENDPOINTS[study], api_params)
    assert r.status_code == 422, r.text
    with pytest.raises(ValueError) as exc:
        getattr(studies, study)(static_params, None)
    assert r.json()["detail"] == str(exc.value)
    return str(exc.value)


@pytest.mark.parametrize(("study", "name", "values"), [
    ("signal_study", "horizons", ["1", "7"]),
    ("monte_carlo", "n", ["10", "20"]),
    ("holdout", "short_windows", ["5,10", "5"]),
    ("signal_study", "symbol", ["SPY", "QQQ"]),          # also the backtest parameters
])
def test_repeated_parameter_with_different_values_is_rejected(study, name, values):
    base = {k: v for k, v in BASE.items() if k != name}
    api = list(base.items()) + [(name, v) for v in values]
    detail = _both_reject(study, api, {**base, name: values})
    assert name in detail and "repeated" in detail


def test_repeated_parameter_with_the_same_value_is_accepted():
    api = list(BASE.items()) + [("horizons", "1,5"), ("horizons", "1,5")]
    r = _api(ENDPOINTS["signal_study"], api)
    assert r.status_code == 200, r.text
    mine = studies.signal_study({**BASE, "horizons": ["1,5", "1,5"]}, None)
    assert _dump(r.json()) == _dump(mine) and [h["horizon"] for h in mine["horizons"]] == [1, 5]


@pytest.mark.parametrize(("study", "name", "suggestion"), [
    ("signal_study", "horizon", "horizons"),
    ("holdout", "short_window_s", "short_windows"),
    ("holdout", "longwindows", "long_windows"),
    ("monte_carlo", "seeds", "seed"),
    ("monte_carlo", "Method", "method"),
    ("signal_study", "position_size", "position_size_pct"),
])
def test_unknown_parameter_close_to_an_option_is_rejected_with_a_hint(study, name, suggestion):
    q = {**BASE, name: "5"}
    detail = _both_reject(study, q, q)
    assert repr(name) in detail and repr(suggestion) in detail


def test_unrelated_parameters_and_options_of_other_studies_are_ignored():
    # Like /api/backtest: a parameter that resembles no option (e.g. anti-cache) is ignored,
    # and another study's options do not give an error (the dashboard can send them all).
    q = {**BASE, "_": "1733059200", "horizons": "1,5", "n": "10", "train_frac": "0.6"}
    r = _api(ENDPOINTS["holdout"], q)
    assert r.status_code == 200, r.text
    assert _dump(r.json()) == _dump(studies.holdout(q, None))
    assert r.json()["split"]["train_bars"] == round(len_mock() * 0.6)


def test_backtest_parameter_names_match_the_api():
    import inspect

    import main

    # «request»: the request is needed to read the chosen strategy's fields.
    assert set(studies.BACKTEST_PARAMS) == set(inspect.signature(main.BacktestRequest.__init__).parameters) - {"self", "request"}


def test_long_values_are_rejected_before_int_and_echo_is_truncated():
    detail = _both_reject("monte_carlo", {**BASE, "n": "1" * 5000}, {**BASE, "n": "1" * 5000})
    assert "too long" in detail and "4300" not in detail and len(detail) < 200
    detail = _both_reject("holdout", {**BASE, "train_frac": "x" * 100}, {**BASE, "train_frac": "x" * 100})
    assert "'" + "x" * 40 + "…'" in detail and "x" * 41 not in detail
    detail = _both_reject("signal_study", {**BASE, "entry": "y" * 60}, {**BASE, "entry": "y" * 60})
    assert "y" * 41 not in detail and "…" in detail


# -------------------------------------------------------------- Limited signal events
def test_signal_events_are_limited_to_the_last_ones(monkeypatch):
    from strategy.quant_model import MovingAverageCrossover
    from strategy.research import signal_study as research_signal_study
    from utils.data_fetcher import generate_mock_ohlcv

    full = studies.signal_study(BASE, None)
    assert full["events_truncated"] is False and full["events_total"] == len(full["events"]) > 8
    monkeypatch.setattr(studies, "MAX_EVENTS", 8)
    r = _api(ENDPOINTS["signal_study"], BASE)
    mine = studies.signal_study(BASE, None)
    assert _dump(r.json()) == _dump(mine)
    assert mine["events_truncated"] is True and mine["events_total"] == full["events_total"]
    assert mine["events"] == full["events"][-8:]                      # the last ones, in order
    assert mine["horizons"] == full["horizons"]                      # the statistics use all the events
    # research.signal_study stays unchanged: it always returns all the events.
    data = generate_mock_ohlcv("SPY", "5y", "1d")
    from strategy.quant_model import StrategyParams
    raw = research_signal_study(MovingAverageCrossover(StrategyParams(short_window=10, long_window=30)), data,
                                entry="next_open")
    assert len(raw["events"]) == full["events_total"] and "events_total" not in raw


def test_signal_events_default_limit_keeps_the_response_small():
    q = {"symbol": "BTC-USD", "interval": "1h", "period": "2y", "short_window": "1", "long_window": "2",
         "horizons": "1,5,20,100,250"}
    out = studies.signal_study(q, None)
    assert out["events_truncated"] is True and out["events_total"] > studies.MAX_EVENTS == len(out["events"])
    assert len(json.dumps(out)) < 80_000


def test_studies_module_is_pure_for_pyodide():
    # In the browser there are no fastapi, config or network: no such import at module level.
    tree = ast.parse((Path(studies.__file__)).read_text(encoding="utf-8"))
    top = {a.name.split(".")[0] for n in tree.body if isinstance(n, ast.Import) for a in n.names}
    top |= {n.module.split(".")[0] for n in tree.body if isinstance(n, ast.ImportFrom) and n.module}
    assert top <= {"__future__", "difflib", "math", "re", "numpy", "pandas", "strategy"}, top


# =========================================================== Grid and several symbols
GRID_CELL_KEYS = {"short_window", "long_window", "total_return_pct", "cagr_pct", "sharpe_ratio",
                  "max_drawdown_pct", "num_trades", "round_trips", "sample_warning", "value"}
BH_KEYS = {"total_return_pct", "cagr_pct", "annual_volatility_pct", "sharpe_ratio", "max_drawdown_pct"}
GRID_KEYS = {"metric", "metric_key", "short_windows", "long_windows", "cells_count", "evaluated_count", "cells",
             "best", "start", "end", "bars", "bars_per_year", "buy_and_hold", "params", "note",
             "symbol", "interval", "period", "data_source"}
PARAMS_KEYS = {"initial_capital", "fee_bps", "slippage_bps", "execution", "position_size_pct", "stop_loss_pct",
               "take_profit_pct", "trailing_pct"}


def test_grid_response_shape():
    q = {**BASE, "short_windows": "5,20", "long_windows": "10,50,100", "metric": "total_return"}
    out = studies.grid(q, None)
    assert set(out) == GRID_KEYS
    assert out["metric"] == "total_return" and out["metric_key"] == "total_return_pct"
    assert out["short_windows"] == [5, 20] and out["long_windows"] == [10, 50, 100]
    # Only the pairs with short < long, in the order of the lists (short outer, long inner).
    assert [(c["short_window"], c["long_window"]) for c in out["cells"]] == [(5, 10), (5, 50), (5, 100),
                                                                            (20, 50), (20, 100)]
    assert out["cells_count"] == out["evaluated_count"] == 5
    for c in out["cells"]:
        assert set(c) == GRID_CELL_KEYS and c["value"] == c["total_return_pct"]
    assert out["best"] == max(out["cells"], key=lambda c: c["value"])
    assert set(out["buy_and_hold"]) == BH_KEYS and set(out["params"]) == PARAMS_KEYS
    assert out["note"] == studies.GRID_NOTE == 'in-sample choice: verify it in "Training and test"'
    assert out["symbol"] == "SPY" and out["data_source"] == "mock" and out["period"] == "5y"
    _python_types_only(out)
    assert json.loads(json.dumps(out)) == out


MULTI_ROW_KEYS = {"symbol", "data_source", "data_warning", "error", "start", "end", "bars", "bars_per_year", "final_equity",
                  "total_return_pct", "cagr_pct", "annual_volatility_pct", "sharpe_ratio", "sortino_ratio",
                  "max_drawdown_pct", "num_trades", "round_trips", "win_rate_pct", "exposure_pct",
                  "buy_and_hold_return_pct", "buy_and_hold", "excess_return_pct"}
MULTI_AVG_KEYS = {"symbol", "count", "mock_excluded", "total_return_pct", "cagr_pct", "sharpe_ratio", "max_drawdown_pct",
                  "num_trades", "win_rate_pct", "exposure_pct", "buy_and_hold_return_pct", "buy_and_hold",
                  "excess_return_pct"}


def test_multi_response_shape():
    q = {**BASE, "symbols": "SPY, qqq,BTC-USD"}
    out = studies.multi(q, {"SPY": None})
    assert set(out) == {"symbols", "rows", "average", "failed_count", "mock_count", "params", "note", "interval",
                        "period"}
    assert out["mock_count"] == 3 and all(r["data_warning"] is True for r in out["rows"])
    assert out["average"]["mock_excluded"] == 0          # all simulated: the average uses them all
    assert out["symbols"] == ["SPY", "QQQ", "BTC-USD"] and out["failed_count"] == 0
    assert [r["symbol"] for r in out["rows"]] == ["SPY", "QQQ", "BTC-USD"]
    for r in out["rows"]:
        assert set(r) == MULTI_ROW_KEYS and r["error"] is None and r["data_source"] == "mock"
        assert set(r["buy_and_hold"]) == BH_KEYS
        assert r["excess_return_pct"] == round(r["total_return_pct"] - r["buy_and_hold"]["total_return_pct"], 2)
    avg = out["average"]
    assert set(avg) == MULTI_AVG_KEYS and avg["symbol"] == "average" and avg["count"] == 3
    assert avg["total_return_pct"] == round(sum(r["total_return_pct"] for r in out["rows"]) / 3, 2)
    assert avg["buy_and_hold"]["sharpe_ratio"] == round(
        sum(r["buy_and_hold"]["sharpe_ratio"] for r in out["rows"]) / 3, 3)
    assert set(out["params"]) == PARAMS_KEYS and "simple average" in out["note"]
    _python_types_only(out)
    assert studies.multi_symbols(q) == ["SPY", "QQQ", "BTC-USD"]


def _cell(out: dict, s: int, lw: int) -> dict:
    return next(c for c in out["cells"] if (c["short_window"], c["long_window"]) == (s, lw))


def _same_metrics(cell: dict, metrics: dict) -> None:
    # Same tolerance as test_vectorized_sma_grid_matches_loop (rounding to 2 decimals).
    for k in ("total_return_pct", "cagr_pct", "max_drawdown_pct"):
        assert cell[k] == pytest.approx(metrics[k], abs=0.011), k
    assert cell["sharpe_ratio"] == pytest.approx(metrics["sharpe_ratio"], abs=1e-3)
    assert cell["num_trades"] == metrics["num_trades"]
    assert cell["round_trips"] == metrics["round_trips"]
    assert cell["sample_warning"] is metrics["sample_warning"] is (metrics["round_trips"] < 30)


@pytest.mark.parametrize("extra", [{}, {"execution": "close", "fee_bps": "12"}, {"slippage_bps": "4"},
                                   {"position_size_pct": "60"}, {"stop_loss_pct": "5"}])
def test_grid_cell_20_50_matches_the_single_backtest(extra):
    from web import static_api

    q = {**BASE, "short_window": "20", "long_window": "50", **extra}
    single = static_api.backtest(q, None)
    # Longest = 50: the grid starts from the 20/50 warm-up, like the backtest alone.
    out = studies.grid({**q, "short_windows": "5,10,20", "long_windows": "30,50"}, None)
    _same_metrics(_cell(out, 20, 50), single["metrics"])
    assert out["start"] == single["metrics"]["start"] and out["bars"] == single["metrics"]["bars"]
    for k in BH_KEYS:
        assert out["buy_and_hold"][k] == single["benchmark_metrics"][k]


def test_grid_cells_share_one_period_with_its_buy_and_hold():
    from strategy.quant_model import MovingAverageCrossover, StrategyParams
    from utils.data_fetcher import generate_mock_ohlcv

    out = studies.grid({**BASE, "short_windows": "5,20", "long_windows": "50,200"}, None)
    data = generate_mock_ohlcv("SPY", "5y", "1d")
    assert out["start"] == data.index[199].strftime("%Y-%m-%d") and out["bars"] == len(data) - 199
    r = MovingAverageCrossover(StrategyParams(short_window=20, long_window=50, fee_bps=5)).backtest(
        data, bars_per_year=252, start=data.index[199])
    _same_metrics(_cell(out, 20, 50), r.metrics)
    assert out["buy_and_hold"]["total_return_pct"] == r.metrics["buy_and_hold_return_pct"]


def test_grid_fees_change_the_cells():
    q = {**BASE, "short_windows": "5,10,20", "long_windows": "30,50", "metric": "total_return"}
    free, costly = studies.grid({**q, "fee_bps": "0"}, None), studies.grid({**q, "fee_bps": "50"}, None)
    for a, b in zip(free["cells"], costly["cells"]):
        assert a["num_trades"] == b["num_trades"] > 0
        assert b["total_return_pct"] < a["total_return_pct"]
    # Buy & Hold pays only the entry commission.
    assert costly["buy_and_hold"]["total_return_pct"] < free["buy_and_hold"]["total_return_pct"]
    assert free["params"]["fee_bps"] == 0 and costly["params"]["fee_bps"] == 50


def test_grid_metric_picks_value_and_best():
    q = {**BASE, "short_windows": "5,10,20", "long_windows": "30,50,100"}
    for metric, key in studies.GRID_METRICS.items():
        out = studies.grid({**q, "metric": metric}, None)
        assert all(c["value"] == c[key] for c in out["cells"])
        assert out["best"]["value"] == max(c[key] for c in out["cells"])
    assert studies.grid(q, None)["metric"] == "sharpe"


def test_grid_cell_beyond_the_data_is_null():
    out = studies.grid({**BASE, "period": "1y", "short_windows": "10", "long_windows": "50,400"}, None)
    assert out["cells_count"] == 2 and out["evaluated_count"] == 1
    far = _cell(out, 10, 400)
    assert far["value"] is None and far["total_return_pct"] is None and out["best"]["long_window"] == 50
    with pytest.raises(ValueError, match="No evaluable pair"):
        studies.grid({**BASE, "period": "1y", "short_windows": "10", "long_windows": "400"}, None)


@pytest.mark.parametrize(("extra", "match"), [
    ({"short_windows": ",".join(map(str, range(1, 31))), "long_windows": ",".join(map(str, range(31, 61)))},
     "Too many cells: 900 pairs"),
    ({"short_windows": "100", "long_windows": "50"}, "No cell"),
    ({"metric": "calmar"}, "metric must be one of"),
    ({"long_windows": "1000"}, "long_windows"),
])
def test_grid_rejects_bad_options(extra, match):
    with pytest.raises(ValueError, match=match):
        studies.grid({**BASE, **extra}, None)


def test_grid_with_400_cells_is_accepted():
    shorts = ",".join(map(str, range(1, 21)))
    longs = ",".join(map(str, range(21, 41)))
    out = studies.grid({**BASE, "short_windows": shorts, "long_windows": longs}, None)
    assert out["cells_count"] == 400 == out["evaluated_count"]


def test_grid_has_no_lookahead():
    # Flat price, then a jump at the close of bar 80 that stays: the short average crosses the
    # long one exactly on that bar. With position = signal of t-1 the jump is not gained:
    # only commissions (entry and, when the averages realign, exit). A look-ahead
    # (position = signal of t) would gain 50%.
    from strategy.quant_model import StrategyParams

    idx = pd.date_range("2022-01-03", periods=200, freq="B")
    close = np.where(np.arange(200) < 80, 100.0, 150.0)
    df = pd.DataFrame({"open": np.r_[100.0, close[:-1]], "high": close, "low": close, "close": close,
                       "volume": 1.0}, index=idx)
    df["high"] = np.maximum(df["open"], df["close"])
    df["low"] = np.minimum(df["open"], df["close"])
    for execution in ("next_open", "close"):
        opts = studies.parse_grid_options({"short_windows": "2,5", "long_windows": "10,20",
                                           "metric": "total_return"})
        out = studies.run_grid(StrategyParams(fee_bps=10, execution=execution), df, 252, opts)
        for c in out["cells"]:
            assert 1 <= c["num_trades"] <= 2, c
            assert c["total_return_pct"] == pytest.approx(((1 - 0.001) ** c["num_trades"] - 1) * 100, abs=0.011), c
        assert out["buy_and_hold"]["total_return_pct"] > 40


def test_grid_cells_do_not_change_when_only_later_bars_change():
    # Truncation: the grid on data[:k] is the same if the bars after k are different.
    from strategy.quant_model import StrategyParams
    from utils.data_fetcher import generate_mock_ohlcv

    data = generate_mock_ohlcv("SPY", "5y", "1d")
    opts = studies.parse_grid_options({"short_windows": "5,10", "long_windows": "20,50"})
    k = 700
    changed = data.copy()
    changed.iloc[k:, :] = changed.iloc[k:, :].to_numpy()[::-1] * 1.7
    a = studies.run_grid(StrategyParams(), data.iloc[:k], 252, opts)
    b = studies.run_grid(StrategyParams(), changed.iloc[:k], 252, opts)
    assert a == b
    # And every cell on data[:k] is the backtest alone on data[:k] (from the same start).
    from strategy.quant_model import MovingAverageCrossover

    for c in a["cells"]:
        r = MovingAverageCrossover(StrategyParams(short_window=c["short_window"], long_window=c["long_window"]))
        _same_metrics(c, r.backtest(data.iloc[:k], bars_per_year=252, start=data.index[49]).metrics)


def test_grid_in_blocks_gives_the_same_json(monkeypatch):
    q = {**BASE, "period": "2y", "short_windows": "5,10,20", "long_windows": "30,50,100"}
    one = studies.grid(q, None)
    monkeypatch.setattr(studies, "GRID_MAX_MATRIX", 1000)          # one block for a few pairs
    assert studies.grid(q, None) == one


# ----------------------------------------------------------------------- Multiple symbols
@pytest.mark.parametrize("extra", [{}, {"execution": "close", "fee_bps": "8"}, {"position_size_pct": "40"},
                                   {"period": "2y", "trailing_pct": "7"}])
def test_multi_rows_equal_the_single_backtest(extra):
    from web import static_api

    q = {**BASE, "symbols": "SPY,qqq,BTC-USD", **extra}
    out = studies.multi(q, None)
    for row, sym in zip(out["rows"], ["SPY", "qqq", "BTC-USD"]):
        single = static_api.backtest({**q, "symbol": sym}, None)
        assert row["symbol"] == single["symbol"] and row["data_source"] == single["data_source"]
        assert {k: row[k] for k in studies.MULTI_ROW_METRICS} == \
            {k: single["metrics"][k] for k in studies.MULTI_ROW_METRICS}
        assert row["buy_and_hold"] == single["benchmark_metrics"]
    assert out["interval"] == "1d" and out["period"] == q.get("period", "5y")


def test_multi_uses_the_snapshot_of_each_symbol():
    from utils.data_fetcher import generate_mock_ohlcv
    from web import static_api

    csv = generate_mock_ohlcv("OTHER", "10y", "1d").to_csv()
    q = {**BASE, "symbols": "spy,QQQ"}
    out = studies.multi(q, {"SPY": csv, "qqq": None})
    assert [r["data_source"] for r in out["rows"]] == ["snapshot", "mock"]
    single = static_api.backtest({**q, "symbol": "spy"}, csv)
    assert out["rows"][0]["total_return_pct"] == single["metrics"]["total_return_pct"]


def test_multi_failing_symbol_does_not_stop_the_others():
    # 1 year: 252 mock bars for SPY (too few for the SMA 300), 365 for BTC-USD.
    q = {**BASE, "period": "1y", "short_window": "10", "long_window": "300", "symbols": "SPY,BTC-USD"}
    out = studies.multi(q, None)
    bad, good = out["rows"]
    assert bad["error"] and "Insufficient" in bad["error"] and bad["total_return_pct"] is None
    assert set(bad) == MULTI_ROW_KEYS and bad["buy_and_hold"] is None and bad["data_source"] is None
    assert good["error"] is None and good["bars"] > 0
    assert out["failed_count"] == 1 and out["average"]["count"] == 1
    assert out["average"]["total_return_pct"] == good["total_return_pct"]
    none = studies.multi({**q, "symbols": "SPY,QQQ"}, None)
    assert none["average"] is None and none["failed_count"] == 2


def test_multi_bad_snapshot_is_an_error_row_too():
    out = studies.multi({**BASE, "symbols": "SPY,QQQ"}, {"SPY": "not,a,csv\n1,2"})
    assert out["rows"][0]["error"] and out["rows"][1]["error"] is None


@pytest.mark.parametrize(("value", "match"), [
    (None, "symbols: give 1 to 6"),
    ("", "symbols: give 1 to 6"),
    ("SPY,,QQQ", "no empty entries"),
    ("A,B,C,D,E,F,G", "at most 6 symbols, received 7"),
    ("SPY,spy", "repetitions"),
    ("X" * 21, "1 to 20 characters"),
])
def test_multi_rejects_bad_symbols(value, match):
    q = {**BASE} if value is None else {**BASE, "symbols": value}
    with pytest.raises(ValueError, match=match):
        studies.multi(q, None)
    with pytest.raises(ValueError, match=match):
        studies.multi_symbols(q)


# ------------------------------------------------------------- GET /api/backtest/grid (B1)
GRID_PARITY = [
    {},
    {"short_windows": "5,10,20", "long_windows": "30,50", "metric": "total_return", "fee_bps": "0"},
    {"metric": "max_drawdown", "execution": "close", "slippage_bps": "3"},
    {"metric": "cagr", "position_size_pct": "50", "short_windows": "5,20", "long_windows": "50,100"},
    {"period": "2y", "symbol": "BTC-USD", "short_windows": "5,10", "long_windows": "20,400"},
]


@pytest.mark.parametrize("extra", GRID_PARITY)
def test_grid_api_and_static_give_byte_identical_json(extra):
    q = {**BASE, **extra}
    r = _api(ENDPOINTS["grid"], q)
    assert r.status_code == 200, r.text
    mine = studies.grid(q, None)
    assert _dump(r.json()) == _dump(mine)
    _python_types_only(mine)


def test_grid_cell_20_50_matches_api_backtest():
    import main

    q = {**BASE, "short_window": "20", "long_window": "50", "fee_bps": "7"}
    with TestClient(main.app) as client:
        single = client.get("/api/backtest", params=q).json()
        out = client.get(ENDPOINTS["grid"], params={**q, "short_windows": "5,10,20", "long_windows": "20,30,50"})
    assert out.status_code == 200, out.text
    out = out.json()
    _same_metrics(_cell(out, 20, 50), single["metrics"])
    assert out["start"] == single["metrics"]["start"]
    assert out["buy_and_hold"] == {k: single["benchmark_metrics"][k] for k in BH_KEYS}
    assert out["note"] == 'in-sample choice: verify it in "Training and test"'


@pytest.mark.parametrize("extra", [
    {"short_windows": ",".join(map(str, range(1, 31))), "long_windows": ",".join(map(str, range(31, 61)))},
    {"short_windows": "100", "long_windows": "50"},
    {"metric": "calmar"},
    {"short_windows": "5,5"},
    {"period": "1y", "short_windows": "10", "long_windows": "400"},
    {"metrc": "sharpe"},
])
def test_grid_api_and_static_reject_with_the_same_text(extra):
    q = {**BASE, **extra}
    r = _api(ENDPOINTS["grid"], q)
    assert r.status_code == 422, r.text
    with pytest.raises(ValueError) as exc:
        studies.grid(q, None)
    assert r.json()["detail"] == str(exc.value)


def test_grid_waits_for_the_study_gate():
    import main

    assert main._STUDY_GATE.acquire(blocking=False)
    try:
        with TestClient(main.app) as client:
            r = client.get(ENDPOINTS["grid"], params=BASE)
            assert r.status_code == 503 and r.json()["detail"] == main.STUDY_BUSY_DETAIL
            assert r.headers["retry-after"] == "5"
            # Wrong options: 422 at once, even with the study busy.
            assert client.get(ENDPOINTS["grid"], params={**BASE, "metric": "x"}).status_code == 422
    finally:
        main._STUDY_GATE.release()
    assert _api(ENDPOINTS["grid"], BASE).status_code == 200
    assert not main._STUDY_GATE.locked()


def test_grid_is_public_like_the_studies():
    import main

    # conftest sets CONTROL_API_KEY: without X-API-Key the grid answers anyway (public read).
    assert main.settings.control_api_key
    assert _api(ENDPOINTS["grid"], BASE).status_code == 200


# ------------------------------------------------------------ GET /api/backtest/multi (B2)
MULTI_PARITY = [
    {"symbols": "SPY"},
    {"symbols": "SPY, qqq ,BTC-USD,ETH-USD,AAPL,MSFT"},
    {"symbols": "SPY,BTC-USD", "execution": "close", "fee_bps": "9", "position_size_pct": "70"},
    {"symbols": "SPY,BTC-USD", "period": "1y", "short_window": "10", "long_window": "300"},   # SPY fails
    {"symbols": "BTC-USD,SPY", "interval": "1h", "period": "60d", "stop_loss_pct": "3"},
]


@pytest.mark.parametrize("extra", MULTI_PARITY)
def test_multi_api_and_static_give_byte_identical_json(extra):
    q = {**BASE, **extra}
    r = _api(ENDPOINTS["multi"], q)
    assert r.status_code == 200, r.text
    mine = studies.multi(q, None)
    assert _dump(r.json()) == _dump(mine)
    _python_types_only(mine)


def test_multi_rows_equal_api_backtest_of_each_symbol():
    import main

    q = {**BASE, "symbols": "SPY,qqq,BTC-USD", "fee_bps": "6"}
    with TestClient(main.app) as client:
        out = client.get(ENDPOINTS["multi"], params=q).json()
        for row, sym in zip(out["rows"], ["SPY", "qqq", "BTC-USD"]):
            single = client.get("/api/backtest", params={**q, "symbol": sym}).json()
            assert row["symbol"] == single["symbol"] and row["data_source"] == single["data_source"]
            assert {k: row[k] for k in studies.MULTI_ROW_METRICS} == \
                {k: single["metrics"][k] for k in studies.MULTI_ROW_METRICS}
            assert row["buy_and_hold"] == single["benchmark_metrics"]
    assert out["average"]["count"] == 3 and out["failed_count"] == 0


def test_multi_symbol_that_breaks_the_source_does_not_stop_the_others(monkeypatch):
    import main

    real = main.engine.fetcher.get_ohlcv_with_info

    def flaky(symbol, *args, **kwargs):
        if symbol.upper() == "QQQ":
            raise RuntimeError("Yahoo does not respond")
        return real(symbol, *args, **kwargs)

    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", flaky)
    seen = []
    monkeypatch.setattr(main.logger, "exception", lambda msg, *a, **k: seen.append((msg % a, sys.exc_info()[1])))
    r = _api(ENDPOINTS["multi"], {**BASE, "symbols": "SPY,QQQ,BTC-USD"})
    assert r.status_code == 200, r.text
    rows = r.json()["rows"]
    # In the public response only the type and a generic text; the detail goes in the server's log.
    assert rows[1]["error"] == "RuntimeError: " + studies.MULTI_UNEXPECTED_ERROR and rows[1]["total_return_pct"] is None
    assert "Yahoo" not in r.text
    assert len(seen) == 1 and "QQQ" in seen[0][0] and str(seen[0][1]) == "Yahoo does not respond"
    assert rows[0]["error"] is None and rows[2]["error"] is None
    assert r.json()["failed_count"] == 1 and r.json()["average"]["count"] == 2
    assert not main._STUDY_GATE.locked()


@pytest.mark.parametrize("extra", [
    {},
    {"symbols": ""},
    {"symbols": "SPY,,QQQ"},
    {"symbols": "A,B,C,D,E,F,G"},
    {"symbols": "SPY,spy"},
    {"symbols": "X" * 21},
    {"symbols": "S" * 400},
    {"symbol": "SPY", "simbols": "SPY"},
])
def test_multi_api_and_static_reject_with_the_same_text(extra):
    q = {**BASE, **extra}
    r = _api(ENDPOINTS["multi"], q)
    assert r.status_code == 422, r.text
    with pytest.raises(ValueError) as exc:
        studies.multi(q, None)
    assert r.json()["detail"] == str(exc.value)


def test_multi_waits_for_the_study_gate():
    import main

    q = {**BASE, "symbols": "SPY,QQQ"}
    assert main._STUDY_GATE.acquire(blocking=False)
    try:
        with TestClient(main.app) as client:
            r = client.get(ENDPOINTS["multi"], params=q)
            assert r.status_code == 503 and r.json()["detail"] == main.STUDY_BUSY_DETAIL
            assert r.headers["retry-after"] == "5"
            assert client.get(ENDPOINTS["multi"], params=BASE).status_code == 422     # symbols is missing
    finally:
        main._STUDY_GATE.release()
    assert _api(ENDPOINTS["multi"], q).status_code == 200
    assert not main._STUDY_GATE.locked()


# ------------------------------------------------- Static site modules
# Project modules that web/studies.py may import only on the server (none, for now): if one day
# one were needed, it must be written here with the reason, and the static site must not reach that line.
STUDIES_SERVER_ONLY: set[str] = set()
_PROJECT_PACKAGES = ("strategy", "web", "utils", "core", "backtest", "execution")


def _module_imports(path: Path) -> set[str]:
    """All the modules imported by the file, also inside functions (local imports), as dotted names."""
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.add(node.module)
            # `from web import studies`: `web.studies` is a module, not a name in web/__init__.py.
            out |= {f"{node.module}.{a.name}" for a in node.names}
    return out


def _module_file(root: Path, module: str) -> str | None:
    rel = module.replace(".", "/")
    if (root / f"{rel}.py").is_file():
        return f"{rel}.py"
    if (root / rel / "__init__.py").is_file():
        return f"{rel}/__init__.py"
    return None                                  # a name inside a module (e.g. strategy.research.monte_carlo)


def test_every_project_module_reached_by_studies_is_in_the_static_site():
    # The static site loads only PY_FILES: an import of strategy.*, web.* or utils.* (even inside a
    # function, even indirect) that is missing there breaks the function in the browser with ModuleNotFoundError.
    from tools import build_static_site

    root = Path(build_static_site.ROOT)
    site = set(build_static_site.PY_FILES) | set(build_static_site.OPTIONAL_PY_FILES)
    todo, seen, missing = ["web/studies.py"], set(), []
    while todo:
        rel = todo.pop()
        if rel in seen:
            continue
        seen.add(rel)
        for module in _module_imports(root / rel):
            if not module.startswith(_PROJECT_PACKAGES) or module in STUDIES_SERVER_ONLY:
                continue
            target = _module_file(root, module)
            if target is None:
                continue
            if target not in site:
                missing.append((rel, module))
            else:
                todo.append(target)
    assert not missing, missing


# ---------------------------------------- Grid: slow branch (one backtest per cell), at most 40
_CELLS_41 = {"short_windows": "1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31,"
                              "32,33,34,35,36,37,38,39,40,41", "long_windows": "60"}


@pytest.mark.parametrize("slow", [{"stop_loss_pct": "5"}, {"position_size_pct": "50"}, {"trailing_pct": "8"},
                                  {"take_profit_pct": "20"}])
def test_slow_grid_over_40_cells_is_rejected_with_the_same_text(slow):
    q = {**BASE, **_CELLS_41, **slow}
    detail = _both_reject_grid(q)
    assert "41 cells" in detail and "at most 40" in detail and "a backtest of its own" in detail
    # Without share and exits the same 41 cells work (single matrix).
    assert studies.grid({**BASE, **_CELLS_41}, None)["cells_count"] == 41


def _both_reject_grid(q) -> str:
    import main

    assert not main._STUDY_GATE.locked()
    r = _api(ENDPOINTS["grid"], q)
    assert r.status_code == 422, r.text
    with pytest.raises(ValueError) as exc:
        studies.grid(q, None)
    assert r.json()["detail"] == str(exc.value)
    assert not main._STUDY_GATE.locked()
    return str(exc.value)


def test_slow_grid_with_40_cells_is_accepted():
    q = {**BASE, "short_windows": ",".join(map(str, range(1, 41))), "long_windows": "60", "stop_loss_pct": "5"}
    out = studies.grid(q, None)
    assert out["cells_count"] == 40 == out["evaluated_count"]


def test_slow_grid_also_has_a_cells_times_bars_budget(monkeypatch):
    monkeypatch.setattr(studies, "GRID_SLOW_MAX_MATRIX", 10 * 1000)
    q = {**BASE, "short_windows": "5,10,15,20,25,30,35,40,45,50,55", "long_windows": "60",
         "position_size_pct": "50"}                                    # 11 cells, 1260 bars > 10 000
    detail = _both_reject_grid(q)
    assert "11 cells" in detail and "at most 7" in detail and "with 1260 bars" in detail
    assert studies.grid({**q, "short_windows": "5,10,15,20,25,30,35"}, None)["cells_count"] == 7


# ------------------------------- Grid: long windows that would leave fewer than 30 evaluated bars
def test_grid_long_window_close_to_the_data_length_is_null():
    from utils.data_fetcher import generate_mock_ohlcv

    data = generate_mock_ohlcv("SPY", "1y", "1d")
    n = len(data)
    q = {**BASE, "period": "1y", "short_windows": "5,10", "long_windows": "20,251"}
    out = studies.grid(q, None)
    # The 251 would leave 2 bars: excluded from the common start, which stays the 20's.
    assert out["start"] == data.index[19].strftime("%Y-%m-%d") and out["bars"] == n - 19
    assert [c["value"] is None for c in out["cells"]] == [False, True, False, True]
    assert out["evaluated_count"] == 2 and out["best"]["long_window"] == 20
    assert _dump(_api(ENDPOINTS["grid"], q).json()) == _dump(out)
    # At the limit: with n bars the maximum long is n − 29 (30 bars evaluated), one more is null.
    edge = studies.grid({**q, "long_windows": f"{n - 29},{n - 28}"}, None)
    assert [c["value"] is None for c in edge["cells"]] == [False, True, False, True]
    assert edge["bars"] == studies.GRID_MIN_BARS == 30


def test_grid_without_any_cell_with_30_bars_is_422():
    q = {**BASE, "period": "1y", "short_windows": "5,10", "long_windows": "251"}
    r = _api(ENDPOINTS["grid"], q)
    assert r.status_code == 422
    with pytest.raises(ValueError) as exc:
        studies.grid(q, None)
    assert r.json()["detail"] == str(exc.value)
    assert "No evaluable pair" in str(exc.value) and "30 evaluated bars" in str(exc.value)



# ------------------------------------------- Multiple symbols: rows with simulated data outside the average
def test_multi_mock_row_stays_out_of_the_average_when_others_have_real_data(monkeypatch):
    import dataclasses

    import main

    real = main.engine.fetcher.get_ohlcv_with_info

    def partly_real(symbol, *args, **kwargs):
        data, info = real(symbol, *args, **kwargs)
        # Fake: «real» data for all except QQQ, which stays on the simulated series (fallback).
        return data, info if symbol.upper() == "QQQ" else dataclasses.replace(info, source="yahoo")

    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", partly_real)
    out = _api(ENDPOINTS["multi"], {**BASE, "symbols": "SPY,QQQ,BTC-USD"}).json()
    spy, qqq, btc = out["rows"]
    assert (spy["data_warning"], qqq["data_warning"], btc["data_warning"]) == (False, True, False)
    assert qqq["data_source"] == "mock" and qqq["total_return_pct"] is not None   # the row stays, with the warning
    assert out["mock_count"] == 1
    avg = out["average"]
    assert avg["count"] == 2 and avg["mock_excluded"] == 1
    assert avg["total_return_pct"] == round((spy["total_return_pct"] + btc["total_return_pct"]) / 2, 2)
    assert "simulated" in out["note"]


def test_multi_static_symbol_without_snapshot_stays_out_of_the_average():
    from utils.data_fetcher import generate_mock_ohlcv

    snaps = {s: generate_mock_ohlcv(s + "X", "10y", "1d").to_csv() for s in ("SPY", "BTC-USD")}
    out = studies.multi({**BASE, "symbols": "SPY,QQQ,BTC-USD"}, snaps)
    assert [r["data_source"] for r in out["rows"]] == ["snapshot", "mock", "snapshot"]
    assert [r["data_warning"] for r in out["rows"]] == [False, True, False]
    assert out["mock_count"] == 1 and out["average"]["count"] == 2 and out["average"]["mock_excluded"] == 1
    rows = out["rows"]
    assert out["average"]["sharpe_ratio"] == round((rows[0]["sharpe_ratio"] + rows[2]["sharpe_ratio"]) / 2, 3)


def test_multi_error_row_has_no_data_warning():
    q = {**BASE, "period": "1y", "short_window": "10", "long_window": "300", "symbols": "SPY,BTC-USD"}
    bad, good = studies.multi(q, None)["rows"]
    assert bad["data_warning"] is None and good["data_warning"] is True


# --------------------------------------- Multiple symbols: same rule as the snapshots' names
@pytest.mark.parametrize("bad", ["BAD SYMBOL", "A..B", "SPY/QQQ", "ÀB", "a$b", "X" * 21])
def test_multi_invalid_symbol_is_422_with_the_same_text(bad):
    q = {**BASE, "symbols": f"SPY,{bad}"}
    r = _api(ENDPOINTS["multi"], q)
    assert r.status_code == 422, r.text
    with pytest.raises(ValueError) as exc:
        studies.multi(q, None)
    assert r.json()["detail"] == str(exc.value)
    assert "invalid symbol" in str(exc.value) and "1 to 20 characters" in str(exc.value)


def test_multi_accepts_the_symbols_the_snapshots_accept():
    from web.static_api import snapshot_name

    syms = ["^GSPC", "EURUSD=X", "brk.b", "BTC-USD", "0700.HK"]
    assert studies.multi_symbols({"symbols": ",".join(syms)}) == [s.upper() for s in syms]
    for s in syms:
        snapshot_name(s)                                  # the same rule, no error



def test_multi_unexpected_error_text_is_generic_and_on_error_sees_the_exception():
    from strategy.quant_model import StrategyParams
    from utils.data_fetcher import generate_mock_ohlcv

    def load(symbol):
        if symbol == "QQQ":
            raise KeyError("/path/secret")
        if symbol == "AAPL":
            raise ValueError("Insufficient data: need at least 50 bars, received 3.")
        return generate_mock_ohlcv(symbol, "2y", "1d"), 252, "mock"

    seen = []
    out = studies.run_multi(StrategyParams(), {"symbols": ("SPY", "QQQ", "AAPL")}, load,
                            on_error=lambda sym, exc: seen.append((sym, type(exc).__name__)))
    errors = [r["error"] for r in out["rows"]]
    assert errors[0] is None and errors[1] == "KeyError: " + studies.MULTI_UNEXPECTED_ERROR
    assert "secret" not in json.dumps(out)
    assert errors[2] == "Insufficient data: need at least 50 bars, received 3."     # ValueError: the text stays
    assert seen == [("QQQ", "KeyError")]                                             # only the unexpected errors


# ------------------------------------------- Options of grid and multi in the other studies (STUDY_OPTIONS)
@pytest.mark.parametrize("study", ["holdout", "monte_carlo", "signal_study", "grid"])
def test_symbols_and_metric_are_ignored_by_the_other_studies(study):
    # `symbols` is an option of multi and `metric` of the grid: in the other studies they are ignored, even
    # with values that there would be errors (`symbols` used to give 422 «maybe 'symbol'?»).
    q = {**BASE, "symbols": "A..B,,", **({} if study == "grid" else {"metric": "calmar"})}
    r = _api(ENDPOINTS[study], q)
    assert r.status_code == 200, r.text
    assert _dump(r.json()) == _dump(getattr(studies, study)(q, None))
    assert "symbols" in studies.STUDY_OPTIONS and "metric" in studies.STUDY_OPTIONS


@pytest.mark.parametrize("study", ["grid", "holdout", "multi"])
def test_metrics_is_rejected_with_a_hint_to_metric(study):
    q = {**BASE, "metrics": "sharpe", "symbols": "SPY"}
    detail = _both_reject(study, q, q)
    assert detail == "Unknown parameter 'metrics': maybe 'metric'?"


def test_grid_lists_are_limited_by_text_length_and_cells_not_by_count():
    # With 300 characters at most a list has about 100 values: the limit that counts is the 400 cells.
    shorts = ",".join(map(str, range(1, 101)))                          # 291 characters, 100 values
    assert len(shorts) <= studies.MAX_TEXT
    with pytest.raises(ValueError, match="Too many cells: 500 pairs"):
        studies.parse_grid_options({"short_windows": shorts, "long_windows": "101,102,103,104,105"})
    with pytest.raises(ValueError, match="too long"):
        studies.parse_grid_options({"short_windows": shorts + ",101,102,103"})
    assert len(studies.parse_grid_options({"short_windows": shorts, "long_windows": "101,102,103,104"})["pairs"]) \
        == 400


def test_slow_grid_limit_uses_the_bot_default_position_size(monkeypatch):
    # Without position_size_pct in the query the bot's POSITION_SIZE_PCT applies: if it is 50 every cell is a
    # backtest of its own even without exits, and 41 cells give 422 (in the static site the default is 100).
    from dataclasses import replace

    import main

    monkeypatch.setattr(main, "settings", replace(main.settings, position_size_pct=50.0))
    r = _api(ENDPOINTS["grid"], {**BASE, **_CELLS_41})
    assert r.status_code == 422, r.text
    assert "41 cells" in r.json()["detail"] and "at most 40" in r.json()["detail"]
    assert not main._STUDY_GATE.locked()
    assert _api(ENDPOINTS["grid"], {**BASE, **_CELLS_41, "position_size_pct": "100"}).status_code == 200


# ------------------------------------- Genetic search in the holdout
GENETIC = {**BASE, "method": "genetic"}


@pytest.mark.parametrize(("extra", "detail"), [
    ({"method": "random"}, "method must be one of grid, genetic, received 'random'"),
    ({"method": "genetic", "seed": "-1"}, "seed must be an integer between 0 and 4294967295, received '-1'"),
    ({"method": "genetic", "seed": "4294967296"}, "seed must be an integer between 0 and 4294967295, received '4294967296'"),
    ({"method": "genetic", "short_windows": "100,60", "long_windows": "50,60"},
     "No combination: with method=genetic the minimum short < maximum long is required (short_windows and long_windows)."),
])
def test_holdout_genetic_errors_have_the_contract_text(extra, detail):
    q = {**BASE, **extra}
    assert _both_reject("holdout", q, q) == detail


def test_holdout_genetic_response_shape():
    out = studies.holdout(GENETIC, None)
    assert out["method"] == "genetic" and out["objective"] == "jesse"
    g = out["genetic"]
    assert set(g) == {"seed", "population", "generations", "elite", "tournament", "mutation_rate", "space",
                      "history", "evaluations", "valid", "shown"}
    assert (g["seed"], g["population"], g["generations"], g["elite"], g["tournament"], g["mutation_rate"]) == \
        (studies.HOLDOUT_SEED_DEFAULT, 16, 10, 2, 3, 0.2) == (12345, studies.GENETIC_POPULATION,
                                                              studies.GENETIC_GENERATIONS, 2, 3, 0.2)
    # Intervals from the default lists: short 5–50, long 50–200.
    assert g["space"] == {"short_window": [5, 50], "long_window": [50, 200]}
    assert len(g["history"]) == 10 and g["valid"] <= g["evaluations"] <= 16 * 11
    assert out["candidates_count"] == g["valid"] and g["shown"] == len(out["candidates"]) <= studies.GENETIC_SHOWN
    assert out["chosen_index"] == 0 and out["candidates"][0]["parameters"] == out["chosen"]
    assert "amounts to choosing on the test" in out["note"]
    # Same keys as the grid, plus method and genetic.
    grid = studies.holdout(BASE, None)
    assert set(out) == set(grid) and grid["method"] == "grid" and grid["genetic"] is None


# Split dates with «today» = 08/12/2026, the day the fingerprints below were written.
_DATES_DEFAULT_SPLIT = {"train_start": "2022-02-09", "training_evaluated_from": "2022-11-15",
                        "train_end": "2025-06-26", "test_start": "2025-06-27", "test_end": "2026-12-08"}
_DATES_SPLIT_0_6 = {"train_start": "2022-02-09", "training_evaluated_from": "2022-06-28",
                    "train_end": "2025-01-01", "test_start": "2025-01-02", "test_end": "2026-12-08"}


def _without_new_param_fields(x):
    """`x` without the keys `rating_filter` and `trailing_channel_bars` (new, off fields of the parameters echo), at every level."""
    if isinstance(x, dict):
        return {k: _without_new_param_fields(v) for k, v in x.items() if k not in ("rating_filter", "trailing_channel_bars")}
    if isinstance(x, list):
        return [_without_new_param_fields(v) for v in x]
    return x


@pytest.mark.parametrize("today", ["2026-12-08 15:30", "2026-12-08 00:00", None, "2027-07-01 09:00",
                                   "2025-02-28 23:59", "2026-12-06 12:00"])
def test_holdout_grid_is_byte_identical_to_the_earlier_one_plus_method(monkeypatch, today):
    # Fingerprints of studies.holdout's JSON before this change (equal with pandas 2.3, pandas 3.0.2 and
    # NumPy 2.4): the grid does not change, only "method": "grid" and "genetic": null are added.
    # The compared JSON contains the split's five dates, which follow «today» (the mock series' index
    # ends at the current date): the fingerprints are valid only with «today» = 08/12/2026, the day on
    # which they were written, and from 09/12/2026 the test failed everywhere. With that date (`utc_now`
    # moved as in the golden genetic test) the JSON is compared byte for byte as it is; with the
    # others (None = real today) it is checked that only those dates change: put back those
    # of 08/12/2026, the fingerprint is the same. The fingerprints must not be rewritten.
    import hashlib

    import utils.data_fetcher as fetcher

    if today is not None:
        monkeypatch.setattr(fetcher, "utc_now", lambda: pd.Timestamp(today))
    for extra, dates_at_2026_12_08, digest in [
        ({}, _DATES_DEFAULT_SPLIT, "095ec8cb25ccde1a7d92010878bc8b6b5e4c1f4d9cb5d6b3f828937c325f59f0"),
        ({"objective": "sharpe", "train_frac": "0.6", "short_windows": "5,20", "long_windows": "50,100",
          "degrade_threshold": "0.3"}, _DATES_SPLIT_0_6,
         "7be737b4af3d9978ed270eaba05ce8b0903255649c9a765a8f16e1438dace394"),
        ({"seed": "-1"}, _DATES_DEFAULT_SPLIT,                                          # seed ignored
         "095ec8cb25ccde1a7d92010878bc8b6b5e4c1f4d9cb5d6b3f828937c325f59f0"),
        ({"method": "grid", "seed": "7"}, _DATES_DEFAULT_SPLIT,
         "095ec8cb25ccde1a7d92010878bc8b6b5e4c1f4d9cb5d6b3f828937c325f59f0"),
    ]:
        out = studies.holdout({**BASE, **extra}, None)
        assert out.pop("method") == "grid" and out.pop("genetic") is None
        for row in out["candidates"]:         # the only extra key, always present
            assert row.pop("sample_warning") is (row["training"]["round_trips"] < 30)
        dates = {k: out["split"][k] for k in dates_at_2026_12_08}
        if today is not None and today.startswith("2026-12-08"):
            assert dates == dates_at_2026_12_08                            # no substitution
        elif today is not None:                                            # the dates follow «today»
            assert dates["test_end"] <= today[:10] and dates != dates_at_2026_12_08
        out["split"].update(dates_at_2026_12_08)
        # The rating filter and the channel trailing add two (off) fields to the parameters echo: the fingerprints are those from before without them.
        assert hashlib.sha256(_dump(_without_new_param_fields(out)).encode()).hexdigest() == digest, (extra, today)


def test_holdout_genetic_accepts_long_lists_without_the_40_candidates_limit():
    shorts = ",".join(map(str, range(1, 46)))                           # 45 values, 45 × 5 pairs
    q = {**GENETIC, "short_windows": shorts, "long_windows": "46,60,80,100,120"}
    r = _api(ENDPOINTS["holdout"], q)
    assert r.status_code == 200, r.text
    assert "Too many candidates" not in r.text
    out = studies.holdout(q, None)
    assert _dump(r.json()) == _dump(out)
    assert out["genetic"]["space"] == {"short_window": [1, 45], "long_window": [46, 120]}
    # The same request with the grid is refused as today.
    assert "Too many candidates" in _both_reject("holdout", {**BASE, "short_windows": "1,2,3,4,5,6,7,8,9,10",
                                                          "long_windows": "11,12,13,14,15"},
                                              {**BASE, "short_windows": "1,2,3,4,5,6,7,8,9,10",
                                               "long_windows": "11,12,13,14,15"})


def test_holdout_genetic_seed_changes_the_search_and_is_repeatable():
    a, b, c = (studies.holdout({**GENETIC, "seed": s}, None) for s in ("7", "7", "8"))
    assert _dump(a) == _dump(b) and a["genetic"]["seed"] == 7
    assert a["candidates"] != c["candidates"]


def test_holdout_genetic_choice_ignores_altered_test_bars():
    from strategy.quant_model import StrategyParams
    from utils.data_fetcher import generate_mock_ohlcv

    data = generate_mock_ohlcv("SPY", "5y", "1d")
    opts = studies.parse_holdout_options({"method": "genetic"})
    a = studies.run_holdout(StrategyParams(fee_bps=5), data, 252, opts)
    changed = data.copy()
    split = a["split"]["train_bars"]
    changed.iloc[split:, :] = changed.iloc[split:, :].to_numpy()[::-1] * 0.5
    b = studies.run_holdout(StrategyParams(fee_bps=5), changed, 252, opts)
    assert a["chosen"] == b["chosen"] and a["candidates"] == b["candidates"] and a["genetic"] == b["genetic"]
    assert a["test"] != b["test"]


@pytest.mark.parametrize("today", [None, "2026-12-08 15:30", "2027-07-01 09:00", "2025-02-28 23:59"])
def test_holdout_genetic_golden_result(monkeypatch, today):
    # «Golden» result with the default seed: if it changes, NumPy's stream (default_rng) changed
    # or the computation; equal with pandas 2.3, pandas 3.0.2 and NumPy 2.4. Data: SPY's 5-year daily
    # mock series (`generate_mock_ohlcv("SPY", "5y", "1d")`, 1260 bars), with the values fixed by the
    # crc32 seed of the symbol; only the index dates depend on today's date, not the numbers. That is why
    # the result is the same with «today» moved (`utc_now`). With period=2y all the combinations
    # stay at Jesse's minimum (0.0001) and the first evaluated wins: it is another result, not the date.
    import utils.data_fetcher as fetcher

    if today is not None:
        monkeypatch.setattr(fetcher, "utc_now", lambda: pd.Timestamp(today))
    out = studies.holdout(GENETIC, None)
    assert out["data_source"] == "mock" and out["split"]["train_bars"] + out["split"]["test_bars"] == 1260
    if today is not None:
        assert out["split"]["test_end"] <= today[:10]                    # the dates follow «today»
    g = out["genetic"]
    assert out["chosen"] == {"short_window": 45, "long_window": 64}
    assert (g["evaluations"], g["valid"], out["candidates_count"], out["usable_candidates"]) == (57, 57, 57, 27)
    assert g["history"] == pytest.approx([0.16507398814330998] * 8 + [0.166540153162096] * 2, rel=1e-12, abs=0)
    assert [tuple(r["parameters"].values()) for r in out["candidates"][:3]] == [(45, 64), (35, 64), (36, 64)]
    assert out["chosen_reason"] == "best_score" and out["test"]["sharpe_ratio"] == 0.457


# ------------------------- Space valid only in part (revision)
@pytest.mark.parametrize(("shorts", "longs", "space"), [
    ("399,400", "2,400", {"short_window": (399, 399), "long_window": (400, 400)}),
    ("5,400", "6,7", {"short_window": (5, 6), "long_window": (6, 7)}),
    ("5,30", "40,150", {"short_window": (5, 30), "long_window": (40, 150)}),      # already all valid: equal
    ("1,10", "5,200", {"short_window": (1, 10), "long_window": (5, 200)}),
])
def test_holdout_genetic_space_keeps_only_pairs_that_can_be_valid(shorts, longs, space):
    # Short up to longest − 1, long from shortest + 1: without that, almost all the space is short >= long.
    opts = studies.parse_holdout_options({"method": "genetic", "short_windows": shorts, "long_windows": longs})
    assert opts["space"] == space


@pytest.mark.parametrize(("shorts", "longs", "seed"), [("399,400", "2,400", "0"), ("399,400", "2,400", "3"),
                                                       ("5,400", "6,7", "0"), ("5,400", "6,7", "2")])
def test_holdout_genetic_skewed_lists_now_find_valid_pairs(shorts, longs, seed):
    # With these seeds, before the fix: 422 «No valid combination found…» or null in history.
    q = {**GENETIC, "short_windows": shorts, "long_windows": longs, "seed": seed}
    r = _api(ENDPOINTS["holdout"], q)
    assert r.status_code == 200, r.text
    out = studies.holdout(q, None)
    assert _dump(r.json()) == _dump(out)
    assert None not in out["genetic"]["history"] and out["genetic"]["valid"] >= 1
    s, lw = out["chosen"]["short_window"], out["chosen"]["long_window"]
    assert s < lw


def test_holdout_genetic_without_valid_combinations_is_422_with_the_contract_text(monkeypatch):
    # None valid in the whole search (forced here: every combination turns out invalid): 422 with the
    # same text in the API and in the static site, which points to short_windows and long_windows.
    from strategy import optimization

    real = optimization.genetic_search

    def nothing_valid(*args, evaluate=None, **kwargs):
        return real(*args, evaluate=lambda params: None, **kwargs)

    monkeypatch.setattr(optimization, "genetic_search", nothing_valid)
    detail = _both_reject("holdout", GENETIC, GENETIC)
    assert detail == ("No valid combination found by the genetic search: widen the ranges of "
                                            "short_windows and long_windows (short < long is required) or change the seed.")


# ====================================================== Minimum closed trades
def test_88_6_parse_holdout_reads_min_round_trips():
    assert studies.parse_holdout_options({})["min_round_trips"] == 0
    assert studies.parse_holdout_options({"min_round_trips": "30"})["min_round_trips"] == 30
    assert studies.parse_holdout_options({"min_round_trips": " 500 "})["min_round_trips"] == 500


def test_88_6_holdout_response_has_the_key_only_when_the_option_is_on():
    assert "min_round_trips" not in studies.holdout(BASE, None)
    out = studies.holdout({**BASE, "min_round_trips": "5"}, None)
    assert out["min_round_trips"] == 5
    assert all(set(r) >= {"sample_warning", "excluded"} for r in out["candidates"])
    assert out["training"]["round_trips"] >= 5 and out["candidates"][out["chosen_index"]]["excluded"] is False
    assert any(r["excluded"] and r["excluded_reason"].startswith("excluded: ") for r in out["candidates"])


def test_88_6_unreachable_threshold_is_422_with_the_text_and_never_500():
    r = _api(ENDPOINTS["holdout"], {**BASE, "min_round_trips": "500"})
    assert r.status_code == 422
    assert r.json()["detail"] == "No combination has at least 500 closed trades in the training"


def test_88_6_a_misspelled_option_gets_the_suggestion():
    with pytest.raises(ValueError, match="maybe 'min_round_trips'"):
        studies.holdout({**BASE, "min_round_trip": "5"}, None)


def test_88_7_grid_cells_have_round_trips_and_a_small_sample_badge():
    out = studies.grid({**BASE, "short_windows": "5,20", "long_windows": "50,100"}, None)
    for c in out["cells"]:
        assert isinstance(c["round_trips"], int) and c["sample_warning"] is (c["round_trips"] < 30)
    assert out["best"]["round_trips"] == max(out["cells"], key=lambda c: c["value"])["round_trips"]


# ============================================ Strategies to compare
MA_NAME, RSI_NAME = "moving_average_crossover", "rsi_macd_fuzzy"


def test_76_3_parse_strategies_gives_the_pairs_then_the_other_strategy_in_the_order_asked():
    both = studies.parse_holdout_options({"strategies": f"{MA_NAME},{RSI_NAME}"})
    assert both["strategies"] == [MA_NAME, RSI_NAME]
    plain = studies.parse_holdout_options({})["candidates"]
    assert len(plain) == 19 and "strategies" not in studies.parse_holdout_options({})
    assert both["candidates"] == [{"strategy": MA_NAME, **c} for c in plain] + [{"strategy": RSI_NAME}]
    swapped = studies.parse_holdout_options({"strategies": f"{RSI_NAME}, {MA_NAME}"})
    assert swapped["candidates"][0] == {"strategy": RSI_NAME} and len(swapped["candidates"]) == 20
    only_rsi = studies.parse_holdout_options({"strategies": RSI_NAME})
    assert only_rsi["candidates"] == [{"strategy": RSI_NAME}]


@pytest.mark.parametrize(("raw", "text"), [
    ("a,b,c,d,e", "strategies: at most 4 names, received 5"),
    (f"{MA_NAME},{MA_NAME}", "strategies must not have repetitions"),
    ("x", f"strategies must be one of ['{MA_NAME}', '{RSI_NAME}', 'volatility_breakout'], received 'x'"),
    (f"{MA_NAME},", "strategies: names separated by commas"),
    ("", "strategies: names separated by commas"),
])
def test_76_3_bad_strategies_are_422_texts(raw, text):
    with pytest.raises(ValueError) as exc:
        studies.parse_holdout_options({"strategies": raw})
    assert text in str(exc.value)


def test_76_3_strategies_with_the_genetic_search_is_an_error_with_a_clear_text():
    with pytest.raises(ValueError) as exc:
        studies.parse_holdout_options({"strategies": MA_NAME, "method": "genetic"})
    assert str(exc.value) == studies.STRATEGIES_GENETIC_TEXT == (
        "strategies only applies with method=grid: the genetic search looks for numbers in a range and does not "
        "choose between strategies")


def test_76_3_more_than_40_candidates_including_the_other_strategies_is_too_many():
    shorts, longs = "1,2,3,4,5,6,7,8", "50,60,70,80,90"                     # 40 pairs
    assert len(studies.parse_holdout_options({"short_windows": shorts, "long_windows": longs,
                                              "strategies": MA_NAME})["candidates"]) == 40
    with pytest.raises(ValueError, match="Too many candidates: 41"):
        studies.parse_holdout_options({"short_windows": shorts, "long_windows": longs,
                                       "strategies": f"{MA_NAME},{RSI_NAME}"})


def test_76_3_check_study_strategy_is_skipped_only_when_strategies_is_asked():
    from strategy.rsi_macd import RsiMacdParams

    with pytest.raises(ValueError, match="only applies to strategy=moving_average_crossover"):
        studies.check_study_strategy("holdout", RsiMacdParams())
    with pytest.raises(ValueError, match="only applies to strategy=moving_average_crossover"):
        studies.check_study_strategy("holdout", RsiMacdParams(), {"strategies": ""})
    studies.check_study_strategy("holdout", RsiMacdParams(), {"strategies": RSI_NAME})
    studies.check_study_strategy("holdout", RsiMacdParams(), {"strategies": [RSI_NAME]})
    with pytest.raises(ValueError, match="The grid only applies"):
        studies.check_study_strategy("grid", RsiMacdParams(), {"strategies": RSI_NAME})   # only for the holdout


def test_76_3_run_holdout_with_two_strategies():
    out = studies.holdout({**BASE, "strategies": f"{MA_NAME},{RSI_NAME}"}, None)
    assert out["candidates_count"] == 20 and out["method"] == "grid"
    assert out["chosen_strategy"] in (MA_NAME, RSI_NAME) and out["chosen"]["strategy"] == out["chosen_strategy"]
    assert sum(out["strategy_counts"].values()) == 1 and set(out["strategy_counts"]) == {MA_NAME, RSI_NAME}
    assert out["selection_note"].startswith("More candidates")
    assert any(r["parameters"] == {"strategy": RSI_NAME} for r in out["candidates"])
    assert "chosen_strategy" not in studies.holdout(BASE, None)


def test_76_3_holdout_works_with_the_parameters_of_another_strategy_when_strategies_is_asked():
    q = {**BASE, "strategy": RSI_NAME}
    del q["short_window"], q["long_window"]
    out = studies.holdout({**q, "strategies": f"{MA_NAME},{RSI_NAME}"}, None)
    assert out["chosen_strategy"] in (MA_NAME, RSI_NAME)
    with pytest.raises(ValueError, match="only applies to strategy=moving_average_crossover"):
        studies.holdout(q, None)


def test_76_4_holdout_with_strategies_and_rsi_parameters_is_identical_in_api_and_site():
    q = {"symbol": "SPY", "period": "5y", "strategy": RSI_NAME, "strategies": f"{MA_NAME},{RSI_NAME}", "fee_bps": "8"}
    r = _api(ENDPOINTS["holdout"], q)
    assert r.status_code == 200, r.text
    assert _dump(r.json()) == _dump(studies.holdout(q, None))
    assert r.json()["base_params"]["fee_bps"] == 8.0 and "rsi_window" in r.json()["base_params"]
    # Without `strategies` the «moving averages only» block is still there, in the API and on the site.
    bad = {k: v for k, v in q.items() if k != "strategies"}
    api = _api(ENDPOINTS["holdout"], bad)
    assert api.status_code == 422
    with pytest.raises(ValueError) as exc:
        studies.holdout(bad, None)
    assert api.json()["detail"] == str(exc.value)


# ================================================================ Empirical Bayes
def test_95_6_parse_select():
    assert studies.parse_holdout_options({})["select"] == "score"
    assert studies.parse_holdout_options({"select": "eb"})["select"] == "eb"
    with pytest.raises(ValueError, match="select must be one of score, eb, received 'bayes'"):
        studies.parse_holdout_options({"select": "bayes"})


def test_95_6_select_score_gives_the_same_json_as_no_option_and_eb_adds_only_the_new_keys():
    plain = studies.holdout(BASE, None)
    assert _dump(studies.holdout({**BASE, "select": "score"}, None)) == _dump(plain)
    assert "select" not in plain and "eb" not in plain
    out = studies.holdout({**BASE, "select": "eb"}, None)
    assert out["select"] == "eb" and out["eb"]["note"] == (
        "Nearby candidates are correlated: the correction is an indication, it is not exact")
    assert {k for k in out if k not in plain} == {"select", "eb"}
    assert out["chosen_reason"] in ("eb_best", "eb_tie_first_by_order")
    assert all(set(r) - {"eb"} == set(plain["candidates"][0]) for r in out["candidates"])
    _python_types_only(out)


def test_95_6_a_misspelled_select_gets_the_suggestion():
    with pytest.raises(ValueError, match="maybe 'select'"):
        studies.holdout({**BASE, "selec": "eb"}, None)


# ============================================ Equal trades, strategy names and interactions with other options
def _equal_trades() -> pd.DataFrame:
    close = np.tile(100 + 10 * np.cos(2 * np.pi * np.arange(12) / 12), 50)          # 600 bars, period 12
    open_ = np.concatenate([[close[-1]], close[:-1]])
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close), "low": np.minimum(open_, close),
                         "close": close, "volume": 1e6}, index=pd.bdate_range("2020-01-01", periods=600))


def test_eb_with_identical_trades_is_a_value_error_never_a_500():
    options = studies.parse_holdout_options({"select": "eb", "objective": "total_return", "short_windows": "2,3",
                                             "long_windows": "4,5"})
    options["train_frac"] = 412 / 600
    with pytest.raises(ValueError, match="standard error about 0"):
        studies.run_holdout(StrategyParams(), _equal_trades(), None, options)


@pytest.mark.parametrize("name", ["x", "y" * 60])
def test_unknown_strategies_name_has_the_same_text_everywhere(name):
    shown = name if len(name) <= 40 else name[:40] + "…"
    text = f"strategies must be one of ['{MA_NAME}', '{RSI_NAME}', 'volatility_breakout'], received '{shown}'"
    with pytest.raises(ValueError) as exc:
        studies.parse_holdout_options({"strategies": name})
    assert str(exc.value) == text
    assert _both_reject("holdout", {**BASE, "strategies": name}, {**BASE, "strategies": name}) == text


def test_holdout_with_the_volatility_breakout_as_a_candidate():
    q = {**BASE, "strategies": f"{MA_NAME},volatility_breakout"}
    r = _api(ENDPOINTS["holdout"], q)
    assert r.status_code == 200, r.text
    assert _dump(r.json()) == _dump(studies.holdout(q, None))
    assert any(row["parameters"] == {"strategy": "volatility_breakout"} for row in r.json()["candidates"])
    eb = {**q, "select": "eb"}
    r = _api(ENDPOINTS["holdout"], eb)
    assert r.status_code == 200, r.text
    assert _dump(r.json()) == _dump(studies.holdout(eb, None))
    # Alone, with its default parameters it never trades on this mock series (BASE, daily): the usual 422 of «eb».
    alone = {**BASE, "strategies": "volatility_breakout", "select": "eb"}
    assert "closed trades" in _both_reject("holdout", alone, alone)


def test_rating_filter_is_ignored_by_the_holdout_with_eb():
    q = {**BASE, "select": "eb"}
    assert _dump(studies.holdout({**q, "rating_filter": "buy"}, None)) == _dump(studies.holdout(q, None))


def test_slow_grid_with_the_channel_cell_trade_count_matches_the_backtest():
    q = {**BASE, "short_windows": "5,10", "long_windows": "30,50", "trailing_channel_bars": "8"}
    out = studies.grid(q, None)
    data, _ = static_api.load_data("SPY", "5y", None, "1d")
    for cell in out["cells"]:
        result = MovingAverageCrossover(StrategyParams(
            short_window=cell["short_window"], long_window=cell["long_window"], trailing_channel_bars=8,
        )).backtest(data, start=out["start"])
        assert cell["round_trips"] == result.metrics["round_trips"]
        assert cell["sample_warning"] is (cell["round_trips"] < 30)


@pytest.mark.parametrize("study", ["signal_study", "monte_carlo", "gap_study"])
def test_studies_without_selection_ignore_the_new_options(study):
    q = {**BASE, "interval": "1d"}
    plain = getattr(studies, study)(dict(q), None)
    assert _dump(getattr(studies, study)({**q, "min_round_trips": "5", "select": "eb"}, None)) == _dump(plain)
