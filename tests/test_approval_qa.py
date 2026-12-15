# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Approval, edge cases: races, restart, token in exceptions, robust reading loop, strategy stop."""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading

import pytest

import core.engine as engine_mod
from core.approval import parse_approvals
from core.telegram_bot import TelegramBot, TelegramClient, TelegramError, make_urllib_transport
from tests.fake_telegram import CHAT, TOKEN, FakeTelegram
from tests.test_approval_engine import ROUND, UP, _held, _id, _pending_id, _shift, make
from tests.test_bot_exits import _params
from tests.test_state_db import _cycles, _engine


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ races
def test_proceed_waits_for_a_running_cycle_then_puts_the_order_back_and_a_later_tap_works(monkeypatch):
    bot, fake, _ = make()
    bot.cycle(0)
    pid = _pending_id(bot)
    monkeypatch.setattr(engine_mod, "APPROVE_LOCK_TIMEOUT", 0.05)
    bot.engine._cycle_lock.acquire()
    try:
        assert bot.engine.approve(pid) == engine_mod.CYCLE_BUSY_TEXT
    finally:
        bot.engine._cycle_lock.release()
    assert bot.broker.orders == [] and bot.engine.approvals.pending[pid].status == "pending_approval"
    assert bot.engine.approve(pid).startswith("executed") and len(bot.broker.orders) == 1


def test_double_proceed_while_a_cycle_runs_makes_one_order(monkeypatch):
    bot, fake, _ = make()
    bot.cycle(0)
    pid = _pending_id(bot)
    out, stop = [], threading.Event()

    def cycles():
        while not stop.is_set():
            try:
                bot.engine.run_cycle()
            except Exception:                                      # CycleBusy
                pass

    t = threading.Thread(target=cycles)
    t.start()
    taps = [threading.Thread(target=lambda: out.append(bot.engine.approve(pid))) for _ in range(6)]
    for x in taps:
        x.start()
    for x in taps:
        x.join()
    stop.set()
    t.join()
    assert len(bot.broker.orders) == 1 and bot.broker.get_position("X") > 0
    assert sum(a.startswith("executed") for a in out) == 1


def test_refused_proceed_leaves_no_pending_and_never_a_sending_order():
    bot, fake, _ = make()
    bot.cycle(0)
    pid = _pending_id(bot)
    bot.engine.kill_switch = True
    bot.engine.approve(pid)
    assert bot.engine.approvals.pending == {}
    assert all(p.status != "sending" for p in bot.engine.approvals.history)


# ------------------------------------------------------------------ restart and archive
def test_restart_with_a_sending_order_already_filled_never_orders_twice(tmp_path, monkeypatch):
    db = tmp_path / "s.db"
    a, fa = _engine(db, monkeypatch, signals=[1], bot_mode="approval", approval_ttl_minutes=60)
    a.notify = lambda text, buttons=None: True
    _cycles(a, fa, 1)
    pid = next(iter(a.approvals.pending))
    item = a.approvals.pending[pid]
    # simulates a shutdown right after sending: order executed but the waiting order still «sending» in the archive
    a.approvals.claim(pid, item.created_at)
    assert item.status == "sending"
    a.executor.send(engine_mod.OrderIntent(item.symbol, "BUY", item.quantity, item.bar_price, "signal"),
                    client_id=item.client_id, since=engine_mod._now())
    a._save_controls()
    a.state_store.close()
    b, fb = _engine(db, monkeypatch, k=60, signals=[1], bot_mode="approval", approval_ttl_minutes=60)
    b.notify = lambda text, buttons=None: True
    assert b.approvals.pending[pid].status == "pending_approval" and len(b.broker.orders) == 1
    assert "already open" in b.approve(pid)
    assert len(b.broker.orders) == 1


