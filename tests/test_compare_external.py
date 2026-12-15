# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Comparison tool with Vibe-Trading: parts that do not require the package."""

import json

import pandas as pd
import pytest

from strategy.quant_model import MovingAverageCrossover, StrategyParams
from tools.compare_external import (
    Summary,
    compare,
    comparison_data,
    prepare_vibe_run,
    qts_summary,
    vibe_summary,
)


def test_comparison_data_aligns_execution_prices():
    d = comparison_data("BTC-USD", "1y")
    assert (d["open"].iloc[1:].values == d["close"].iloc[:-1].values).all()
    assert (d["high"] >= d[["open", "close"]].max(axis=1)).all()
    assert (d["low"] <= d[["open", "close"]].min(axis=1)).all()
    assert (d.index.to_series().diff().dropna() == pd.Timedelta(days=1)).all()   # 24/7


def test_prepare_vibe_run_writes_inputs(tmp_path):
    d = comparison_data("BTC-USD", "1y")
    params = StrategyParams(short_window=7, long_window=21, fee_bps=8)
    run, home = prepare_vibe_run(tmp_path, d, params)
    config = json.loads((run / "config.json").read_text())
    assert config["commission"] == pytest.approx(0.0008) and config["slippage"] == 0.0
    assert config["source"] == "local" and config["initial_cash"] == 10_000
    code = (run / "code" / "signal_engine.py").read_text()
    assert "short_window: int = 7" in code and "long_window: int = 21" in code
    compile(code, "signal_engine.py", "exec")
    assert (home / ".vibe-trading" / "data-bridge" / "config.yaml").read_text().count("BTC-USDT") == 1


def _fake_artifacts(run, final, trades):
    art = run / "artifacts"
    art.mkdir(parents=True)
    pd.DataFrame({"max_drawdown": [-0.1], "benchmark_return": [0.2]}).to_csv(art / "metrics.csv", index=False)
    pd.DataFrame({"equity": [10_000, final]}).to_csv(art / "equity.csv", index=False)
    pd.DataFrame(trades, columns=["side", "reason"]).to_csv(art / "trades.csv", index=False)


def test_vibe_summary_ignores_end_of_backtest_close(tmp_path):
    _fake_artifacts(tmp_path, 11_000, [("buy", "signal"), ("sell", "signal"), ("buy", "signal"),
                                       ("sell", "end_of_backtest")])
    s = vibe_summary(tmp_path, 10_000)
    assert (s.buys, s.sells) == (2, 1)
    assert s.total_return_pct == pytest.approx(10.0)
    assert s.max_drawdown_pct == pytest.approx(-10.0) and s.buy_and_hold_pct == pytest.approx(20.0)


def test_compare_flags_differences():
    a = Summary("QTS", 11_000, 10.0, -10.0, 2, 1, 20.0)
    same = Summary("Vibe-Trading", 11_000.5, 10.005, -10.002, 2, 1, 20.001)
    assert all(r["ok"] for r in compare(a, same, 0.1))
    off = Summary("Vibe-Trading", 11_200, 12.0, -10.0, 3, 1, 20.0)
    bad = {r["measure"] for r in compare(a, off, 0.1) if not r["ok"]}
    assert bad == {"final_equity", "total_return_pct", "buys"}


def test_qts_summary_charges_final_close_when_in_position():
    d = comparison_data("BTC-USD", "2y")
    p0 = StrategyParams(fee_bps=0)
    p5 = StrategyParams(fee_bps=5)
    s0 = qts_summary(d, p0, 365)
    s5 = qts_summary(d, p5, 365)
    assert s5.final_equity < s0.final_equity
    assert s0.buys >= s0.sells


def test_qts_summary_benchmark_uses_the_other_engine_rule():
    # Vibe-Trading measures Buy & Hold from bar 0, close on close and without costs: in the comparison
    # QTS does the same, otherwise the row would always be «DIFFERENT» (QTS's backtest starts after
    # the warm-up and pays the entry commission).
    d = comparison_data("BTC-USD", "2y")
    expected = (d["close"].iloc[-1] / d["close"].iloc[0] - 1) * 100
    for fee in (0, 25):
        s = qts_summary(d, StrategyParams(fee_bps=fee), 365)
        assert s.buy_and_hold_pct == pytest.approx(expected)
    own = MovingAverageCrossover(StrategyParams(fee_bps=25)).backtest(d, bars_per_year=365).metrics
    assert abs(own["buy_and_hold_return_pct"] - expected) > 0.1


# ===================================================================================
# Backtesting.py and Backtrader: parts that do not require the libraries
# ===================================================================================
import contextlib  # noqa: E402
import importlib.util  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import warnings  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402

