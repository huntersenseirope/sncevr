# free signals: https://194-242-56-10.sslip.io/m/gh
"""Monte Carlo on the order of the trades."""

import json

import numpy as np
import pandas as pd
import pytest

from strategy.quant_model import MovingAverageCrossover, StrategyParams
from strategy.research import monte_carlo
from utils.data_fetcher import generate_mock_ohlcv


def _trades(net_pcts, status=None) -> pd.DataFrame:
    status = status or ["closed"] * len(net_pcts)
    return pd.DataFrame({"net_pct": [float(v) for v in net_pcts], "status": status})


MIXED = _trades([10, -20, 10, 5, -3, 7, -12, 4, 2, -1, 8, -6])


def test_actual_path_by_hand():
    # Factors 1.1, 0.8, 1.1: equity 1 → 1.1 → 0.88 → 0.968. Worst drawdown 0.88/1.1 − 1 = −20%.
    out = monte_carlo(_trades([10, -20, 10]), n=50, seed=1)
    assert out["trades"] == 3
    assert out["actual"]["final_return_pct"] == pytest.approx(-3.2)
    assert out["actual"]["max_drawdown_pct"] == pytest.approx(-20.0)


def test_first_trade_losing_uses_initial_capital_as_peak():
    # Factors 0.9, 1.2, 0.95: equity 0.9 → 1.08 → 1.026. The first peak is the initial capital (1),
    # so the worst drawdown is −10% and not 0 (first point) nor −5% (1.026 / 1.08 − 1).
    out = monte_carlo(_trades([-10, 20, -5]), n=10, seed=1)
    assert out["actual"]["max_drawdown_pct"] == pytest.approx(-10.0)
    assert out["actual"]["final_return_pct"] == pytest.approx(2.6)


@pytest.mark.parametrize(("k", "warning"), [(29, True), (30, False)])
def test_sample_warning_boundary(k, warning):
    assert monte_carlo(_trades([1.0, -0.5] * 15)[:k], n=5, seed=1)["sample_warning"] is warning


def test_result_does_not_depend_on_chunks(monkeypatch):
    from strategy import research

    for method in ("shuffle", "bootstrap"):
        whole = monte_carlo(MIXED, n=257, seed=4, method=method)
        monkeypatch.setattr(research, "_MC_CHUNK_VALUES", 7 * len(MIXED))     # blocks of 7 scenarios
        assert monte_carlo(MIXED, n=257, seed=4, method=method) == whole
        monkeypatch.setattr(research, "_MC_CHUNK_VALUES", 1)                  # one scenario per block
        assert monte_carlo(MIXED, n=257, seed=4, method=method) == whole
        monkeypatch.undo()


def test_exposure_scales_each_trade():
    # With 50% invested the factors become 1 + 0.5 · net: 1.05, 0.9, 1.05.
    out = monte_carlo(_trades([10, -20, 10]), n=50, seed=1, exposure=0.5)
    assert out["actual"]["final_return_pct"] == pytest.approx((1.05 * 0.9 * 1.05 - 1) * 100)
    assert out["actual"]["max_drawdown_pct"] == pytest.approx((0.9 * 1.05 / 1.05 - 1) * 100)


@pytest.mark.parametrize("method", ["shuffle", "bootstrap"])
def test_fixed_seed_is_reproducible(method):
    a = monte_carlo(MIXED, n=300, seed=7, method=method)
    b = monte_carlo(MIXED, n=300, seed=7, method=method)
    assert a == b
    c = monte_carlo(MIXED, n=300, seed=8, method=method)
    assert c["max_drawdown_pct"] != a["max_drawdown_pct"]


def test_shuffle_keeps_final_return_and_median_equals_actual():
    out = monte_carlo(MIXED, n=500, seed=3, method="shuffle")
    final = out["final_return_pct"]
    # The product of the factors does not depend on the order: all the percentiles coincide with the real one.
    assert final["p50"] == out["actual"]["final_return_pct"]
    assert final["p5"] == final["p95"] == final["p50"]
    dd = out["max_drawdown_pct"]
    assert dd["p5"] <= dd["p25"] <= dd["p50"] <= dd["p75"] <= dd["p95"] <= 0
    assert dd["p5"] < dd["p95"]          # the order changes the drawdown


