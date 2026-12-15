"""
execution/broker.py
===================
Order execution layer.

* `PaperBroker`  -> simulated in-memory broker (default). No real money.
* `AlpacaBroker` -> placeholder for Alpaca (US stocks, paper endpoint).
* `CcxtBroker`   -> placeholder for crypto exchanges via ccxt (Binance, etc.).

The placeholders show where and how to connect the real APIs: the keys are
read ONLY from environment variables (never committed to GitHub).
"""

from __future__ import annotations

import math
import numbers
import threading
from abc import ABC, abstractmethod
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import uuid4

from utils.logger import get_logger

if TYPE_CHECKING:  # only for create_broker's type: on the serverless site (Pyodide) config.py is not there
    from config import Settings

logger = get_logger(__name__)

# Orders without a log (`quiet_orders`): the event-driven backtest creates its own PaperBroker for every request
# and, on the VM, runs in the same process as the bot. Without this a single 60d request at 5 minutes
# would write hundreds of [PAPER] rows in the bot's log (500 rows, /api/logs). It is a context
# variable: it holds only in the thread (or task) that turns it on, not for the bot's cycle.
_QUIET_ORDERS: ContextVar[bool] = ContextVar("qts_quiet_orders", default=False)


@contextmanager
def quiet_orders():
    """Inside the block the PaperBrokers do not write executed and rejected orders to the log."""
    token = _QUIET_ORDERS.set(True)
    try:
        yield
    finally:
        _QUIET_ORDERS.reset(token)


def _log_fill(side: str, quantity: float, symbol: str, fill: float, price: float, slippage_bps: float, fee: float) -> None:
    if not _QUIET_ORDERS.get():
        logger.info("[PAPER] %s %.4f %s @ %.4f (market %.4f, slippage %s bps, fee %.2f)",
                    side, quantity, symbol, fill, price, slippage_bps, fee)


def _log_rejection(reason: str | None) -> None:
    if not _QUIET_ORDERS.get():
        logger.warning("[PAPER] order rejected: %s", reason)

# Order states, from Vibe-Trading's list (agent/src/tools/paper_trade/
# order_lifecycle.py, MIT), which uses JoinQuant's names. There "filled" means
# partly executed and "held" fully executed: here the names
# in common use are kept, so "partially_filled" and "filled".
STATUS_NEW = "new"
STATUS_OPEN = "open"
STATUS_PARTIALLY_FILLED = "partially_filled"
STATUS_FILLED = "filled"
STATUS_CANCELED = "canceled"
STATUS_REJECTED = "rejected"
STATUS_PENDING_CANCEL = "pending_cancel"
ORDER_STATUSES = (
    STATUS_NEW, STATUS_OPEN, STATUS_PARTIALLY_FILLED, STATUS_FILLED,
    STATUS_CANCELED, STATUS_REJECTED, STATUS_PENDING_CANCEL,
)
TERMINAL_STATUSES = frozenset({STATUS_FILLED, STATUS_CANCELED, STATUS_REJECTED})
# Transitions allowed from each state; final states cannot be left. An order is born `new`: the
# PaperBroker closes it at once (`filled` or `rejected`), a real broker opens it and executes it
# even in pieces (`partially_filled` can repeat) or cancels it.
ORDER_TRANSITIONS: dict[str, frozenset[str]] = {
    STATUS_NEW: frozenset({STATUS_OPEN, STATUS_FILLED, STATUS_REJECTED, STATUS_CANCELED}),
    STATUS_OPEN: frozenset({STATUS_PARTIALLY_FILLED, STATUS_FILLED, STATUS_PENDING_CANCEL,
                            STATUS_CANCELED, STATUS_REJECTED}),
    STATUS_PARTIALLY_FILLED: frozenset({STATUS_PARTIALLY_FILLED, STATUS_FILLED, STATUS_PENDING_CANCEL,
                                        STATUS_CANCELED}),
    STATUS_PENDING_CANCEL: frozenset({STATUS_CANCELED, STATUS_FILLED}),
    STATUS_FILLED: frozenset(),
    STATUS_CANCELED: frozenset(),
    STATUS_REJECTED: frozenset(),
}
# States that make no sense without a reason.
_REASON_REQUIRED = frozenset({STATUS_REJECTED, STATUS_CANCELED})