def test_restart_keeps_declined_and_does_not_duplicate_the_pending_message(tmp_path, monkeypatch):
    db = tmp_path / "s.db"
    a, fa = _engine(db, monkeypatch, signals=[1], bot_mode="approval", approval_ttl_minutes=60)
    fake = FakeTelegram()
    a.notify = TelegramBot(TelegramClient(TOKEN, transport=fake), CHAT, a).notify
    _cycles(a, fa, 1)
    pid = next(iter(a.approvals.pending))
    a.state_store.close()
    b, fb = _engine(db, monkeypatch, k=60, signals=[1], bot_mode="approval", approval_ttl_minutes=60)
    fake2 = FakeTelegram()
    b.notify = TelegramBot(TelegramClient(TOKEN, transport=fake2), CHAT, b).notify
    _cycles(b, fb, 1)                                       # same signal: the waiting order is already there, no duplicates
    assert list(b.approvals.pending) == [pid] and fake2.sent == []
    assert b.decline(pid) == "canceled"
    b.state_store.close()
    c, fc = _engine(db, monkeypatch, k=60, signals=[1], bot_mode="approval", approval_ttl_minutes=60)
    fake3 = FakeTelegram()
    c.notify = TelegramBot(TelegramClient(TOKEN, transport=fake3), CHAT, c).notify
    assert c.approvals.declined and set(c.approvals.declined.values()) == {"BUY"}
    _cycles(c, fc, 1)
    assert c.approvals.pending == {} and fake3.sent == [] and c.broker.orders == []


@pytest.mark.parametrize("raw", ["{not json", "[1, 2]", '"text"', "5", "null"])
def test_garbled_approvals_column_never_stops_the_engine(tmp_path, monkeypatch, raw):
    db = tmp_path / "s.db"
    a, fa = _engine(db, monkeypatch, signals=[1], bot_mode="approval")
    a.notify = lambda text, buttons=None: True
    _cycles(a, fa, 1)
    a.state_store.close()
    con = sqlite3.connect(db)
    con.execute("UPDATE snapshots SET approvals = ?", (raw,))
    con.commit()
    con.close()
    b, fb = _engine(db, monkeypatch, k=fa.k, signals=[1], bot_mode="approval")
    assert b.state_store.suspended is None and b.approvals.pending == {}


def test_parse_approvals_discards_a_pending_wait_with_negative_or_nan_quantity():
    item = {"id": "a", "client_id": "c", "symbol": "X", "side": "BUY", "quantity": float("nan"), "bar_price": 1.0,
            "bar": "b", "reason": "signal", "created_at": "2020-01-01T00:00:00",
            "expires_at": "2020-01-01T00:10:00", "status": "pending_approval"}
    assert parse_approvals({"pending": [item, {**item, "quantity": -1}, {**item, "quantity": "3"}]})["pending"] == []


# ------------------------------------------------------------------ token and reading loop
def test_token_with_a_space_never_appears_in_errors_or_logs(caplog):
    token = "12 3:SECRET-TOKEN-ABC"
    client = TelegramClient(token, transport=make_urllib_transport(token, "http://127.0.0.1:9"))
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(TelegramError) as info:
            client.send_message("1", "x")
        TelegramBot(client, "1", object()).notify("x")
    assert "SECRET" not in str(info.value) + str(client.last_error) + caplog.text
    assert "SECRET" not in repr(info.value.__cause__) + repr(info.value.__context__)


def test_polling_survives_an_error_in_expire_approvals():
    bot, fake, tbot = make()

    def boom():
        raise RuntimeError("archive")

    bot.engine.expire_approvals = boom
    fake.tap(f"no:{'zz'}")
    try:
        run(tbot.poll_once())
    except Exception:
        pytest.fail("poll_once must not bring down the reading loop")


@pytest.mark.parametrize("result", [5, "x", {"a": 1}, [None, 3, "t"]])
def test_polling_survives_a_malformed_getupdates_result(result):
    bot, fake, tbot = make()
    tbot.client._transport = lambda m, p: {"ok": True, "result": result}
    try:
        run(tbot.poll_once())
    except Exception:
        pytest.fail("poll_once must not bring down the reading loop")


def test_loop_keeps_running_after_an_unexpected_error():
    bot, fake, tbot = make()
    calls = []

    async def poll():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("unexpected")
        tbot._stopping = True
        return 0

    async def sleep(s):
        pass

    tbot.poll_once, tbot._sleep = poll, sleep
    try:
        run(tbot._loop())
    except Exception:
        pytest.fail("the loop stops at the first unexpected error and does not restart")
    assert len(calls) == 2


# ------------------------------------------------------------------ strategy stop
STOP_ROWS = [(100, 101, 99, 100, 1), (100, 102, 98, 101, 1), (100, 101, 90, 92, 1), (92, 93, 90, 91, 1),
             (91, 92, 89, 90, 1)]


