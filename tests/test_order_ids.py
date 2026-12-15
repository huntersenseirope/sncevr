# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Fixed client_id of orders, find_order, duplicates and the «unknown» outcome (broker and Executor)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pandas as pd
import pytest

from core.pipeline import make_client_id
from execution.broker import Order, PaperBroker
from tests.test_order_states import ORDER_KEYS, STATE_KEYS

CID = "20240305-1400-BTC-USD-buy-moving_average_crossover"


# ------------------------------------------------------------------ 1-4: format and state
def test_client_id_format_uses_the_candle_in_utc():
    assert make_client_id("2024-03-05T14:00:00", "BTC-USD", "BUY", "moving_average_crossover") == CID
    assert make_client_id(pd.Timestamp("2024-03-05 14:00"), "BTC-USD", "BUY", "moving_average_crossover") == CID
    assert make_client_id(datetime(2024, 3, 5, 14, tzinfo=timezone.utc), "BTC-USD", "BUY",
                          "moving_average_crossover") == CID
    # with a time zone: converted to UTC (14:00+02:00 = 12:00 UTC)
    assert make_client_id("2024-03-05T14:00:00+02:00", "BTC-USD", "SELL", "rsi") == "20240305-1200-BTC-USD-sell-rsi"
    # daily: HHMM = 0000
    assert make_client_id(pd.Timestamp("2024-03-05"), "SPY", "buy", "rsi") == "20240305-0000-SPY-buy-rsi"


def test_order_id_stays_random_and_client_id_is_separate():
    a = Order("X", "BUY", 1, 10, client_id=CID)
    b = Order("X", "BUY", 1, 10, client_id=CID)
    assert a.id != b.id and len(a.id) == 12 and int(a.id, 16) >= 0
    assert Order("X", "BUY", 1, 10).client_id is None


def test_order_without_client_id_serializes_as_before():
    broker = PaperBroker(initial_cash=1000, fee_bps=0)
    broker.place_order("X", "BUY", 1, 10)
    assert set(broker.orders[0].to_dict()) == ORDER_KEYS
    assert set(broker.to_state()) == STATE_KEYS
    assert set(Order("X", "BUY", 1, 10, client_id=CID).to_dict()) == ORDER_KEYS | {"client_id"}


def test_client_id_round_trips_in_the_broker_state():
    broker = PaperBroker(initial_cash=1000, fee_bps=0)
    broker.orders.append(Order("X", "BUY", 1, 10, client_id=CID))
    broker.cash, broker.positions, broker.last_prices = 990.0, {"X": 1.0}, {"X": 10.0}
    state = json.loads(json.dumps(broker.to_state()))
    assert state["orders"][0]["client_id"] == CID
    again = PaperBroker.from_state(state)
    assert again.orders[0].client_id == CID
    for bad in ("", "x" * 129, 5, ["a"]):
        state["orders"][0]["client_id"] = bad
        with pytest.raises(ValueError, match="client_id"):
            PaperBroker.from_state(state)


# ------------------------------------------------------------------ 5-9: broker
import threading

from execution.broker import BaseBroker, OrderAlreadySent, OrderOutcomeUnknown


def test_paper_find_order_ignores_rejected_orders():
    broker = PaperBroker(initial_cash=100, fee_bps=0)
    order = broker.place_order("X", "BUY", 10, 50, client_id=CID)       # insufficient liquidity
    assert order.status == "rejected" and order.client_id == CID
    assert broker.find_order(CID) is None


def test_paper_duplicate_client_id_never_executes_twice_even_from_two_threads():
    broker = PaperBroker(initial_cash=1000, fee_bps=0)
    barrier = threading.Barrier(2)
    results = []

    def go():
        barrier.wait()
        try:
            results.append(broker.place_order("X", "BUY", 1, 10, client_id=CID))
        except OrderAlreadySent as exc:
            results.append(exc)

    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(isinstance(r, OrderAlreadySent) for r in results) == 1
    assert len(broker.orders) == 1 and broker.cash == 990.0 and broker.get_position("X") == 1.0
    assert broker.find_order(CID) is broker.orders[0]


def test_base_broker_stamps_client_id_on_submit_order_brokers():
    class OnlySubmit(BaseBroker):
        def submit_order(self, symbol, side, quantity, price):
            return Order(symbol, side, quantity, price)

        def get_position(self, symbol):
            return 0.0

        def get_account(self):
            return {}

    broker = OnlySubmit()
    assert broker.place_order("X", "BUY", 1, 10, client_id=CID).client_id == CID
    assert broker.place_order("X", "BUY", 1, 10).client_id is None
    assert broker.find_order(CID) is None


def test_simulated_unknown_after_execution():
    broker = PaperBroker(initial_cash=1000, fee_bps=0)
    broker.simulate_unknown_next(executed=True)
    with pytest.raises(OrderOutcomeUnknown) as info:
        broker.place_order("X", "BUY", 1, 10, client_id=CID)
    assert info.value.client_id == CID
    assert len(broker.orders) == 1 and broker.get_position("X") == 1.0 and broker.find_order(CID)
    broker.place_order("X", "BUY", 1, 10, client_id="other")            # only once
    assert len(broker.orders) == 2


