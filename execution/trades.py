# free signals: https://194-242-56-10.sslip.io/m/gh
"""
execution/trades.py
===================
Trades of the paper account: round trips rebuilt from the broker's executed orders.

A trade opens when the symbol's quantity leaves 0 and closes when it returns to 0; several BUYs or
partial SELLs are averaged by quantity. Pure functions, used by the server and by the browser (Pyodide).
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

import pandas as pd

from strategy.metrics import round_trip_stats

QTY_TOLERANCE = 1e-9


def _trade(open_: dict, last_prices: Mapping[str, float]) -> dict:
    """One row from the accumulated fills; `open_` still holds a quantity when the trade is not closed."""
    closed = open_["held"] <= QTY_TOLERANCE
    buy_qty, buy_value, buy_fees = open_["buy_qty"], open_["buy_value"], open_["buy_fees"]
    sell_qty, sell_value, sell_fees = open_["sell_qty"], open_["sell_value"], open_["sell_fees"]
    entry = buy_value / buy_qty
    last = None if closed else last_prices.get(open_["symbol"])
    exit_value = exit_price = None                   # open: the part sold at its prices, the rest at `last`
    if closed:
        exit_value, exit_price = sell_value, sell_value / sell_qty
    elif last:
        exit_value = sell_value + open_["held"] * float(last)
        exit_price = exit_value / (sell_qty + open_["held"])
    pnl = gross = net = None
    if exit_price is not None:
        pnl = exit_value - sell_fees - buy_value - buy_fees
        gross = (exit_price / entry - 1) * 100
        c_in = buy_fees / buy_value
        c_out = sell_fees / exit_value               # the rest has paid no exit fee yet
        net = (exit_price / entry * (1 - c_in) * (1 - c_out) - 1) * 100
    return {
        "id": open_["id"], "symbol": open_["symbol"], "entry_time": open_["entry_time"],
        "exit_time": open_["exit_time"] if closed else None, "entry_price": entry, "exit_price": exit_price,
        "quantity": buy_qty, "fees": buy_fees + sell_fees, "pnl": pnl, "gross_pct": gross, "net_pct": net,
        "status": "closed" if closed else "open",
        "exit_reason": (open_["exit_reason"] or "signal") if closed else None,
    }


def trades_from_orders(orders: Iterable[Mapping[str, Any]], fee_bps: float,
                       last_prices: Mapping[str, float] | None = None) -> list[dict]:
    """
    Round trips, oldest first (by the time they close; the open ones last). Only `filled` orders count and
    each keeps its own fee (`fee_bps` if it has none). A SELL with nothing held (truncated list) is ignored.
    An open trade values what was sold at its prices (with its fees) and the rest at `last_prices` without
    exit fee; without a price its result is None.
    """
    prices = dict(last_prices or {})
    books: dict[str, dict] = {}
    out: list[dict] = []
    for order in orders:
        if order.get("status", "filled") != "filled":
            continue
        symbol, side = order["symbol"], str(order["side"]).upper()
        qty, price = float(order["quantity"]), float(order["price"])
        own = order.get("fee_bps")
        rate = float(fee_bps if own is None else own) / 10_000
        book = books.get(symbol)
        if side == "BUY":
            if book is None:
                book = books[symbol] = {
                    "id": order.get("id"), "symbol": symbol, "entry_time": order.get("timestamp"),
                    "exit_time": None, "exit_reason": None, "held": 0.0, "buy_qty": 0.0, "buy_value": 0.0,
                    "buy_fees": 0.0, "sell_qty": 0.0, "sell_value": 0.0, "sell_fees": 0.0}
            book["held"] += qty
            book["buy_qty"] += qty
            book["buy_value"] += qty * price
            book["buy_fees"] += qty * price * rate
        elif book is not None:
            qty = min(qty, book["held"])
            book["held"] -= qty
            book["sell_qty"] += qty
            book["sell_value"] += qty * price
            book["sell_fees"] += qty * price * rate
            book["exit_time"], book["exit_reason"] = order.get("timestamp"), order.get("reason")
            if book["held"] <= QTY_TOLERANCE:
                out.append(_trade(books.pop(symbol), prices))
    return out + [_trade(book, prices) for book in books.values()]


def trade_stats(trades: list[dict]) -> dict:
    """
    The backtest's round-trip statistics (same keys and rounding) on the closed trades. Each trade enters as
    a pair with price ratio 1 + net_pct, so every order's own fee counts and `fee_bps` is 0 here.
    """
    rows: list[tuple[str, float]] = []
    for t in trades:
        if t["status"] == "closed":
            rows += [("BUY", 1.0), ("SELL", 1 + t["net_pct"] / 100)]
    if any(t["status"] != "closed" for t in trades):
        rows.append(("BUY", 1.0))                     # counted in open_trades
    return round_trip_stats(pd.DataFrame(rows, columns=["side", "price"]), None, 0.0)