def test_bootstrap_varies_final_return():
    out = monte_carlo(MIXED, n=500, seed=3, method="bootstrap")
    final = out["final_return_pct"]
    assert final["p5"] < final["p50"] < final["p95"]
    assert out["method"] == "bootstrap" and out["simulations"] == 500


def test_open_trade_is_ignored():
    with_open = _trades([10, -20, 10, 50], status=["closed", "closed", "closed", "open"])
    assert monte_carlo(with_open, n=20, seed=1) == monte_carlo(_trades([10, -20, 10]), n=20, seed=1)


def test_no_closed_trades_gives_clear_empty_result():
    for table in (_trades([]), _trades([5.0], status=["open"])):
        out = monte_carlo(table, n=100, seed=1)
        assert out["trades"] == 0
        assert out["actual"] is None
        assert out["final_return_pct"] is None and out["max_drawdown_pct"] is None
        assert "no closed trade" in out["note"]


def test_accepts_list_of_dicts_from_json():
    rows = [{"net_pct": v, "status": "closed"} for v in (10.0, -20.0, 10.0)]
    assert monte_carlo(rows, n=40, seed=2) == monte_carlo(_trades([10, -20, 10]), n=40, seed=2)


def test_rejects_invalid_arguments():
    with pytest.raises(ValueError):
        monte_carlo(MIXED, n=0)
    with pytest.raises(ValueError):
        monte_carlo(MIXED, method="permute")
    for exposure in (0, -0.5, 1.5):
        with pytest.raises(ValueError):
            monte_carlo(MIXED, exposure=exposure)
    with pytest.raises(ValueError):
        monte_carlo(pd.DataFrame({"pnl": [1.0]}))
    for bad in ({"n": True}, {"n": 10_001}, {"n": 2.0}, {"exposure": True}):
        with pytest.raises(ValueError):
            monte_carlo(MIXED, **bad)
    with pytest.raises(ValueError, match="n · trade"):
        monte_carlo(_trades([1.0] * 5000), n=10_000)
    for seed in (-1, 2**32, True, 1.5):
        with pytest.raises(ValueError, match="seed"):
            monte_carlo(MIXED, seed=seed)
    assert monte_carlo(MIXED, n=3, seed=2**32 - 1)["seed"] == 2**32 - 1


@pytest.mark.parametrize("size", [100.0, 50.0])
def test_actual_matches_backtest_equity_at_last_exit(size):
    data = generate_mock_ohlcv("MC", period="5y")
    res = MovingAverageCrossover(StrategyParams(short_window=10, long_window=30, fee_bps=10,
                                                position_size_pct=size)).backtest(data, bars_per_year=252)
    closed = res.round_trips[res.round_trips["status"] == "closed"]
    assert len(closed) > 5
    out = monte_carlo(res.round_trips, n=10, seed=1, exposure=size / 100)
    # Outside the trades the equity does not move: after the last exit it is worth capital × Π factors.
    last_exit = closed["exit_time"].iloc[-1]
    expected = (res.equity_curve.loc[last_exit] / res.metrics["initial_capital"] - 1) * 100
    assert out["actual"]["final_return_pct"] == pytest.approx(expected, abs=1e-4)


def test_pinned_numbers_same_on_every_version():
    # Values fixed with numpy 2.5 / pandas 2.3 and rechecked with pandas 3.0.2 (Pyodide's):
    # RandomState has a stable sequence, so server and browser must give these numbers.
    boot = monte_carlo(MIXED, n=200, seed=11, method="bootstrap")
    assert boot["final_return_pct"] == {"p5": -41.6476, "p25": -20.7307, "p50": 4.2311, "p75": 27.8937,
                                        "p95": 58.3393}
    assert boot["max_drawdown_pct"]["p5"] == -49.3565
    shuffle = monte_carlo(MIXED, n=200, seed=11)
    assert shuffle["max_drawdown_pct"] == {"p5": -34.4858, "p25": -29.6, "p50": -24.8, "p75": -20.8, "p95": -20.0}


