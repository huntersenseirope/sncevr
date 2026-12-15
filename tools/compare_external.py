"""
tools/compare_external.py
=========================
Compares QTS's backtest with independent engines, on the same data,
commissions, capital and execution rules.

Engines: Vibe-Trading (`--engine vibe`, default), Backtesting.py
(`--engine backtesting`) and Backtrader (`--engine backtrader`); `--engine all`
runs all three.

Exit codes:
* 0  all the rows fall within the tolerances;
* 1  at least one row is "DIFFERENT" (a real difference between QTS and an engine);
* 2  wrong usage (invalid parameters, nonexistent comparison Python:
     argparse message) or the engine's library is not installed;
* 3  error that prevented a comparison (runner failed, timeout,
     unreadable result, incomplete OHLC, no common start).
With several engines and series the winner is, in order, 1, then 3, then 2. An engine that
fails does not stop the others. With `--json` the errors are also in the JSON
(`{"error", "message"}`), together with `exit_code`.

Backtesting.py and Backtrader
-----------------------------
Licenses: Backtesting.py is AGPL-3.0, Backtrader GPLv3+. They are only test
tools: they are in `requirements-compare.txt`, in a separate environment, and run
in a subprocess (`tools/external_runners/`). They do not enter
`requirements.txt` or the static site; the Docker image contains the runners and
`requirements-compare.txt` (the Dockerfile copies the whole repo) but does not install
or run the libraries.

    python3 -m venv ~/.venvs/qts-compare
    ~/.venvs/qts-compare/bin/pip install -r requirements-compare.txt
    python tools/compare_external.py --engine backtesting backtrader \
        --compare-python ~/.venvs/qts-compare/bin/python      # or QTS_COMPARE_PYTHON

Rules made equal:
* Data: `generate_mock_ohlcv` as it is (open different from the previous close,
  so `next_open` is really verified), two series: 2 years daily and
  5 days at 5 minutes.
* Execution: order decided at the close of t, executed at the open of t+1.
* Commission `fee_bps / 10000` on entry and exit, slippage 0. QTS applies it
  in multiplicative form (equity · (1 − c)), the two engines buy
  cash / (open · (1 + c)) units: expected difference of the order of c² for
  each entry (2.5e-7 with 5 bps).
* Fully invested at every entry.
* Common start `start_index = long_window`: QTS with
  `backtest(start=data.index[long_window])`, the runners do not trade before. The
  first possible order is executed at the open of `start_index + 1`.
* Position open at the end of the series: it is not closed, the last close counts without
  exit commission. The order born on the last bar is not executed: it must
  coincide with QTS's `pending_order`.
* Buy & Hold: the engines' benchmark statistics are not used; every runner
  has a `buy_and_hold` mode (buys at the open of `start_index + 1`, pays the
  commission, does not sell) compared with QTS's `benchmark_curve`.
* Tolerances: number, side and date of the trades exact; relative executed
  price <= 1e-9; max drawdown of the corrected curve (see below) <= 0.1 points, the
  curves start from the same bar.
  Equity: the known gap c² per entry is removed by multiplying the engine's equity
  by (1 − c²)^entries (1 entry for the Buy & Hold); corrected final equity,
  whole curve and Buy & Hold must coincide within 1e-6 relative.
  The raw rows (`final_equity`, `buy_and_hold_final`, `max_drawdown_pct`)
  are informative only:
  with 50 bps and dozens of entries they exceed 0.1% without any error, while
  0.1% would not see a wrong commission on the Buy & Hold.
* Complete OHLC: a missing or non-finite value is a runner error.

Vibe-Trading
------------
Vibe-Trading (HKUDS, MIT) must be installed in a separate environment with
Python >= 3.11, because it brings many dependencies:

    python3.11 -m venv ~/.venvs/vibe && ~/.venvs/vibe/bin/pip install vibe-trading-ai
    python tools/compare_external.py --vibe-python ~/.venvs/vibe/bin/python

Execution rules made equal:
* QTS and Vibe-Trading both execute at the open of the bar after the signal
  (`execution="next_open"`, position at t = signal of t-1). The comparison data
  has open(t) = close(t-1): the execution price is the same
  even with `execution="close"` (close of the signal bar).
* Commission: `fee_bps` for QTS, `commission = fee_bps / 10000` (maker =
  taker) for Vibe-Trading; slippage and funding at zero.
* Vibe-Trading closes the open position at the last bar (end_of_backtest)
  and pays the commission: the comparison removes the same commission from QTS's final
  equity and does not count that sale among the trades.
* Buy & Hold: Vibe-Trading measures it from bar 0, close on close and without
  costs. QTS's backtest instead starts it after the indicators' warm-up
  and charges the entry commission. To compare the
  same thing, here QTS's Buy & Hold is recomputed with Vibe-Trading's
  rule: close[-1] / close[0] − 1 (the output declares it).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from strategy.metrics import bars_per_year  # noqa: E402
from strategy.quant_model import BaseStrategy, MovingAverageCrossover, StrategyParams  # noqa: E402
from utils.data_fetcher import generate_mock_ohlcv  # noqa: E402

VIBE_SYMBOL = "BTC-USDT"   # crypto symbol for Vibe-Trading's 24/7 engine

SIGNAL_ENGINE = '''"""Long-only SMA crossover, same rule as QTS's MovingAverageCrossover."""

