# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
execution/reconcile.py
======================
Independent reconciliation of the PaperBroker's ledger.

Recomputes from scratch, with `Decimal` arithmetic, fees, cash, positions, average
cost and NAV starting from the initial capital and the executed orders, **without**
using the code that produced them: so it also finds the broker's errors.
Then it compares field by field with `get_account()` and reports the fields that
do not match.

Principle taken from Vibe-Trading (HKUDS), `agent/src/tools/paper_trade/
reconcile.py` (commit 597d902, 23/11/2026), reduced to QTS's long-only broker.

    Copyright (c) 2026 Vibe-Trading Contributors — MIT License
    https://github.com/HKUDS/Vibe-Trading/blob/main/LICENSE
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Iterable, Mapping

# The broker rounds the account's money fields to 2 decimals.
MONEY_TOLERANCE = Decimal("0.01")
QTY_TOLERANCE = Decimal("1e-9")
_BPS = Decimal(10_000)


def _d(value: Any) -> Decimal:
    """Decimal from a float going through `repr`, without the float's binary tail."""
    return Decimal(repr(float(value)))


@dataclass
class Reconciliation:
    cash: float
    positions: dict[str, float]
    avg_cost: dict[str, float]
    fees: float
    realized_pnl: float
    market_value: float
    equity: float
    pnl: float
    issues: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues


def reconcile(
    initial_cash: float,
    fee_bps: float,
    orders: Iterable[Mapping[str, Any]],
    last_prices: Mapping[str, float] | None = None,
) -> Reconciliation:
    """
    Recomputes the ledger from the orders. Only those with status `filled` count.

    An order's fee is the one written in the order (`fee_bps`), if
    there is one; otherwise the broker's `fee_bps` (orders saved before the
    fee was recorded order by order).

    The average cost includes the purchase fee; the realized profit of a
    sale is net proceeds minus quantity × average cost.
    """
    fee_rate = _d(fee_bps) / _BPS
    cash = _d(initial_cash)
    qty: dict[str, Decimal] = {}
    cost: dict[str, Decimal] = {}     # total cost of the open position
    fees = realized = Decimal(0)

    for o in orders:
        if o.get("status", "filled") != "filled":
            continue
        sym, side = o["symbol"], str(o["side"]).upper()
        q, px = _d(o["quantity"]), _d(o["price"])
        notional = q * px
        own_fee = o.get("fee_bps")
        fee = notional * (fee_rate if own_fee is None else _d(own_fee) / _BPS)
        fees += fee
        held = qty.get(sym, Decimal(0))
        if side == "BUY":
            cash -= notional + fee
            qty[sym] = held + q
            cost[sym] = cost.get(sym, Decimal(0)) + notional + fee
        elif side == "SELL":
            avg = cost[sym] / held if held else Decimal(0)
            cash += notional - fee
            realized += notional - fee - q * avg
            qty[sym] = held - q
            cost[sym] = cost.get(sym, Decimal(0)) - q * avg
        else:
            raise ValueError(f"Invalid side in order {o!r}")

    prices = {s: _d(p) for s, p in (last_prices or {}).items()}
    open_pos = {s: q for s, q in qty.items() if abs(q) > QTY_TOLERANCE}
    market_value = sum((q * prices.get(s, Decimal(0)) for s, q in open_pos.items()), Decimal(0))
    equity = cash + market_value
    return Reconciliation(
        cash=float(cash),
        positions={s: float(q) for s, q in open_pos.items()},
        avg_cost={s: float(cost[s] / q) for s, q in open_pos.items()},
        fees=float(fees),
        realized_pnl=float(realized),
        market_value=float(market_value),
        equity=float(equity),
        pnl=float(equity - _d(initial_cash)),
    )


def compare_account(expected: Reconciliation, account: Mapping[str, Any]) -> list[dict]:
    """Compares the recomputation with `get_account()`: one element per differing field."""
    issues: list[dict] = []
    for name in ("cash", "market_value", "equity", "pnl"):
        exp, act = _d(getattr(expected, name)), _d(account[name])
        if abs(exp - act) > MONEY_TOLERANCE:
            issues.append({"field": name, "expected": round(float(exp), 2), "actual": float(act)})
    actual_pos = {s: q for s, q in account.get("positions", {}).items() if q}
    for sym in sorted(set(expected.positions) | set(actual_pos)):
        exp, act = _d(expected.positions.get(sym, 0.0)), _d(actual_pos.get(sym, 0.0))
        if abs(exp - act) > QTY_TOLERANCE:
            issues.append({"field": f"positions.{sym}", "expected": float(exp), "actual": float(act)})
    return issues


def reconcile_broker(broker) -> Reconciliation:
    """Recomputes the ledger of a `PaperBroker` and compares it with its account."""
    with broker._lock:
        orders = [o.to_dict() for o in broker.orders]
        prices = dict(broker.last_prices)
    result = reconcile(broker.initial_cash, broker.fee_bps, orders, prices)
    result.issues = compare_account(result, broker.get_account())
    return result