def test_result_is_plain_json():
    out = monte_carlo(MIXED, n=100, seed=5, method="bootstrap")
    assert json.loads(json.dumps(out, allow_nan=False)) == out
    assert isinstance(out["final_return_pct"]["p50"], float)
    assert np.isfinite(out["max_drawdown_pct"]["p5"])


# ------------------------------------------------ Equity bands after every trade
BAND_KEYS = ("p5", "p25", "p50", "p75", "p95")


def test_bands_are_off_by_default_and_do_not_change_the_draws():
    plain = monte_carlo(MIXED, n=300, seed=7, method="bootstrap")
    assert "bands" not in plain
    banded = monte_carlo(MIXED, n=300, seed=7, method="bootstrap", bands=True)
    assert {k: v for k, v in banded.items() if k not in ("bands", "bands_note")} == plain
    assert banded["bands_note"] is None


def test_bands_format_and_actual_path_by_hand():
    # Factors 1.1, 0.8, 1.1: equity after every trade 1 → 1.1 → 0.88 → 0.968.
    out = monte_carlo(_trades([10, -20, 10]), n=50, seed=1, bands=True)
    b = out["bands"]
    assert set(b) == {"step", *BAND_KEYS, "actual"}
    assert b["step"] == [0, 1, 2, 3]
    assert b["actual"] == pytest.approx([0.0, 10.0, -12.0, -3.2])
    assert all(len(b[k]) == 4 for k in (*BAND_KEYS, "actual"))
    assert all(b[k][0] == 0.0 for k in (*BAND_KEYS, "actual"))      # step 0 = initial capital
    assert b["actual"][-1] == out["actual"]["final_return_pct"]


@pytest.mark.parametrize("method", ["shuffle", "bootstrap"])
def test_bands_are_ordered_at_every_step(method):
    b = monte_carlo(MIXED, n=400, seed=9, method=method, bands=True)["bands"]
    for i in range(len(b["step"])):
        assert b["p5"][i] <= b["p25"][i] <= b["p50"][i] <= b["p75"][i] <= b["p95"][i]
    assert any(b["p5"][i] < b["p95"][i] for i in range(1, len(b["step"]) - 1))


def test_shuffle_bands_end_on_the_actual_return():
    out = monte_carlo(MIXED, n=500, seed=3, method="shuffle", bands=True)
    b = out["bands"]
    # The product of the factors does not depend on the order: at the last step every percentile is the real one.
    assert b["p50"][-1] == b["actual"][-1] == out["actual"]["final_return_pct"]
    assert all(b[k][-1] == b["actual"][-1] for k in BAND_KEYS)


def test_bootstrap_bands_end_on_the_final_return_percentiles():
    out = monte_carlo(MIXED, n=500, seed=3, method="bootstrap", bands=True)
    for k in BAND_KEYS:
        assert out["bands"][k][-1] == pytest.approx(out["final_return_pct"][k], abs=1e-4)


def test_bands_same_seed_same_numbers_and_chunk_independent(monkeypatch):
    from strategy import research

    a = monte_carlo(MIXED, n=257, seed=4, method="bootstrap", bands=True)
    assert monte_carlo(MIXED, n=257, seed=4, method="bootstrap", bands=True) == a
    monkeypatch.setattr(research, "_MC_CHUNK_VALUES", 1)                  # one scenario per block
    assert monte_carlo(MIXED, n=257, seed=4, method="bootstrap", bands=True) == a
    assert monte_carlo(MIXED, n=257, seed=5, method="bootstrap", bands=True)["bands"] != a["bands"]


