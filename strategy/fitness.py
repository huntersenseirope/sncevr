"""
strategy/fitness.py
===================
Is the bot's strategy still "suitable"? Information only: the bot never pauses because of it.

Rule (from a course, unproven): over the latest L = 60 recorded days and the latest S = 30 of them, the
strategy is suitable if the sum of the daily returns over L is > 0, the sum over S is > 0 and the monthly
mean over S is higher than over L. Days come from the paper account first (simulated data excluded) and
are completed with the backtest of the bot's configuration, only for dates before the first paper day.

Pure functions (stdlib, numpy and pandas only): used by the server, by the browser (Pyodide) and by the tests.
Dates are UTC days as `YYYY-MM-DD` text.
"""

from __future__ import annotations

import copy
import math
import re
from datetime import date

import numpy as np
import pandas as pd

LONG_DAYS = 60
SHORT_DAYS = 30
SUITABLE = "suitable"
NOT_SUITABLE = "not suitable"
INSUFFICIENT = "insufficient data"
FITNESS_NOTE = "course rule, unproven"
MOSTLY_BACKTEST = "(mostly from backtest)"
KEEP_DAYS = 400                        # days kept by a DayBook

# Same rule as `core.bot_months.STAMP_RE` (a test compares them): `core` is not imported here.
STAMP_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|\+00:00)?$", re.ASCII)