@dataclass
class Order:
    symbol: str
    side: str          # "BUY" | "SELL"
    quantity: float
    price: float
    id: str = field(default_factory=lambda: uuid4().hex[:12])
    status: str = STATUS_FILLED
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    reason: str | None = None   # reason of the rejection or cancellation
    # Market price passed to the broker; `price` is the executed one, slippage included.
    # None in orders saved before the broker had slippage.
    reference_price: float | None = None
    # Fee applied to the order, in basis points: it stays the one of that time even if the
    # configuration changes. None in orders saved earlier: the broker's applies.
    fee_bps: float | None = None
    # Fixed name of the order: UTC date-time of the signal's candle, symbol, side, rule.
    # Order.id stays random. None for orders without a client_id (backtest, serverless site).
    client_id: str | None = None

    def __post_init__(self) -> None:
        if self.status not in ORDER_STATUSES:
            raise ValueError(f"Invalid order status: {self.status!r} (expected: {ORDER_STATUSES})")

    def transition(self, status: str, reason: str | None = None) -> "Order":
        """
        Moves the order to state `status` if `ORDER_TRANSITIONS` allows it,
        otherwise `ValueError` and the order stays as it is. `rejected` and `canceled`
        require a `reason`. Returns the order itself.
        """
        if status not in ORDER_STATUSES:
            raise ValueError(f"Invalid order status: {status!r} (expected: {ORDER_STATUSES})")
        if status not in ORDER_TRANSITIONS[self.status]:
            allowed = sorted(ORDER_TRANSITIONS[self.status]) or "none: final status"
            raise ValueError(f"Status transition not allowed for order {self.id}: "
                                                          f"{self.status} -> {status} (allowed: {allowed})")
        if status in _REASON_REQUIRED and not (isinstance(reason, str) and reason.strip()):
            raise ValueError(f"The transition to {status} requires a reason (reason).")
        self.status = status
        if reason is not None:
            self.reason = reason
        return self

    def to_dict(self) -> dict:
        out = asdict(self)
        if out.get("client_id") is None:     # the key is there only if the order has a client_id
            del out["client_id"]
        return out


class OrderRejected(ValueError):
    """Order rejected by the broker. The order (state `rejected`) is in `.order`."""

    def __init__(self, order: Order) -> None:
        super().__init__(order.reason or "Order rejected")
        self.order = order


OUTCOME_UNKNOWN = "unknown"   # uncertain outcome (timeout or network error after sending): it is not an order state


class OrderOutcomeUnknown(RuntimeError):
    """
    Uncertain outcome of an order: it is not known whether the broker received it. A real
    broker raises it after a timeout or a network error following the send; whoever receives it rereads account and orders
    (`find_order`) and does not resend.
    """

    outcome = OUTCOME_UNKNOWN

    def __init__(self, client_id: str | None, symbol: str, side: str, quantity: float, price: float) -> None:
        super().__init__(f"Uncertain outcome of order {client_id}: {side} {quantity} {symbol} at {price}")
        self.client_id, self.symbol, self.side = client_id, symbol, side
        self.quantity, self.price = quantity, price


class OrderAlreadySent(ValueError):
    """An order with this `client_id` has already been executed: it is not executed again. The order is in `.order`."""

    def __init__(self, order: Order) -> None:
        super().__init__(f"order already sent: {order.client_id}")
        self.order = order