import tools.compare_external as ce  # noqa: E402
from tests.conftest import CLOSE, OPEN, SIGNAL, FixedSignal  # noqa: E402
from tools.build_static_site import PY_FILES  # noqa: E402
from utils.data_fetcher import generate_mock_ohlcv  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RUNNERS = ROOT / "tools" / "external_runners"


def _trade(time, side, price, size=1.0):
    return {"time": time, "side": side, "price": price, "size": size}


def test_runner_config_carries_fee_capital_and_start_index(tmp_path):
    params = StrategyParams(short_window=7, long_window=21, fee_bps=8, initial_capital=25_000)
    config = ce.runner_config(params, start_index=21)
    assert config["fee"] == pytest.approx(0.0008) and config["fee_bps"] == 8
    assert config["initial_capital"] == 25_000 and config["start_index"] == 21
    assert (config["short_window"], config["long_window"], config["mode"]) == (7, 21, "sma")
    assert config["slippage"] == 0.0 and config["execution"] == "next_open"
    column = ce.runner_config(params, start_index=0, mode="signal_column", signal_column="sig")
    assert column["mode"] == "signal_column" and column["signal_column"] == "sig" and column["start_index"] == 0
    assert ce.runner_config(params, start_index=21, mode="buy_and_hold")["mode"] == "buy_and_hold"
    with pytest.raises(ValueError):
        ce.runner_config(params, start_index=21, mode="martingale")
    with pytest.raises(ValueError):
        ce.runner_config(params, start_index=0, mode="signal_column")           # the column is missing
    with pytest.raises(ValueError):
        ce.runner_config(StrategyParams(slippage_bps=5), start_index=50)        # slippage not compared
    with pytest.raises(ValueError):
        ce.runner_config(StrategyParams(execution="close"), start_index=50)     # only next_open

    # The files written for the runner: CSV with the time as text and the same prices, JSON with the configuration.
    data = generate_mock_ohlcv("BTC-USD", "5d", "5m")
    csv, cfg = ce.write_runner_inputs(tmp_path, data, config)
    back = pd.read_csv(csv, float_precision="round_trip")
    assert list(back.columns[:6]) == ["time", "open", "high", "low", "close", "volume"] and len(back) == len(data)
    assert back["time"].iloc[-1] == data.index[-1].strftime(ce.TIME_FORMAT) and back["time"].is_unique
    np.testing.assert_array_equal(back["open"].to_numpy(), data["open"].to_numpy())   # no rounding
    np.testing.assert_array_equal(back["close"].to_numpy(), data["close"].to_numpy())
    assert json.loads(cfg.read_text()) == config


def test_runner_result_parsing_from_fake_json():
    payload = {"engine": "backtesting", "version": "0.6.5", "final_equity": 10_500.0, "pending_order": None,
               "equity": [10_000.0, 10_200.0, 10_500.0],
               "trades": [{"time": "2024-01-04 00:00:00", "side": "BUY", "price": 11.0, "size": 909.09, "bar": 3}]}
    res = ce.parse_runner_result(payload)
    assert (res.engine, res.version, res.final_equity, res.pending_order) == ("backtesting", "0.6.5", 10_500.0, None)
    assert res.equity == [10_000.0, 10_200.0, 10_500.0]
    assert res.trades == [_trade("2024-01-04 00:00:00", "BUY", 11.0, 909.09)]
    with pytest.raises(RuntimeError, match="final_equity"):
        ce.parse_runner_result({k: v for k, v in payload.items() if k != "final_equity"})
    with pytest.raises(RuntimeError, match="equity"):
        ce.parse_runner_result({**payload, "final_equity": 9_999.0})          # it is not the last point of the curve
    with pytest.raises(RuntimeError, match="side"):
        ce.parse_runner_result({**payload, "trades": [{**payload["trades"][0], "side": "SHORT"}]})
    with pytest.raises(RuntimeError, match="order rejected"):
        ce.parse_runner_result({"engine": "backtrader", "error": "runner_error", "message": "order rejected"})
    with pytest.raises(ce.MissingLibrary) as missing:
        ce.parse_runner_result({"engine": "backtrader", "error": "missing_library", "library": "backtrader",
                                "message": "No module named 'backtrader'"})
    assert missing.value.library == "backtrader"


