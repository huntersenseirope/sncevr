# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""client_id and uncertain symbols in the engine, in the API, in the saved state and in the relay."""
from __future__ import annotations

import json
import logging
import threading

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main
from core.engine import TradingEngine
from execution.broker import Order, PaperBroker
from tests.test_bot_exits import Bot, _candles, _params

AUTH = {"X-API-Key": "test-key"}
UP = [(100, 101, 99, 100, 1)] * 6          # signal 1 on every daily candle
CID0 = "20240101-0000-X-buy-fixed_signal"


class OpenPaper(PaperBroker):
    """Broker that accepts the order but does not execute it (position and cash fixed): used to test find_order."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.sent: list[Order] = []

    def place_order(self, symbol, side, quantity, price, *, timestamp=None, client_id=None):
        order = Order(symbol, side, quantity, price, status="new", client_id=client_id)
        self.sent.append(order)
        return order

    def find_order(self, client_id):
        return next((o for o in self.sent if o.client_id == client_id), None)


def _bot(rows=UP, broker=None, **kw):
    return Bot(_candles(rows), _params(), broker=broker, **kw)


# ------------------------------------------------------------------ 15-16
def test_bot_client_id_is_the_closed_signal_candle_not_the_cycle_time():
    bot = _bot()
    signal = bot.cycle(0, late=pd.Timedelta(days=1, minutes=3))        # cycle 3 minutes after the close
    assert signal["order"]["client_id"] == CID0
    signal = bot.cycle(3)
    assert signal["timestamp"].startswith("2024-01-04")


def test_same_signal_twice_in_the_same_candle_sends_one_order(caplog):
    broker = OpenPaper(initial_cash=10_000, fee_bps=0)
    bot = _bot(broker=broker)
    bot.cycle(0)
    with caplog.at_level(logging.INFO):
        second = bot.cycle(0)
    assert len(broker.sent) == 1
    assert second["skipped"] == f"order already sent: {CID0}" and second["order"] is None


# ------------------------------------------------------------------ 17
def test_two_engines_on_the_same_state_send_one_order():
    broker = OpenPaper(initial_cash=10_000, fee_bps=0)
    a, b = _bot(broker=broker), _bot(broker=broker)
    a.cycle(0)
    second = b.cycle(0)
    assert len(broker.sent) == 1 and second["skipped"] == f"order already sent: {CID0}"


def test_two_engines_in_two_threads_on_one_paper_broker_send_one_order():
    broker = PaperBroker(initial_cash=10_000, fee_bps=0)
    bots = [_bot(broker=broker), _bot(broker=broker)]
    barrier = threading.Barrier(2)
    out = []

    def go(bot):
        barrier.wait()
        out.append(bot.cycle(0))

    threads = [threading.Thread(target=go, args=(b,)) for b in bots]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(broker.orders) == 1
    assert sorted(bool(s["order"]) for s in out) == [False, True]


# ------------------------------------------------------------------ 18-19
def test_unknown_with_the_order_present_updates_the_position():
    broker = PaperBroker(initial_cash=10_000, fee_bps=0)
    broker.simulate_unknown_next(executed=True)
    bot = _bot(broker=broker)
    signal = bot.cycle(0)
    assert len(broker.orders) == 1 and broker.get_position("X") > 0
    assert signal["action"] == "BUY" and signal["order"]["client_id"] == CID0
    assert bot.engine.executor.uncertain_symbols == {}
    # with the strategy's stops on the trade appears open
    broker2 = PaperBroker(initial_cash=10_000, fee_bps=0)
    broker2.simulate_unknown_next(executed=True)
    bot2 = Bot(_candles(UP), _params(stop_loss_pct=5.0), broker=broker2)
    bot2.cycle(0)
    assert bot2.engine.exits.trade is not None


@pytest.fixture
def blocked_bot(monkeypatch, caplog):
    broker = PaperBroker(initial_cash=10_000, fee_bps=0)
    broker.simulate_unknown_next(executed=False)
    bot = _bot(broker=broker)
    monkeypatch.setattr(main, "engine", bot.engine)
    with caplog.at_level(logging.INFO):
        bot.first = bot.cycle(0)
    return bot


def test_unknown_without_the_order_blocks_and_warns(blocked_bot, caplog):
    bot = blocked_bot
    assert bot.broker.orders == [] and bot.first["order"] is None and bot.first["skipped"]
    assert any(r.levelno == logging.ERROR and CID0 in r.getMessage() for r in caplog.get_records("setup"))
    with TestClient(main.app) as client:
        status = client.get("/api/status").json()
    [entry] = status["uncertain_symbols"]
    assert entry["symbol"] == "X" and entry["client_id"] == CID0 and entry["side"] == "BUY" and entry["since"]
    later = bot.cycle(1)
    assert later["order"] is None and "blocked" in later["skipped"] and later["orders_blocked"] is None
    assert bot.broker.orders == []
    # the sell is blocked too
    bot.broker.positions["X"], bot.broker.cash = 1.0, 9_900.0
    bot.broker.orders.append(Order("X", "BUY", 1.0, 100.0, client_id="x"))
    bot.broker.last_prices["X"] = 100.0
    bot.data["sig"] = 0
    sold = bot.cycle(2)
    assert sold["order"] is None and "blocked" in sold["skipped"]


# ------------------------------------------------------------------ 29-30
def test_status_has_the_new_fields_with_safe_defaults():
    bot = _bot()
    assert bot.engine.controls_status()["uncertain_symbols"] == []
    assert "uncertain_symbols" not in bot.engine.status()          # engine.status() does not change
    with TestClient(main.app) as client:
        status = client.get("/api/status").json()
    assert status["uncertain_symbols"] == []


def test_event_backtest_and_static_site_orders_have_no_client_id():
    from web import static_api

    q = {"symbol": "SPY", "short_window": "10", "long_window": "30", "period": "2y", "engine": "events"}
    with TestClient(main.app) as client:
        api = client.get("/api/backtest", params=q).json()
    mine = static_api.backtest(q, None)
    assert mine == api and api["trades"]
    assert "client_id" not in json.dumps(api) and "client_id" not in json.dumps(mine)


# ------------------------------------------------------------------ 23-28: saved state
import sqlite3
from pathlib import Path

from tests.test_state_db import _cycles, _engine
from tools import bot_once


def _snapshot_columns(path):
    con = sqlite3.connect(path)
    try:
        return {r[1] for r in con.execute("PRAGMA table_info(snapshots)")}
    finally:
        con.close()


def test_restart_from_the_archive_keeps_the_symbol_blocked(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    a, fa = _engine(path, monkeypatch, signals=[1])
    a.broker.simulate_unknown_next(executed=False)
    first = _cycles(a, fa, 1)[0]
    assert first["order"] is None and a.broker.orders == []
    a.state_store.close()
    con = sqlite3.connect(path)
    raw = con.execute("SELECT uncertain_symbols FROM snapshots").fetchone()[0]
    con.close()
    [entry] = json.loads(raw)
    assert entry["symbol"] == "X" and entry["client_id"].endswith("-X-buy-moving_average_crossover")
    b, fb = _engine(path, monkeypatch, signals=[1])
    assert [e["symbol"] for e in b.controls_status()["uncertain_symbols"]] == ["X"]
    second = _cycles(b, fb, 1)[0]
    assert second["order"] is None and "blocked" in second["skipped"] and b.broker.orders == []


def test_record_controls_saves_outside_a_cycle(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    eng, fetcher = _engine(path, monkeypatch, signals=[0])
    _cycles(eng, fetcher, 1)
    eng.executor.uncertain_symbols["X"] = {"client_id": "c", "side": "BUY", "since": "t"}
    assert eng._save_controls() is True
    eng.state_store.close()
    again, _ = _engine(path, monkeypatch, signals=[0])
    assert again.executor.uncertain_symbols == {"X": {"client_id": "c", "side": "BUY", "since": "t"}}


def test_bot_once_keeps_the_symbol_blocked_between_runs(tmp_path, monkeypatch):
    for k, v in (("DATA_SOURCE", "mock"), ("SYMBOL", "BTC-USD"), ("DATA_INTERVAL", "1h"), ("DATA_PERIOD", "60d")):
        monkeypatch.setenv(k, v)
    env = tmp_path / "state"
    import core.engine as engine_mod

    monkeypatch.setattr(engine_mod.MovingAverageCrossover, "latest_signal",
                        lambda self, data: {"timestamp": "t", "close": 1.0, "signal": 1, "action": "BUY"})
    original = PaperBroker.place_order

    def unknown(self, *a, **k):
        self.simulate_unknown_next(executed=False)
        return original(self, *a, **k)

    with monkeypatch.context() as m:
        m.setattr(PaperBroker, "place_order", unknown)
        assert bot_once.main(["--state-dir", str(env)]) == 0
    status = json.loads((env / "status.json").read_text())
    assert [e["symbol"] for e in status["uncertain_symbols"]] == ["BTC-USD"]
    assert status["last_signal"]["order"] is None
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = json.loads((env / "status.json").read_text())
    assert status["last_signal"]["order"] is None and "blocked" in status["last_signal"]["skipped"]
    assert [e["symbol"] for e in status["uncertain_symbols"]] == ["BTC-USD"]
    assert PaperBroker.from_state(json.loads((env / "broker.json").read_text())).orders == []


@pytest.mark.parametrize("bad", ["x", {"BTC-USD": 1}, [1], [{"symbol": "", "client_id": "c", "side": "BUY"}],
                                 [{"symbol": "X", "client_id": 5, "side": "BUY"}]])
def test_bad_uncertain_symbols_in_status_json_stops_the_run_safely(tmp_path, monkeypatch, bad):
    for k, v in (("DATA_SOURCE", "mock"), ("SYMBOL", "BTC-USD"), ("DATA_INTERVAL", "1h"), ("DATA_PERIOD", "60d")):
        monkeypatch.setenv(k, v)
    env = tmp_path / "state"
    assert bot_once.main(["--state-dir", str(env)]) == 0
    before = (env / "broker.json").read_bytes()
    status = json.loads((env / "status.json").read_text())
    (env / "status.json").write_text(json.dumps({**status, "uncertain_symbols": bad}))
    assert bot_once.main(["--state-dir", str(env)]) == 1
    assert (env / "broker.json").read_bytes() == before
    assert "uncertain_symbols" in json.loads((env / "status.json").read_text())["last_error"]


def test_relay_take_and_release_keep_the_symbol_blocked():
    # Takeover and release of the relay stop and restart the same engine: the block is in the Executor.
    import asyncio

    bot = _bot()
    bot.engine.executor.uncertain_symbols["X"] = {"client_id": "c", "side": "BUY", "since": "t"}

    async def go():
        await bot.engine.start()
        await bot.engine.stop()
        await bot.engine.start()
        await bot.engine.stop()

    asyncio.run(go())
    assert "X" in bot.engine.executor.uncertain_symbols
    signal = bot.cycle(0)
    assert signal["order"] is None and "blocked" in signal["skipped"]


def test_client_id_is_archived_with_the_order(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    eng, fetcher = _engine(path, monkeypatch, signals=[1])
    _cycles(eng, fetcher, 1)
    [order] = eng.broker.orders
    eng.state_store.close()
    con = sqlite3.connect(path)
    raw = json.loads(con.execute("SELECT raw FROM orders").fetchone()[0])
    con.close()
    assert raw["client_id"] == order.client_id
    again, _ = _engine(path, monkeypatch, signals=[1])
    assert again.broker.find_order(order.client_id) is not None


def test_old_archive_gets_the_new_columns(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    eng, fetcher = _engine(path, monkeypatch, signals=[1])
    _cycles(eng, fetcher, 1)
    eng.state_store.close()
    con = sqlite3.connect(path)
    con.execute("ALTER TABLE snapshots DROP COLUMN kill_switch")
    con.execute("ALTER TABLE snapshots DROP COLUMN uncertain_symbols")
    con.commit()
    con.close()
    assert not {"kill_switch", "uncertain_symbols"} & _snapshot_columns(path)
    again, _ = _engine(path, monkeypatch, signals=[1])
    assert {"kill_switch", "uncertain_symbols"} <= _snapshot_columns(path)
    assert again.cycles == 1 and again.broker.orders and again.controls_status()["uncertain_symbols"] == []
    again.state_store.close()
    con = sqlite3.connect(path)
    assert con.execute("SELECT kill_switch FROM snapshots").fetchone()[0] == 0
    con.close()


# ------------------------------------------------------------------ 20-22: POST /api/bot/unblock
def test_unblock_then_new_orders_are_possible(blocked_bot, caplog):
    bot = blocked_bot
    with TestClient(main.app) as client, caplog.at_level(logging.WARNING):
        r = client.post("/api/bot/unblock", params={"symbol": "X"}, headers=AUTH)
        assert r.status_code == 200, r.text
        assert r.json()["symbol"] == "X" and r.json()["uncertain_symbols"] == []
        assert client.get("/api/status").json()["uncertain_symbols"] == []
    assert any(r.levelno == logging.WARNING and "unblocked" in r.getMessage() for r in caplog.records)
    signal = bot.cycle(1)          # new candle: the BUY goes out
    assert signal["action"] == "BUY" and bot.broker.get_position("X") > 0


def test_unblock_validates_the_symbol(blocked_bot):
    with TestClient(main.app) as client:
        assert client.post("/api/bot/unblock", params={"symbol": "OTHER"}, headers=AUTH).status_code == 404
        for bad in ("", "x" * 33, "a b", "a/b", "<script>"):
            assert client.post("/api/bot/unblock", params={"symbol": bad}, headers=AUTH).status_code == 422, bad
        assert client.post("/api/bot/unblock", headers=AUTH).status_code == 422
        assert [e["symbol"] for e in client.get("/api/status").json()["uncertain_symbols"]] == ["X"]


def test_unblock_without_key_is_rejected_like_the_other_commands(blocked_bot):
    with TestClient(main.app) as client:
        stop = client.post("/api/bot/stop")
        assert stop.status_code == 401
        for headers in ({}, {"X-API-Key": "wrong"}):
            r = client.post("/api/bot/unblock", params={"symbol": "X"}, headers=headers)
            assert r.status_code == 401 and r.json() == stop.json()
        assert [e["symbol"] for e in client.get("/api/status").json()["uncertain_symbols"]] == ["X"]


def test_two_engines_loading_the_same_archive_send_one_order(tmp_path, monkeypatch):
    """
    Two TradingEngines on the same saved state (SQLite archive) and the same signal: a single order.
    Note: here it is NOT the client_id that protects but the archive's lock (`flock`): the second engine has
    the archive suspended and its orders are suspended. The client_id protects instead two engines that see the
    same broker (test above) or the same candle redone after a crash. Two separate copies of status.json and
    broker.json are not «the same state»: each would have its own account.
    """
    path = tmp_path / "state.db"
    a, fa = _engine(path, monkeypatch, signals=[1])
    b, fb = _engine(path, monkeypatch, signals=[1])          # same file, while A keeps it open
    assert b.store_block is not None and a.store_block is None
    out_a, out_b = _cycles(a, fa, 1)[0], _cycles(b, fb, 1)[0]
    assert out_a["order"] is not None and out_b["order"] is None and out_b["orders_blocked"]
    assert len(a.broker.orders) == 1 and b.broker.orders == []
