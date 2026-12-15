# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
tools/external_runners/common.py
================================
Parts common to the external engines' runners (QTS code, written from scratch).

A runner is launched in a subprocess, with the Python of the separate environment
where the libraries of `requirements-compare.txt` are installed:

    python <engine>_runner.py data.csv config.json result.json

* `data.csv`: columns time, open, high, low, close, volume (plus the optional
  signals column); `time` is text and comes back identical in the trades.
* `config.json`: the one from `tools.compare_external.runner_config`.
* `result.json`: `trades` [{time, side, price, size, bar}], `equity` (one
  entry per bar from `start_index`), `final_equity`, `pending_order`.

Exit codes: 0 result written, 2 wrong usage, 3 missing library,
4 error (unreadable configuration, incomplete data, engine exception). With 3 and
4 the JSON contains `error` and `message`, never a traceback.

The comparison requires complete OHLC: a missing or non-finite open, high, low or close
is an error (QTS falls back to the previous close if the open is missing, the engines do not,
so the comparison would not be like for like).

This file does not import the external libraries and uses only the standard library
until pandas is needed (which comes with Backtesting.py).
"""

from __future__ import annotations

import importlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path

EXIT_USAGE, EXIT_MISSING, EXIT_ERROR = 2, 3, 4
MODES = ("sma", "buy_and_hold", "signal_column")
PRICE_COLUMNS = ("open", "high", "low", "close", "volume")


@dataclass
class Job:
    engine: str
    csv: Path
    config: dict
    out: Path

    @property
    def mode(self) -> str:
        return self.config["mode"]

    @property
    def start_index(self) -> int:
        return int(self.config["start_index"])

    @property
    def fee(self) -> float:
        return float(self.config["fee"])

    @property
    def cash(self) -> float:
        return float(self.config["initial_capital"])


def parse_args(engine: str, argv: list[str]) -> Job:
    """Reads the arguments; with wrong usage it exits with 2 before importing any library."""
    if len(argv) != 3:
        print(f"usage: python {engine}_runner.py data.csv config.json result.json", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)
    csv, config, out = (Path(a) for a in argv)
    job = Job(engine=engine, csv=csv, config={}, out=out)
    try:
        job.config = json.loads(config.read_text(encoding="utf-8"))
        job.config["mode"], job.config["start_index"], job.config["fee"], job.config["initial_capital"]
    except Exception as exc:  # noqa: BLE001 - any problem goes into the JSON, without a traceback
        fail(job, "runner_error", f"configuration unreadable ({config}): {exc!r}")
    if job.mode not in MODES:
        fail(job, "runner_error", f"invalid mode: {job.mode!r} (allowed: {', '.join(MODES)})")
    if job.config.get("execution", "next_open") != "next_open" or float(job.config.get("slippage", 0.0)) != 0.0:
        fail(job, "runner_error", "the runner only runs next_open with slippage 0")
    return job


def write(job: Job, payload: dict) -> None:
    job.out.write_text(json.dumps({"engine": job.engine, **payload}, indent=1), encoding="utf-8")


def fail(job: Job, error: str, message: str, code: int = EXIT_ERROR, **extra) -> None:
    """Writes the error to the JSON (no traceback) and exits."""
    write(job, {"error": error, "message": message, **extra})
    print(f"{job.engine}_runner: {message}", file=sys.stderr)
    raise SystemExit(code)


def require(job: Job, module: str):
    """Imports a library of the separate environment; if missing it says so in the JSON and exits with 3."""
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        fail(job, "missing_library", f"{module} cannot be imported: {exc}", code=EXIT_MISSING, library=module)


def run(job: Job, work) -> int:
    """Runs `work(job)`: any exception becomes `runner_error` in the JSON and code 4."""
    try:
        return work(job)
    except Exception as exc:  # noqa: BLE001
        fail(job, "runner_error", repr(exc))


def exact_float(value) -> float:
    """CSV text -> exact float (NaN for empty cells or non-numeric text)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float("nan")


def load_frame(job: Job):
    """
    The CSV as a DataFrame with a date index; the original time stays in the `time` column.

    Prices must come back identical, bit for bit, to QTS's. pandas's number parser
    does not guarantee it in every version (pandas 2 without `float_precision="round_trip"` and
    pandas 3.0 get the last digit wrong; in 3.1 that option is deprecated): open, high, low and
    close are read as text and converted with Python's `float()`, which is exact everywhere.
    An empty cell becomes NaN and the OHLC check below rejects it.
    """
    pd = require(job, "pandas")
    as_text = {"time": str, **{c: str for c in ("open", "high", "low", "close")}}
    frame = pd.read_csv(job.csv, dtype=as_text)
    for column in ("open", "high", "low", "close"):
        if column in frame.columns:
            frame[column] = [exact_float(v) for v in frame[column]]
    missing = [c for c in ("time", *PRICE_COLUMNS) if c not in frame.columns]
    if job.mode == "signal_column" and job.config.get("signal_column") not in frame.columns:
        missing.append(str(job.config.get("signal_column")))
    if missing:
        fail(job, "runner_error", f"columns missing in the CSV: {', '.join(missing)}")
    ohlc = frame[["open", "high", "low", "close"]].apply(pd.to_numeric, errors="coerce")
    bad = ~(ohlc.notna() & ohlc.abs().lt(float("inf")))
    if bad.any().any():
        detail = ", ".join(f"{col} {int(n)} bars (the first at row {int(bad[col].to_numpy().argmax())})"
                           for col, n in bad.sum().items() if n)
        fail(job, "runner_error", f"Incomplete OHLC: missing or non-finite values in {detail}. "
                                                                    "The comparison requires complete OHLC.")
    if not 0 <= job.start_index < len(frame):
        fail(job, "runner_error", f"start_index {job.start_index} outside the series ({len(frame)} bars)")
    frame.index = pd.DatetimeIndex(pd.to_datetime(frame["time"]), name="date")
    return frame


def target_from_column(job: Job, frame) -> list[int]:
    """Wanted position at the close of each bar (0 or 1) for the modes without indicators."""
    if job.mode == "buy_and_hold":
        return [1] * len(frame)
    return [int(v) for v in frame[job.config["signal_column"]]]


def finish(job: Job, version: str, frame, trades: list[dict], equity: list[float], pending: str | None) -> None:
    """Common checks and writing of the result: curve from `start_index`, trades in bar order."""
    if len(equity) != len(frame):
        fail(job, "runner_error", f"curve of {len(equity)} points for {len(frame)} bars")
    times = list(frame["time"])
    trades = sorted(trades, key=lambda t: t["bar"])
    for t in trades:
        t["time"] = times[t["bar"]]
    curve = [float(v) for v in equity[job.start_index:]]
    write(job, {"version": version, "mode": job.mode, "start_index": job.start_index, "trades": trades,
                "equity": curve, "final_equity": curve[-1], "pending_order": pending})