def test_compare_trades_flags_date_side_and_price_differences():
    qts = [_trade("2024-01-04 00:00:00", "BUY", 11.0), _trade("2024-01-06 00:00:00", "SELL", 12.0),
           _trade("2024-01-08 00:00:00", "BUY", 9.5)]
    same = [dict(t, price=t["price"] * (1 + 5e-10), size=3.0) for t in qts]   # within 1e-9, the quantity does not matter
    ok = ce.compare_trades(qts, same)
    assert (ok["count_qts"], ok["count_other"], ok["time_mismatches"], ok["side_mismatches"]) == (3, 3, 0, 0)
    assert 0 < ok["max_price_rel_diff"] <= 1e-9 and ok["first_difference"] is None

    late = [qts[0], dict(qts[1], time="2024-01-07 00:00:00"), qts[2]]
    d = ce.compare_trades(qts, late)
    assert d["time_mismatches"] == 1 and d["side_mismatches"] == 0
    assert d["first_difference"]["index"] == 1 and d["first_difference"]["other"]["time"] == "2024-01-07 00:00:00"

    flipped = [qts[0], dict(qts[1], side="BUY"), qts[2]]
    assert ce.compare_trades(qts, flipped)["side_mismatches"] == 1

    priced = [qts[0], qts[1], dict(qts[2], price=9.5 * (1 + 1e-6))]
    d = ce.compare_trades(qts, priced)
    assert d["max_price_rel_diff"] == pytest.approx(1e-6, rel=1e-3) and d["first_difference"]["index"] == 2

    d = ce.compare_trades(qts, qts[:2])
    assert (d["count_qts"], d["count_other"]) == (3, 2) and d["first_difference"]["index"] == 2
    assert d["first_difference"]["other"] is None

    # The table's rows: every real difference becomes «DIFFERENT».
    c = 5 / 10_000
    k = 1 - c ** 2                    # known gap per entry: multiplicative commission in QTS
    reference = {"trades": qts, "equity": [10_000.0, 10_400.0, 9_984.0, 11_483.25], "entry_counts": [0, 1, 1, 2],
                 "final_equity": 11_483.25, "pending_order": None, "max_drawdown_pct": -4.0,
                 "benchmark_final": 9_000.0}

    def engine_curve(ref):
        return [v / k ** n for v, n in zip(ref["equity"], ref["entry_counts"])]

    def rows_for(trades=same, pending=None, bh=9_000.0 / k, curve=None, ref=reference, fee=c):
        curve = engine_curve(ref) if curve is None else curve
        result = ce.EngineResult("backtesting", "0.6.6", list(trades), curve, curve[-1], pending)
        bench = ce.EngineResult("backtesting", "0.6.6", [], [10_000.0, bh], bh, None)
        return {r["measure"]: r for r in ce.compare_engine(ref, result, bench, fee=fee, tolerance_pct=0.1)}

    def bad(**kw):
        return {name for name, r in rows_for(**kw).items() if not r["ok"]}

    good = rows_for()
    assert all(r["ok"] for r in good.values()), good
    # Raw rows only informative; the ones corrected with (1 − c²)^entries decide.
    assert good["final_equity"]["informational"] and good["buy_and_hold_final"]["informational"]
    assert not good["final_equity_corrected"]["informational"]
    assert good["final_equity"]["difference"] == pytest.approx((1 / k ** 2 - 1) * 100)   # real gap, in %
    assert abs(good["final_equity_corrected"]["difference"]) < 1e-12
    assert abs(good["curve_max_rel_corrected"]["difference"]) < 1e-12
    assert abs(good["buy_and_hold_corrected"]["difference"]) < 1e-12
    assert bad(trades=late) == {"trade_times"}
    assert bad(trades=flipped) == {"trade_sides"}
    assert bad(trades=priced) == {"trade_price_max_rel"}
    assert bad(trades=qts[:2]) == {"num_trades"}
    assert bad(pending="SELL") == {"pending_order"}
    last_off = engine_curve(reference)
    last_off[-1] *= 1 + 2e-6
    assert bad(curve=last_off) == {"final_equity_corrected", "curve_max_rel_corrected"}
    mid_off = engine_curve(reference)
    mid_off[1] *= 1 + 2e-6
    assert bad(curve=mid_off) == {"curve_max_rel_corrected"}
    assert "curve_max_rel_corrected" in bad(curve=engine_curve(reference)[1:])           # different length
    dip = engine_curve(reference)
    dip[2] = 9_000.0
    assert bad(curve=dip) == {"max_drawdown_pct_corrected", "curve_max_rel_corrected"}
    assert good["max_drawdown_pct"]["informational"] and not good["max_drawdown_pct_corrected"]["informational"]
    assert abs(good["max_drawdown_pct_corrected"]["difference"]) < 1e-9
    # Buy & Hold commission wrong by 1e-5: the raw 0.1% does not see it, the corrected row does.
    assert bad(bh=9_000.0 / k * (1 + 1e-5)) == {"buy_and_hold_corrected"}
    assert rows_for(bh=9_000.0 / k * (1 + 1e-5))["buy_and_hold_final"]["ok"]
    # 50 bps and 60 entries: the raw gap exceeds 0.1% without any error, the outcome stays ok.
    c50 = 50 / 10_000
    many = {**reference, "entry_counts": [0, 20, 40, 60]}
    curve50 = [v / (1 - c50 ** 2) ** n for v, n in zip(many["equity"], many["entry_counts"])]
    rows50 = rows_for(ref=many, curve=curve50, fee=c50, bh=9_000.0 / (1 - c50 ** 2))
    assert rows50["final_equity"]["difference"] > 0.1 and all(r["ok"] for r in rows50.values())
    # The c² gap grows along the curve and moves the raw drawdown beyond 0.1 points: the corrected one decides.
    c150 = 150 / 10_000
    deep = {**reference, "equity": [10_000.0, 10_400.0, 9_984.0, 9_000.0], "max_drawdown_pct": -13.4615384615,
            "entry_counts": [0, 0, 0, 60], "final_equity": 9_000.0}
    curve150 = [v / (1 - c150 ** 2) ** n for v, n in zip(deep["equity"], deep["entry_counts"])]
    rows150 = rows_for(ref=deep, curve=curve150, fee=c150, bh=9_000.0 / (1 - c150 ** 2))
    assert abs(rows150["max_drawdown_pct"]["difference"]) > 0.1 and rows150["max_drawdown_pct"]["informational"]
    assert all(r["ok"] for r in rows150.values()), rows150
    table = ce.format_engine_table(list(rows_for(trades=late).values()), "Backtesting.py")
    assert "DIFFERENT" in table and "trade_times" in table and "Backtesting.py" in table
    assert "info" in table and "final_equity_corrected" in table


