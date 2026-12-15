# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
core/bot_months.py
==================
Months of the bot's paper account (bot part).

Pure functions (only `re` and `math`): used by the engine (`TradingEngine.equity_months`, from memory) and by the tests;
the archive (`StateStore.equity_month_digests`) produces the same per-month summary with an aggregate query, and the
serverless site's page has the same rule in JavaScript (`botMonthDigests`, `botMonthly`) over the rows of
`state/equity.csv`. Shared fixture: `tests/fixtures/bot_months.json`.

Rule (a single one, the same in Python, SQL and JavaScript):
- rows = those of /api/bot/equity, in the order they were written; `timestamp`, `equity`, `price` and
  `data_source` count, the other columns are ignored;
- valid row: `timestamp` is text that satisfies `STAMP_RE` (UTC with `Z`, `+00:00` or with no zone; other zones are
  discarded, not converted: so the month is always `timestamp[:7]`), `equity` a finite number ≥ 0, `price` a finite
  number > 0 (real numbers: no booleans or text). The other rows count in `skipped_rows`;
- for each month the first and last valid row (by position), `cycles` (valid rows) and `mock_cycles`
  (`data_source == "mock"`);
- base = first valid row; month return = (equity at the month's last row / equity at the last row of the
  previous month with rows − 1)·100, the first month against the base; `None` if the denominator is 0. Buy & Hold in the
  same way on prices, without costs;
- `gap_before`: the previous month with rows is not the calendar month before (bot off); `partial`: first
  month, last month or `gap_before`; `simulated`: `mock_cycles > 0`. A full month = not partial and not simulated;
- averages = sum from left to right / count over the full months with a return (not `None`); `compounded_pct`
  = (equity of the last row / base equity − 1)·100, `None` if a month has a `None` return (chain broken by an
  account at 0: the product of the months does not exist); the same for Buy & Hold;
- numbers not rounded, `-0.0` normalized to `0.0`;
- a return, an average or a compounded value that is not finite (valid but extreme numbers: equity 1e-320 then 10 000, price
  1e-308 then 1e308, sums above 1.8e308) becomes `None`, like a month without a return: the month does not enter the
  averages and the compounded value is `None`. So the JSON never has `Infinity` or `NaN` (fixture: `extreme` cases).
"""

from __future__ import annotations

import math
import re

BOT_MONTHS_RULE = ("Return of each month of the bot's paper account: equity at the month's last cycle against the last "
                                      "cycle of the previous month with cycles (the first month against the first recorded cycle); Buy & Hold from the "
                                      "price, without costs. Months in UTC. The first month, the current one and those after a pause are "
                                      "partial; months with cycles on simulated data are flagged. Averages are over whole months on "
                                      "real data only.")

# UTC instant as the engine and tools/bot_once.py write it (`…+00:00`); `Z` and no zone = UTC. ASCII digits only
# (like `\d` in JavaScript and `[0-9]` in SQLite's GLOB). To be used with `fullmatch`.
STAMP_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|\+00:00)?$", re.ASCII)


def _number(value) -> float | None:
    """`value` as a float if it is a finite number (not a boolean), otherwise None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        out = float(value)
    except OverflowError:
        return None
    return out if math.isfinite(out) else None


def _point(timestamp: str, equity: float, price: float) -> dict:
    return {"timestamp": timestamp, "equity": equity, "price": price}


def month_digests(rows) -> tuple[list[dict], int]:
    """
    Per-month summary of the valid rows, in month order:
    ([{"month", "cycles", "mock_cycles", "first": {"timestamp", "equity", "price"}, "last": {…}}], skipped_rows).
    """
    by_month: dict[str, dict] = {}
    skipped = 0
    for row in rows:
        get = getattr(row, "get", None)
        if get is None:
            skipped += 1
            continue
        ts, equity, price = get("timestamp"), _number(get("equity")), _number(get("price"))
        if not isinstance(ts, str) or STAMP_RE.fullmatch(ts) is None or equity is None or equity < 0 \
                or price is None or price <= 0:
            skipped += 1
            continue
        point = _point(ts, equity, price)
        month = ts[:7]
        digest = by_month.get(month)
        if digest is None:
            digest = by_month[month] = {"month": month, "cycles": 0, "mock_cycles": 0, "first": point, "last": point}
        digest["cycles"] += 1
        digest["mock_cycles"] += 1 if get("data_source") == "mock" else 0
        digest["last"] = point
    return [by_month[m] for m in sorted(by_month)], skipped