import pandas as pd


class SignalEngine:
    def __init__(self, short_window: int = {short}, long_window: int = {long}):
        self.short_window = short_window
        self.long_window = long_window

    def generate(self, data_map):
        out = {{}}
        for code, df in data_map.items():
            close = df["close"]
            short = close.rolling(self.short_window, min_periods=self.short_window).mean()
            long = close.rolling(self.long_window, min_periods=self.long_window).mean()
            out[code] = ((short > long) & long.notna()).astype(float)
        return out
'''


@dataclass
class Summary:
    engine: str
    final_equity: float
    total_return_pct: float
    max_drawdown_pct: float
    buys: int
    sells: int
    buy_and_hold_pct: float


# ------------------------------------------------------------------ Data
def comparison_data(symbol: str, period: str, end: str = "2026-11-20") -> pd.DataFrame:
    """
    Daily 24/7 mock data with open(t) = close(t-1).

    With this constraint the open of the bar after the signal (QTS's and
    Vibe-Trading's rule) and the close of the signal bar are the same price.
    """
    d = generate_mock_ohlcv(symbol, period, "1d")
    d.index = pd.date_range(end=end, periods=len(d), freq="D", name="date")
    d["open"] = d["close"].shift(1).fillna(d["open"])
    d["high"] = d[["open", "high", "close"]].max(axis=1)
    d["low"] = d[["open", "low", "close"]].min(axis=1)
    return d


# ------------------------------------------------------------------ QTS
def qts_summary(data: pd.DataFrame, params: StrategyParams, bpy: int) -> Summary:
    res = MovingAverageCrossover(params).backtest(data, bars_per_year=bpy)
    m = res.metrics
    final = float(res.equity_curve.iloc[-1])
    if int(res.signals["in_market"].iloc[-1]) == 1:   # in position at the last bar
        final -= final * params.fee_bps / 10_000    # close like Vibe-Trading
    sides = res.trades["side"].value_counts()
    return Summary(
        engine="QTS",
        final_equity=final,
        total_return_pct=(final / params.initial_capital - 1) * 100,
        max_drawdown_pct=m["max_drawdown_pct"],
        buys=int(sides.get("BUY", 0)),
        sells=int(sides.get("SELL", 0)),
        # The other engine's rule: from bar 0, close on close, without costs (see the docstring).
        buy_and_hold_pct=float(data["close"].iloc[-1] / data["close"].iloc[0] - 1) * 100,
    )


# ---------------------------------------------------------- Vibe-Trading
def prepare_vibe_run(work: Path, data: pd.DataFrame, params: StrategyParams) -> tuple[Path, Path]:
    """Run folder (config.json + code/signal_engine.py) and isolated HOME with the data."""
    run = work / "run"
    (run / "code").mkdir(parents=True, exist_ok=True)
    home = work / "home"
    bridge = home / ".vibe-trading" / "data-bridge"
    bridge.mkdir(parents=True, exist_ok=True)
    csv = work / "data.csv"
    data.reset_index().to_csv(csv, index=False)
    (bridge / "config.yaml").write_text(
        f'sources:\n  - symbol: "{VIBE_SYMBOL}"\n    type: csv\n    path: "{csv}"\n    date_format: "%Y-%m-%d"\n',
        encoding="utf-8",
    )
    config = {
        "source": "local", "codes": [VIBE_SYMBOL], "interval": "1D", "engine": "daily",
        "start_date": str(data.index[0].date()), "end_date": str(data.index[-1].date()),
        "initial_cash": params.initial_capital, "commission": params.fee_bps / 10_000,
        "slippage": 0.0, "funding_rate": 0.0,
    }
    (run / "config.json").write_text(json.dumps(config, indent=1), encoding="utf-8")
    (run / "code" / "signal_engine.py").write_text(
        SIGNAL_ENGINE.format(short=params.short_window, long=params.long_window), encoding="utf-8"
    )
    return run, home


def run_vibe(vibe_python: str, run: Path, home: Path, timeout: int = 600) -> None:
    env = {**os.environ, "HOME": str(home), "VIBE_TRADING_ALLOWED_RUN_ROOTS": str(run.parent)}
    proc = subprocess.run([vibe_python, "-m", "backtest.runner", str(run)], env=env,
                          capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0 or not (run / "artifacts" / "equity.csv").exists():
        raise RuntimeError(f"Vibe-Trading produced no results:\n{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}")


def vibe_summary(run: Path, initial_capital: float) -> Summary:
    art = run / "artifacts"
    metrics = pd.read_csv(art / "metrics.csv").iloc[0]
    equity = pd.read_csv(art / "equity.csv")
    trades = pd.read_csv(art / "trades.csv")
    signal_trades = trades[trades["reason"] != "end_of_backtest"]
    final = float(equity["equity"].iloc[-1])
    return Summary(
        engine="Vibe-Trading",
        final_equity=final,
        total_return_pct=(final / initial_capital - 1) * 100,
        max_drawdown_pct=float(metrics["max_drawdown"]) * 100,
        buys=int((signal_trades["side"] == "buy").sum()),
        sells=int((signal_trades["side"] == "sell").sum()),
        buy_and_hold_pct=float(metrics["benchmark_return"]) * 100,
    )


# -------------------------------------------------------------- Comparison
def compare(qts: Summary, other: Summary, tolerance_pct: float = 0.1) -> list[dict]:
    """One row per measurement; `ok` is False if the difference exceeds the tolerance."""
    rows = []
    for field, kind in [("final_equity", "rel"), ("total_return_pct", "abs"), ("max_drawdown_pct", "abs"),
                        ("buy_and_hold_pct", "abs"), ("buys", "exact"), ("sells", "exact")]:
        a, b = getattr(qts, field), getattr(other, field)
        if kind == "exact":
            diff, ok = b - a, a == b
        elif kind == "rel":
            diff = (b / a - 1) * 100 if a else float("inf")
            ok = abs(diff) <= tolerance_pct
        else:
            diff = b - a
            ok = abs(diff) <= tolerance_pct
        rows.append({"measure": field, "QTS": a, other.engine: b, "difference": diff, "ok": ok})
    return rows


def format_table(rows: list[dict], other: str) -> str:
    lines = [f"{'measure':<18}{'QTS':>14}{other:>16}{'difference':>13}  result"]
    for r in rows:
        unit = " %" if r["measure"] == "final_equity" else ""
        lines.append(f"{r['measure']:<18}{r['QTS']:>14.4f}{r[other]:>16.4f}{r['difference']:>11.4f}{unit:<2}  "
                     f"{'ok' if r['ok'] else 'DIFFERENT'}")
    return "\n".join(lines)


# ============================================== Backtesting.py and Backtrader
RUNNERS = ROOT / "tools" / "external_runners"
ENGINES = {
    "backtesting": {"label": "Backtesting.py", "module": "backtesting", "runner": RUNNERS / "backtesting_runner.py"},
    "backtrader": {"label": "Backtrader", "module": "backtrader", "runner": RUNNERS / "backtrader_runner.py"},
}
SERIES = {"2y-1d": ("2y", "1d"), "5d-5m": ("5d", "5m")}
RUNNER_MODES = ("sma", "buy_and_hold", "signal_column")
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
PRICE_RTOL = 1e-9            # executed price: maximum relative difference
CORRECTED_RTOL = 1e-6        # equity corrected for the known gap (1 − c²)^entries: maximum relative difference
# Exit codes. With several engines and series the most serious for the reader wins: a real difference (1),
# then an error that prevented a comparison (3), then a missing library or Python (2).
EXIT_OK, EXIT_DIFFERENT, EXIT_MISSING, EXIT_ERROR = 0, 1, 2, 3
EXIT_PRIORITY = (EXIT_DIFFERENT, EXIT_ERROR, EXIT_MISSING, EXIT_OK)
INSTALL_HINT = (
    "pip install -r requirements-compare.txt in a separate environment and QTS_COMPARE_PYTHON=<python of "
    "that environment> (or --compare-python)"
)


class MissingLibrary(RuntimeError):
    """The requested engine is not installed in the comparison's Python."""

    def __init__(self, library: str, detail: str = "") -> None:
        self.library = library
        super().__init__(f"{library} not installed: {INSTALL_HINT}" + (f" [{detail}]" if detail else ""))


@dataclass
class EngineResult:
    engine: str
    version: str
    trades: list[dict]
    equity: list[float] = field(repr=False)
    final_equity: float
    pending_order: str | None


def worst_exit(*codes: int) -> int:
    """The most important exit code among those given (order: 1, 3, 2, 0)."""
    return next((c for c in EXIT_PRIORITY if c in codes), EXIT_OK)


def common_start_index(params: StrategyParams) -> int:
    """First evaluated bar, equal for all the engines: the one where the long average has existed for one bar."""
    return int(params.long_window)


def engine_data(symbol: str, series: str) -> pd.DataFrame:
    """Mock series as it is: open different from the previous close, to really verify `next_open`."""
    period, interval = SERIES[series]
    return generate_mock_ohlcv(symbol, period, interval)


def runner_config(params: StrategyParams, start_index: int, mode: str = "sma",
                  signal_column: str | None = None) -> dict:
    """Configuration for a runner: same commissions, capital and start as QTS."""
    if mode not in RUNNER_MODES:
        raise ValueError(f"invalid mode: {mode!r} (allowed: {', '.join(RUNNER_MODES)})")
    if mode == "signal_column" and not signal_column:
        raise ValueError("mode='signal_column' needs the name of the signals column.")
    if params.execution != "next_open":
        raise ValueError("The comparison with external engines only holds for execution='next_open'.")
    if params.slippage_bps != 0:
        raise ValueError("The comparison with external engines is at slippage 0.")
    if start_index < 0:
        raise ValueError("start_index must be >= 0.")
    return {
        "mode": mode, "short_window": int(params.short_window), "long_window": int(params.long_window),
        "fee_bps": params.fee_bps, "fee": params.fee_bps / 10_000, "slippage": 0.0,
        "initial_capital": params.initial_capital, "start_index": int(start_index),
        "execution": "next_open", "signal_column": signal_column,
    }


def write_runner_inputs(work: Path, data: pd.DataFrame, config: dict) -> tuple[Path, Path]:
    """Data CSV (time as text, prices at full precision) and configuration JSON."""
    work.mkdir(parents=True, exist_ok=True)
    frame = data.copy()
    frame.insert(0, "time", data.index.strftime(TIME_FORMAT))
    if "volume" not in frame.columns:
        frame["volume"] = 0.0
    for column in ("high", "low"):            # hand-made series without high and low: consistent with open and close
        if column not in frame.columns:
            frame[column] = frame[["open", "close"]].max(axis=1) if column == "high" else \
                frame[["open", "close"]].min(axis=1)
    extra = [c for c in frame.columns if c not in ("time", "open", "high", "low", "close", "volume")]
    csv, cfg = work / "data.csv", work / "config.json"
    frame[["time", "open", "high", "low", "close", "volume", *extra]].to_csv(csv, index=False, float_format="%.17g")
    cfg.write_text(json.dumps(config, indent=1), encoding="utf-8")
    return csv, cfg


def max_drawdown_pct(equity: list[float]) -> float:
    """Maximum drop from the peak, in percent (negative), on the given curve."""
    curve = pd.Series(equity, dtype=float)
    return float((curve / curve.cummax() - 1).min() * 100) if len(curve) else 0.0


def qts_reference(strategy: BaseStrategy, data: pd.DataFrame, start_index: int,
                  bars_per_year: int | None = None) -> dict:
    """
    QTS's backtest with the common start (`start=data.index[start_index]`),
    in the shape of the runners' results: unrounded prices, time as text.
    """
    if not 0 <= start_index < len(data) - 1:
        raise ValueError(f"start_index {start_index} is outside the series ({len(data)} bars): "
                         "at least one bar after the start is needed to execute an order.")
    res = strategy.backtest(data, bars_per_year=bars_per_year, start=data.index[start_index])
    actual = len(data) - len(res.equity_curve)          # bar from which QTS really starts
    if actual != start_index:
        warmup = int(strategy.warmup_bars())
        why = (f"is inside the strategy warm-up ({warmup} bars)" if actual == warmup > start_index
               else "the index dates are not increasing or are duplicated")
        raise ValueError(f"Start not common: QTS starts from bar {actual} instead of {start_index}, "
                         f"because {why}.")
    equity = [float(v) for v in res.equity_curve]
    held = res.signals["in_market"].to_numpy()[-len(equity):]
    entries = [int(h == 1 and (i == 0 or held[i - 1] == 0)) for i, h in enumerate(held)]
    return {
        "entry_counts": [int(v) for v in pd.Series(entries).cumsum()],
        "trades": [{"time": ts.strftime(TIME_FORMAT), "side": str(row["side"]), "price": float(row["price"])}
                   for ts, row in res.trades.iterrows()],
        "equity": equity,
        "final_equity": equity[-1],
        "pending_order": res.metrics["pending_order"],
        "max_drawdown_pct": max_drawdown_pct(equity),
        "benchmark_final": float(res.benchmark_curve.iloc[-1]),
    }


def parse_runner_result(payload: dict) -> EngineResult:
    """Validates a runner's JSON. `MissingLibrary` if the library is missing, `RuntimeError` for the rest."""
    engine = str(payload.get("engine", "?"))
    if payload.get("error") == "missing_library":
        raise MissingLibrary(str(payload.get("library", engine)), str(payload.get("message", "")))
    if payload.get("error"):
        raise RuntimeError(f"The {engine} runner failed: {payload.get('message', payload['error'])}")
    for key in ("version", "trades", "equity", "final_equity", "pending_order"):
        if key not in payload:
            raise RuntimeError(f"Result of {engine} incomplete: missing {key}")
    equity = [float(v) for v in payload["equity"]]
    final = float(payload["final_equity"])
    if not equity or equity[-1] != final:
        raise RuntimeError(f"Result of {engine} inconsistent: final_equity is not the last equity point")
    trades = []
    for t in payload["trades"]:
        if t.get("side") not in ("BUY", "SELL"):
            raise RuntimeError(f"Result of {engine}: invalid side in {t}")
        trades.append({"time": str(t["time"]), "side": t["side"], "price": float(t["price"]),
                       "size": float(t["size"])})
    pending = payload["pending_order"]
    if pending not in (None, "BUY", "SELL"):
        raise RuntimeError(f"Result of {engine}: invalid pending_order ({pending!r})")
    return EngineResult(engine, str(payload["version"]), trades, equity, final, pending)


def run_engine(engine: str, python: str, data: pd.DataFrame, config: dict, workdir: Path | None = None,
               extra_env: dict | None = None, timeout: int = 600) -> EngineResult:
    """
    Launches the engine's runner in the comparison's Python and reads its result.

    Without `workdir` it works in a temporary folder that it deletes at the end,
    even on error. `RuntimeError` if the Python does not exist, the runner
    exceeds `timeout`, does not write the result or writes it unreadable.
    """
    if workdir is None:
        with tempfile.TemporaryDirectory(prefix=f"qts-{engine}-") as tmp:
            return run_engine(engine, python, data, config, Path(tmp), extra_env, timeout)
    work = Path(workdir)
    csv, cfg = write_runner_inputs(work, data, config)
    out = work / "result.json"
    out.unlink(missing_ok=True)                 # never read the result of an earlier run
    try:
        proc = subprocess.run([python, str(ENGINES[engine]["runner"]), str(csv), str(cfg), str(out)],
                              env={**os.environ, **(extra_env or {})}, capture_output=True, text=True,
                              timeout=timeout)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Comparison Python not found: {python}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"The {engine} runner exceeded {timeout} s") from exc
    if not out.exists():
        raise RuntimeError(f"The {engine} runner did not write the result (code {proc.returncode}):\n"
                           f"{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}")
    try:
        payload = json.loads(out.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Result of {engine} unreadable ({out}): {exc}") from exc
    return parse_runner_result(payload)


def engine_available(python: str, engine: str, timeout: int = 120) -> bool:
    """True if the given Python really imports the engine's library."""
    try:
        proc = subprocess.run([python, "-W", "ignore", "-c", f"import {ENGINES[engine]['module']}"],
                              capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def python_exists(python: str) -> bool:
    """True if `python` is an existing executable (path or name in the PATH)."""
    return shutil.which(python) is not None or (Path(python).is_file() and os.access(python, os.X_OK))


def resolve_compare_python(arg: str | None) -> str:
    """`--compare-python`, then `QTS_COMPARE_PYTHON`, otherwise the current Python (if it has the libraries)."""
    return arg or os.getenv("QTS_COMPARE_PYTHON") or sys.executable


def compare_trades(qts: list[dict], other: list[dict], price_rtol: float = PRICE_RTOL) -> dict:
    """Trade-by-trade comparison, in order: number, date and side exact, price within `price_rtol`."""
    times = sides = 0
    worst = 0.0
    first = None
    for i in range(max(len(qts), len(other))):
        a = qts[i] if i < len(qts) else None
        b = other[i] if i < len(other) else None
        different = a is None or b is None
        if not different:
            rel = abs(b["price"] / a["price"] - 1)
            worst = max(worst, rel)
            times += a["time"] != b["time"]
            sides += a["side"] != b["side"]
            different = a["time"] != b["time"] or a["side"] != b["side"] or rel > price_rtol
        if different and first is None:
            first = {"index": i, "qts": a, "other": b}
    return {"count_qts": len(qts), "count_other": len(other), "time_mismatches": times, "side_mismatches": sides,
            "max_price_rel_diff": worst, "first_difference": first}


def compare_engine(reference: dict, result: EngineResult, buy_and_hold: EngineResult, fee: float,
                   tolerance_pct: float = 0.1, price_rtol: float = PRICE_RTOL,
                   corrected_rtol: float = CORRECTED_RTOL) -> list[dict]:
    """
    One row per quantity: QTS's value, the engine's, the real difference and `ok`.

    Known gap: QTS pays the commission as equity·(1 − c), the engines buy
    cash / (open·(1 + c)); each entry separates them by a factor 1 − c².
    The `final_equity`, `buy_and_hold_final` and `max_drawdown_pct` rows show
    the raw gap and are informative only (with 50 bps and dozens of entries it exceeds 0.1% without
    any error). The corrected rows decide, engine · (1 − c²)^entries,
    within `corrected_rtol`: so even a slightly wrong commission shows.
    The drawdown that decides is also the corrected curve's (if the curves have
    the same length; otherwise the curve row is already "DIFFERENT").
    """
    t = compare_trades(reference["trades"], result.trades, price_rtol)
    k = 1 - fee ** 2
    raw_dd = max_drawdown_pct(result.equity)
    same_length = len(result.equity) == len(reference["equity"])
    fixed_curve = ([b * k ** n for b, n in zip(result.equity, reference["entry_counts"])] if same_length
                   else list(result.equity))
    fixed_dd = max_drawdown_pct(fixed_curve)

    def rel(a: float, b: float) -> float:
        return b / a - 1 if a else float("inf")

    def row(name, a, b, diff, ok, unit="", info=False):
        return {"measure": name, "QTS": a, "other": b, "difference": diff, "unit": unit,
                "ok": True if info else bool(ok), "informational": info}

    entries = reference["entry_counts"][-1]
    final_fixed = result.final_equity * k ** entries
    curve_gap = (max(abs(rel(a, b)) for a, b in zip(reference["equity"], fixed_curve)) if same_length
                 else float("inf"))
    bh_fixed = buy_and_hold.final_equity * k
    eq_raw = rel(reference["final_equity"], result.final_equity) * 100
    bh_raw = rel(reference["benchmark_final"], buy_and_hold.final_equity) * 100
    return [
        row("num_trades", t["count_qts"], t["count_other"], t["count_other"] - t["count_qts"],
            t["count_qts"] == t["count_other"]),
        row("trade_times", t["count_qts"], t["count_qts"] - t["time_mismatches"], t["time_mismatches"],
            t["time_mismatches"] == 0, "different"),
        row("trade_sides", t["count_qts"], t["count_qts"] - t["side_mismatches"], t["side_mismatches"],
            t["side_mismatches"] == 0, "different"),
        row("trade_price_max_rel", 0.0, t["max_price_rel_diff"], t["max_price_rel_diff"],
            t["max_price_rel_diff"] <= price_rtol, "rel"),
        row("final_equity", reference["final_equity"], result.final_equity, eq_raw, None, "%", info=True),
        row("final_equity_corrected", reference["final_equity"], final_fixed, rel(reference["final_equity"], final_fixed),
            abs(rel(reference["final_equity"], final_fixed)) <= corrected_rtol, "rel"),
        row("curve_max_rel_corrected", 0.0, curve_gap, curve_gap, curve_gap <= corrected_rtol, "rel"),
        row("buy_and_hold_final", reference["benchmark_final"], buy_and_hold.final_equity, bh_raw, None, "%",
            info=True),
        row("buy_and_hold_corrected", reference["benchmark_final"], bh_fixed, rel(reference["benchmark_final"], bh_fixed),
            abs(rel(reference["benchmark_final"], bh_fixed)) <= corrected_rtol, "rel"),
        row("max_drawdown_pct", reference["max_drawdown_pct"], raw_dd, raw_dd - reference["max_drawdown_pct"], None,
            "points", info=True),
        row("max_drawdown_pct_corrected", reference["max_drawdown_pct"], fixed_dd,
            fixed_dd - reference["max_drawdown_pct"], abs(fixed_dd - reference["max_drawdown_pct"]) <= tolerance_pct,
            "points"),
        row("pending_order", reference["pending_order"], result.pending_order,
            0 if reference["pending_order"] == result.pending_order else 1,
            reference["pending_order"] == result.pending_order),
    ]


def format_engine_table(rows: list[dict], label: str) -> str:
    def cell(v) -> str:
        if v is None or isinstance(v, str):
            return str(v)
        return f"{v:d}" if isinstance(v, (int, bool)) else f"{v:.6g}" if abs(v) < 1 else f"{v:.4f}"

    lines = [f"{'measure':<26}{'QTS':>16}{label:>18}{'difference':>15} {'unit':<8} result"]
    for r in rows:
        diff = r["difference"]
        shown = f"{diff:d}" if isinstance(diff, int) else f"{diff:+.3e}"
        verdict = "info" if r.get("informational") else "ok" if r["ok"] else "DIFFERENT"
        lines.append(f"{r['measure']:<26}{cell(r['QTS']):>16}{cell(r['other']):>18}{shown:>15} {r['unit']:<8} "
                     f"{verdict}")
    return "\n".join(lines)


def compare_with_engine(engine: str, python: str, data: pd.DataFrame, params: StrategyParams,
                        tolerance_pct: float = 0.1, workdir: Path | None = None,
                        bars_per_year: int | None = None) -> dict:
    """SMA strategy and Buy & Hold with the external engine, compared with QTS on the same data."""
    start = common_start_index(params)
    reference = qts_reference(MovingAverageCrossover(params), data, start, bars_per_year)
    result = run_engine(engine, python, data, runner_config(params, start), workdir / "sma" if workdir else None)
    bench = run_engine(engine, python, data, runner_config(params, start, mode="buy_and_hold"),
                       workdir / "buy_and_hold" if workdir else None)
    rows = compare_engine(reference, result, bench, params.fee_bps / 10_000, tolerance_pct)
    return {"engine": engine, "label": ENGINES[engine]["label"], "version": result.version, "bars": len(data),
            "start_index": start, "rows": rows, "ok": all(r["ok"] for r in rows),
            "first_trade_difference": compare_trades(reference["trades"], result.trades)["first_difference"]}


def run_engines(args, engines: list[str], params: StrategyParams) -> tuple[int, list[dict]]:
    """
    Comparison with Backtesting.py and Backtrader on every series. Returns (exit code, results).

    An error on an engine or a series becomes an entry `{"error", "message"}` and code 3,
    without stopping the other comparisons.
    """
    python = resolve_compare_python(args.compare_python)
    codes, reports = [EXIT_OK], []
    for engine in engines:
        label = ENGINES[engine]["label"]
        if not engine_available(python, engine):
            print(f"{label}: {MissingLibrary(ENGINES[engine]['module'])} (Python used: {python})", file=sys.stderr)
            reports.append({"engine": engine, "label": label, "missing": True})
            codes.append(EXIT_MISSING)
            continue
        for series in args.series:
            work = args.workdir / engine / series if args.workdir else None
            try:
                data = engine_data(args.symbol, series)
                bpy = bars_per_year(SERIES[series][1], "crypto")
                report = compare_with_engine(engine, python, data, params, args.tolerance, work, bpy)
            except MissingLibrary as exc:
                print(f"{label}: {exc} (Python used: {python})", file=sys.stderr)
                reports.append({"engine": engine, "label": label, "missing": True})
                codes.append(EXIT_MISSING)
                break
            except Exception as exc:  # noqa: BLE001 - a broken engine does not stop the others
                message = str(exc) or repr(exc)
                print(f"{label} · series {series}: error, comparison not run: {message}", file=sys.stderr)
                reports.append({"engine": engine, "label": label, "series": series, "error": "runner_error",
                                "message": message})
                codes.append(EXIT_ERROR)
                continue
            report["series"] = series
            reports.append(report)
            codes.append(EXIT_OK if report["ok"] else EXIT_DIFFERENT)
            if not args.json:
                print(f"\n{label} {report['version']} · series {series}: mock {args.symbol}, {report['bars']} bars, "
                      f"common start at bar {report['start_index']}, SMA {args.short}/{args.long}, "
                      f"fee {args.fee_bps} bps, capital {args.capital:g}, next_open")
                print(format_engine_table(report["rows"], label))
                if report["first_trade_difference"]:
                    print(f"First differing trade: {json.dumps(report['first_trade_difference'], default=str)}")
    return worst_exit(*codes), reports


# -------------------------------------------------------------------- CLI
def run_vibe_comparison(args, ap, params: StrategyParams) -> tuple[int, dict]:
    """The comparison with Vibe-Trading, as it was before the other engines arrived."""
    if not args.vibe_python:
        ap.error("give --vibe-python or VIBE_TRADING_PYTHON")
    data = comparison_data(args.symbol, args.period)
    bpy = bars_per_year("1d", "crypto")
    qts = qts_summary(data, params, bpy)

    work = args.workdir or Path(tempfile.mkdtemp(prefix="qts-compare-"))
    run, home = prepare_vibe_run(work, data, params)
    run_vibe(args.vibe_python, run, home)
    vibe = vibe_summary(run, args.capital)

    rows = compare(qts, vibe, args.tolerance)
    if not args.json:
        print(f"Data: mock {args.symbol} {args.period} ({len(data)} bars, open = previous close), "
              f"SMA {args.short}/{args.long}, fee {args.fee_bps} bps, capital {args.capital:g}, "
              f"daily 24/7 series (365 bars/year, Vibe-Trading crypto engine)")
        print(format_table(rows, vibe.engine))
        print("buy_and_hold_pct: for both from bar 0, close to close and without costs (Vibe-Trading rule); "
              "the QTS backtest computes it after the warm-up and with the entry fee.")
        print(f"Vibe-Trading artifacts: {run / 'artifacts'}")
    return (0 if all(r["ok"] for r in rows) else EXIT_DIFFERENT), {"rows": rows, "workdir": str(work)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Compares the QTS backtest with Vibe-Trading, Backtesting.py and Backtrader.")
    ap.add_argument("--engine", nargs="+", default=["vibe"], choices=["vibe", *ENGINES, "all"],
                    help="engines to compare (default: vibe; all = all three)")
    ap.add_argument("--vibe-python", default=os.getenv("VIBE_TRADING_PYTHON"),
                    help="Python of the environment with vibe-trading-ai (or VIBE_TRADING_PYTHON)")
    ap.add_argument("--compare-python",
                    help="Python of the environment with requirements-compare.txt (or QTS_COMPARE_PYTHON; "
                         "if missing the current Python is used)")
    ap.add_argument("--series", nargs="+", default=list(SERIES), choices=list(SERIES),
                    help="mock series for Backtesting.py and Backtrader (default: all)")
    ap.add_argument("--symbol", default="BTC-USD", help="seed of the mock series (default BTC-USD)")
    ap.add_argument("--period", default="2y", help="series period for Vibe-Trading")
    ap.add_argument("--short", type=int, default=20)
    ap.add_argument("--long", type=int, default=50)
    ap.add_argument("--fee-bps", type=float, default=5.0)
    ap.add_argument("--capital", type=float, default=10_000.0)
    ap.add_argument("--tolerance", type=float, default=0.1,
                    help="tolerance in percentage points (final equity: relative difference %%)")
    ap.add_argument("--workdir", type=Path, help="working folder (default: temporary)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    wanted = ["vibe", *ENGINES] if "all" in args.engine else list(dict.fromkeys(args.engine))
    engines = [e for e in wanted if e != "vibe"]
    params = validate_args(ap, args, engines)

    if wanted == ["vibe"]:                      # historical path: same output as before
        try:
            code, vibe = run_vibe_comparison(args, ap, params)
        except Exception as exc:  # noqa: BLE001
            return report_error(args, "Vibe-Trading", exc)
        if args.json:
            print(json.dumps(vibe, indent=2, default=float))
        return code

    codes, out = [EXIT_OK], {}
    if engines:
        code, out["engines"] = run_engines(args, engines, params)
        codes.append(code)
    if "vibe" in wanted:
        if args.vibe_python:
            if args.workdir:
                args.workdir = args.workdir / "vibe"
            if not args.json:
                print("\nVibe-Trading")
            try:
                vibe_code, out["vibe"] = run_vibe_comparison(args, ap, params)
            except Exception as exc:  # noqa: BLE001
                print(f"Vibe-Trading: error, comparison not run: {exc}", file=sys.stderr)
                out["vibe"] = {"error": "runner_error", "message": str(exc) or repr(exc)}
                vibe_code = EXIT_ERROR
            codes.append(vibe_code)
        else:
            print("Vibe-Trading: not run, --vibe-python (or VIBE_TRADING_PYTHON) is missing: "
                  "pip install vibe-trading-ai in a separate environment with Python >= 3.11", file=sys.stderr)
            out["vibe"] = {"missing": True}
            codes.append(EXIT_MISSING)
    code = worst_exit(*codes)
    if args.json:
        print(json.dumps({**out, "exit_code": code}, indent=2, default=float))
    return code


def report_error(args, label: str, exc: Exception) -> int:
    """Error that prevented the comparison: message without traceback, JSON with --json, code 3."""
    message = str(exc) or repr(exc)
    print(f"{label}: error, comparison not run: {message}", file=sys.stderr)
    if args.json:
        print(json.dumps({"error": "runner_error", "message": message, "exit_code": EXIT_ERROR}, indent=2))
    return EXIT_ERROR


def validate_args(ap: argparse.ArgumentParser, args, engines: list[str]) -> StrategyParams:
    """Parameters checked before running anything; an error exits with 2 (wrong usage)."""
    def usage(message: str):
        if args.json:
            print(json.dumps({"error": "usage", "message": message, "exit_code": EXIT_MISSING}, indent=2))
        ap.error(message)

    try:
        params = StrategyParams(short_window=args.short, long_window=args.long,
                                initial_capital=args.capital, fee_bps=args.fee_bps)
    except ValueError as exc:
        usage(f"invalid parameters: {exc} (short_window={args.short}, long_window={args.long}, "
              f"fee_bps={args.fee_bps}, initial_capital={args.capital})")
    if not (args.tolerance >= 0):
        usage("--tolerance must be >= 0")
    if engines:
        for series in args.series:
            bars = len(engine_data(args.symbol, series))
            if common_start_index(params) >= bars - 1:
                usage(f"--long {args.long} too long for series {series}: {bars} bars, the common start "
                      f"(bar {common_start_index(params)}) must leave at least one bar to execute an order")
        python = resolve_compare_python(args.compare_python)
        if not python_exists(python):
            usage(f"Comparison Python not found: {python} (--compare-python or QTS_COMPARE_PYTHON)")
    return params


if __name__ == "__main__":
    sys.exit(main())