def test_qts_reference_uses_common_start():
    data = generate_mock_ohlcv("BTC-USD", "2y", "1d")
    params = StrategyParams(short_window=10, long_window=30, fee_bps=5)
    start = ce.common_start_index(params)
    assert start == 30                                              # long_window, equal for all the engines
    strat = MovingAverageCrossover(params)
    ref = ce.qts_reference(strat, data, start)
    own = strat.backtest(data, start=data.index[start])
    assert len(ref["equity"]) == len(data) - start and ref["equity"][0] == params.initial_capital
    assert ref["final_equity"] == pytest.approx(float(own.equity_curve.iloc[-1]))
    assert ref["benchmark_final"] == pytest.approx(float(own.benchmark_curve.iloc[-1]))
    assert ref["pending_order"] == own.metrics["pending_order"]
    assert len(ref["trades"]) == len(own.trades) > 2
    # Entries executed up to every bar: needed to correct the known c² gap of the curve.
    counts = ref["entry_counts"]
    assert len(counts) == len(ref["equity"]) and counts[0] == 0
    assert all(b - a in (0, 1) for a, b in zip(counts, counts[1:]))
    assert counts[-1] == sum(t["side"] == "BUY" for t in ref["trades"])
    first = ref["trades"][0]
    assert first["time"] >= data.index[start + 1].strftime(ce.TIME_FORMAT)      # first possible order: start + 1
    assert first["price"] == float(data["open"].loc[pd.Timestamp(first["time"])])   # full price, not rounded
    # Without a common start QTS would start one bar earlier (warm-up = long_window − 1).
    assert len(strat.backtest(data).equity_curve) == len(ref["equity"]) + 1
    # Hand series from conftest: the same trades verified in tests/test_execution.py.
    idx = pd.date_range("2024-01-01", periods=len(CLOSE), freq="D")
    hand = pd.DataFrame({"open": OPEN, "close": CLOSE, "sig": SIGNAL}, index=idx, dtype=float)
    ref = ce.qts_reference(FixedSignal(StrategyParams(short_window=1, long_window=2, fee_bps=0)), hand, 0)
    assert [(t["time"][:10], t["side"], t["price"]) for t in ref["trades"]] == [
        ("2024-01-04", "BUY", 11.0), ("2024-01-06", "SELL", 12.0), ("2024-01-08", "BUY", 9.5)]
    assert ref["final_equity"] == pytest.approx(11_483.25, abs=0.005)
    assert ref["entry_counts"] == [0, 0, 0, 1, 1, 1, 1, 2]
    # Non-common start: the message says from which bar QTS really starts and why.
    with pytest.raises(ValueError, match="warm-up"):
        ce.qts_reference(MovingAverageCrossover(params), data, 5)
    with pytest.raises(ValueError) as err:
        ce.qts_reference(FixedSignal(StrategyParams(short_window=1, long_window=2)),
                         hand.iloc[[0, 1, 2, 3, 2, 5, 6, 7]].set_axis(idx[[0, 1, 2, 3, 2, 5, 6, 7]]), 4)
    assert "warm-up" not in str(err.value) and "date" in str(err.value)
    with pytest.raises(ValueError, match="outside"):
        ce.qts_reference(MovingAverageCrossover(params), data, len(data))