def _finite(value: float) -> float | None:
    """`value` if it is finite, otherwise None (no Infinity or NaN in the JSON)."""
    return value if math.isfinite(value) else None


def _pct(start: float, end: float) -> float | None:
    if start == 0:
        return None
    return _finite((end / start - 1) * 100 + 0.0)


def _month_before(month: str) -> str:
    year, mon = int(month[:4]), int(month[5:7])
    return f"{year - 1:04d}-12" if mon == 1 else f"{year:04d}-{mon - 1:02d}"


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    total = 0.0
    for v in values:
        total += v
    return _finite(total / len(values) + 0.0)


def monthly_from_digests(digests: list[dict], skipped_rows: int = 0) -> dict:
    """
    Months and summary from the per-month summaries (of `month_digests` or of the archive):
    {"first", "last", "cycles", "months": [{"month", "return_pct", "buy_hold_pct", "start", "end", "cycles",
    "mock_cycles", "partial", "gap_before", "simulated"}], "summary": {...}}.
    """
    months: list[dict] = []
    n = len(digests)
    prev_equity = prev_price = None
    prev_month = None
    for i, d in enumerate(digests):
        first, last = d["first"], d["last"]
        if i == 0:
            prev_equity, prev_price = first["equity"], first["price"]
        gap = prev_month is not None and prev_month != _month_before(d["month"])
        months.append({
            "month": d["month"], "return_pct": _pct(prev_equity, last["equity"]),
            "buy_hold_pct": _pct(prev_price, last["price"]), "start": first["timestamp"], "end": last["timestamp"],
            "cycles": d["cycles"], "mock_cycles": d["mock_cycles"], "partial": i == 0 or i == n - 1 or gap,
            "gap_before": gap, "simulated": d["mock_cycles"] > 0,
        })
        prev_equity, prev_price, prev_month = last["equity"], last["price"], d["month"]

    full = [m for m in months if not m["partial"] and not m["simulated"]]
    full_returns = [m["return_pct"] for m in full if m["return_pct"] is not None]
    full_bh = [m["buy_hold_pct"] for m in full if m["buy_hold_pct"] is not None]
    compounded = bh_compounded = None
    if digests:
        base, end = digests[0]["first"], digests[-1]["last"]
        if all(m["return_pct"] is not None for m in months):
            compounded = _pct(base["equity"], end["equity"])
        if all(m["buy_hold_pct"] is not None for m in months):
            bh_compounded = _pct(base["price"], end["price"])
    summary = {
        "months": len(months), "full_months": len(full), "simulated_months": sum(1 for m in months if m["simulated"]),
        "mean_full_pct": _mean(full_returns), "buy_hold_mean_full_pct": _mean(full_bh),
        "positive_full_months": sum(1 for v in full_returns if v > 0),
        "compounded_pct": compounded, "buy_hold_compounded_pct": bh_compounded, "skipped_rows": int(skipped_rows),
    }
    return {"first": digests[0]["first"]["timestamp"] if digests else None,
            "last": digests[-1]["last"]["timestamp"] if digests else None,
            "cycles": sum(d["cycles"] for d in digests), "months": months, "summary": summary}


def bot_monthly(rows) -> dict:
    """Bot months from a list of /api/bot/equity rows (= `monthly_from_digests(*month_digests(rows))`)."""
    return monthly_from_digests(*month_digests(rows))