class BaseBroker(ABC):
    name = "base"

    @abstractmethod
    def submit_order(self, symbol: str, side: str, quantity: float, price: float) -> Order: ...

    def place_order(self, symbol: str, side: str, quantity: float, price: float, *,
                    timestamp: str | None = None, client_id: str | None = None) -> Order:
        """
        Sends the order and always returns an `Order`: a rejection is an order
        with state `rejected` and the reason, not an exception. It is the method the
        engine uses (`core.pipeline.Executor`).

        Default for brokers that only know `submit_order` (the Alpaca and ccxt
        placeholders, the test brokers): it calls it and turns `OrderRejected`
        into its order. `timestamp` (ISO 8601) is the order's time for those with a
        simulated clock; here it is ignored, because `submit_order` does not receive it.
        `client_id` is the order's fixed name: here it is put on the returned order.
        """
        try:
            order = self.submit_order(symbol, side, quantity, price)
        except OrderRejected as exc:
            order = exc.order
        if client_id is not None:
            order.client_id = client_id
        return order

    def find_order(self, client_id: str) -> Order | None:
        """The order executed with this `client_id`, or None. Default: none (the placeholders have no orders)."""
        return None

    @abstractmethod
    def get_position(self, symbol: str) -> float: ...

    @abstractmethod
    def get_account(self) -> dict: ...


def _finite_number(value) -> bool:
    """A finite int or float (not a boolean, not text); an integer too large for a float is not one."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:       # math.isfinite(10**400): such an integer does not fit in a float
        return False


def check_cost_bps(name: str, value) -> float:
    """
    Cost in basis points: a finite number (not a boolean, not text) with
    0 <= value < 10000; `ValueError` otherwise.
    """
    if not (_finite_number(value) and 0 <= value < 10_000):
        raise ValueError(
            f"{name} must be a finite number between 0 (included) and 10000 (excluded), received {value!r}."
        )
    return float(value)


def check_slippage_bps(value) -> float:
    """Slippage in basis points: see `check_cost_bps`."""
    return check_cost_bps("slippage_bps", value)


_ORDER_FIELDS = frozenset(f.name for f in fields(Order))


def _order_from_state(raw) -> Order:
    """
    Order from a saved dictionary. Unknown fields (state written by a
    newer version) are ignored; an order without the required fields is a
    `ValueError`, not a constructor `TypeError`.
    """
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid saved order: {raw!r}")
    try:
        return Order(**{k: v for k, v in raw.items() if k in _ORDER_FIELDS})
    except TypeError as exc:
        raise ValueError(f"Saved order incomplete ({exc}): {raw!r}") from exc


def _state_number(name: str, value, minimum: float = 0.0, strict: bool = False) -> float:
    """
    Number read from the saved state: int or float (not a boolean, not text),
    finite, >= `minimum` (> if `strict`). `ValueError` with the field name otherwise.
    """
    if not (_finite_number(value) and (value > minimum if strict else value >= minimum)):
        bound = f"greater than {minimum:g}" if strict else f"at least {minimum:g}"
        raise ValueError(f"Invalid broker state: {name} must be a finite number {bound}, "
                                                  f"received {value!r}.")
    return float(value)


def _state_mapping(name: str, value, strict: bool) -> dict[str, float]:
    if not isinstance(value, dict):
        raise ValueError(f"Invalid broker state: {name} must be an object, received {value!r}.")
    return {str(k): _state_number(f"{name}[{k}]", v, strict=strict) for k, v in value.items()}


def _state_orders(name: str, value, status: str) -> list[Order]:
    if not isinstance(value, list):
        raise ValueError(f"Invalid broker state: {name} must be a list, received {value!r}.")
    out = []
    for i, raw in enumerate(value):
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid broker state: {name}[{i}] must be an object, received {raw!r}.")
        order = _order_from_state(raw)
        for attr in ("symbol", "side"):     # text: a list or an object would give a TypeError later on
            if not isinstance(getattr(order, attr), str):
                raise ValueError(f"Invalid broker state: {name}[{i}].{attr} must be a text, "
                                                                  f"received {getattr(order, attr)!r}.")
        for attr in ("quantity", "price"):
            _state_number(f"{name}[{i}].{attr}", getattr(order, attr), strict=True)
        cid = order.client_id
        if cid is not None and not (isinstance(cid, str) and 1 <= len(cid) <= 128):
            raise ValueError(f"Invalid broker state: {name}[{i}].client_id must be a text of "
                                                          f"1-128 characters, received {_short(cid)}.")
        # On disk only closed orders: executed ones in the ledger, rejected ones among the rejected.
        if order.status != status:
            raise ValueError(f"Invalid broker state: {name}[{i}].status must be {status!r}, "
                                                          f"received {order.status!r}.")
        out.append(order)
    return out


def _positive_number(value) -> bool:
    return _finite_number(value) and value > 0


def _positive_real(value) -> bool:
    """Number of an incoming order (also from NumPy) that is finite and greater than 0."""
    try:
        return math.isfinite(value) and value > 0
    except OverflowError:       # integer too large for a float
        return False


def _check_side(side) -> str:
    """The order's side in uppercase; `ValueError` if it is not "BUY" or "SELL" (even if it is not text)."""
    up = side.upper() if isinstance(side, str) else None
    if up not in {"BUY", "SELL"}:
        raise ValueError(f"Invalid side: {side!r}")
    return up