def test_strategy_stop_expired_then_repropose_sells_once_and_exit_state_is_consistent():
    bot, fake, _ = _held(STOP_ROWS, params=_params(stop_loss_pct=5.0))
    bot.cycle(1)
    bot.cycle(2)
    (item,) = bot.engine.approvals.pending.values()
    assert item.reason == "stop_loss" and bot.engine.exits.trade is not None
    _shift(bot, minutes=11)
    bot.engine.expire_approvals()
    bot.cycle(3)                                            # no new proposal and exit state intact
    assert bot.engine.approvals.pending == {} and bot.engine.exits.trade is not None and not bot.engine.exits.stopped
    assert [o.side for o in bot.broker.orders] == ["BUY"]
    assert "new proposal" in bot.engine.repropose()
    (second,) = bot.engine.approvals.pending.values()
    assert second.reason == "stop_loss"
    assert bot.engine.approve(second.id).startswith("executed")
    assert [o.side for o in bot.broker.orders] == ["BUY", "SELL"] and bot.broker.get_position("X") == 0
    assert bot.engine.exits.stopped and bot.engine.exits.trade is None
    bot.cycle(4)
    assert len(bot.broker.orders) == 2 and bot.engine.approvals.pending == {}


def test_strategy_stop_declined_keeps_the_position_and_exit_state():
    bot, fake, _ = _held(STOP_ROWS, params=_params(stop_loss_pct=5.0))
    bot.cycle(1)
    bot.cycle(2)
    bot.engine.decline(_pending_id(bot))
    before = json.dumps(bot.engine.exits.to_state(), sort_keys=True, default=str)
    bot.cycle(3)
    assert json.dumps(bot.engine.exits.to_state(), sort_keys=True, default=str) == before
    assert bot.broker.get_position("X") > 0 and bot.engine.approvals.pending == {}


def test_strategy_stop_with_telegram_down_does_not_sell_and_keeps_trying():
    bot, fake, _ = _held(STOP_ROWS, params=_params(stop_loss_pct=5.0))
    bot.cycle(1)
    fake.fail = TelegramError("down", 500)
    out = bot.cycle(2)
    assert out["order"] is None and bot.broker.get_position("X") > 0 and bot.engine.exits.trade is not None
    fake.fail = None
    bot.cycle(3)
    (item,) = bot.engine.approvals.pending.values()
    assert item.side == "SELL" and item.reason == "stop_loss"


def test_refused_proceed_is_reproposed_at_the_next_cycle_with_the_same_name_only_once_open():
    bot, fake, _ = make()
    bot.cycle(0)
    first = next(iter(bot.engine.approvals.pending.values()))
    bot.broker.cash = 1.0
    assert "budget" in bot.engine.approve(first.id)
    assert bot.engine.approvals.pending == {}
    bot.cycle(0)
    assert len(bot.engine.approvals.pending) <= 1 and bot.broker.orders == []


# ------------------------------------------------------------------ archive and thread
def test_tap_from_another_thread_while_cycles_run_writes_the_archive_without_errors(tmp_path, monkeypatch):
    db = tmp_path / "s.db"
    eng, fk = _engine(db, monkeypatch, k=60, signals=[1], bot_mode="approval", approval_ttl_minutes=60)
    eng.notify = lambda text, buttons=None: True
    eng.run_cycle()
    pid = next(iter(eng.approvals.pending))
    out, errors = [], []

    def tap():
        try:
            out.append(eng.approve(pid))
        except Exception as exc:                                  # noqa: BLE001
            errors.append(exc)

    taps = [threading.Thread(target=tap) for _ in range(3)]
    for t in taps:
        t.start()
    for _ in range(3):
        try:
            eng.run_cycle()
        except engine_mod.CycleBusy:
            pass
    for t in taps:
        t.join()
    assert errors == [] and len(eng.broker.orders) == 1
    assert eng.state_store.suspended is None and eng.state_store.last_error is None
    eng.state_store.close()
    snap = _engine(db, monkeypatch, k=60, signals=[1], bot_mode="approval")[0]
    assert snap.approvals.pending == {} and len(snap.broker.orders) == 1


def test_repropose_client_id_stays_inside_the_stored_limit_with_a_long_symbol():
    from core.pipeline import make_client_id
    from strategy.quant_model import strategy_names
    for name in strategy_names():
        assert len(make_client_id("2024-01-01T00:00:00", "A" * 32, "SELL", f"{name}-rep235959123456")) <= 128
