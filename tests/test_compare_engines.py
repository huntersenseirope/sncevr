# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
Comparison of QTS's backtest with Backtesting.py and Backtrader.

Tests marked `external`: they run only if the libraries are in a separate environment

    python3 -m venv ~/.venvs/qts-compare
    ~/.venvs/qts-compare/bin/pip install -r requirements-compare.txt
    QTS_COMPARE_PYTHON=~/.venvs/qts-compare/bin/python python -m pytest -q -m external

Without, they are skipped with the reason (CI does not install `requirements-compare.txt`).
Backtesting.py is AGPL-3.0 and Backtrader GPLv3+: test tools only. No network: mock data.
"""

import json
import subprocess

import pandas as pd
import pytest

import tools.compare_external as ce
from strategy.quant_model import MovingAverageCrossover, StrategyParams
from tests.conftest import CLOSE, OPEN, SIGNAL, FixedSignal

pytestmark = pytest.mark.external

SERIES = list(ce.SERIES)                      # 2y-1d and 5d-5m
PARAMS = StrategyParams(short_window=20, long_window=50, fee_bps=5, initial_capital=10_000)
TOLERANCE_PCT = 0.1                           # final equity and Buy & Hold: relative; drawdown: points
_available: dict[str, bool] = {}


def compare_python(engine: str) -> str:
    """Comparison Python; skips the test, saying how to fix it, if the library is missing."""
    python = ce.resolve_compare_python(None)
    if engine not in _available:
        _available[engine] = ce.engine_available(python, engine)
    if not _available[engine]:
        pytest.skip(f"{ce.ENGINES[engine]['module']} not installed: `pip install -r requirements-compare.txt` "
                    f"in a separate environment and `QTS_COMPARE_PYTHON=…` (Python tried: {python})")
    return python


def _matches_qts(engine: str, series: str, tmp_path, params: StrategyParams = PARAMS) -> None:
    python = compare_python(engine)
    data = ce.engine_data("BTC-USD", series)
    # The data are not tamed: the open differs from the previous close, so getting the
    # bar or the execution price wrong would show.
    assert (data["open"].iloc[1:].to_numpy() != data["close"].iloc[:-1].to_numpy()).mean() > 0.99
    report = ce.compare_with_engine(engine, python, data, params, TOLERANCE_PCT, workdir=tmp_path)
    rows = {r["measure"]: r for r in report["rows"]}
    table = ce.format_engine_table(report["rows"], report["label"])
    print(f"\n{report['label']} {report['version']} · {series} · {report['bars']} bars\n{table}")

    assert rows["num_trades"]["QTS"] >= 4, "too few trades for the comparison to say anything"
    assert rows["num_trades"]["ok"], (table, report["first_trade_difference"])
    assert rows["trade_times"]["difference"] == 0, (table, report["first_trade_difference"])
    assert rows["trade_sides"]["difference"] == 0, (table, report["first_trade_difference"])
    assert rows["trade_price_max_rel"]["difference"] <= 1e-9, (table, report["first_trade_difference"])
    # Equity: the row corrected for the known gap (1 − c²)^entries decides, with 1e-6; the raw one is informative.
    assert abs(rows["final_equity_corrected"]["difference"]) <= 1e-6, table
    assert abs(rows["curve_max_rel_corrected"]["difference"]) <= 1e-6, table
    assert abs(rows["buy_and_hold_corrected"]["difference"]) <= 1e-6, table
    assert abs(rows["max_drawdown_pct"]["difference"]) <= TOLERANCE_PCT, table
    assert rows["pending_order"]["ok"], table
    assert report["ok"], table
    # The expected gap is of the order of c² per entry (multiplicative commission in QTS): far
    # below the tolerance. If a day were a hundred times as much, a rule is no longer equal.
    entries = (rows["num_trades"]["QTS"] + 1) // 2
    c = params.fee_bps / 10_000
    assert abs(rows["final_equity"]["difference"]) / 100 <= 100 * entries * c ** 2, table
    assert rows["final_equity"]["informational"]


@pytest.mark.parametrize("series", SERIES)
def test_backtesting_py_matches_qts(series, tmp_path):
    _matches_qts("backtesting", series, tmp_path)


@pytest.mark.parametrize("series", SERIES)
def test_backtrader_matches_qts(series, tmp_path):
    _matches_qts("backtrader", series, tmp_path)


@pytest.mark.parametrize("engine", list(ce.ENGINES))
def test_high_fee_intraday_matches_after_known_correction(engine, tmp_path):
    # 50 bps on the 5-minute series: the raw gap n·c² approaches 0.1% without any error;
    # the corrected row stays within 1e-6 and decides the outcome.
    _matches_qts(engine, "5d-5m", tmp_path, StrategyParams(short_window=20, long_window=50, fee_bps=50))


@pytest.mark.parametrize("engine", list(ce.ENGINES))
def test_very_high_fee_drawdown_is_compared_on_corrected_curve(engine, tmp_path):
    # 150 bps on 5d-5m: the raw drawdown differs by more than 0.1 points from the c² gap alone; the
    # on the corrected curve it stays equal and decides the outcome.
    python = compare_python(engine)
    params = StrategyParams(short_window=20, long_window=50, fee_bps=150)
    report = ce.compare_with_engine(engine, python, ce.engine_data("BTC-USD", "5d-5m"), params, TOLERANCE_PCT,
                                    workdir=tmp_path)
    rows = {r["measure"]: r for r in report["rows"]}
    table = ce.format_engine_table(report["rows"], report["label"])
    print(f"\n{report['label']} · 5d-5m · 150 bps\n{table}")
    assert abs(rows["max_drawdown_pct"]["difference"]) > TOLERANCE_PCT and rows["max_drawdown_pct"]["informational"]
    assert abs(rows["max_drawdown_pct_corrected"]["difference"]) <= 1e-6, table
    assert report["ok"], table


@pytest.mark.parametrize("engine", list(ce.ENGINES))
def test_runner_error_inside_work_is_reported_without_traceback(engine, tmp_path):
    # A non-numeric signal column makes the runner's job raise, after the library import:
    # code 4 and JSON runner_error, no traceback.
    python = compare_python(engine)
    hand = pd.DataFrame({"open": OPEN, "close": CLOSE, "sig": ["x"] * len(CLOSE)},
                        index=pd.date_range("2024-01-01", periods=len(CLOSE), freq="D"))
    config = ce.runner_config(StrategyParams(short_window=1, long_window=2, fee_bps=0), 0,
                              mode="signal_column", signal_column="sig")
    csv, cfg = ce.write_runner_inputs(tmp_path, hand, config)
    out = tmp_path / "result.json"
    proc = subprocess.run([python, str(ce.ENGINES[engine]["runner"]), str(csv), str(cfg), str(out)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 4, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(out.read_text())
    assert payload["error"] == "runner_error" and "ValueError" in payload["message"]
    with pytest.raises(RuntimeError, match="failed"):
        ce.run_engine(engine, python, hand, config, tmp_path / "again")


@pytest.mark.parametrize("engine", list(ce.ENGINES))
def test_runner_refuses_missing_ohlc(engine, tmp_path):
    python = compare_python(engine)
    data = ce.engine_data("BTC-USD", "2y-1d")
    data.iloc[100, data.columns.get_loc("low")] = float("nan")
    with pytest.raises(RuntimeError, match="OHLC"):
        ce.run_engine(engine, python, data, ce.runner_config(PARAMS, 50), tmp_path)


def test_runner_reads_prices_exactly_in_compare_environment(tmp_path):
    # Same CSV read with the separate environment's pandas (also pandas 3, without round_trip).
    python = compare_python("backtesting")
    data = ce.engine_data("BTC-USD", "5d-5m")
    config = ce.runner_config(PARAMS, 50)
    csv, _ = ce.write_runner_inputs(tmp_path, data, config)
    expected = tmp_path / "expected.json"
    expected.write_text(json.dumps({c: data[c].tolist() for c in ("open", "high", "low", "close")}))
    snippet = (
        "import json, sys, warnings; from pathlib import Path; import pandas; "
        "warnings.simplefilter('error'); "           # also Pandas4Warning (DeprecationWarning) of float_precision
        "sys.path.insert(0, sys.argv[1]); import common; "
        "job = common.Job('backtesting', Path(sys.argv[2]), json.loads(sys.argv[3]), Path(sys.argv[4])); "
        "f = common.load_frame(job); e = json.load(open(sys.argv[5])); "
        "sys.exit(0 if all(f[c].tolist() == e[c] for c in e) else 1)"
    )
    proc = subprocess.run([python, "-c", snippet, str(ce.RUNNERS), str(csv), json.dumps(config),
                           str(tmp_path / "out.json"), str(expected)], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("series", SERIES)
@pytest.mark.parametrize("engine", list(ce.ENGINES))
def test_buy_and_hold_matches(engine, series, tmp_path):
    python = compare_python(engine)
    data = ce.engine_data("BTC-USD", series)
    start = ce.common_start_index(PARAMS)
    own = MovingAverageCrossover(PARAMS).backtest(data, start=data.index[start])
    bench = ce.run_engine(engine, python, data, ce.runner_config(PARAMS, start, mode="buy_and_hold"), tmp_path)

    # A single buy, at the open of the bar after the common start, never sold.
    assert [(t["time"], t["side"]) for t in bench.trades] == [(data.index[start + 1].strftime(ce.TIME_FORMAT), "BUY")]
    assert bench.trades[0]["price"] == pytest.approx(float(data["open"].iloc[start + 1]), rel=1e-9)
    assert bench.pending_order is None and len(bench.equity) == len(own.benchmark_curve)
    final = float(own.benchmark_curve.iloc[-1])
    gap_pct = (bench.final_equity / final - 1) * 100
    print(f"\n{engine} · {series} · final Buy & Hold: QTS {final:.4f}, engine {bench.final_equity:.4f}, "
          f"gap {gap_pct:+.3e} %")
    assert abs(gap_pct) <= TOLERANCE_PCT
    # The whole curve, not just the last point.
    worst = max(abs(b / a - 1) for a, b in zip(own.benchmark_curve, bench.equity))
    assert worst * 100 <= TOLERANCE_PCT


@pytest.mark.parametrize("engine", list(ce.ENGINES))
def test_hand_made_series_matches_expected_trades(engine, tmp_path):
    # Hand series from conftest with the signals already ready: the trades verified by hand in
    # tests/test_execution.py (BUY 11 at bar 3, SELL 12 at 5, BUY 9.5 at 7).
    python = compare_python(engine)
    idx = pd.date_range("2024-01-01", periods=len(CLOSE), freq="D")
    hand = pd.DataFrame({"open": OPEN, "close": CLOSE, "sig": SIGNAL}, index=idx, dtype=float)
    params = StrategyParams(short_window=1, long_window=2, fee_bps=0)
    config = ce.runner_config(params, start_index=0, mode="signal_column", signal_column="sig")
    res = ce.run_engine(engine, python, hand, config, tmp_path / "fee0")

    times = [idx[i].strftime(ce.TIME_FORMAT) for i in (3, 5, 7)]
    assert [(t["time"], t["side"], t["price"]) for t in res.trades] == [
        (times[0], "BUY", pytest.approx(11.0, rel=1e-9)), (times[1], "SELL", pytest.approx(12.0, rel=1e-9)),
        (times[2], "BUY", pytest.approx(9.5, rel=1e-9))]
    expected = [10000, 10000, 10000, 10909.09, 11363.64, 10909.09, 10909.09, 11483.25]
    assert res.equity == pytest.approx(expected, abs=0.005)
    assert res.pending_order is None
    # Fully invested: the quantity bought is the whole cash at the open.
    assert res.trades[0]["size"] == pytest.approx(10_000 / 11, rel=1e-6)
    assert res.trades[2]["size"] == pytest.approx(10_909.0909 / 9.5, rel=1e-6)
    # Same trades as QTS's backtest on the same series.
    ref = ce.qts_reference(FixedSignal(params), hand, 0)
    same = ce.compare_trades(ref["trades"], res.trades)
    assert same["first_difference"] is None and same["count_other"] == 3

    # With commission: it stays open until the end, no exit commission (c² of expected gap).
    fee = StrategyParams(short_window=1, long_window=2, fee_bps=10)
    held = hand.assign(sig=[0, 0, 1, 1, 1, 1, 1, 1])
    res = ce.run_engine(engine, python, held, ce.runner_config(fee, 0, mode="signal_column", signal_column="sig"),
                        tmp_path / "fee10")
    c = 10 / 10_000
    assert res.final_equity == pytest.approx(10_000 * (CLOSE[-1] / OPEN[3]) / (1 + c), rel=1e-6)
    assert res.final_equity == pytest.approx(10_000 * (CLOSE[-1] / OPEN[3]) * (1 - c), rel=2 * c ** 2)   # QTS
    assert res.final_equity * (1 - c ** 2) == pytest.approx(10_000 * (CLOSE[-1] / OPEN[3]) * (1 - c), rel=1e-9)

    # Order born on the last bar: it is not executed, it stays pending like QTS's `pending_order`.
    for signal, pending, sides in (([0, 0, 1, 1, 0, 0, 0, 1], "BUY", ["BUY", "SELL"]),
                                   ([0, 0, 1, 1, 1, 1, 1, 0], "SELL", ["BUY"])):
        late = hand.assign(sig=signal)
        res = ce.run_engine(engine, python, late, config, tmp_path / f"pending-{pending}")
        ref = ce.qts_reference(FixedSignal(params), late, 0)
        assert res.pending_order == pending == ref["pending_order"]
        assert [t["side"] for t in res.trades] == sides == [t["side"] for t in ref["trades"]]
