# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
Risk profile: `strategy.metrics.drawdown_episodes`, `web.report.classify_risk`
and the `risk_profile` key of the /api/backtest response, for the strategy and for Buy & Hold of the same capital and
period. Only mock or constructed data: no network calls.
"""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main
from strategy.metrics import drawdown_episodes
from strategy.quant_model import MovingAverageCrossover, StrategyParams, compute_metrics
from tests.conftest import FixedSignal
from utils.data_fetcher import generate_mock_ohlcv
from web import static_api
from web.report import (
    LEVEL_TEXTS,
    RECOVERY_CLASSES,
    RECOVERY_TEXTS,
    RISK_LEVELS,
    RISK_RULES_TEXT,
    RISK_THRESHOLDS,
    RISK_UNCLASSIFIED_TEXT,
    benchmark_metrics,
    classify_risk,
    risk_profile,
)

PLAN_CURVE = [100, 99, 98, 97, 96, 95, 97, 99, 100, 101]       # 5 bars down, again at most at bar 8
PROFILE_KEYS = ["bars", "max_drawdown_pct", "annual_volatility_pct", "total_return_pct", "recovery_factor",
                "time_under_water_bars", "time_under_water_days", "time_under_water_text", "worst_drawdown",
                "avg_time_under_water_bars", "drawdowns", "recovered_drawdowns", "level", "level_text", "recovery",
                "recovery_text"]


def _result(curve, capital=None, index=None, benchmark=None):
    """Result built by hand with the metrics of `compute_metrics` on the curve (like the backtest)."""
    eq = pd.Series(curve, dtype=float, index=index if index is not None else pd.RangeIndex(len(curve)))
    capital = float(capital if capital is not None else curve[0])
    dated = eq.set_axis(pd.date_range("2025-01-01", periods=len(eq), freq="D"))   # compute_metrics writes the dates
    prev = dated.shift(1)
    prev.iloc[0] = capital
    ret = dated / prev - 1
    trades = pd.DataFrame(columns=["side", "price", "reason"])
    metrics = compute_metrics(ret, ret, dated, trades, capital, bars_per_year=252)
    metrics["params"] = {"initial_capital": capital, "risk_free_rate": 0.0}
    bench = eq if benchmark is None else pd.Series(benchmark, dtype=float, index=eq.index)
    return SimpleNamespace(metrics=metrics, equity_curve=eq, benchmark_curve=bench, trades=trades)


def _bench(result):
    """`benchmark_metrics` (compute_metrics wants a date index: for integer indexes a dated copy)."""
    if isinstance(result.benchmark_curve.index, pd.DatetimeIndex):
        return benchmark_metrics(result)
    dates = pd.date_range("2025-01-01", periods=len(result.benchmark_curve), freq="D")
    return benchmark_metrics(SimpleNamespace(metrics=result.metrics, trades=result.trades,
                                             benchmark_curve=result.benchmark_curve.set_axis(dates)))


def _profile(curve, **kw):
    result = _result(curve, **kw)
    return risk_profile(result, _bench(result))["strategy"]


# ------------------------------------------------ B1. 5-bar drawdown recovered in 8
def test_drawdown_of_five_bars_recovered_in_eight():
    assert drawdown_episodes(PLAN_CURVE) == [{"peak": 0, "start": 1, "trough": 5, "end": 7, "recovery": 8,
                                              "depth": pytest.approx(-0.05)}]
    p = _profile(PLAN_CURVE, index=pd.date_range("2025-01-01", periods=10, freq="D"))
    assert list(p) == PROFILE_KEYS
    assert p["time_under_water_bars"] == 8 and p["avg_time_under_water_bars"] == 8.0
    assert p["time_under_water_days"] == 8.0 and p["time_under_water_text"] == "8 bars"
    w = p["worst_drawdown"]
    assert w == {"depth_pct": -5.0, "peak": "2025-01-01", "trough": "2025-01-06", "recovery": "2025-01-09",
                 "recovered": True, "bars_under_water": 7}
    assert p["drawdowns"] == p["recovered_drawdowns"] == 1
    # Fewer than 30 bars: no class.
    assert p["level"] is None and p["recovery"] is None
    assert p["level_text"] == p["recovery_text"] == RISK_UNCLASSIFIED_TEXT == "unclassified: fewer than 30 bars"


def test_index_without_dates_has_no_dates_and_no_days():
    p = _profile(PLAN_CURVE)
    assert p["time_under_water_bars"] == 8 and p["time_under_water_days"] is None
    w = p["worst_drawdown"]
    assert w["peak"] is None and w["trough"] is None and w["recovery"] is None


# ------------------------------------------------ B2. Never recovered
def test_never_recovered_says_so_instead_of_a_number():
    p = _profile([100, 95, 96, 97])
    assert p["time_under_water_bars"] is None and p["time_under_water_days"] is None
    assert p["time_under_water_text"] == "not recovered (below the high for 3 bars)"
    assert p["worst_drawdown"]["recovered"] is False and p["worst_drawdown"]["bars_under_water"] == 3
    assert p["avg_time_under_water_bars"] is None and p["recovered_drawdowns"] == 0
    assert _profile([100, 95])["time_under_water_text"] == "not recovered (below the high for 1 bar)"
    # With enough bars the recovery class is «not recovered».
    long = [100.0 + i for i in range(30)] + [120.0, 121.0]
    q = _profile(long)
    assert q["recovery"] == "not recovered" and q["recovery_text"] == RECOVERY_TEXTS["not recovered"]


# ------------------------------------------------ B3. Worst ≠ longest
def test_worst_drawdown_is_the_deepest_not_the_longest():
    curve = [100, 80, 100, 99, 98, 99, 98, 99, 98, 99, 98, 99, 100, 101]
    episodes = drawdown_episodes(curve)
    assert [(e["peak"], e["recovery"]) for e in episodes] == [(0, 2), (2, 12)]
    p = _profile(curve)
    assert p["time_under_water_bars"] == 2 and p["worst_drawdown"]["depth_pct"] == -20.0
    assert p["avg_time_under_water_bars"] == 6.0
    eq = pd.Series(curve, dtype=float, index=pd.date_range("2025-01-01", periods=len(curve), freq="D"))
    ret = eq.pct_change().fillna(0.0)
    dur = compute_metrics(ret, ret, eq, pd.DataFrame(columns=["side", "price", "reason"]), 100.0,
                          bars_per_year=252)["max_drawdown_duration_bars"]
    assert max(e["end"] - e["start"] + 1 for e in episodes) == dur == 9


# ------------------------------------------------ B4. Flat equity (in cash)
def test_flat_equity_at_the_peak_counts_from_the_last_bar_at_the_peak():
    assert drawdown_episodes([100, 100, 100, 90, 100])[0]["peak"] == 2
    assert _profile([100, 100, 100, 90, 100])["time_under_water_bars"] == 2


# ------------------------------------------------ B5. Always rising
def test_always_rising_has_no_drawdown():
    p = _profile([100.0 + i for i in range(40)])
    assert p["recovery"] == "no drawdown" and p["recovery_text"] == RECOVERY_TEXTS["no drawdown"]
    assert p["recovery_factor"] is None and p["worst_drawdown"] is None and p["time_under_water_text"] == "no drawdown"
    assert p["time_under_water_bars"] is None and p["drawdowns"] == 0 and p["level"] == "cautious"
    assert drawdown_episodes([]) == []


# ------------------------------------------------ B6. Recovery factor
def test_recovery_factor_by_hand():
    assert _profile(PLAN_CURVE)["recovery_factor"] == round(0.01 / 0.05, 3)
    neg = _profile([100, 90, 95], capital=100)
    assert neg["recovery_factor"] == round(-0.05 / 0.10, 3) < 0
    # The capital is the initial one, not the first bar of the curve.
    assert _profile([110, 99, 121], capital=100)["recovery_factor"] == round(0.21 / 0.10, 3)


# ------------------------------------------------ B7. Classification edges
@pytest.mark.parametrize(("dd", "vol", "level"), [
    (-9.99, 14.99, "cautious"), (-10.0, 5.0, "moderate"), (-5.0, 15.0, "moderate"), (-25.0, 40.0, "moderate"),
    (-25.01, 1.0, "aggressive"), (None, 1.0, None), (-1.0, None, None),
])
def test_level_borders(dd, vol, level):
    assert classify_risk(dd, vol, 5, True, True, 30, RISK_THRESHOLDS)[0] == level


@pytest.mark.parametrize(("tuw", "recovery"), [(19, "fast"), (20, "medium"), (100, "medium"), (101, "slow")])
def test_recovery_borders(tuw, recovery):
    assert classify_risk(-5.0, 5.0, tuw, True, True, 30) == ("cautious", recovery)


def test_classification_needs_thirty_bars_and_declares_its_thresholds():
    assert classify_risk(-5.0, 5.0, 3, True, True, 29) == (None, None)
    assert classify_risk(-5.0, 5.0, None, False, True, 30)[1] == "not recovered"
    assert classify_risk(0.0, 0.0, None, False, False, 30) == ("cautious", "no drawdown")
    assert RISK_LEVELS == ("cautious", "moderate", "aggressive") and set(LEVEL_TEXTS) == set(RISK_LEVELS)
    assert RECOVERY_CLASSES == ("fast", "medium", "slow", "not recovered", "no drawdown")
    assert set(RECOVERY_TEXTS) == set(RECOVERY_CLASSES)
    assert RISK_THRESHOLDS == {"prudent_max_drawdown_pct": 10.0, "prudent_max_volatility_pct": 15.0,
                               "aggressive_max_drawdown_pct": 25.0, "fast_recovery_bars": 20, "slow_recovery_bars": 100,
                               "min_bars": 30}
    assert "cautious if max drawdown < 10% and annual volatility < 15%" in RISK_RULES_TEXT
    assert "aggressive if max drawdown > 25%" in RISK_RULES_TEXT and "Under 30 bars no class." in RISK_RULES_TEXT
    assert LEVEL_TEXTS["cautious"] == "cautious (max drawdown below 10% and annual volatility below 15%)"
    assert RECOVERY_TEXTS["medium"] == "medium (20 to 100 bars)"


def test_class_uses_the_values_shown():
    # 9.996% shows as 10.00: it is not cautious (the class coincides with the number that is seen).
    curve = [100.0] * 40 + [90.004] + [100.0] * 5
    p = _profile(curve)
    assert p["max_drawdown_pct"] == -10.0 and p["level"] == "moderate"


# ------------------------------------------------ B8. Buy & Hold of the same capital and period; API = site
def test_benchmark_profile_uses_the_benchmark_curve_and_metrics():
    data = generate_mock_ohlcv("SPY", "2y", "1d")
    strategy = MovingAverageCrossover(StrategyParams(fee_bps=5, slippage_bps=5))
    result = strategy.backtest(data, bars_per_year=252)
    bm = benchmark_metrics(result)
    rp = risk_profile(result, bm)
    assert set(rp) == {"thresholds", "rules", "strategy", "benchmark"} and rp["rules"] == RISK_RULES_TEXT
    s, b = rp["strategy"], rp["benchmark"]
    for key in ("max_drawdown_pct", "annual_volatility_pct", "total_return_pct"):
        assert s[key] == result.metrics[key] and b[key] == bm[key]
    assert s["bars"] == b["bars"] == len(result.benchmark_curve) == result.metrics["bars"]
    assert b["worst_drawdown"]["depth_pct"] == bm["max_drawdown_pct"]
    assert s["worst_drawdown"]["depth_pct"] == result.metrics["max_drawdown_pct"]
    alone = _result(list(result.benchmark_curve), capital=10_000.0, index=result.benchmark_curve.index)
    assert risk_profile(alone, _bench(alone))["strategy"] == b


def test_strategy_in_cash_has_no_drawdown_and_the_benchmark_has_one():
    data = generate_mock_ohlcv("SPY", "2y", "1d").assign(sig=0)
    result = FixedSignal(StrategyParams()).backtest(data, bars_per_year=252)
    rp = risk_profile(result, benchmark_metrics(result))
    assert rp["strategy"]["recovery"] == "no drawdown" and rp["strategy"]["level"] == "cautious"
    assert rp["benchmark"]["drawdowns"] > 0


Q = {"symbol": "SPY", "period": "2y", "short_window": "10", "long_window": "30", "fee_bps": "5", "slippage_bps": "5"}


@pytest.mark.parametrize("extra", [{}, {"engine": "events"}, {"stop_loss_pct": "3", "take_profit_pct": "6"},
                                   {"position_size_pct": "50"}])
def test_risk_profile_is_the_same_on_the_api_and_the_site(extra):
    q = {**Q, **extra}
    with TestClient(main.app) as client:
        api = client.get("/api/backtest", params=q).json()
    assert api["risk_profile"] == static_api.backtest(q, None)["risk_profile"]
    assert api["risk_profile"]["benchmark"]["max_drawdown_pct"] == api["benchmark_metrics"]["max_drawdown_pct"]
    assert api["risk_profile"]["strategy"]["max_drawdown_pct"] == api["metrics"]["max_drawdown_pct"]