def test_simulated_unknown_without_execution():
    broker = PaperBroker(initial_cash=1000, fee_bps=0)
    broker.simulate_unknown_next(executed=False)
    assert "simulate" not in json.dumps(broker.to_state()) and "unknown" not in json.dumps(broker.to_state())
    with pytest.raises(OrderOutcomeUnknown):
        broker.place_order("X", "BUY", 1, 10, client_id=CID)
    assert broker.orders == [] and broker.cash == 1000.0 and broker.find_order(CID) is None
    # no configuration turns it on
    import dataclasses
    from config import Settings
    assert not [f.name for f in dataclasses.fields(Settings) if "unknown" in f.name.lower()]


# ------------------------------------------------------------------ 10-14: Executor.send
import logging

from core.pipeline import Executor, OrderIntent


def _intent(side="BUY", symbol="SPY", reason=None):
    return OrderIntent(symbol=symbol, side=side, quantity=1.0, reference_price=100.0, reason=reason)


class OpenOrderBroker(BaseBroker):
    """Broker that accepts the order but does not execute it (the position does not change): find_order is needed."""
    name = "open"

    def __init__(self):
        self.sent: list[Order] = []
        self.calls: list[str] = []

    def submit_order(self, symbol, side, quantity, price):
        raise AssertionError("use place_order")

    def place_order(self, symbol, side, quantity, price, *, timestamp=None, client_id=None):
        self.calls.append("place_order")
        order = Order(symbol, side, quantity, price, status="new", client_id=client_id)
        self.sent.append(order)
        return order

    def find_order(self, client_id):
        self.calls.append("find_order")
        return next((o for o in self.sent if o.client_id == client_id), None)

    def get_position(self, symbol):
        return 0.0

    def get_account(self):
        self.calls.append("get_account")
        return {"cash": 1000.0}


def test_send_does_not_resend_an_order_already_at_the_broker(caplog):
    broker = OpenOrderBroker()
    ex = Executor(broker)
    order, skipped = ex.send(_intent(), client_id=CID)
    assert order is not None and skipped is None and len(broker.sent) == 1
    broker.calls.clear()
    with caplog.at_level(logging.INFO):
        order, skipped = ex.send(_intent(), client_id=CID)
    assert order is None and skipped == f"order already sent: {CID}"
    assert "place_order" not in broker.calls and len(broker.sent) == 1
    assert any("order already sent" in r.getMessage() and CID in r.getMessage() for r in caplog.records)


def test_send_unknown_with_the_order_present_uses_it():
    broker = PaperBroker(initial_cash=1000, fee_bps=0)
    broker.simulate_unknown_next(executed=True)
    ex = Executor(broker)
    order, skipped = ex.send(_intent(), client_id=CID)
    assert skipped is None and order is broker.orders[0] and order.status == "filled"
    assert len(broker.orders) == 1 and broker.get_position("SPY") == 1.0
    assert ex.uncertain_symbols == {}


def test_send_unknown_without_the_order_blocks_the_symbol(caplog):
    broker = PaperBroker(initial_cash=1000, fee_bps=0)
    broker.simulate_unknown_next(executed=False)
    ex = Executor(broker)
    with caplog.at_level(logging.ERROR):
        order, skipped = ex.send(_intent(), client_id=CID, since="2024-03-05T14:03:00+00:00")
    assert order is None and "uncertain outcome" in skipped
    assert ex.uncertain_symbols["SPY"] == {"client_id": CID, "side": "BUY", "since": "2024-03-05T14:03:00+00:00"}
    assert any(r.levelno == logging.ERROR and CID in r.getMessage() for r in caplog.records)
    for side in ("BUY", "SELL"):
        order, skipped = ex.send(_intent(side), client_id="other-" + side)
        assert order is None and "SPY" in skipped
    assert broker.orders == []
    order, skipped = ex.send(_intent(symbol="QQQ"), client_id="q")      # another symbol goes through
    assert order is not None and skipped is None


def test_send_unknown_rereads_account_and_orders():
    class Spy(PaperBroker):
        def __init__(self):
            super().__init__(initial_cash=1000, fee_bps=0)
            self.calls = []

        def get_account(self):
            self.calls.append("get_account")
            return super().get_account()

        def find_order(self, client_id):
            self.calls.append("find_order")
            return super().find_order(client_id)

    broker = Spy()
    broker.simulate_unknown_next(executed=False)
    Executor(broker).send(_intent(), client_id=CID)
    assert broker.calls[-2:] == ["get_account", "find_order"]


def test_execute_without_client_id_is_unchanged():
    class Spy(PaperBroker):
        def __init__(self):
            super().__init__(initial_cash=1000, fee_bps=0)
            self.kwargs = []
            self.finds = 0

        def place_order(self, *args, **kwargs):
            self.kwargs.append(kwargs)
            return super().place_order(*args, **kwargs)

        def find_order(self, client_id):
            self.finds += 1
            return super().find_order(client_id)

    broker = Spy()
    order = Executor(broker).execute(_intent())
    assert broker.kwargs == [{"timestamp": None}] and broker.finds == 0
    assert order.client_id is None and "client_id" not in order.to_dict()
    ex = Executor(PaperBroker(initial_cash=1, fee_bps=0))
    assert ex.execute(_intent()).status == "rejected" and ex.last_rejection is not None
