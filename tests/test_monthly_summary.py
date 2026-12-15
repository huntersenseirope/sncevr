"""
Monthly summary of the backtest: `web.report.monthly_summary` on the rows of
`monthly_returns` and the `monthly_summary` key of the /api/backtest response, for the strategy and Buy & Hold.
Only mock or constructed data: no network calls.
"""

from __future__ import annotations

import math

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main
from web import static_api
from web.report import MONTHLY_FEW_TEXT, MONTHLY_NO_MONTHS_TEXT, MONTHLY_RULE_TEXT, monthly_returns, monthly_summary

SUMMARY_KEYS = ["rule", "months", "full_months", "partial_months", "mean_full_pct", "benchmark_mean_full_pct",
                "mean_all_pct", "benchmark_mean_all_pct", "positive_full_months", "benchmark_positive_full_months",
                "compounded_pct", "benchmark_compounded_pct", "note"]
Q = {"symbol": "SPY", "period": "2y", "short_window": "10", "long_window": "30", "fee_bps": "5", "slippage_bps": "5"}


def _rows(values, bench=None):
    months = pd.period_range("2025-01", periods=len(values), freq="M").strftime("%Y-%m")
    bench = bench if bench is not None else [None] * len(values)
    return [{"month": m, "return_pct": r, "benchmark_pct": b} for m, r, b in zip(months, values, bench)]


# ------------------------------------------------ C1. Compound = total return of the curve
@pytest.mark.parametrize("extra", [{}, {"engine": "events"}, {"stop_loss_pct": "3"}, {"position_size_pct": "40"}])
def test_compounded_months_are_the_total_return(extra):
    q = {**Q, **extra}
    with TestClient(main.app) as client:
        body = client.get("/api/backtest", params=q).json()
        breakdown = client.get("/api/backtest", params={**q, "costs_breakdown": "true"}).json()["costs_breakdown"]
    ms = body["monthly_summary"]
    assert list(ms) == SUMMARY_KEYS and ms["rule"] == MONTHLY_RULE_TEXT and ms["note"] is None
    # Strategy: final equity / capital − 1 (the unrounded net of the costs breakdown).
    assert math.isclose(ms["compounded_pct"], breakdown["net_return_pct"], rel_tol=1e-9)
    curve = [p["equity"] for p in body["equity_curve"]]                   # the JSON's equity: 2 decimals
    assert ms["compounded_pct"] == pytest.approx((curve[-1] / 10_000 - 1) * 100, abs=1e-4)
    assert ms["benchmark_compounded_pct"] == pytest.approx(body["benchmark_metrics"]["total_return_pct"], abs=0.006)
    assert ms["months"] == len(body["monthly_returns"]) and ms["full_months"] == ms["months"] - 2
    assert static_api.backtest(q, None)["monthly_summary"] == ms


# ------------------------------------------------ C2. Partial months, averages, short cases
def test_partial_months_and_means_by_hand():
    rows = _rows([1.0, 2.0, -1.0, 4.0, 0.5], bench=[0.5, -2.0, 3.0, None, 1.0])
    ms = monthly_summary(rows)
    assert ms["partial_months"] == ["2025-01", "2025-05"] and ms["months"] == 5 and ms["full_months"] == 3
    assert ms["mean_full_pct"] == pytest.approx((2.0 - 1.0 + 4.0) / 3, rel=1e-15)
    assert ms["mean_all_pct"] == pytest.approx(6.5 / 5, rel=1e-15)
    # The month without Buy & Hold (None) stays out of the averages and makes the compound None.
    assert ms["benchmark_mean_full_pct"] == pytest.approx(0.5, rel=1e-15)
    assert ms["benchmark_mean_all_pct"] == pytest.approx(2.5 / 4, rel=1e-15)
    assert ms["positive_full_months"] == 2 and ms["benchmark_positive_full_months"] == 1
    expected = (1.01 * 1.02 * 0.99 * 1.04 * 1.005 - 1) * 100
    assert ms["compounded_pct"] == pytest.approx(expected, rel=1e-12) and ms["benchmark_compounded_pct"] is None
    assert ms["note"] is None


@pytest.mark.parametrize("n", [1, 2])
def test_one_or_two_months_have_no_full_month(n):
    ms = monthly_summary(_rows([1.0, 2.0][:n], bench=[3.0, 4.0][:n]))
    assert ms["full_months"] == 0 and ms["note"] == MONTHLY_FEW_TEXT
    assert ms["partial_months"] == ["2025-01", "2025-02"][:n]
    assert ms["mean_full_pct"] is None and ms["benchmark_mean_full_pct"] is None
    assert ms["mean_all_pct"] == pytest.approx(sum([1.0, 2.0][:n]) / n)
    assert ms["positive_full_months"] == 0


def test_no_months_without_a_date_index():
    rows = monthly_returns(pd.Series([1.0, 2.0]), 1.0)
    ms = monthly_summary(rows)
    assert rows == [] and ms["months"] == 0 and ms["partial_months"] == [] and ms["note"] == MONTHLY_NO_MONTHS_TEXT
    assert ms["mean_all_pct"] is None and ms["compounded_pct"] is None and ms["benchmark_compounded_pct"] is None


def test_shorter_buy_and_hold_is_left_out_of_its_means():
    idx = pd.DatetimeIndex(["2025-01-31", "2025-02-28", "2025-03-31", "2025-04-30"])
    rows = monthly_returns(pd.Series([10_100.0, 10_200.0, 10_302.0, 10_302.0], index=idx), 10_000.0,
                           pd.Series([100.0, 110.0, 121.0]))
    ms = monthly_summary(rows)
    assert rows[0]["benchmark_pct"] is None and rows[1]["benchmark_pct"] is None
    assert ms["benchmark_mean_full_pct"] == pytest.approx(10.0) and ms["benchmark_mean_all_pct"] == pytest.approx(10.0)
    assert [r["benchmark_pct"] for r in rows][2:] == pytest.approx([10.0, 10.0])
    assert ms["benchmark_compounded_pct"] is None
    assert ms["compounded_pct"] == pytest.approx(3.02, rel=1e-12)


def test_no_negative_zero():
    ms = monthly_summary(_rows([-0.0, -0.0, -0.0], bench=[0.0, -0.0, 0.0]))
    for key in ("mean_full_pct", "mean_all_pct", "compounded_pct", "benchmark_mean_full_pct"):
        assert math.copysign(1.0, ms[key]) == 1.0, key