def _check_numbers(*values) -> None:
    """`ValueError` if a value is not a real number (text, None, boolean, list…)."""
    for value in values:
        if not isinstance(value, numbers.Real) or isinstance(value, bool):
            raise ValueError(f"A number was expected, received {value!r}")


def _finite_or_zero(value) -> float:
    try:
        number = float(value)
    except OverflowError:
        return 0.0
    return number if math.isfinite(number) else 0.0


def _short(value) -> str:
    """Value for a message, without the hundreds of digits of a huge integer."""
    text = repr(value)
    return text if len(text) <= 40 else f"{text[:20]}… ({len(text)} digits)"


class PaperBroker(BaseBroker):
    """
    Simulated broker: executes orders instantly.

    The executed price is the given one moved against you by `slippage_bps`,
    as in the backtest (`strategy.quant_model.position_returns`): buy at
    price × (1 + s), sell at price × (1 − s), with s = slippage_bps / 10000.
    The fee is paid on the executed value.
    """

    name = "paper"

    def __init__(self, initial_cash: float = 10_000.0, fee_bps: float = 5.0, slippage_bps: float = 0.0) -> None:
        self.initial_cash = initial_cash
        self.cash = initial_cash
        self.fee_bps = check_cost_bps("fee_bps", fee_bps)
        self.slippage_bps = check_slippage_bps(slippage_bps)
        self.positions: dict[str, float] = {}
        self.last_prices: dict[str, float] = {}
        self.orders: list[Order] = []                      # executed orders (the ledger)
        self.rejected_orders: deque[Order] = deque(maxlen=50)   # latest rejected, not in the ledger
        self.rejected_count = 0
        self._lock = threading.Lock()
        # (ledger key, realized profit, {symbol: (quantity, cost)}): recomputed only
        # when the executed orders change; the unrealized one also depends on prices.
        self._ledger_cache: tuple | None = None
        # Only for tests: simulates the «unknown» outcome of the next order with a client_id.
        # It is not in the saved state nor configurable.
        self._simulate_unknown: bool | None = None

    def simulate_unknown_next(self, executed: bool) -> None:
        """
        Only for tests: the next order with a `client_id` raises `OrderOutcomeUnknown`, once only.
        With `executed=True` the order is executed first (ledger, cash, position); with `False` it is not.
        """
        self._simulate_unknown = bool(executed)

    def find_order(self, client_id: str) -> Order | None:
        """The order executed with this `client_id` (not the rejected ones: they put nothing on the market)."""
        with self._lock:
            return next((o for o in self.orders if o.client_id == client_id), None)

    def place_order(self, symbol: str, side: str, quantity: float, price: float, *,
                    timestamp: str | None = None, client_id: str | None = None) -> Order:
        """
        Executes the order instantly and always returns an `Order`: `filled`,
        or `rejected` with the reason when the market or the account do not
        allow it (insufficient liquidity, nothing to sell, quantity or
        price not positive or not finite). A rejected order touches neither cash
        nor positions: it is counted in `rejected_count` and kept in `rejected_orders`
        (except one with an invalid quantity or price, which the state on disk
        could not represent: only counted and written to the logs).

        `ValueError` only for a programming error: unknown `side`,
        quantity or price that are not numbers. `timestamp` (ISO 8601) is the order's
        time for those with a simulated clock; without it, it is now.

        `client_id`: if an executed order already has that name `OrderAlreadySent` is raised
        without executing (check under the lock, so atomic even with two engines on the same broker).
        """
        side = _check_side(side)
        _check_numbers(quantity, price)
        stamp = {} if timestamp is None else {"timestamp": timestamp}
        if client_id is not None:
            stamp["client_id"] = client_id
        unknown_after = False

        with self._lock:
            if client_id is not None:
                done = next((o for o in self.orders if o.client_id == client_id), None)
                if done is not None:
                    raise OrderAlreadySent(done)
                if self._simulate_unknown is not None:
                    executed, self._simulate_unknown = self._simulate_unknown, None
                    if not executed:
                        raise OrderOutcomeUnknown(client_id, symbol, side, quantity, price)
                    unknown_after = True
            invalid = [f"{label} {_short(value)}" for label, value in (("quantity", quantity), ("price", price))
                       if not _positive_real(value)]
            if invalid:
                # Counted among the rejected but not kept in `rejected_orders`: that list goes to
                # disk, and state v1 accepts only orders with finite quantity and price > 0
                # (with NaN or infinity it would not even be a JSON the browser reads).
                order = Order(symbol=symbol, side=side, quantity=_finite_or_zero(quantity),
                              price=_finite_or_zero(price), fee_bps=self.fee_bps, status=STATUS_NEW, **stamp)
                return self._reject(order, f"Invalid order: {' and '.join(invalid)} "
                                                                                      "(must be finite numbers greater than 0)", keep=False)

            # From here only floats: an np.int64 or a Fraction must not end up in the state like that.
            quantity, price = float(quantity), float(price)
            # Executed price: the market one moved against you by the slippage.
            slip = self.slippage_bps / 10_000
            fill = price * (1 + slip) if side == "BUY" else price * (1 - slip)
            held = self.positions.get(symbol, 0.0)
            if side == "SELL":
                requested = quantity
                quantity = min(quantity, held)  # long-only: no short
                if quantity <= 0:
                    order = Order(symbol=symbol, side=side, quantity=requested, price=fill, reference_price=price,
                                  fee_bps=self.fee_bps, status=STATUS_NEW, **stamp)
                    return self._reject(order, f"No position to sell on {symbol}")

            order = Order(symbol=symbol, side=side, quantity=quantity, price=fill, reference_price=price,
                          fee_bps=self.fee_bps, status=STATUS_NEW, **stamp)
            notional = quantity * fill
            fee = notional * self.fee_bps / 10_000
            if side == "BUY":
                if notional + fee > self.cash:
                    return self._reject(
                        order, f"Insufficient cash: {notional + fee:.2f} needed, {self.cash:.2f} available")
                self.cash -= notional + fee
                self.positions[symbol] = held + quantity
            else:
                self.cash += notional - fee
                self.positions[symbol] = held - quantity

            self.last_prices[symbol] = price     # the portfolio is valued at the market price
            order.transition(STATUS_FILLED)
            self.orders.append(order)

        _log_fill(side, quantity, symbol, fill, price, self.slippage_bps, fee)
        if unknown_after:
            raise OrderOutcomeUnknown(client_id, symbol, side, quantity, price)
        return order

    def _reject(self, order: Order, reason: str, keep: bool = True) -> Order:
        """
        Closes the order as rejected and counts it; with `keep` it also keeps it among
        the latest rejected (`rejected_orders`). Called with the lock taken.
        """
        order.transition(STATUS_REJECTED, reason=reason)
        if keep:
            self.rejected_orders.append(order)
        self.rejected_count += 1
        _log_rejection(order.reason)
        return order

    def submit_order(self, symbol: str, side: str, quantity: float, price: float) -> Order:
        """
        Like `place_order`, but a rejected order raises `OrderRejected`
        (which is a `ValueError` and carries the order in `.order`). It stays for those who
        prefer the exception; the engine uses `place_order`.
        """
        side = _check_side(side)
        _check_numbers(quantity, price)        # before the comparison: text would give a TypeError
        if quantity <= 0 or price <= 0:
            raise ValueError("quantity and price must be > 0")
        order = self.place_order(symbol, side, quantity, price)
        if order.status == STATUS_REJECTED:
            raise OrderRejected(order)
        return order

    def get_position(self, symbol: str) -> float:
        return self.positions.get(symbol, 0.0)

    def mark_price(self, symbol: str, price: float) -> None:
        """
        Updates the market price for the portfolio valuation.
        `ValueError` if it is not a finite number > 0: a 0 or a NaN here makes the
        saved state no longer loadable (the next cycle would stop).
        """
        _check_numbers(price)
        if not _positive_real(price):
            raise ValueError(f"Invalid market price for {symbol}: {_short(price)} "
                                                          "(a finite number greater than 0 was expected)")
        self.last_prices[symbol] = float(price)

    def set_costs(self, fee_bps: float | None = None, slippage_bps: float | None = None) -> dict:
        """
        Fee and slippage for the **following** orders (None = unchanged).

        Orders already executed do not change: slippage is in their price and the
        fee paid stays written in each order (those saved without one
        receive the one in force until now here), so the reconciliation keeps
        matching. Returns the changed costs: {name: (before, after)}.
        """
        new_fee = self.fee_bps if fee_bps is None else check_cost_bps("fee_bps", fee_bps)
        new_slip = self.slippage_bps if slippage_bps is None else check_slippage_bps(slippage_bps)
        changed: dict = {}
        with self._lock:
            if new_fee != self.fee_bps:
                for o in self.orders:
                    if o.fee_bps is None:
                        o.fee_bps = self.fee_bps
                changed["fee_bps"] = (self.fee_bps, new_fee)
                self.fee_bps = new_fee
            if new_slip != self.slippage_bps:
                changed["slippage_bps"] = (self.slippage_bps, new_slip)
                self.slippage_bps = new_slip
        return changed

    # ------------------------------------------------------- State on disk
    def to_state(self) -> dict:
        """Complete state, serializable to JSON (bot on GitHub Actions: one cycle per run)."""
        with self._lock:
            return {
                "version": 1,
                "initial_cash": self.initial_cash,
                "fee_bps": self.fee_bps,
                "slippage_bps": self.slippage_bps,
                "cash": self.cash,
                "positions": dict(self.positions),
                "last_prices": dict(self.last_prices),
                "orders": [o.to_dict() for o in self.orders],
                "rejected_orders": [o.to_dict() for o in self.rejected_orders],
                "rejected_count": self.rejected_count,
            }

    @classmethod
    def from_state(cls, state: dict) -> "PaperBroker":
        """
        Recreates the broker from `to_state()` and verifies it with the independent
        reconciliation: a hand-modified or corrupted state (cash or positions
        that do not match the orders) raises ValueError instead of restarting.
        """
        from execution.reconcile import reconcile_broker

        if not isinstance(state, dict):
            raise ValueError(f"Invalid broker state: an object was expected, received {type(state).__name__}.")
        if state.get("version") != 1:
            raise ValueError(f"Unsupported broker state version: {state.get('version')!r}")
        missing = [k for k in ("initial_cash", "cash", "fee_bps") if k not in state]
        if missing:
            raise ValueError(f"Invalid broker state: missing fields {missing}.")
        # Every number is checked before use (no text, booleans, NaN): a wrong
        # value is a ValueError that says which field, not a conversion error later on.
        # States saved before slippage do not have the field: they count as 0, as they did then.
        b = cls(initial_cash=_state_number("initial_cash", state["initial_cash"], strict=True),
                fee_bps=state["fee_bps"], slippage_bps=state.get("slippage_bps", 0.0))
        b.cash = _state_number("cash", state["cash"])
        b.positions = _state_mapping("positions", state.get("positions", {}), strict=False)
        b.last_prices = _state_mapping("last_prices", state.get("last_prices", {}), strict=True)
        b.orders = _state_orders("orders", state.get("orders", []), STATUS_FILLED)
        b.rejected_orders.extend(_state_orders("rejected_orders", state.get("rejected_orders", []), STATUS_REJECTED))
        count = state.get("rejected_count", len(b.rejected_orders))
        if not (isinstance(count, int) and not isinstance(count, bool) and count >= 0):
            raise ValueError("Invalid broker state: rejected_count must be a non-negative "
                                                          f"integer, received {count!r}.")
        if count < len(b.rejected_orders):
            raise ValueError(f"Invalid broker state: rejected_count ({count}) is less than the orders "
                                                          f"in rejected_orders ({len(b.rejected_orders)}).")
        b.rejected_count = count
        # The reconciliation checks that the accounts add up, not that they make sense:
        # a coherent ledger but with negative quantities or cash must be rejected first.
        issues = []
        if b.initial_cash <= 0 or b.cash < 0:
            issues.append(f"negative cash or non-positive initial capital (cash={b.cash})")
        issues += [f"negative position on {k}: {q}" for k, q in b.positions.items() if q < 0]
        issues += [f"non-positive price for {k}: {v}" for k, v in b.last_prices.items() if v <= 0]
        for o in b.orders + list(b.rejected_orders):
            if o.side not in {"BUY", "SELL"} or not _positive_number(o.quantity) or not _positive_number(o.price):
                issues.append(f"order {o.id} not valid ({o.side} {o.quantity!r} @ {o.price!r})")
            elif o.reference_price is not None and not _positive_number(o.reference_price):
                issues.append(f"order {o.id}: invalid reference price (reference_price) ({o.reference_price!r})")
            elif o.fee_bps is not None:
                try:
                    check_cost_bps("fee_bps", o.fee_bps)
                except ValueError as exc:
                    issues.append(f"order {o.id}: {exc}")
        if issues:
            raise ValueError(f"Invalid broker state: {issues}")
        issues = reconcile_broker(b).issues
        if issues:
            raise ValueError(f"Broker state inconsistent with its orders: {issues}")
        return b

    def get_account(self) -> dict:
        """
        Account valued at the latest prices. `pnl` (equity − initial capital) is split into
        `realized_pnl`, profit of the closed trades net of fees, and `unrealized_pnl`,
        market value minus cost of the open positions (purchase fee included),
        with the average-cost rule of `execution/reconcile.py`: the sum equals `pnl`
        within one cent, because each of the three is rounded on its own. Realized and
        cost are recomputed only when the executed orders change.
        """
        from execution import reconcile as _reconcile   # pure: does not call get_account

        with self._lock:
            market_value = sum(q * self.last_prices.get(s, 0.0) for s, q in self.positions.items())
            equity = self.cash + market_value
            key = (id(self.orders), len(self.orders), self.initial_cash)
            if self._ledger_cache is None or self._ledger_cache[0] != key:
                ledger = _reconcile.reconcile(self.initial_cash, self.fee_bps,
                                              [o.to_dict() for o in self.orders])
                held = {s: (q, ledger.avg_cost[s] * q) for s, q in ledger.positions.items()}
                self._ledger_cache = (key, ledger.realized_pnl, held)
            _, realized, held = self._ledger_cache
            unrealized = sum(q * self.last_prices.get(s, 0.0) - cost for s, (q, cost) in held.items())
            return {
                "broker": self.name,
                "cash": round(self.cash, 2),
                "market_value": round(market_value, 2),
                "equity": round(equity, 2),
                "pnl": round(equity - self.initial_cash, 2),
                "realized_pnl": round(realized, 2) + 0.0,          # + 0.0: no -0.0
                "unrealized_pnl": round(unrealized, 2) + 0.0,
                "positions": {s: q for s, q in self.positions.items() if q},
                "orders": [o.to_dict() for o in self.orders[-50:]],
                "rejected_orders": [o.to_dict() for o in list(self.rejected_orders)[-10:]],
                "order_counts": {"filled": len(self.orders), "rejected": self.rejected_count},
            }