def _number(value) -> float | None:
    """`value` as a float if it is a finite number (not a boolean), otherwise None."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.integer, np.floating)):
        return None
    try:
        out = float(value)
    except OverflowError:
        return None
    return out if math.isfinite(out) else None


def _finite(value: float) -> float | None:
    return value if math.isfinite(value) else None


def _pct(start: float, end: float) -> float | None:
    return _finite((end / start - 1) * 100 + 0.0) if start else None


class DayBook:
    """
    Equity rows of the paper account (oldest first) summarized by UTC day. A valid row has a UTC
    `timestamp`, a finite `equity` >= 0 and a finite `price` > 0; the others are counted in `skipped`.
    With `initial_capital` an account reset is recognised: flat position and cash back to the initial
    capital with a different equity, without a SELL. The day's return then restarts from that row.
    """

    def __init__(self, initial_capital: float | None = None) -> None:
        self.initial_capital = _number(initial_capital)
        self.skipped = 0
        self._days: dict[str, dict] = {}
        self._previous_equity: float | None = None

    def add(self, row: dict) -> bool:
        get = getattr(row, "get", None)
        ts = get("timestamp") if get else None
        equity = _number(get("equity")) if get else None
        price = _number(get("price")) if get else None
        day = None
        if isinstance(ts, str) and STAMP_RE.fullmatch(ts):
            try:
                day = date.fromisoformat(ts[:10]).isoformat()
            except ValueError:
                day = None
        if day is None or equity is None or equity < 0 or price is None or price <= 0:
            self.skipped += 1
            return False
        point = {"timestamp": ts, "equity": equity, "price": price}
        digest = self._days.get(day)
        if digest is None:
            digest = self._days[day] = {"date": day, "cycles": 0, "mock_cycles": 0, "first": point,
                                        "last": point, "base": None, "reset": False}
            while len(self._days) > KEEP_DAYS:
                del self._days[min(self._days)]
        digest["cycles"] += 1
        digest["mock_cycles"] += 1 if get("data_source") == "mock" else 0
        digest["last"] = point
        if self._is_reset(row, equity):
            digest["base"], digest["reset"] = equity, True
        self._previous_equity = equity
        return True

    def _is_reset(self, row: dict, equity: float) -> bool:
        cash, position = _number(row.get("cash")), _number(row.get("position"))
        return (self.initial_capital is not None and self._previous_equity is not None
                and position == 0 and cash is not None and abs(cash - self.initial_capital) <= 0.005
                and abs(equity - self._previous_equity) > 0.005 and row.get("action") != "SELL")

    def digests(self) -> list[dict]:
        """One summary per day, by date (a copy)."""
        return copy.deepcopy([self._days[d] for d in sorted(self._days)])

    def copy(self) -> "DayBook":
        return copy.deepcopy(self)

    @property
    def first_real_day(self) -> str | None:
        """First day without simulated cycles."""
        return min((d for d, v in self._days.items() if not v["mock_cycles"]), default=None)


def daily_rows(digests: list[dict], today: str) -> list[dict]:
    """
    One row per recorded day, oldest first. A day starts from the previous recorded day's last equity (gaps
    are not filled); the first day, a day after a change between simulated and real data, and a day with an
    account reset start from their own row. One simulated cycle makes the whole day simulated.
    """
    rows: list[dict] = []
    previous: dict | None = None
    for d in digests:
        simulated = d["mock_cycles"] > 0
        chained = previous is not None and (previous["mock_cycles"] > 0) == simulated
        before = previous["last"] if chained else d["first"]
        start = d["base"] if d["reset"] else before["equity"]
        end = d["last"]["equity"]
        rows.append({
            "date": d["date"], "start_equity": start, "end_equity": end, "pnl": _finite(end - start),
            "return_pct": _pct(start, end), "buy_hold_pct": _pct(before["price"], d["last"]["price"]),
            "cycles": d["cycles"], "mock_cycles": d["mock_cycles"], "simulated": simulated,
            "reset": d["reset"], "complete": d["date"] < today,
        })
        previous = d
    return rows


def paper_returns(rows: list[dict]) -> list[tuple[str, float]]:
    """(date, return in %) of the complete days on real data."""
    return [(r["date"], r["return_pct"]) for r in rows
            if r["complete"] and not r["simulated"] and r["return_pct"] is not None]


def backtest_returns(equity: pd.Series, capital: float) -> list[tuple[str, float]]:
    """Daily returns of an equity curve: last value of each date against the previous one (the first against `capital`)."""
    out: list[tuple[str, float]] = []
    previous = float(capital)
    for day, value in _daily_closes(equity):
        ret = _pct(previous, value)
        if ret is not None:
            out.append((day, ret))
        previous = value
    return out


def _daily_closes(series: pd.Series) -> list[tuple[str, float]]:
    closes: dict[str, float] = {}
    for stamp, value in zip(pd.DatetimeIndex(series.index).strftime("%Y-%m-%d"), series.to_numpy(dtype=float)):
        closes[stamp] = float(value)
    return list(closes.items())


def strategy_fitness(paper, backtest, *, first_paper_day: str | None = None,
                     long_days: int = LONG_DAYS, short_days: int = SHORT_DAYS) -> dict:
    """
    The rule on `paper` and `backtest`, both lists of (date, return in %). Backtest days count only before
    `first_paper_day` (default: the first paper date). The window is the latest `long_days` recorded days.
    """
    paper = dict(paper)
    cut = first_paper_day or min(paper, default=None)
    days = {d: (r, False) for d, r in backtest if cut is None or d < cut}
    days.update({d: (r, True) for d, r in paper.items()})
    window = sorted(days.items())[-long_days:]
    n = len(window)
    returns = [r for _, (r, _p) in window]
    paper_days = sum(1 for _, (_r, is_paper) in window if is_paper)
    total_long = math.fsum(returns) if n >= long_days else None
    total_short = math.fsum(returns[-short_days:]) if n >= short_days else None
    mean_long = None if total_long is None else total_long / (long_days / 30)
    mean_short = None if total_short is None else total_short / (short_days / 30)
    if total_long is None:
        state = INSUFFICIENT
    elif total_long > 0 and total_short > 0 and mean_short > mean_long:
        state = SUITABLE
    else:
        state = NOT_SUITABLE

    def shown(value):
        return None if value is None else _finite(round(value, 4) + 0.0)

    return {
        "state": state, "days": n, "long_days": long_days, "short_days": short_days, "paper_days": paper_days,
        "backtest_days": n - paper_days, "sum_long_pct": shown(total_long), "sum_short_pct": shown(total_short),
        "monthly_long_pct": shown(mean_long), "monthly_short_pct": shown(mean_short),
        "mostly_backtest": n - paper_days > long_days / 2,
        "from": window[0][0] if window else None, "to": window[-1][0] if window else None, "note": FITNESS_NOTE,
    }


def _block(values: list[float], capital: float) -> dict:
    curve = np.array([capital, *values], dtype=float)
    drawdown = (curve / np.maximum.accumulate(curve) - 1).min() * 100
    return {"final_equity": round(float(curve[-1]), 2),
            "total_return_pct": round((float(curve[-1]) / capital - 1) * 100 + 0.0, 2),
            "max_drawdown_pct": round(float(drawdown) + 0.0, 2)}


def fitness_study(equity: pd.Series, benchmark: pd.Series, held, *, capital: float, cost_bps: float,
                  exposure: float) -> dict:
    """
    The rule applied day by day to a backtest, each day with the previous days only: a day is paused when the
    state is "not suitable" ("insufficient data" trades normally) and then returns 0. A pause or a resume with
    the strategy holding at the end of the previous day costs `exposure` x `cost_bps`. `held` is the position
    (0 or 1) per bar, aligned with `equity`.
    """
    closes = _daily_closes(equity)
    returns = backtest_returns(equity, capital)
    needed = LONG_DAYS + 1
    if len(returns) < needed or len(returns) != len(closes):
        raise ValueError(f"The fitness study needs at least {needed} evaluated days, found {len(returns)}: "
                         "choose a longer period or a longer interval (for example 1h or 1d).")
    last_held = dict(zip(pd.DatetimeIndex(equity.index).strftime("%Y-%m-%d"), np.asarray(held)))
    bench = dict(_daily_closes(benchmark))
    k = exposure * cost_bps / 10_000
    value, previous_paused, pauses, paused_days, insufficient = float(capital), False, 0, 0, 0
    curve = []
    for i, (day, ret) in enumerate(returns):
        state = strategy_fitness([], returns[max(0, i - LONG_DAYS):i])["state"]
        paused = state == NOT_SUITABLE
        factor = 1.0 if paused else 1 + ret / 100
        if paused != previous_paused and i and last_held[returns[i - 1][0]]:
            factor *= 1 - k
        value *= factor
        pauses += paused and not previous_paused
        paused_days += paused
        insufficient += state == INSUFFICIENT
        previous_paused = paused
        curve.append({"date": day, "rule": round(value, 2), "strategy": round(closes[i][1], 2),
                      "buy_hold": round(bench[day], 2), "state": state})
    ruled = [value]                    # unrounded final value for the block, rounded daily closes for drawdown
    return {
        "long_days": LONG_DAYS, "short_days": SHORT_DAYS, "days": len(returns), "start": returns[0][0],
        "end": returns[-1][0], "insufficient_days": int(insufficient), "paused_days": int(paused_days),
        "pauses": int(pauses),
        "with_rule": _block([c["rule"] for c in curve[:-1]] + ruled, capital),
        "without_rule": _block([v for _, v in closes], capital),
        "buy_and_hold": _block([bench[d] for d, _ in closes], capital),
        "curve": curve, "note": FITNESS_NOTE,
    }
