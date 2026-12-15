"""BOT_MODE=approval in the engine (fake Telegram, injected clock, no network)."""
from __future__ import annotations

import json
import logging
import threading

import pandas as pd
import pytest

from core.telegram_bot import TelegramBot, TelegramClient, TelegramError
from tests.fake_telegram import CHAT, TOKEN, FakeTelegram
from tests.test_bot_exits import Bot, _candles, _params
from tests.test_state_db import FULL, _cycles, _engine

UP = [(100, 101, 99, 100, 1)] * 6
ROUND = [(100, 101, 99, 100, 1), (100, 101, 99, 100, 1), (100, 101, 99, 100, 0), (100, 101, 99, 100, 0),
         (100, 101, 99, 100, 1), (100, 101, 99, 100, 1)]


def make(rows=UP, *, mode="approval", telegram=True, params=None, **cfg):
    fake = FakeTelegram()
    bot = Bot(_candles(rows), params or _params(), bot_mode=mode, **cfg)
    client = TelegramClient(TOKEN, transport=fake)
    tbot = TelegramBot(client, CHAT, bot.engine)
    if telegram:
        bot.engine.notify = tbot.notify
    return bot, fake, tbot


def _id(fake):
    return fake.buttons()[0].split(":")[1]


def _pending_id(bot):
    (item,) = bot.engine.approvals.pending.values()
    return item.id


def _shift(bot, **delta):
    bot.now["t"] = bot.now["t"] + pd.Timedelta(**delta)


# ------------------------------------------------------------------ a) auto = as today
def test_auto_mode_orders_are_identical_to_today():
    plain = Bot(_candles(ROUND), _params())
    auto, fake, _ = make(ROUND, mode="auto")
    assert plain.engine.approvals is None and auto.engine.approvals is None
    for t in range(6):
        plain.cycle(t), auto.cycle(t)
    strip = [{k: v for k, v in o.to_dict().items() if k not in ("id", "timestamp")} for o in plain.broker.orders]
    assert strip == [{k: v for k, v in o.to_dict().items() if k not in ("id", "timestamp")} for o in auto.broker.orders]
    assert [o.side for o in auto.broker.orders] == ["BUY", "SELL", "BUY"]
    assert auto.engine.approval_status() is None
    # with Telegram configured the executed orders are notified, but without buttons and without proposals
    assert len(fake.sent) == 3 and all("reply_markup" not in p for p in fake.sent)


# ------------------------------------------------------------------ b) no order without a tap
def test_approval_prepares_two_messages_and_sends_nothing_without_a_tap():
    bot, fake, _ = make()
    signal = bot.cycle(0)
    assert bot.broker.orders == [] and signal["order"] is None and "waiting for approval" in signal["skipped"]
    (item,) = bot.engine.approvals.pending.values()
    assert item.status == "pending_approval" and item.side == "BUY" and item.client_id.endswith("-buy-fixed_signal")
    details, short = fake.texts()
    assert "SIMULATION" in details and "BUY" in details and "X" in details and "Protections" in details
    assert "Account" in details and "Reason" in details
    assert item.id in short and "UTC" in short
    assert fake.buttons() == [f"ok:{item.id}", f"no:{item.id}"]
    labels = [b["text"] for row in fake.sent[-1]["reply_markup"]["inline_keyboard"] for b in row]
    assert labels == ["✅ Proceed", "❌ Leave it"]              # the texts the README describes
    for _ in range(3):                                      # the following cycles (same time) do not repeat the proposal
        bot.engine.run_cycle()
    assert bot.broker.orders == [] and len(fake.sent) == 2 and len(bot.engine.approvals.pending) == 1


def test_proceed_sends_the_order_once_with_the_same_client_id():
    bot, fake, _ = make()
    bot.cycle(0)
    item = next(iter(bot.engine.approvals.pending.values()))
    answer = bot.engine.approve(item.id)
    assert answer.startswith("executed")
    (order,) = bot.broker.orders
    assert order.side == "BUY" and order.client_id == item.client_id and order.status == "filled"
    assert item.status == "sent" and bot.engine.approvals.pending == {}
    assert any("Order executed" in t for t in fake.texts())
    bot.cycle(1)                                            # already in position: no new proposal
    assert len(bot.broker.orders) == 1