class AlpacaBroker(BaseBroker):
    """
    Placeholder for Alpaca. To activate it:
        1. `pip install alpaca-py`
        2. Set ALPACA_API_KEY / ALPACA_SECRET_KEY (paper trading!)
        3. Implement the methods with `alpaca.trading.client.TradingClient`.
    """

    name = "alpaca"

    def __init__(self, api_key: str, secret_key: str, base_url: str) -> None:
        if not api_key or not secret_key:
            raise RuntimeError("ALPACA_API_KEY and ALPACA_SECRET_KEY are required for BROKER=alpaca")
        self.base_url = base_url
        # Example:
        # from alpaca.trading.client import TradingClient
        # self.client = TradingClient(api_key, secret_key, paper="paper" in base_url)

    def submit_order(self, symbol: str, side: str, quantity: float, price: float) -> Order:
        # from alpaca.trading.requests import MarketOrderRequest
        # from alpaca.trading.enums import OrderSide, TimeInForce
        # req = MarketOrderRequest(symbol=symbol, qty=quantity,
        #                          side=OrderSide.BUY if side == "BUY" else OrderSide.SELL,
        #                          time_in_force=TimeInForce.DAY)
        # self.client.submit_order(req)
        raise NotImplementedError("Alpaca integration still to be completed (see comments).")

    def get_position(self, symbol: str) -> float:
        raise NotImplementedError

    def get_account(self) -> dict:
        raise NotImplementedError


