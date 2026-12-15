# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
core/approval.py
================
Orders waiting for approval (BOT_MODE=approval). Pure module: no network, no clock of its own
(the time comes from the caller), no import of the rest of the project. Not part of the static site.

Life cycle of a prepared order (`PendingApproval.status`):

    pending_approval -> sending -> sent | rejected | refused      («Proceed»: claim, recheck, send)
    pending_approval -> canceled                                  («Leave it»)
    pending_approval -> expired                                   (expiry reached)

`Approvals.claim` moves from pending_approval to sending under a lock: two taps on «Proceed» cannot
both succeed (a single order). Only one waiting order per symbol. After an expiry or a «Leave it»
the same proposal is not made again at every cycle: `declined[symbol]` remembers the side, until the signal changes
side or the user writes /repropose.
"""
from __future__ import annotations

import logging
import secrets
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("quant.approval")

PENDING, SENDING, SENT = "pending_approval", "sending", "sent"
REJECTED, REFUSED, CANCELED, EXPIRED = "rejected", "refused", "canceled", "expired"
STATUSES = (PENDING, SENDING, SENT, REJECTED, REFUSED, CANCELED, EXPIRED)
SIDES = ("BUY", "SELL")
EXPIRED_TEXT = "expired"
HISTORY_MAX = 20


def to_dt(value) -> datetime:
    """Instant as a naive UTC `datetime`: accepts datetime, pandas.Timestamp or ISO 8601 text."""
    if isinstance(value, str):
        text = value.strip()
        value = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    elif hasattr(value, "to_pydatetime"):
        value = value.to_pydatetime(warn=False)
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def iso(value) -> str:
    return to_dt(value).isoformat(timespec="seconds")


@dataclass
class PendingApproval:
    """A prepared order, not yet sent. The `client_id` is the fixed name."""

    id: str
    client_id: str
    symbol: str
    side: str
    quantity: float
    bar_price: float
    bar: str
    reason: str
    created_at: str
    expires_at: str
    status: str = PENDING
    simulation: bool = True

    def to_dict(self) -> dict:
        return {"id": self.id, "client_id": self.client_id, "symbol": self.symbol, "side": self.side,
                "quantity": self.quantity, "bar_price": self.bar_price, "bar": self.bar, "reason": self.reason,
                "created_at": self.created_at, "expires_at": self.expires_at, "status": self.status,
                "simulation": self.simulation}

    def public(self) -> dict:
        """For /api/status: everything except the internal fixed name."""
        out = self.to_dict()
        out.pop("client_id", None)
        return out


def _text(value, name):
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a text")
    return value


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0 or value == float("inf"):
        raise ValueError(f"{name} must be a number greater than 0")
    return float(value)


def parse_approval(raw) -> PendingApproval:
    """A waiting order from the saved state; `ValueError` if the shape is wrong."""
    if not isinstance(raw, dict):
        raise ValueError("not an object")
    side = raw.get("side")
    if side not in SIDES:
        raise ValueError(f"side {side!r} not valid")
    if raw.get("status") not in (PENDING, SENDING):
        raise ValueError(f"status {raw.get('status')!r} not valid")
    created, expires = _text(raw.get("created_at"), "created_at"), _text(raw.get("expires_at"), "expires_at")
    to_dt(created), to_dt(expires)                      # ValueError if they are not dates
    return PendingApproval(
        id=_text(raw.get("id"), "id"), client_id=_text(raw.get("client_id"), "client_id"),
        symbol=_text(raw.get("symbol"), "symbol"), side=side, quantity=_number(raw.get("quantity"), "quantity"),
        bar_price=_number(raw.get("bar_price"), "bar_price"), bar=_text(raw.get("bar"), "bar"),
        reason=_text(raw.get("reason"), "reason"), created_at=created, expires_at=expires, status=PENDING,
        simulation=bool(raw.get("simulation", True)))


def parse_approvals(raw) -> dict:
    """
    Saved state -> {"pending": [PendingApproval], "declined": {symbol: side}}. Entries with the wrong shape
    are discarded with a WARNING (never an error: an archive with an unreadable waiting order does not stop the bot);
    `None` or absent = empty. An order that was being sent («sending») goes back to waiting: it will expire or be
    tapped again, and the fixed name prevents a double order anyway.
    """
    out: dict = {"pending": [], "declined": {}}
    if raw is None:
        return out
    if not isinstance(raw, dict):
        logger.warning("approvals of the saved state discarded: not an object")
        return out
    pending = raw.get("pending", [])
    if not isinstance(pending, list):
        logger.warning("approvals.pending discarded: not a list")
        pending = []
    for i, item in enumerate(pending):
        try:
            out["pending"].append(parse_approval(item))
        except (ValueError, TypeError) as exc:
            logger.warning("waiting order no. %d discarded from the saved state: %s", i, exc)
    declined = raw.get("declined", {})
    if isinstance(declined, dict):
        for sym, side in declined.items():
            if isinstance(sym, str) and sym and side in SIDES:
                out["declined"][sym] = side
            else:
                logger.warning("approvals.declined: entry discarded (wrong shape)")
    else:
        logger.warning("approvals.declined discarded: not an object")
    return out


@dataclass
class Approvals:
    """Waiting orders, with a lock: the Telegram commands arrive from a thread other than the cycle's."""

    ttl_minutes: int = 10
    pending: dict = field(default_factory=dict)         # id -> PendingApproval (pending_approval or sending)
    declined: dict = field(default_factory=dict)        # symbol -> side
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY_MAX))
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # ------------------------------------------------------------ Preparation
    def prepare(self, *, symbol: str, side: str, quantity: float, bar_price: float, bar: str, reason: str,
                client_id: str, now, simulation: bool = True) -> PendingApproval | None:
        """
        New waiting order, or None if the symbol already has a waiting order or the same proposal was
        dropped (`declined`) and the signal has not changed.
        """
        with self._lock:
            if any(p.symbol == symbol for p in self.pending.values()):
                return None
            if self.declined.get(symbol) == side:
                return None
            start = to_dt(now)
            item = PendingApproval(
                id=secrets.token_hex(4), client_id=client_id, symbol=symbol, side=side, quantity=float(quantity),
                bar_price=float(bar_price), bar=str(bar), reason=reason, created_at=iso(start),
                expires_at=iso(start + timedelta(minutes=self.ttl_minutes)), simulation=simulation)
            self.pending[item.id] = item
            return item

    def waiting(self, symbol: str) -> PendingApproval | None:
        with self._lock:
            return next((p for p in self.pending.values() if p.symbol == symbol), None)

    def get(self, approval_id: str) -> PendingApproval | None:
        with self._lock:
            return self.pending.get(approval_id)

    # ------------------------------------------------------------ Expiry and taps
    def expire(self, now) -> list[PendingApproval]:
        """Closes the expired waiting orders (status expired) and returns them, for the «expired» message."""
        moment, out = to_dt(now), []
        with self._lock:
            for item in list(self.pending.values()):
                if item.status == PENDING and moment >= to_dt(item.expires_at):
                    self._close(item, EXPIRED)
                    self.declined[item.symbol] = item.side
                    out.append(item)
        return out

    def claim(self, approval_id: str, now) -> tuple[PendingApproval | None, str | None]:
        """
        «Proceed»: (order, None) if it was waiting and not expired (moves to `sending`, only once); otherwise
        (order or None, «expired»): unknown, already closed, already being sent (double tap) or expired just now.
        """
        moment = to_dt(now)
        with self._lock:
            item = self.pending.get(approval_id)
            if item is None or item.status != PENDING:
                return None, EXPIRED_TEXT
            if moment >= to_dt(item.expires_at):
                self._close(item, EXPIRED)
                self.declined[item.symbol] = item.side
                return item, EXPIRED_TEXT
            item.status = SENDING
            return item, None

    def release(self, approval_id: str) -> None:
        """Puts back to waiting an order that was taken but not worked (cycle busy): it can be tapped again."""
        with self._lock:
            item = self.pending.get(approval_id)
            if item is not None and item.status == SENDING:
                item.status = PENDING

    def close(self, approval_id: str, status: str) -> PendingApproval | None:
        """Closes a taken order (sent, rejected or refused)."""
        with self._lock:
            item = self.pending.get(approval_id)
            if item is not None:
                self._close(item, status)
            return item

    def decline(self, approval_id: str) -> PendingApproval | None:
        """«Leave it»: canceled if it was still waiting; None if it was not there (already closed, expired, being sent)."""
        with self._lock:
            item = self.pending.get(approval_id)
            if item is None or item.status != PENDING:
                return None
            self._close(item, CANCELED)
            self.declined[item.symbol] = item.side
            return item

    def cancel_all(self) -> list[PendingApproval]:
        """Cancels all the waiting orders that are not being sent (Close everything and stop)."""
        with self._lock:
            out = [p for p in self.pending.values() if p.status == PENDING]
            for item in out:
                self._close(item, CANCELED)
            return out

    def sync_declined(self, symbol: str, wanted_side: str | None) -> None:
        """The signal changed side (or no longer wants an order): the dropped proposal can be made again."""
        with self._lock:
            if self.declined.get(symbol) not in (None, wanted_side):
                del self.declined[symbol]

    def forget_declined(self, symbol: str) -> bool:
        with self._lock:
            return self.declined.pop(symbol, None) is not None

    def _close(self, item: PendingApproval, status: str) -> None:
        item.status = status
        self.pending.pop(item.id, None)
        self.history.append(item)

    # ------------------------------------------------------------ State
    def to_state(self) -> dict:
        with self._lock:
            return {"pending": [p.to_dict() for p in self.pending.values()], "declined": dict(self.declined)}

    def load_state(self, raw) -> list[PendingApproval]:
        """Loads the saved state; returns the loaded waiting orders (to expire or leave approvable)."""
        parsed = parse_approvals(raw)
        with self._lock:
            self.pending = {p.id: p for p in parsed["pending"]}
            self.declined = dict(parsed["declined"])
            return list(self.pending.values())

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [p.public() for p in self.pending.values()]


# ---------------------------------------------------------------- Message texts (plain text)
SIMULATION_TEXT = "SIMULATION (paper broker): no real order"


def details_text(item: PendingApproval, *, protections: str, account: str) -> str:
    """First message: the details of the proposed order."""
    lines = [f"Proposed order: {item.side} {item.quantity:g} {item.symbol}",
             f"Candle price: {item.bar_price:.4f} (candle {item.bar})",
             f"Reason: {item.reason}",
             f"Protections: {protections}",
             f"Account: {account}"]
    if item.simulation:
        lines.insert(0, SIMULATION_TEXT)
    return "\n".join(lines)


def short_text(item: PendingApproval) -> str:
    """Second message (with the buttons): one line with the expiry."""
    return f"{item.side} {item.symbol}: reply by {to_dt(item.expires_at):%H:%M} UTC (code {item.id})"