@pytest.mark.parametrize("engine", ["backtesting", "backtrader"])
def test_missing_library_is_reported_not_crashed(engine, tmp_path, monkeypatch, capsys):
    # A fake library that cannot be imported, placed in front of the real one (if there is one): the runner must say so
    # with a JSON and code 3, without a traceback; the tool exits with 2 and explains how to install it.
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / f"{engine}.py").write_text(f'raise ImportError("No module named {engine!r} (fake)")\n', encoding="utf-8")
    data = generate_mock_ohlcv("BTC-USD", "1y", "1d")
    config = ce.runner_config(StrategyParams(), start_index=50)
    with pytest.raises(ce.MissingLibrary) as err:
        ce.run_engine(engine, sys.executable, data, config, workdir=tmp_path / "work",
                      extra_env={"PYTHONPATH": str(fake)})
    assert err.value.library == engine and "requirements-compare.txt" in str(err.value)
    assert "Traceback" not in str(err.value)

    monkeypatch.setenv("PYTHONPATH", str(fake))
    monkeypatch.delenv("QTS_COMPARE_PYTHON", raising=False)
    assert ce.engine_available(sys.executable, engine) is False
    code = ce.main(["--engine", engine, "--series", "2y-1d"])
    out = capsys.readouterr()
    assert code == 2
    assert "requirements-compare.txt" in out.err and "QTS_COMPARE_PYTHON" in out.err and "Traceback" not in out.err
    assert "ok" not in out.out.split() and "DIFFERENT" not in out.out          # no parity declared


def test_compare_python_comes_from_argument_then_environment(monkeypatch):
    monkeypatch.setenv("QTS_COMPARE_PYTHON", "/env/python")
    assert ce.resolve_compare_python("/arg/python") == "/arg/python"
    assert ce.resolve_compare_python(None) == "/env/python"
    monkeypatch.delenv("QTS_COMPARE_PYTHON")
    assert ce.resolve_compare_python(None) == sys.executable


def test_requirements_compare_is_not_referenced_by_runtime_files():
    text = (ROOT / "requirements-compare.txt").read_text(encoding="utf-8")
    header = "\n".join(line for line in text.splitlines() if line.startswith("#"))
    assert "AGPL-3.0" in header and "GPLv3+" in header and "separate environment" in header
    assert "test tools only" in header.lower()
    pins = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
    assert pins == ["-c constraints-compare.txt", "backtesting==0.6.6", "backtrader==1.9.78.123"]
    # Dependency constraints at the tested versions: the comparison is reproducible.
    constraints = (ROOT / "constraints-compare.txt").read_text(encoding="utf-8")
    pinned = dict(line.split("==") for line in constraints.splitlines() if "==" in line and not line.startswith("#"))
    assert pinned["pandas"] == "3.1.1" and pinned["numpy"] == "2.5.5" and pinned["bokeh"] == "3.10.2"
    assert "pandas 2.3.3" in header and "3.1.1" in header             # pandas versions tried
    for name in ("requirements.txt", "requirements-dev.txt", "Dockerfile"):
        runtime = (ROOT / name).read_text(encoding="utf-8").lower()
        for word in ("requirements-compare", "constraints-compare", "backtesting", "backtrader"):
            assert word not in runtime, (name, word)


def test_runners_are_not_in_static_site_files():
    assert RUNNERS.is_dir()
    for rel in PY_FILES:
        assert not rel.startswith("tools/") and "external_runners" not in rel, rel
        source = (ROOT / rel).read_text(encoding="utf-8")
        for word in ("import backtesting", "from backtesting", "import backtrader", "from backtrader",
                     "external_runners", "compare_external"):
            assert word not in source, (rel, word)
    # Not even the comparison tool imports the libraries: they run only in the subprocess.
    tool = (ROOT / "tools" / "compare_external.py").read_text(encoding="utf-8")
    assert "import backtesting" not in tool and "import backtrader" not in tool