# ------------------------------------------------------------------ c) expiry
def test_tap_after_expiry_sends_nothing_and_answers_expired():
    bot, fake, _ = make(approval_ttl_minutes=10)
    bot.cycle(0)
    pid = _pending_id(bot)
    _shift(bot, minutes=11)
    assert bot.engine.approve(pid) == "expired"
    assert bot.broker.orders == [] and bot.engine.approvals.pending == {}
    assert any("Expired" in t for t in fake.texts())
    assert bot.engine.approve(pid) == "expired"             # order already closed: still «expired»
    assert bot.broker.orders == []


def test_expired_wait_is_closed_by_the_next_cycle_with_a_message_and_not_reproposed():
    bot, fake, _ = make(approval_ttl_minutes=10)
    bot.cycle(0)
    _shift(bot, minutes=11)
    bot.engine.expire_approvals()
    assert bot.engine.approvals.pending == {} and any("Expired" in t for t in fake.texts())
    n = len(fake.sent)
    bot.cycle(1)                                            # same signal: no new proposal
    assert bot.broker.orders == [] and len(fake.sent) == n and bot.engine.approvals.pending == {}


# ------------------------------------------------------------------ d) double tap
def test_double_proceed_makes_a_single_order():
    bot, fake, _ = make()
    bot.cycle(0)
    pid = _pending_id(bot)
    out = []
    threads = [threading.Thread(target=lambda: out.append(bot.engine.approve(pid))) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(bot.broker.orders) == 1
    assert sorted(out).count("expired") == 3


# ------------------------------------------------------------------ e) Leave it
def test_leave_it_cancels_and_the_same_signal_is_not_reproposed_until_it_changes():
    bot, fake, _ = make(ROUND)
    bot.cycle(0)
    pid = _pending_id(bot)
    assert bot.engine.decline(pid) == "canceled"
    assert bot.broker.orders == [] and bot.engine.approvals.pending == {}
    n = len(fake.sent)
    bot.cycle(1)
    assert len(fake.sent) == n and bot.broker.orders == []
    bot.cycle(2)                                            # signal at 0: changes side
    bot.cycle(3)
    bot.cycle(4)                                            # signal at 1 again: new proposal
    assert len(bot.engine.approvals.pending) == 1 and len(fake.sent) == n + 2
    assert bot.engine.decline(pid) == "expired"             # the old button no longer counts


def test_repropose_rechecks_the_signal_and_prepares_a_new_order_with_a_new_name():
    bot, fake, _ = make()
    bot.cycle(0)
    first = next(iter(bot.engine.approvals.pending.values()))
    bot.engine.decline(first.id)
    bot.fetcher.t = 1
    _shift(bot, minutes=1)
    text = bot.engine.repropose()
    assert "new proposal" in text
    (second,) = bot.engine.approvals.pending.values()
    assert second.id != first.id and second.client_id != first.client_id and "-rep" in second.client_id
    assert bot.engine.repropose().startswith("there is already")


# ------------------------------------------------------------------ sales and protections
def _held(rows, params=None, **cfg):
    """Bot in approval with an open position (BUY approved at cycle 0)."""
    bot, fake, tbot = make(rows, params=params, **cfg)
    bot.cycle(0)
    assert bot.engine.approve(_pending_id(bot)).startswith("executed")
    return bot, fake, tbot


def test_strategy_sell_asks_for_approval():
    bot, fake, _ = _held(ROUND)
    bot.cycle(1)
    bot.cycle(2)                                            # signal at 0 with a position
    (item,) = bot.engine.approvals.pending.values()
    assert item.side == "SELL" and [o.side for o in bot.broker.orders] == ["BUY"]
    assert bot.engine.approve(item.id).startswith("executed")
    assert [o.side for o in bot.broker.orders] == ["BUY", "SELL"] and bot.broker.get_position("X") == 0


def test_protection_stop_sells_without_approval_and_notifies():
    rows = [(100, 101, 99, 100, 1), (100, 102, 98, 101, 1), (100, 101, 90, 92, 1)]
    bot, fake, _ = make(rows, risk=None, risk_stop_loss_pct=3.0)
    bot.cycle(0)
    assert bot.engine.approve(_pending_id(bot)).startswith("executed")
    bot.cycle(1)
    out = bot.cycle(2)
    assert out["order"]["side"] == "SELL" and out["order"]["reason"] == "risk_stop_loss"
    assert bot.engine.approvals.pending == {}
    assert any("risk_stop_loss" in t and "Order executed" in t for t in fake.texts())


def test_strategy_stop_loss_asks_for_approval_and_keeps_the_exit_state():
    rows = [(100, 101, 99, 100, 1), (100, 102, 98, 101, 1), (100, 101, 90, 92, 1), (92, 93, 90, 91, 1)]
    bot, fake, _ = _held(rows, params=_params(stop_loss_pct=5.0))
    bot.cycle(1)
    out = bot.cycle(2)
    assert out["order"] is None and [o.side for o in bot.broker.orders] == ["BUY"]
    (item,) = bot.engine.approvals.pending.values()
    assert item.side == "SELL" and item.reason == "stop_loss"
    bot.engine.approve(item.id)
    sold = bot.broker.orders[-1]
    assert sold.side == "SELL" and sold.reason == "stop_loss"
    assert bot.engine.exits.stopped and bot.engine.exits.trade is None


# ------------------------------------------------------------------ recheck of «Proceed»
def test_proceed_with_insufficient_budget_gives_the_reason_and_no_order():
    bot, fake, _ = make()
    bot.cycle(0)
    pid = _pending_id(bot)
    bot.broker.cash = 1.0
    assert "insufficient budget" in bot.engine.approve(pid)
    assert bot.broker.orders == [] and any("insufficient budget" in t for t in fake.texts())


def test_proceed_with_kill_switch_gives_the_reason_and_no_order():
    bot, fake, _ = make()
    bot.cycle(0)
    pid = _pending_id(bot)
    bot.engine.kill_switch = True
    assert "kill_switch" in bot.engine.approve(pid)
    assert bot.broker.orders == [] and bot.engine.approvals.pending == {}


def test_flatten_cancels_the_waits():
    bot, fake, _ = _held(ROUND)
    bot.cycle(1)
    bot.cycle(2)
    pid = _pending_id(bot)
    bot.engine.flatten(timeout=2)
    assert bot.engine.approvals.pending == {} and bot.broker.get_position("X") == 0
    assert any("canceled" in t for t in fake.texts())
    assert bot.engine.approve(pid) == "expired"


# ------------------------------------------------------------------ i) Telegram down
def test_telegram_down_means_no_new_order_and_no_error():
    bot, fake, tbot = make()
    fake.fail = TelegramError("HTTP 500", 500)
    signal = bot.cycle(0)                                   # no exception
    assert bot.broker.orders == [] and "Telegram does not answer" in signal["skipped"]
    assert bot.engine.approvals.pending == {} and tbot.client.ok is False
    fake.fail = None
    bot.cycle(1)                                            # back up: the proposal is made
    assert len(bot.engine.approvals.pending) == 1


def test_telegram_down_protections_still_sell():
    rows = [(100, 101, 99, 100, 1), (100, 102, 98, 101, 1), (100, 101, 90, 92, 1)]
    bot, fake, _ = make(rows, risk=None, risk_stop_loss_pct=3.0)
    bot.cycle(0)
    bot.engine.approve(_pending_id(bot))
    fake.fail = ConnectionError("down")
    bot.cycle(1)
    out = bot.cycle(2)
    assert out["order"]["side"] == "SELL"


def test_approval_without_telegram_configured_never_orders(caplog):
    bot, fake, _ = make(telegram=False)
    with caplog.at_level(logging.ERROR):
        signal = bot.cycle(0)
    assert bot.broker.orders == [] and "Telegram is not configured" in signal["skipped"]
    assert "Telegram is not configured" in caplog.text


# ------------------------------------------------------------------ notifications (part 31)
def test_cycle_error_and_data_trust_are_notified_once():
    bot, fake, _ = make(mode="auto")
    boom = {"on": True}
    real = bot.fetcher.get_ohlcv_with_info

    def failing(*a):
        if boom["on"]:
            raise RuntimeError("source down")
        return real(*a)

    bot.fetcher.get_ohlcv_with_info = failing
    for _ in range(3):
        with pytest.raises(RuntimeError):
            bot.engine.run_cycle()
    assert [t for t in fake.texts() if "Trading cycle error" in t] == ["Trading cycle error: RuntimeError: source down"]
    boom["on"] = False
    bot.cycle(0)
    # unreliable data: the data guard suspends the orders
    bot.engine._notify_data_trust("old data")
    bot.engine._notify_data_trust("old data")
    bot.engine._notify_data_trust(None)
    texts = fake.texts()
    assert sum("Unreliable data" in t for t in texts) == 1 and sum("reliable again" in t for t in texts) == 1


# ------------------------------------------------------------------ g) restart with a waiting order
def test_restart_with_a_pending_order_expires_it_without_sending(tmp_path, monkeypatch):
    db = tmp_path / "s.db"
    a, fa = _engine(db, monkeypatch, signals=[1], bot_mode="approval", approval_ttl_minutes=10)
    fake = FakeTelegram()
    a.notify = TelegramBot(TelegramClient(TOKEN, transport=fake), CHAT, a).notify
    _cycles(a, fa, 1)
    assert len(a.approvals.pending) == 1 and a.broker.orders == []
    a.state_store.close()
    b, fb = _engine(db, monkeypatch, k=fa.k + 3, signals=[1], bot_mode="approval", approval_ttl_minutes=10)
    assert len(b.approvals.pending) == 1                    # resumed from the archive, still to be judged
    fake2 = FakeTelegram()
    b.notify = TelegramBot(TelegramClient(TOKEN, transport=fake2), CHAT, b).notify
    b.run_cycle()
    assert b.approvals.pending == {} and b.broker.orders == []
    assert any("Expired" in t for t in fake2.texts())
    assert b.approve("deadbeef") == "expired"


def test_restart_before_expiry_keeps_the_order_approvable(tmp_path, monkeypatch):
    db = tmp_path / "s.db"
    a, fa = _engine(db, monkeypatch, signals=[1], bot_mode="approval", approval_ttl_minutes=60)
    a.notify = lambda text, buttons=None: True
    _cycles(a, fa, 1)
    pid = next(iter(a.approvals.pending))
    a.state_store.close()
    b, fb = _engine(db, monkeypatch, k=60, signals=[1], bot_mode="approval", approval_ttl_minutes=60)
    b.notify = lambda text, buttons=None: True
    assert b.approvals.pending[pid].status == "pending_approval" and b.broker.orders == []
    assert b.approve(pid).startswith("executed") and len(b.broker.orders) == 1


# ------------------------------------------------------------------ j) the token never leaks
def test_token_never_in_logs_status_or_state(caplog, tmp_path):
    bot, fake, tbot = make(ROUND, telegram_bot_token=TOKEN, telegram_chat_id=CHAT)
    with caplog.at_level(logging.DEBUG):
        bot.cycle(0)
        fake.fail = TelegramError(f"error with {TOKEN}", 500)
        bot.engine.approve(_pending_id(bot))
        bot.engine.notify("x")
        fake.fail = None
        bot.engine.approve("zzzz")
    blob = json.dumps(bot.engine.status(), default=str) + json.dumps(bot.engine.approval_status(), default=str)
    blob += json.dumps(bot.engine.approvals.to_state()) + json.dumps(tbot.status()) + caplog.text + bot.engine.approval_text()
    assert TOKEN not in blob and CHAT not in blob
