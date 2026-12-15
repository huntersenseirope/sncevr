# free signals: https://194-242-56-10.sslip.io/m/gh
"""
utils/data_health.py
====================
Data source check with "canary" symbols.

    python -m utils.data_health            # exits with 1 if a source is not healthy
    python -m utils.data_health --output report.json
    python -m utils.data_health --compare SPY [--period 1mo --interval 1d]   # Yahoo against Alpaca

For each canary it downloads the data from Yahoo **without** falling back to the mock series
and checks schema, values and freshness. Each check runs in a separate
process with a time limit: a source that does not answer makes the
command fail, it is never silently skipped.

Adapted from Vibe-Trading (HKUDS), `agent/backtest/loader_health.py`
(commit 597d902, 2026-11-23), reduced to QTS's Yahoo source only.

    Copyright (c) 2026 Vibe-Trading Contributors — MIT License
    https://github.com/HKUDS/Vibe-Trading/blob/main/LICENSE
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

# Canary symbol -> (period, interval). BTC trades 24/7, so the
# hourly candle must be recent; SPY covers the US stock market.
CANARY_SYMBOLS: dict[str, tuple[str, str]] = {
    "BTC-USD": ("5d", "1h"),
    "SPY": ("1mo", "1d"),
}
PROBE_TIMEOUT_SECONDS = 60
OHLCV = ["open", "high", "low", "close", "volume"]


def check_frame(frame: pd.DataFrame, interval: str, now: pd.Timestamp | None = None) -> dict:
    """
    Checks a normalized OHLCV DataFrame and returns status and reason.

    Statuses: `healthy`, `stale` (last candle too old) or `invalid`
    with the reason (`empty_frame`, `schema`, `nonfinite_values`, …).
    """
    from utils.data_fetcher import bar_age, interval_timedelta, max_bar_age, utc_now

    def bad(reason: str) -> dict:
        return {"status": "invalid", "reason": reason}

    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return bad("empty_frame")
    if not frame.columns.is_unique or not set(OHLCV) <= set(frame.columns):
        return bad("schema")
    if not isinstance(frame.index, pd.DatetimeIndex) or frame.index.hasnans:
        return bad("datetime_index")
    if not frame.index.is_monotonic_increasing or not frame.index.is_unique:
        return bad("index_order")
    values = frame[OHLCV].to_numpy(dtype=float)
    if not np.isfinite(values).all():
        return bad("nonfinite_values")
    if (values[:, :4] <= 0).any() or (values[:, 4] < 0).any():
        return bad("invalid_prices_or_volume")
    if (frame["high"] < frame[["open", "close", "low"]].max(axis=1)).any() or (
        frame["low"] > frame[["open", "close"]].min(axis=1)
    ).any():
        return bad("ohlc_order")

    now = now if now is not None else utc_now()
    last = frame.index[-1]
    if last > now + interval_timedelta(interval) + pd.Timedelta(days=1):
        return bad("future_bar")
    age = bar_age(last, now)
    out = {"rows": len(frame), "last_bar": last.isoformat(), "age_seconds": round(age.total_seconds())}
    if age > max_bar_age(interval):
        return {"status": "stale", "reason": "last_bar_too_old", **out}
    return {"status": "healthy", **out}


def _by_day(frame: pd.DataFrame) -> dict:
    """{ISO day: (candles, last close)} of an OHLCV DataFrame (UTC days of the index)."""
    out = {}
    for day, rows in frame.groupby(frame.index.date):
        out[day.isoformat()] = (int(len(rows)), float(rows["close"].iloc[-1]))
    return out


def compare(symbol: str, period: str = "1mo", interval: str = "1d", *, yahoo=None, alpaca=None) -> dict:
    """
    The same days from Yahoo and from Alpaca: per day `yahoo_bars`, `alpaca_bars`, `yahoo_close`,
    `alpaca_close` (last close of the day) and `diff_pct` (Alpaca against Yahoo, in %), plus the `totals`. No orders,
    no import of the engine or the broker. `ok` is true only if both sources answer; otherwise
    `errors` says which one and why (never the keys).
    """
    from utils import data_fetcher

    yahoo = yahoo or data_fetcher.fetch_yahoo
    alpaca = alpaca or data_fetcher.fetch_alpaca
    frames, errors = {}, {"yahoo": None, "alpaca": None}
    for name, fetch in (("yahoo", yahoo), ("alpaca", alpaca)):
        try:
            frames[name] = _by_day(fetch(symbol, period, interval))
        except Exception as exc:  # network, rate limit, keys, symbol
            frames[name] = {}
            errors[name] = f"{type(exc).__name__}: {str(exc)[:200]}"
    days, diffs = [], []
    for day in sorted(set(frames["yahoo"]) | set(frames["alpaca"])):
        y_bars, y_close = frames["yahoo"].get(day, (0, None))
        a_bars, a_close = frames["alpaca"].get(day, (0, None))
        diff = (a_close - y_close) / y_close * 100 if y_close and a_close is not None else None
        if diff is not None:
            diffs.append(abs(diff))
        days.append({"date": day, "yahoo_bars": y_bars, "alpaca_bars": a_bars, "yahoo_close": y_close,
                     "alpaca_close": a_close, "diff_pct": diff})
    return {
        "ok": errors["yahoo"] is None and errors["alpaca"] is None,
        "symbol": symbol, "period": period, "interval": interval, "errors": errors, "days": days,
        "totals": {"days": len(days), "common_days": len(diffs),
                   "yahoo_bars": sum(v[0] for v in frames["yahoo"].values()),
                   "alpaca_bars": sum(v[0] for v in frames["alpaca"].values()),
                   "max_abs_diff_pct": max(diffs) if diffs else None,
                   "mean_abs_diff_pct": sum(diffs) / len(diffs) if diffs else None},
    }


def probe(symbol: str, period: str, interval: str) -> dict:
    """Downloads from Yahoo without fallback and checks the result."""
    from utils import data_fetcher

    row = {"symbol": symbol, "period": period, "interval": interval, "source": "yahoo"}
    try:
        frame = data_fetcher.fetch_yahoo(symbol, period, interval)
    except Exception as exc:  # network, rate limit, symbol, missing dependency
        return {**row, "status": "error", "reason": type(exc).__name__, "detail": str(exc)[:200]}
    return {**row, **check_frame(frame, interval)}


def _probe_isolated(symbol: str, period: str, interval: str, timeout: int) -> dict:
    """Runs `probe` in a child process with a maximum time."""
    row = {"symbol": symbol, "period": period, "interval": interval, "source": "yahoo"}
    cmd = [sys.executable, "-m", "utils.data_health", "--probe", symbol, period, interval]
    root = Path(__file__).resolve().parent.parent
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=root)
    except subprocess.TimeoutExpired:
        return {**row, "status": "error", "reason": "timeout", "detail": f"no response in {timeout} s"}
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        return {**row, "status": "error", "reason": "probe_crashed", "detail": proc.stderr[-200:]}


def run(inline: bool = False, timeout: int = PROBE_TIMEOUT_SECONDS) -> dict:
    """Checks all the canaries and returns the report."""
    rows = [
        probe(s, p, i) if inline else _probe_isolated(s, p, i, timeout)
        for s, (p, i) in CANARY_SYMBOLS.items()
    ]
    return {
        "ok": all(r["status"] == "healthy" for r in rows),
        "checked_at": pd.Timestamp.now(tz="UTC").isoformat(),
        "sources": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check of the data source (Yahoo) with canary symbols.")
    parser.add_argument("--output", type=Path, help="also writes the JSON report to this file")
    parser.add_argument("--inline", action="store_true", help="no separate processes (for tests)")
    parser.add_argument("--timeout", type=int, default=PROBE_TIMEOUT_SECONDS)
    parser.add_argument("--probe", nargs=3, metavar=("SYMBOL", "PERIOD", "INTERVAL"), help=argparse.SUPPRESS)
    parser.add_argument("--compare", metavar="SYMBOL", help="compares Yahoo and Alpaca on the same days "
                                                "(ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY are required in the environment)")
    parser.add_argument("--period", default="1mo", help="period of --compare (default 1mo)")
    parser.add_argument("--interval", default="1d", help="interval of --compare (default 1d)")
    args = parser.parse_args(argv)

    if args.probe:  # child process: one JSON line on stdout
        print(json.dumps(probe(*args.probe)))
        return 0

    if args.compare:    # Yahoo against Alpaca, exits with 0 only if both answer
        report = compare(args.compare, args.period, args.interval)
        text = json.dumps(report, indent=2)
        print(text)
        if args.output:
            args.output.write_text(text + "\n", encoding="utf-8")
        return 0 if report["ok"] else 1

    report = run(inline=args.inline, timeout=args.timeout)
    text = json.dumps(report, indent=2)
    print(text)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