def test_runners_compile():
    names = sorted(p.name for p in RUNNERS.glob("*.py"))
    assert {"backtesting_runner.py", "backtrader_runner.py"} <= set(names)
    for path in RUNNERS.glob("*.py"):
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
    # Without arguments the runner explains the usage and exits with 2: the library is not needed to know it.
    for name in ("backtesting_runner.py", "backtrader_runner.py"):
        proc = subprocess.run([sys.executable, str(RUNNERS / name)], capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2 and "usage:" in proc.stderr and "Traceback" not in proc.stderr


def test_vibe_path_is_still_the_default(capsys):
    # The Vibe-Trading path stays as it is: without --engine --vibe-python is asked for as before.
    with pytest.raises(SystemExit) as err:
        ce.main([])
    assert err.value.code == 2 and "--vibe-python" in capsys.readouterr().err



# Series, exit codes, errors
def test_engine_series_are_really_different():
    daily, intraday = ce.engine_data("BTC-USD", "2y-1d"), ce.engine_data("BTC-USD", "5d-5m")
    assert len(daily) == 730 and len(intraday) == 1440
    assert (daily.index.to_series().diff().dropna() == pd.Timedelta(days=1)).all()
    assert (intraday.index.to_series().diff().dropna() == pd.Timedelta(minutes=5)).all()


def _fake_report(engine, ok=True):
    row = {"measure": "num_trades", "QTS": 1, "other": 1 if ok else 2, "difference": 0 if ok else 1, "unit": "",
           "ok": ok, "informational": False}
    return {"engine": engine, "label": ce.ENGINES[engine]["label"], "version": "x", "bars": 1, "start_index": 50,
            "rows": [row], "ok": ok, "first_trade_difference": None}


@pytest.fixture
def fake_engines(monkeypatch):
    """Fake engines: for each one «ok», «different», «error» or «missing»; records the calls."""
    behaviour, calls = {}, []
    monkeypatch.setattr(ce, "engine_available", lambda python, engine: True)

    def fake(engine, python, data, params, tolerance_pct=0.1, workdir=None, bars_per_year=None):
        calls.append(engine)
        what = behaviour.get(engine, "ok")
        if what == "error":
            raise RuntimeError("The test runner failed: JSON unreadable")
        if what == "missing":
            raise ce.MissingLibrary(ce.ENGINES[engine]["module"])
        return _fake_report(engine, ok=what == "ok")

    monkeypatch.setattr(ce, "compare_with_engine", fake)
    return behaviour, calls


ALL_TWO = ["--engine", "backtesting", "backtrader", "--series", "2y-1d"]


def test_exit_codes_ok_different_error_and_mixed(fake_engines, capsys):
    behaviour, calls = fake_engines
    assert ce.main(ALL_TWO) == 0 and calls == ["backtesting", "backtrader"]
    behaviour["backtesting"] = "different"
    assert ce.main(ALL_TWO) == ce.EXIT_DIFFERENT == 1
    # An error is not «DIFFERENT»: code 3, and the other engine runs anyway.
    behaviour.clear()
    behaviour["backtesting"] = "error"
    calls.clear()
    assert ce.main(ALL_TWO) == ce.EXIT_ERROR == 3
    assert calls == ["backtesting", "backtrader"]
    err = capsys.readouterr().err
    assert "JSON unreadable" in err and "Traceback" not in err
    # Mixed case: a real difference counts more than an error (1 > 3 > 2 > 0).
    behaviour["backtrader"] = "different"
    assert ce.main(ALL_TWO) == 1
    behaviour.clear()
    behaviour["backtrader"] = "missing"
    assert ce.main(ALL_TWO) == ce.EXIT_MISSING == 2
    behaviour["backtesting"] = "error"
    assert ce.main(ALL_TWO) == 3


def test_errors_are_written_in_json_too(fake_engines, capsys):
    behaviour, _ = fake_engines
    behaviour["backtesting"] = "error"
    assert ce.main([*ALL_TWO, "--json"]) == 3
    out = json.loads(capsys.readouterr().out)
    by_engine = {r["engine"]: r for r in out["engines"]}
    assert by_engine["backtesting"]["error"] == "runner_error" and "unreadable" in by_engine["backtesting"]["message"]
    assert by_engine["backtrader"]["ok"] is True and out["exit_code"] == 3


@pytest.mark.parametrize("argv, words", [
    (["--long", "2000"], "bars"),
    (["--short", "50", "--long", "20"], "short_window"),
    (["--fee-bps", "-5"], "fee_bps"),
    (["--capital", "0"], "initial_capital"),
    (["--compare-python", "/does/not/exist/python"], "not found"),
])
def test_bad_parameters_stop_before_running(argv, words, capsys, monkeypatch):
    monkeypatch.setattr(ce, "compare_with_engine", lambda *a, **k: pytest.fail("it should not have run"))
    with pytest.raises(SystemExit) as err:
        ce.main(["--engine", "backtesting", *argv])
    assert err.value.code == 2
    stderr = capsys.readouterr().err
    assert words in stderr and "Traceback" not in stderr and "not installed" not in stderr
    with pytest.raises(SystemExit):
        ce.main(["--engine", "backtesting", "--json", *argv])
    assert words in json.loads(capsys.readouterr().out)["message"]


def test_vibe_error_is_reported_with_code_3(tmp_path, capsys):
    code = ce.main(["--vibe-python", str(tmp_path / "missing" / "python"), "--workdir", str(tmp_path / "w")])
    assert code == 3
    assert "Traceback" not in capsys.readouterr().err


def _fake_runner(tmp_path, body, name):
    script = tmp_path / f"fake_runner_{name}.py"
    script.write_text("import json, sys\n" + body, encoding="utf-8")
    return script


def test_run_engine_ignores_stale_result_and_cleans_temp_dirs(tmp_path, monkeypatch):
    data = generate_mock_ohlcv("BTC-USD", "1y", "1d")
    config = ce.runner_config(StrategyParams(), start_index=50)
    # A stale result.json in the working folder and a runner that writes nothing: error, not the stale one.
    work = tmp_path / "work"
    work.mkdir()
    (work / "result.json").write_text(json.dumps({"engine": "backtesting", "version": "stale", "trades": [],
                                                  "equity": [1.0], "final_equity": 1.0, "pending_order": None}))
    silent = _fake_runner(tmp_path, "sys.exit(0)\n", "silent")
    monkeypatch.setitem(ce.ENGINES, "backtesting", {**ce.ENGINES["backtesting"], "runner": silent})
    with pytest.raises(RuntimeError, match="did not write"):
        ce.run_engine("backtesting", sys.executable, data, config, workdir=work)
    # Unreadable JSON: clear error.
    garbled = _fake_runner(tmp_path, "open(sys.argv[3], 'w').write('{not json')\n", "garbled")
    monkeypatch.setitem(ce.ENGINES, "backtesting", {**ce.ENGINES["backtesting"], "runner": garbled})
    with pytest.raises(RuntimeError, match="unreadable"):
        ce.run_engine("backtesting", sys.executable, data, config, workdir=work)
    # Nonexistent Python: said as such, not as a missing library.
    with pytest.raises(RuntimeError, match="not found"):
        ce.run_engine("backtesting", str(tmp_path / "missing"), data, config, workdir=work)
    # Without workdir: no folder left around, neither with success nor with error.
    temp = tmp_path / "tmp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    good = _fake_runner(tmp_path, "json.dump({'engine': 'backtesting', 'version': '0', 'trades': [], "
                                  "'equity': [1.0], 'final_equity': 1.0, 'pending_order': None}, "
                                  "open(sys.argv[3], 'w'))\n", "good")
    monkeypatch.setitem(ce.ENGINES, "backtesting", {**ce.ENGINES["backtesting"], "runner": good})
    assert ce.run_engine("backtesting", sys.executable, data, config).final_equity == 1.0
    monkeypatch.setitem(ce.ENGINES, "backtesting", {**ce.ENGINES["backtesting"], "runner": silent})
    with pytest.raises(RuntimeError):
        ce.run_engine("backtesting", sys.executable, data, config)
    assert list(temp.iterdir()) == []


# Runner modules loaded in the tests' process: `common` is imported by backtesting_runner.py itself.
RUNNER_MODULES = ("common", "qts_runner_common", "qts_backtesting_runner")


@contextlib.contextmanager
def isolated_runner_imports():
    """
    Loads the runners without side effects on the session: on exit `sys.path` is back as it was and
    `sys.modules` loses the runners' modules (also `common`, which the runner imports by itself).
    """
    saved_path = list(sys.path)
    saved = {name: sys.modules[name] for name in RUNNER_MODULES if name in sys.modules}
    try:
        yield
    finally:
        sys.path[:] = saved_path
        folder = str(RUNNERS)
        for name, module in list(sys.modules.items()):
            if name in RUNNER_MODULES or str(getattr(module, "__file__", "") or "").startswith(folder):
                del sys.modules[name]
        sys.modules.update(saved)


def load_runner_module(filename: str, name: str):
    """Loads a file of tools/external_runners as module `name` (to be used in `isolated_runner_imports`)."""
    spec = importlib.util.spec_from_file_location(name, RUNNERS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module                  # the dataclasses look for the module here
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def runner_modules():
    """Fixture: gives `load_runner_module` and at the end checks that the runners leave no traces."""
    with isolated_runner_imports():
        yield load_runner_module
    assert _runner_traces() == ([], [])


def test_runner_load_frame_reads_prices_exactly(tmp_path, runner_modules):
    common = runner_modules("common.py", "qts_runner_common")
    data = generate_mock_ohlcv("BTC-USD", "5d", "5m")
    config = ce.runner_config(StrategyParams(), start_index=50)
    csv, cfg = ce.write_runner_inputs(tmp_path, data, config)
    job = common.Job("backtesting", csv, config, tmp_path / "result.json")
    with warnings.catch_warnings():
        warnings.simplefilter("error")              # no warning, with any version of pandas
        frame = common.load_frame(job)
    for column in ("open", "high", "low", "close"):
        np.testing.assert_array_equal(frame[column].to_numpy(), data[column].to_numpy())   # bit per bit
    assert list(frame["time"]) == list(data.index.strftime(ce.TIME_FORMAT))
    # Values that pandas 3.0.2's default parser rounds badly (0.1234567890123456 instead of
    # 0.12345678901234568): the reading must be exact like Python's float(), in every version.
    tricky = ["0.1234567890123456789", "1e-320", "123456789.12345678901", "2.2250738585072014e-308"]
    hand = tmp_path / "hand.csv"
    hand.write_text("time,open,high,low,close,volume\n" + "".join(
        f"2024-01-0{i + 1} 00:00:00,{v},{v},{v},{v},1\n" for i, v in enumerate(tricky)), encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        frame = common.load_frame(common.Job("backtesting", hand, {**config, "start_index": 0},
                                             tmp_path / "hand.json"))
    for column in ("open", "high", "low", "close"):
        assert frame[column].tolist() == [float(v) for v in tricky]
        assert frame[column].dtype == np.float64


def test_runner_refuses_missing_ohlc_and_bad_config(tmp_path, runner_modules):
    common = runner_modules("common.py", "qts_runner_common")
    data = generate_mock_ohlcv("BTC-USD", "1y", "1d")
    data.iloc[7, data.columns.get_loc("high")] = np.nan
    config = ce.runner_config(StrategyParams(), start_index=50)
    csv, _ = ce.write_runner_inputs(tmp_path, data, config)
    out = tmp_path / "result.json"
    with pytest.raises(SystemExit) as err:
        common.load_frame(common.Job("backtrader", csv, config, out))
    assert err.value.code == 4
    payload = json.loads(out.read_text())
    assert payload["error"] == "runner_error" and "OHLC" in payload["message"] and "high" in payload["message"]
    # Configuration that does not exist: error in the JSON and code 4, without a traceback and without importing the library.
    for name in ("backtesting_runner.py", "backtrader_runner.py"):
        out.unlink(missing_ok=True)
        proc = subprocess.run([sys.executable, str(RUNNERS / name), str(csv), str(tmp_path / "missing.json"), str(out)],
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 4 and "Traceback" not in proc.stderr, proc.stderr
        assert json.loads(out.read_text())["error"] == "runner_error"


def test_backtesting_runner_fails_on_canceled_orders(tmp_path, runner_modules):
    # Real message of Backtesting.py 0.6.6 when the margin is missing: it must stop the runner, not pass.
    runner = runner_modules("backtesting_runner.py", "qts_backtesting_runner")
    common = sys.modules["common"]              # imported by the runner; the fixture removes it at the end
    job = common.Job("backtesting", tmp_path / "data.csv", {}, tmp_path / "result.json")

    class Caught:
        def __init__(self, message):
            self.message = UserWarning(message)

    canceled = ("time=412: Broker canceled the relative-sized order due to insufficient margin "
                "(equity=9.99e+03, margin=1.0).")
    runner.check_warnings(job, [Caught("any FutureWarning"), Caught("other warning")])     # no error
    assert not job.out.exists()
    with pytest.raises(SystemExit) as err:
        runner.check_warnings(job, [Caught("other warning"), Caught(canceled)])
    assert err.value.code == 4
    payload = json.loads(job.out.read_text())
    assert payload["error"] == "runner_error" and "insufficient margin" in payload["message"]


def _runner_traces() -> tuple[list[str], list[str]]:
    """Entries of `sys.path` and modules of `sys.modules` that come from the runners (they must stay empty)."""
    folder = str(RUNNERS)
    paths = [p for p in sys.path if Path(p or ".").resolve() == RUNNERS]
    modules = sorted(name for name, mod in list(sys.modules.items())
                     if name in RUNNER_MODULES or str(getattr(mod, "__file__", "") or "").startswith(folder))
    return paths, modules


def test_loading_runners_leaves_the_session_unchanged():
    # The Backtesting.py runner puts tools/external_runners in sys.path and imports `common`: inside the
    # fixture it is seen, outside it must vanish, so other tests do not find an arbitrary `common`.
    path_before, modules_before = list(sys.path), set(sys.modules)
    assert _runner_traces() == ([], [])
    with isolated_runner_imports():
        runner = load_runner_module("backtesting_runner.py", "qts_backtesting_runner")
        common = load_runner_module("common.py", "qts_runner_common")
        assert callable(runner.check_warnings) and callable(common.load_frame)
        paths, modules = _runner_traces()
        assert paths and {"common", "qts_backtesting_runner", "qts_runner_common"} <= set(modules)
    assert sys.path == path_before
    assert _runner_traces() == ([], [])
    assert not {"common", "qts_backtesting_runner", "qts_runner_common"} & (set(sys.modules) - modules_before)


def test_runner_tests_left_no_trace():
    # Runs after the tests that load the runners in this file (pytest follows the file's order).
    assert _runner_traces() == ([], [])