class CcxtBroker(BaseBroker):
    """
    Placeholder for crypto exchanges via ccxt. To activate it:
        1. `pip install ccxt`
        2. Set CCXT_EXCHANGE, CCXT_API_KEY, CCXT_SECRET (CCXT_SANDBOX=true)
        3. Implement the methods with `exchange.create_market_order(...)`.
    """

    name = "ccxt"

    def __init__(self, exchange: str, api_key: str, secret: str, sandbox: bool = True) -> None:
        if not api_key or not secret:
            raise RuntimeError("CCXT_API_KEY and CCXT_SECRET are required for BROKER=ccxt")
        self.exchange_id = exchange
        # Example:
        # import ccxt
        # self.exchange = getattr(ccxt, exchange)({"apiKey": api_key, "secret": secret})
        # self.exchange.set_sandbox_mode(sandbox)

    def submit_order(self, symbol: str, side: str, quantity: float, price: float) -> Order:
        # self.exchange.create_market_order(symbol, side.lower(), quantity)
        raise NotImplementedError("ccxt integration still to be completed (see comments).")

    def get_position(self, symbol: str) -> float:
        raise NotImplementedError

    def get_account(self) -> dict:
        raise NotImplementedError


def create_broker(cfg: Settings) -> BaseBroker:
    """Factory: chooses the broker according to the BROKER environment variable."""
    if cfg.broker == "alpaca":
        return AlpacaBroker(cfg.alpaca_api_key, cfg.alpaca_secret_key, cfg.alpaca_base_url)
    if cfg.broker == "ccxt":
        return CcxtBroker(cfg.ccxt_exchange, cfg.ccxt_api_key, cfg.ccxt_secret, cfg.ccxt_sandbox)
    if cfg.broker != "paper":
        logger.warning("Unknown BROKER=%r: using the PaperBroker.", cfg.broker)
    return PaperBroker(initial_cash=cfg.initial_capital, fee_bps=cfg.fee_bps, slippage_bps=cfg.slippage_bps)