def test_bands_keep_at_most_200_points_with_first_and_last_step():
    trades = _trades(([1.5, -1.0, 0.7, -0.4] * 100)[:399])                # 399 trade → 400 step
    b = monte_carlo(trades, n=50, seed=2, bands=True)["bands"]
    assert len(b["step"]) == 200 and b["step"][0] == 0 and b["step"][-1] == 399
    assert all(x < y for x, y in zip(b["step"], b["step"][1:]))
    assert b["step"] == [i * 399 // 199 for i in range(200)]               # deterministic, integers only
    assert all(len(b[k]) == 200 for k in (*BAND_KEYS, "actual"))
    full = np.concatenate(([1.0], np.cumprod(1 + trades["net_pct"].to_numpy() / 100)))
    assert b["actual"] == pytest.approx(((full[b["step"]] - 1) * 100).tolist(), abs=1e-4)


def test_bands_limit_on_simulated_values():
    trades = _trades(([1.5, -1.0, 0.7, -0.4] * 100)[:399])                # K + 1 = 400
    ok = monte_carlo(trades, n=5000, seed=2, bands=True)                    # 5000 · 400 = 2 000 000
    assert ok["bands"] is not None and ok["bands_note"] is None
    over = monte_carlo(trades, n=5001, seed=2, bands=True)                  # 2 000 400 > 2 000 000
    assert over["bands"] is None and "2,000,000" in over["bands_note"]
    assert over["final_return_pct"] == monte_carlo(trades, n=5001, seed=2)["final_return_pct"]


def test_bands_without_closed_trades():
    out = monte_carlo(_trades([5.0], status=["open"]), n=10, seed=1, bands=True)
    assert out["bands"] is None and "no closed trade" in out["bands_note"]


def test_bands_reject_non_boolean():
    for bad in ("true", 1, None):
        with pytest.raises(ValueError, match="bands"):
            monte_carlo(MIXED, n=5, seed=1, bands=bad)


def test_bands_pinned_numbers_same_on_every_version():
    # Fixed with numpy 2.5 / pandas 2.3; the same tests run with pandas 3.0.2 and numpy 2.4.
    b = monte_carlo(MIXED, n=200, seed=11, method="bootstrap", bands=True)["bands"]
    assert b["p5"][6] == -34.9156 and b["p50"][3] == 1.64 and b["p75"][9] == 21.5502
    # The last step coincides with the final-return percentiles already fixed above.
    assert b["p5"][12] == -41.6476 and b["p95"][12] == 58.3393


def test_bands_are_plain_json():
    out = monte_carlo(MIXED, n=100, seed=5, method="bootstrap", bands=True)
    assert json.loads(json.dumps(out, allow_nan=False)) == out
    assert all(type(v) is int for v in out["bands"]["step"])
    assert all(type(v) is float for k in (*BAND_KEYS, "actual") for v in out["bands"][k])


@pytest.mark.parametrize(("execution", "offset"), [("next_open", 0), ("close", 1)])
def test_band_actual_matches_backtest_equity_after_each_exit(execution, offset):
    # Invested share 40% (exposure 0.4) and slippage: actual[k] is the backtest's equity after the k-th
    # closed trade. With next_open the exit is paid on the exit_time bar; with close the backtest's equity
    # pays it on the bar after exit_time (return close → close of the next bar).
    data = generate_mock_ohlcv("MC", period="5y")
    res = MovingAverageCrossover(StrategyParams(short_window=10, long_window=30, fee_bps=10, slippage_bps=5,
                                                position_size_pct=40, execution=execution)).backtest(data,
                                                                                                     bars_per_year=252)
    closed = res.round_trips[res.round_trips["status"] == "closed"]
    assert len(closed) > 10
    b = monte_carlo(res.round_trips, n=5, seed=1, exposure=0.4, bands=True)["bands"]
    eq, cap = res.equity_curve, res.metrics["initial_capital"]
    expected = [(eq.iloc[eq.index.get_loc(t) + offset] / cap - 1) * 100 for t in closed["exit_time"]]
    assert b["step"] == list(range(len(closed) + 1))
    assert b["actual"][1:] == pytest.approx(expected, abs=1e-4)
    # With the wrong exposure (1 instead of 0.4) the path does not coincide.
    wrong = monte_carlo(res.round_trips, n=5, seed=1, exposure=1.0, bands=True)["bands"]["actual"][1:]
    assert wrong != pytest.approx(expected, abs=1e-2)
