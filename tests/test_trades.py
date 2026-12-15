"""Round trips from the broker's orders. No network."""

import pandas as pd
import pytest

from execution.broker import PaperBroker
from execution.reconcile import reconcile
from execution.trades import trade_stats, trades_from_orders
from strategy.metrics import round_trip_stats


def _orders(steps, fee_bps=10.0, slippage_bps=0.0, symbol="BTC-USD"):
    broker = PaperBroker(initial_cash=100_000.0, fee_bps=fee_bps, slippage_bps=slippage_bps)
    for i, (side, qty, price) in enumerate(steps):
        broker.place_order(symbol, side, qty, price, timestamp=f"2026-01-{i + 1:02d}T10:00:00+00:00")
    return [o.to_dict() for o in broker.orders]


ROUND_TRIPS = [("BUY", 2, 100), ("SELL", 2, 110), ("BUY", 1, 120), ("BUY", 3, 100), ("SELL", 1, 130),
               ("SELL", 3, 90), ("BUY", 1, 100), ("SELL", 1, 100)]


def test_round_trips_average_partial_fills():
    orders = _orders(ROUND_TRIPS)
    trades = trades_from_orders(orders, 10.0)
    assert [t["status"] for t in trades] == ["closed"] * 3
    second = trades[1]
    assert second["id"] == orders[2]["id"]
    assert second["quantity"] == 4 and second["entry_price"] == pytest.approx(105.0)
    assert second["exit_price"] == pytest.approx(100.0) and second["exit_reason"] == "signal"
    assert second["entry_time"].startswith("2026-01-03") and second["exit_time"].startswith("2026-01-06")
    assert second["gross_pct"] == pytest.approx((100 / 105 - 1) * 100)
    assert second["net_pct"] == pytest.approx((100 / 105 * 0.999 ** 2 - 1) * 100)


def test_sum_of_closed_pnl_is_the_ledger_realized_pnl():
    orders = _orders(ROUND_TRIPS, slippage_bps=3.0)
    trades = trades_from_orders(orders, 10.0)
    ledger = reconcile(100_000.0, 10.0, orders)
    assert sum(t["pnl"] for t in trades) == pytest.approx(ledger.realized_pnl)
    assert sum(t["fees"] for t in trades) == pytest.approx(ledger.fees)


def test_stats_are_the_backtest_ones_at_a_constant_fee():
    orders = _orders(ROUND_TRIPS)
    trades = trades_from_orders(orders, 10.0)
    frame = pd.DataFrame({"side": [s for t in trades for s in ("BUY", "SELL")],
                          "price": [p for t in trades for p in (t["entry_price"], t["exit_price"])]})
    assert trade_stats(trades) == round_trip_stats(frame, None, 10.0)


def test_each_order_keeps_its_own_fee():
    orders = _orders([("BUY", 1, 100), ("SELL", 1, 110)])
    orders[0]["fee_bps"], orders[1]["fee_bps"] = 100.0, None
    (trade,) = trades_from_orders(orders, 50.0)
    assert trade["net_pct"] == pytest.approx((1.1 * 0.99 * 0.995 - 1) * 100)
    assert trade["fees"] == pytest.approx(1.0 + 0.55)
    assert trade_stats([trade])["best_trade_pct"] == round(trade["net_pct"], 2)


def test_open_trade_is_valued_at_the_last_price_without_exit_fee():
    orders = _orders([("BUY", 2, 100), ("SELL", 2, 110), ("BUY", 2, 100)])
    trades = trades_from_orders(orders, 10.0, {"BTC-USD": 120.0})
    assert trades[1]["status"] == "open" and trades[1]["exit_time"] is None
    assert trades[1]["pnl"] == pytest.approx(40 - 0.2) and trades[1]["exit_reason"] is None
    assert trades[1]["net_pct"] == pytest.approx((1.2 * 0.999 - 1) * 100)
    stats = trade_stats(trades)
    assert stats["round_trips"] == 1 and stats["open_trades"] == 1
    unpriced = trades_from_orders(orders, 10.0)[1]
    assert unpriced["pnl"] is None and unpriced["net_pct"] is None and unpriced["exit_price"] is None


def test_exit_reason_of_the_last_sell():
    orders = _orders([("BUY", 1, 100), ("SELL", 1, 90)])
    orders[1]["reason"] = "risk_stop_loss"
    assert trades_from_orders(orders, 10.0)[0]["exit_reason"] == "risk_stop_loss"


def test_orphan_sell_and_rejected_orders_are_ignored():
    orders = _orders([("BUY", 1, 100), ("SELL", 1, 110), ("BUY", 1, 100), ("SELL", 1, 120)])
    orders = orders[1:] + [dict(orders[0], status="rejected")]
    trades = trades_from_orders(orders, 10.0)
    assert len(trades) == 1 and trades[0]["exit_price"] == 120.0


def test_no_orders():
    assert trades_from_orders([], 10.0) == []
    stats = trade_stats([])
    assert stats["round_trips"] == 0 and stats["win_rate_pct"] is None and stats["open_trades"] == 0


def test_partly_sold_open_trade_is_consistent():
    orders = _orders([("BUY", 2, 100), ("SELL", 1, 200)], fee_bps=0.0)
    (trade,) = trades_from_orders(orders, 0.0, {"BTC-USD": 100.0})
    assert trade["status"] == "open" and trade["exit_time"] is None and trade["quantity"] == 2
    assert trade["exit_price"] == pytest.approx(150.0) and trade["pnl"] == pytest.approx(100.0)
    assert trade["gross_pct"] == pytest.approx(50.0) and trade["net_pct"] == pytest.approx(50.0)
    (paid,) = trades_from_orders(_orders([("BUY", 2, 100), ("SELL", 1, 200)]), 10.0, {"BTC-USD": 100.0})
    assert paid["pnl"] == pytest.approx(100 - 0.2 - 0.2)
    assert paid["net_pct"] == pytest.approx((1.5 * 0.999 * (1 - 0.2 / 300) - 1) * 100)
    (unpriced,) = trades_from_orders(orders, 0.0)
    assert [unpriced[k] for k in ("exit_price", "pnl", "net_pct", "gross_pct")] == [None] * 4
