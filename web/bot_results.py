# free signals: https://194-242-56-10.sslip.io/m/gh
"""
web/bot_results.py
==================
Responses of GET /api/trades, /api/profit and /api/daily, built from data already read:
the same functions serve the server (`core/bot_results.py`) and the site without a server (`web/static_api.py`,
from status.json and equity.csv). Pure: no network, files, FastAPI or `config`.
"""

from __future__ import annotations

import csv
import io
import math

from execution.reconcile import reconcile
from execution.trades import trade_stats, trades_from_orders
from strategy.fitness import daily_rows

_CSV_NUMBERS = ("price", "cash", "equity", "position")
SHORTER_PERIOD_NOTE = "Buy & Hold covers a shorter period than the total return"


def _clean(value):
    """Non-finite floats become None (no Infinity or NaN in the JSON)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _common(symbol, source, reserve, notes) -> dict:
    return {"symbol": symbol, "source": source, "reserve": bool(reserve), "notes": list(dict.fromkeys(notes))}


def parse_equity_csv(text: str | None) -> list[dict]:
    """Rows of the bot's equity.csv; an empty or invalid number is None."""
    rows = []
    for raw in csv.DictReader(io.StringIO(text or "")):
        row = dict(raw)
        for name in _CSV_NUMBERS:
            try:
                number = float(row.get(name) or "")
            except ValueError:
                number = math.nan
            row[name] = number if math.isfinite(number) else None
        rows.append(row)
    return rows


def trades_response(*, symbol, source, reserve, notes, trades: list[dict], limit: int, offset: int) -> dict:
    """A page of `trades` (oldest first, as built), newest first."""
    newest = trades[::-1]
    closed = sum(t["status"] == "closed" for t in trades)
    return _clean({**_common(symbol, source, reserve, notes), "total": len(trades), "closed": closed,
                   "open": len(trades) - closed, "limit": limit, "offset": offset,
                   "trades": newest[offset:offset + limit]})


def _price_span(digests: list[dict]) -> tuple:
    """
    (first, last) rows of Buy & Hold: those of the days without simulated cycles, so it never goes from a
    simulated price to a real one. An all-simulated history is used as it is; mixed days only give nothing.
    """
    days = [d for d in digests if not d["mock_cycles"]]
    if not days and all(d["mock_cycles"] == d["cycles"] for d in digests):
        days = digests
    return (days[0]["first"], days[-1]["last"]) if days else (None, None)


def profit_response(*, symbol, source, reserve, notes, initial_capital: float, account: dict | None,
                    orders: list[dict], fee_bps: float, last_prices: dict | None, digests: list[dict],
                    num_trades: int | None = None) -> dict:
    """Money from the account, fees and statistics from the orders, period and Buy & Hold from the daily summaries."""
    account = account or {}
    trades = trades_from_orders(orders, fee_bps, last_prices)
    filled = [o for o in orders if o.get("status", "filled") == "filled"]
    first = digests[0]["first"] if digests else None
    last = digests[-1]["last"] if digests else None
    equity = account.get("equity")
    base, end = _price_span(digests)
    opened = str(filled[0].get("timestamp") or "")[:10] if filled else ""
    if opened and digests and opened < digests[0]["date"]:
        notes = [*notes, SHORTER_PERIOD_NOTE]
    return _clean({
        **_common(symbol, source, reserve, notes), "initial_capital": initial_capital, "equity": equity,
        "pnl": account.get("pnl"), "realized_pnl": account.get("realized_pnl"),
        "unrealized_pnl": account.get("unrealized_pnl"),
        "total_return_pct": (equity / initial_capital - 1) * 100 if equity is not None and initial_capital else None,
        "buy_and_hold_return_pct": (end["price"] / base["price"] - 1) * 100 if base else None,
        "fees": reconcile(initial_capital, fee_bps, filled).fees,
        "first": first["timestamp"] if first else None, "last": last["timestamp"] if last else None,
        "cycles": sum(d["cycles"] for d in digests), "mock_cycles": sum(d["mock_cycles"] for d in digests),
        "num_trades": len(filled) if num_trades is None else num_trades, "stats": trade_stats(trades),
    })


def daily_response(*, symbol, source, reserve, notes, digests: list[dict], today: str, trades: list[dict],
                   days: int) -> dict:
    """The latest `days` recorded days, oldest first, each with the number of trades closed that day."""
    closed: dict[str, int] = {}
    for t in trades:
        if t["status"] == "closed" and t["exit_time"]:
            closed[t["exit_time"][:10]] = closed.get(t["exit_time"][:10], 0) + 1
    rows = [{**r, "trades": closed.get(r["date"], 0)} for r in daily_rows(digests, today)[-days:]]
    return _clean({**_common(symbol, source, reserve, notes), "days": days, "rows": rows})
