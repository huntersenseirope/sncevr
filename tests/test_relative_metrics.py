"""
Metrics relative to Buy & Hold: `strategy.metrics.relative_stats` and the
`relative_metrics` key of the /api/backtest response (`web.report.relative_metrics`).

Per-bar returns of the strategy and of Buy & Hold of the same period and capital, from bar t0+1 (the first in
which Buy & Hold is invested): no warm-up data. At the end the round's invariants (D): result metrics
unchanged, API = jobs = site without a server for the three new keys.

Only mock or constructed data: no network calls.
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main
from backtest.event_driven import run_event_backtest
from strategy.metrics import RELATIVE_ZERO_STD, bar_returns, relative_stats
from strategy.quant_model import MovingAverageCrossover, StrategyParams, compute_metrics
from tests.conftest import FixedSignal
from tests.test_jobs import api_jobs, poll_done, post_job  # noqa: F401  (api_jobs is a fixture)
from utils.data_fetcher import generate_mock_ohlcv
from web import report, static_api
from web.report import (
    REL_DROPPED_TEXT,
    REL_FEW_TEXT,
    REL_FLAT_BENCH_TEXT,
    REL_FLAT_STRATEGY_TEXT,
    REL_SAME_TEXT,
    REL_SHORT_TEXT,
    RELATIVE_METHOD,
    RELATIVE_MIN_BARS,
    RELATIVE_MIN_TRACKING_ERROR_PCT,
    relative_metrics,
)

REL_KEYS = ["method", "bars", "dropped_bars", "few_bars", "beta", "alpha_annual_pct", "correlation", "tracking_error_pct",
            "information_ratio", "active_return_annual_pct", "notes"]
STATS_KEYS = {"bars", "dropped_bars", "beta", "alpha_annual", "correlation", "tracking_error_annual", "information_ratio",
              "active_return_annual", "flat_benchmark", "flat_strategy"}
RELATIVE_KEYS = ("relative_metrics", "risk_profile", "monthly_summary")


def _fixed(sig, **params):
    data = generate_mock_ohlcv("SPY", "2y", "1d").assign(sig=sig)
    return FixedSignal(StrategyParams(**{"fee_bps": 5, "slippage_bps": 5, **params})), data


def _fake(equity, benchmark, bars_per_year=252, risk_free_rate=0.0):
    """Result built by hand: only what `relative_metrics` reads."""
    equity = pd.Series(equity, dtype=float)
    return SimpleNamespace(equity_curve=equity, benchmark_curve=pd.Series(benchmark, dtype=float, index=equity.index),
                           metrics={"bars_per_year": bars_per_year, "params": {"risk_free_rate": risk_free_rate}})


# ------------------------------------------------ A1. Always invested: beta 1, alpha 0
def test_always_invested_has_beta_one_and_zero_alpha_vectorized():
    strategy, data = _fixed(1)
    rel = relative_metrics(strategy.backtest(data, bars_per_year=252))
    assert list(rel) == REL_KEYS and rel["method"] == RELATIVE_METHOD
    assert rel["beta"] == 1.0 and rel["alpha_annual_pct"] == 0.0 and rel["correlation"] == 1.0
    assert rel["tracking_error_pct"] == 0.0 and rel["active_return_annual_pct"] == 0.0
    assert rel["information_ratio"] is None and rel["notes"] == [REL_SAME_TEXT]
    assert rel["bars"] == len(data) - 1 and rel["dropped_bars"] == 0 and rel["few_bars"] is False


def test_always_invested_has_beta_one_and_zero_alpha_events():
    strategy, data = _fixed(1)
    result = run_event_backtest(strategy, data, bars_per_year=252, strict=False)
    rel = relative_metrics(result)
    # Broker equity rounded and entry commission (1 − c²): rounding differences, IR not defined.
    assert abs(rel["beta"] - 1) < 1e-6 and abs(rel["alpha_annual_pct"]) < 1e-3
    assert rel["information_ratio"] is None and REL_SAME_TEXT in rel["notes"]
    stats = relative_stats(result.equity_curve, result.benchmark_curve, 252)
    assert stats["tracking_error_annual"] * 100 < RELATIVE_MIN_TRACKING_ERROR_PCT


# ------------------------------------------------ A2. Never invested
def test_never_invested_has_zero_beta_and_no_correlation():
    strategy, data = _fixed(0)
    result = strategy.backtest(data, bars_per_year=252)
    rel = relative_metrics(result)
    assert rel["beta"] == 0.0 and rel["alpha_annual_pct"] == 0.0
    assert rel["correlation"] is None and rel["notes"] == [REL_FLAT_STRATEGY_TEXT]
    # Tracking error = Buy & Hold's volatility without bar t0 (there Buy & Hold is not yet invested).
    bench = result.benchmark_curve.to_numpy()
    rb = bench[1:] / bench[:-1] - 1
    assert rel["tracking_error_pct"] == round(float(np.std(rb) * math.sqrt(252) * 100), 2)
    assert rel["active_return_annual_pct"] == round(float(-rb.mean() * 252 * 100), 2)
    assert rel["information_ratio"] == round(float(-rb.mean() / np.std(rb) * math.sqrt(252)), 3)


# ------------------------------------------------ A3. Formulas on built curves
def test_relative_stats_match_the_formulas():
    rng = np.random.RandomState(7)
    rb = rng.normal(0.0004, 0.01, 300)
    rs = 0.3 * rb + rng.normal(0.0002, 0.006, 300)
    bench = 1000 * np.r_[1.0, np.cumprod(1 + rb)]
    equity = 1000 * np.r_[1.0, np.cumprod(1 + rs)]
    out = relative_stats(equity, bench, 252, risk_free_rate=0.02)
    assert set(out) == STATS_KEYS
    assert np.allclose(bar_returns(equity), rs, rtol=0, atol=1e-12) and np.allclose(bar_returns(bench), rb, rtol=0, atol=1e-12)
    rs, rb = bar_returns(equity), bar_returns(bench)
    xs, xb = rs - 0.02 / 252, rb - 0.02 / 252
    cov = np.cov(xs, xb, ddof=0)
    beta = cov[0, 1] / cov[1, 1]
    active = rs - rb
    expected = {
        "beta": beta,
        "alpha_annual": (xs.mean() - beta * xb.mean()) * 252,
        "correlation": np.corrcoef(xs, xb)[0, 1],
        "tracking_error_annual": active.std() * math.sqrt(252),
        "information_ratio": active.mean() / active.std() * math.sqrt(252),
        "active_return_annual": active.mean() * 252,
    }
    for key, value in expected.items():
        assert math.isclose(out[key], value, rel_tol=1e-12), (key, out[key], value)
    assert out["bars"] == 300 and out["dropped_bars"] == 0
    assert out["flat_benchmark"] is False and out["flat_strategy"] is False
    with pytest.raises(ValueError):
        relative_stats(equity[:-1], bench, 252)
    assert len(bar_returns([5.0])) == 0 and RELATIVE_ZERO_STD == 1e-12


# ------------------------------------------------ A4. Edge cases and notes
def test_constant_prices_have_no_beta():
    data = pd.DataFrame({"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 1.0, "sig": 1},
                        index=pd.date_range("2025-01-01", periods=60, freq="D"))
    result = FixedSignal(StrategyParams(fee_bps=0, slippage_bps=0)).backtest(data, bars_per_year=252)
    rel = relative_metrics(result)
    assert rel["beta"] is None and rel["alpha_annual_pct"] is None and rel["correlation"] is None
    assert REL_FLAT_BENCH_TEXT in rel["notes"] and REL_FLAT_STRATEGY_TEXT in rel["notes"]
    assert rel["notes"].index(REL_FLAT_BENCH_TEXT) < rel["notes"].index(REL_FLAT_STRATEGY_TEXT)


@pytest.mark.parametrize("n", [1, 2])
def test_one_or_two_bars_are_too_short(n):
    rel = relative_metrics(_fake([100.0, 101.0][:n], [100.0, 99.0][:n]))
    assert rel["bars"] == n - 1 and rel["notes"] == [REL_SHORT_TEXT] and rel["few_bars"] is True
    assert all(rel[k] is None for k in ("beta", "alpha_annual_pct", "correlation", "tracking_error_pct",
                                         "information_ratio", "active_return_annual_pct"))


def test_few_bars_are_computed_with_a_warning():
    rng = np.random.RandomState(3)
    bench = 100 * np.cumprod(1 + rng.normal(0, 0.01, 10))
    equity = 100 * np.cumprod(1 + rng.normal(0, 0.01, 10))
    rel = relative_metrics(_fake(equity, bench))
    assert rel["bars"] == 9 and rel["few_bars"] is True and RELATIVE_MIN_BARS == 30
    assert rel["notes"] == [REL_FEW_TEXT.format(n=RELATIVE_MIN_BARS)] and rel["beta"] is not None


def test_equity_going_to_zero_drops_the_bars_without_a_return():
    rng = np.random.RandomState(5)
    bench = 100 * np.cumprod(1 + rng.normal(0, 0.01, 50))
    equity = 100 * np.cumprod(1 + rng.normal(0, 0.01, 50))
    equity[40:] = 0.0                        # bar 40: −100%; from 41 no return (0/0)
    rel = relative_metrics(_fake(equity, bench))
    assert rel["dropped_bars"] == 9 and rel["bars"] == 40
    assert REL_DROPPED_TEXT.format(n=9) in rel["notes"] and rel["beta"] is not None


# ------------------------------------------------ A5. Window after the warm-up
def test_relative_metrics_start_after_the_warmup():
    data = generate_mock_ohlcv("SPY", "2y", "1d")
    strategy = MovingAverageCrossover(StrategyParams(short_window=20, long_window=50, fee_bps=5, slippage_bps=5))
    result = strategy.backtest(data, bars_per_year=252)
    m, rel = result.metrics, relative_metrics(result)
    assert rel["bars"] == m["bars"] - 1 == len(data) - 50
    assert result.equity_curve.index[0] == result.benchmark_curve.index[0] == data.index[49]
    assert m["start"] == data.index[49].strftime("%Y-%m-%d")
    stats = relative_stats(result.equity_curve, result.benchmark_curve, m["bars_per_year"])
    assert rel["beta"] == round(stats["beta"], 4) and rel["tracking_error_pct"] == round(stats["tracking_error_annual"] * 100, 2)

    # Later start: strategy and Buy & Hold start from the same bar.
    late = strategy.backtest(data, bars_per_year=252, start=data.index[200])
    assert relative_metrics(late)["bars"] == late.metrics["bars"] - 1 == len(data) - 201
    assert late.equity_curve.index[0] == late.benchmark_curve.index[0] == data.index[200]

    # Closes before t0 − 49 changed (no signal from t0 − 1 on reads them): identical relative metrics.
    changed = data.copy()
    changed.iloc[:100, :4] *= 1.37
    again = strategy.backtest(changed, bars_per_year=252, start=data.index[200])
    assert (again.signals["signal"].iloc[199:] == late.signals["signal"].iloc[199:]).all()
    assert relative_metrics(again) == relative_metrics(late)


# ------------------------------------------------ A6. 50% position
def test_half_position_has_beta_near_one_half():
    strategy, data = _fixed(1, position_size_pct=50)
    rel = relative_metrics(strategy.backtest(data, bars_per_year=252))
    # Without rebalancing the invested share drifts with prices: it is not exactly 0.5.
    assert 0.4 < rel["beta"] < 0.6 and rel["information_ratio"] is not None


# ------------------------------------------------ D. Invariants
# Keys of `result.metrics` at 86f6501 (MA 20/50, vectorized, without stops or lens): no new key.
METRIC_KEYS_86F6501 = {
    "accuracy_frequency_pct", "accuracy_magnitude_pct", "annual_volatility_pct", "avg_holding_bars", "avg_loss_pct",
    "avg_trade_pct", "avg_win_pct", "bars", "bars_per_year", "best_trade_pct", "buy_and_hold_return_pct", "cagr_pct",
    "calmar_ratio", "data_start", "end", "expectancy_pct", "exposure_pct", "final_equity", "fragility_ratio",
    "initial_capital", "max_consecutive_losses", "max_consecutive_wins", "max_drawdown_duration_bars",
    "max_drawdown_pct", "num_trades", "open_missing_bars", "open_trades", "params", "pending_order", "profit_factor",
    "profit_loss_ratio", "round_trips", "sample_warning", "sharpe_ratio", "sortino_ratio", "start", "strategy",
    "total_return_pct", "warmup_bars", "win_rate_pct", "worst_trade_pct",
}


def test_result_metrics_keep_the_keys_of_before():
    data = generate_mock_ohlcv("SPY", "2y", "1d")
    result = MovingAverageCrossover(StrategyParams()).backtest(data, bars_per_year=252)
    assert set(result.metrics) == METRIC_KEYS_86F6501
    plain = compute_metrics(result.equity_curve.pct_change().fillna(0.0), result.equity_curve.pct_change().fillna(0.0),
                            result.equity_curve, result.trades, 10_000.0, bars_per_year=252)
    assert not set(plain) & {*RELATIVE_KEYS, "beta", "alpha_annual_pct", "tracking_error_pct", "recovery_factor"}


API_Q = {"symbol": "SPY", "period": "2y", "short_window": "10", "long_window": "30", "fee_bps": "5", "slippage_bps": "5"}
PARITY = {
    "vectorized": {},
    "events": {"engine": "events"},
    "stops_lens": {"stop_loss_pct": "3", "take_profit_pct": "6", "trailing_pct": "4", "lens": "5m"},
    "rsi": {"strategy": "rsi_macd_fuzzy", "short_window": None, "long_window": None, "rsi_window": "7"},
    "size50_events": {"position_size_pct": "50", "engine": "events"},
}


def _query(extra: dict) -> dict:
    return {k: v for k, v in {**API_Q, **extra}.items() if v is not None}


@pytest.mark.parametrize("name", list(PARITY))
def test_new_keys_are_the_same_on_the_api_and_the_site(name):
    q = _query(PARITY[name])
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 200, r.text
    api, site = r.json(), static_api.backtest(q, None)
    for key in RELATIVE_KEYS:
        assert key in api and api[key] == site[key], key
    assert api == site
    assert api["relative_metrics"]["bars"] == api["metrics"]["bars"] - 1


@pytest.mark.parametrize("name", ["vectorized", "events"])
def test_backtest_job_has_the_same_new_keys(name, api_jobs):  # noqa: F811
    api_jobs()
    q = _query(PARITY[name])
    with TestClient(main.app) as client:
        r = post_job(client, "backtest", q)
        assert r.status_code == 202, r.text
        st = poll_done(client, r.json()["id"])
        get = client.get("/api/backtest", params=q).json()
    assert st["status"] == "done", st
    assert {k: st["result"][k] for k in RELATIVE_KEYS} == {k: get[k] for k in RELATIVE_KEYS}


def test_report_adds_the_new_keys_in_order():
    data = generate_mock_ohlcv("SPY", "2y", "1d")
    strategy = MovingAverageCrossover(StrategyParams())
    result = strategy.backtest(data, bars_per_year=252)
    out = report.report(result, {}, 252, data, strategy=strategy)
    assert list(out) == ["assumptions", "benchmark_metrics", "bars", "monthly_returns", *RELATIVE_KEYS, "costs_breakdown"]
