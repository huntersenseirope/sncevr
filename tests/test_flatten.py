"""«Close all and stop» and kill_switch (no new BUY, even after a restart or the relay)."""
from __future__ import annotations

import json
import sqlite3

import pytest

from execution.broker import PaperBroker
from tests.test_bot_exits import Bot, _candles, _params
from tests.test_state_db import _cycles, _engine
from tools import bot_once

UP = [(100, 101, 99, 100, 1)] * 6


def _bot(rows=UP, **kw):
    return Bot(_candles(rows), _params(), **kw)


# ------------------------------------------------------------------
def test_kill_switch_blocks_buys_but_lets_sells_and_stops_pass():
    from core.engine import KILL_SWITCH_TEXT

    # only BUY blocked
    bot = _bot()
    bot.engine.kill_switch = True
    signal = bot.cycle(0)
    assert signal["order"] is None and signal["skipped"] == KILL_SWITCH_TEXT and bot.broker.orders == []
    # SELL from the signal: passes
    rows = [(100, 101, 99, 100, 1), (100, 101, 99, 100, 0), (100, 101, 99, 100, 0)]
    bot = Bot(_candles(rows), _params())
    bot.cycle(0)
    bot.engine.kill_switch = True
    assert bot.cycle(1)["action"] == "SELL"
    # strategy exit (stop loss) passes
    rows = [(100, 101, 99, 100, 1), (100, 102, 98, 101, 1), (100, 101, 90, 92, 1)]
    bot = Bot(_candles(rows), _params(stop_loss_pct=5.0))
    bot.cycle(0)
    bot.engine.kill_switch = True
    bot.cycle(1)
    out = bot.cycle(2)
    assert out["order"]["side"] == "SELL" and out["order"]["reason"] == "stop_loss"
    # protections' stop passes
    bot = Bot(_candles(rows), _params(), risk=None, risk_stop_loss_pct=3.0)
    bot.cycle(0)
    bot.engine.kill_switch = True
    bot.cycle(1)
    out = bot.cycle(2)
    assert out["order"] and out["order"]["side"] == "SELL"


# ------------------------------------------------------------------
def test_restart_from_the_archive_never_buys_with_kill_switch(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    a, fa = _engine(path, monkeypatch, signals=[0])
    a.kill_switch = True
    _cycles(a, fa, 1)
    a.state_store.close()
    con = sqlite3.connect(path)
    assert con.execute("SELECT kill_switch FROM snapshots").fetchone()[0] == 1
    con.close()
    b, fb = _engine(path, monkeypatch, signals=[1])
    assert b.kill_switch is True and b.controls_status()["kill_switch"] is True
    out = _cycles(b, fb, 2)
    assert all(s["order"] is None for s in out) and b.broker.orders == []


# ------------------------------------------------------------------
def _bot_once_env(monkeypatch):
    import core.engine as engine_mod

    for k, v in (("DATA_SOURCE", "mock"), ("SYMBOL", "BTC-USD"), ("DATA_INTERVAL", "1h"), ("DATA_PERIOD", "60d")):
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(engine_mod.MovingAverageCrossover, "latest_signal",
                        lambda self, data: {"timestamp": "t", "close": 1.0, "signal": 1, "action": "BUY"})


def test_bot_once_kill_switch_survives_between_runs(tmp_path, monkeypatch):
    _bot_once_env(monkeypatch)
    env = tmp_path / "state"
    (env).mkdir()
    (env / "status.json").write_text(json.dumps({"cycles": 1, "kill_switch": True}))
    for _ in range(2):
        assert bot_once.main(["--state-dir", str(env)]) == 0
        status = json.loads((env / "status.json").read_text())
        assert status["kill_switch"] is True and status["last_signal"]["order"] is None
        assert PaperBroker.from_state(json.loads((env / "broker.json").read_text())).orders == []
    status["kill_switch"] = "si"
    (env / "status.json").write_text(json.dumps(status))
    before = (env / "broker.json").read_bytes()
    assert bot_once.main(["--state-dir", str(env)]) == 1
    assert (env / "broker.json").read_bytes() == before
    assert "kill_switch" in json.loads((env / "status.json").read_text())["last_error"]


# ------------------------------------------------------------------
def test_kill_switch_off_leaves_the_bot_as_before(monkeypatch):
    from tests.test_risk import test_default_settings_keep_the_bot_identical

    assert _bot().engine.kill_switch is False
    assert _bot().engine.controls_status()["kill_switch"] is False
    test_default_settings_keep_the_bot_identical(monkeypatch)


# ------------------------------------------------------------------ API: flatten and resume
import asyncio
import logging

from fastapi.testclient import TestClient

import main

AUTH = {"X-API-Key": "test-key"}


def _post(client, path, key="k-1", **headers):
    h = {**AUTH, **headers}
    if key is not None:
        h["Idempotency-Key"] = key
    return client.post(path, headers=h)


@pytest.fixture
def held(tmp_path, monkeypatch):
    """Engine with archive and an open position (a BUY), connected to main.engine."""
    eng, fetcher = _engine(tmp_path / "state.db", monkeypatch, signals=[1])
    out = _cycles(eng, fetcher, 1)[0]
    assert out["action"] == "BUY"
    monkeypatch.setattr(main, "engine", eng)
    main._idempotency.clear()
    yield eng, fetcher, tmp_path / "state.db"
    main._idempotency.clear()


def _sells(eng):
    return [o for o in eng.broker.orders if o.side == "SELL"]


def test_flatten_sells_stops_and_saves_kill_switch(held, caplog):
    eng, fetcher, path = held
    qty = eng.broker.get_position("X")
    with TestClient(main.app) as client, caplog.at_level(logging.WARNING):
        assert client.post("/api/bot/start", headers=AUTH).json()["started"] is True
        r = _post(client, "/api/bot/flatten")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["stopped"] is True and body["running"] is False and body["kill_switch"] is True
        assert body["order"]["reason"] == "manual_flatten" and body["order"]["side"] == "SELL"
        assert body["order"]["quantity"] == qty and body["order"]["price"] == pytest.approx(eng.broker.last_prices["X"])
        assert "-sell-manual_flatten-" in body["order"]["client_id"]
        status = client.get("/api/status").json()
        assert status["kill_switch"] is True and status["running"] is False
        assert status["account"]["positions"].get("X", 0) == 0
    assert eng.broker.get_position("X") == 0 and len(_sells(eng)) == 1
    assert any("Close everything" in r.getMessage() for r in caplog.records)
    eng.state_store.close()
    con = sqlite3.connect(path)
    assert con.execute("SELECT kill_switch FROM snapshots").fetchone()[0] == 1
    assert json.loads(con.execute("SELECT raw FROM orders WHERE side = 'SELL'").fetchone()[0])["reason"] \
        == "manual_flatten"
    con.close()


def test_resume_allows_buys_again(held):
    eng, fetcher, path = held
    with TestClient(main.app) as client:
        assert _post(client, "/api/bot/flatten").status_code == 200
        r = client.post("/api/bot/resume", headers=AUTH)
        assert r.status_code == 200 and r.json()["kill_switch"] is False and r.json()["running"] is False
        assert client.get("/api/status").json()["kill_switch"] is False
    fetcher.k += 1
    out = eng.run_cycle()                     # new candle: the BUY becomes possible again
    assert out["action"] == "BUY" and eng.is_running is False
    eng.state_store.close()
    con = sqlite3.connect(path)
    assert con.execute("SELECT kill_switch FROM snapshots").fetchone()[0] == 0
    con.close()


def test_double_tap_with_the_same_key_sells_once(held):
    eng, _, _ = held
    with TestClient(main.app) as client:
        first, again = _post(client, "/api/bot/flatten", "tap-1"), _post(client, "/api/bot/flatten", "tap-1")
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert len(_sells(eng)) == 1


def test_double_tap_in_parallel_sells_once(held):
    import httpx

    eng, _, _ = held

    async def go():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            h = {**AUTH, "Idempotency-Key": "par-1"}
            return await asyncio.gather(*(c.post("/api/bot/flatten", headers=h) for _ in range(3)))

    results = asyncio.run(go())
    assert {r.status_code for r in results} == {200} and len({r.text for r in results}) == 1
    assert len(_sells(eng)) == 1


def test_second_flatten_without_the_same_key_does_not_sell_again(held):
    eng, _, _ = held
    with TestClient(main.app) as client:
        first = _post(client, "/api/bot/flatten", "a-1")
        second = _post(client, "/api/bot/flatten", "b-2")
        third = _post(client, "/api/bot/flatten", None)
    assert first.json()["order"] is not None
    for r in (second, third):
        assert r.status_code == 200 and r.json()["order"] is None and "no position" in r.json()["skipped"]
    assert len(_sells(eng)) == 1


def test_flatten_without_position_only_stops_and_sets_kill_switch(tmp_path, monkeypatch):
    eng, fetcher = _engine(tmp_path / "state.db", monkeypatch, signals=[0])
    _cycles(eng, fetcher, 1)
    monkeypatch.setattr(main, "engine", eng)
    main._idempotency.clear()
    rejected = eng.broker.rejected_count
    with TestClient(main.app) as client:
        client.post("/api/bot/start", headers=AUTH)
        r = _post(client, "/api/bot/flatten")
        assert r.status_code == 200 and r.json()["order"] is None and r.json()["stopped"] is True
        assert client.get("/api/status").json()["kill_switch"] is True
    assert eng.broker.orders == [] and eng.broker.rejected_count == rejected and eng.is_running is False
    eng.state_store.close()
    con = sqlite3.connect(tmp_path / "state.db")
    assert con.execute("SELECT kill_switch FROM snapshots").fetchone()[0] == 1
    con.close()


@pytest.mark.parametrize("path", ["/api/bot/flatten", "/api/bot/resume", "/api/bot/unblock?symbol=X"])
def test_flatten_and_resume_without_key_are_rejected(held, path):
    eng, _, _ = held
    with TestClient(main.app) as client:
        for headers in ({}, {"X-API-Key": "wrong"}):
            assert client.post(path, headers=headers).status_code == 401
    assert eng.kill_switch is False and eng.broker.get_position("X") > 0 and len(_sells(eng)) == 0


def test_flatten_on_the_reserve_with_the_vm_up_is_409(held, monkeypatch):
    from core.standby import StandbyOptions, StandbyRelay

    eng, _, _ = held
    fake = StandbyRelay("http://vm.invalid", eng,
                        StandbyOptions(check_seconds=3600, down_seconds=0, up_seconds=0, timeout_seconds=1),
                        probe=lambda u, t: True)
    monkeypatch.setattr(main, "relay", fake)
    with TestClient(main.app) as client:
        r = _post(client, "/api/bot/flatten")
        assert r.status_code == 409 and "VM" in r.json()["detail"]
    assert _sells(eng) == [] and eng.kill_switch is False


def test_flatten_while_a_cycle_holds_the_lock_waits_then_409(held, monkeypatch):
    eng, _, _ = held
    monkeypatch.setattr(main, "FLATTEN_LOCK_TIMEOUT", 0.2)
    assert eng._cycle_lock.acquire(blocking=False)
    try:
        with TestClient(main.app) as client:
            r = _post(client, "/api/bot/flatten")
            assert r.status_code == 409
            assert client.get("/api/status").json()["kill_switch"] is True
    finally:
        eng._cycle_lock.release()
    assert _sells(eng) == []


def test_flatten_on_an_uncertain_symbol_does_not_sell(held):
    eng, _, _ = held
    eng.executor.uncertain_symbols["X"] = {"client_id": "c", "side": "BUY", "since": "t"}
    with TestClient(main.app) as client:
        r = _post(client, "/api/bot/flatten")
    assert r.status_code == 200 and r.json()["order"] is None and "uncertain outcome" in r.json()["skipped"]
    assert r.json()["kill_switch"] is True and _sells(eng) == []


def test_bad_idempotency_key_is_422_like_run_once(held):
    eng, _, _ = held
    with TestClient(main.app) as client:
        assert _post(client, "/api/bot/flatten", "invalid!").status_code == 422
        assert _post(client, "/api/bot/run-once", "invalid!").status_code == 422
    assert eng.kill_switch is False and _sells(eng) == []


# ------------------------------------------------------------------ relay
import urllib.request

from core import standby as standby_mod
from core.standby import StandbyOptions, StandbyRelay

_OPTS = StandbyOptions(check_seconds=3600, down_seconds=0, up_seconds=0, timeout_seconds=1)


def _run_checks(relay, *oks):
    async def go():
        for _ in oks:
            await relay.check_once()
        await relay.engine.stop()

    asyncio.run(go())


def test_relay_take_keeps_kill_switch():
    bot = _bot()
    bot.engine.kill_switch = True
    relay = StandbyRelay("https://vm.example/health", bot.engine, _OPTS, probe=lambda u, t: False)
    _run_checks(relay, False)
    assert relay.standby.active and bot.engine.kill_switch is True
    signal = bot.cycle(0)
    assert signal["order"] is None and bot.broker.orders == []


def test_relay_copies_the_vm_kill_switch_at_take():
    bot = _bot()
    answers = iter([(True, None, {"kill_switch": True}), (False, "VM down")])
    relay = StandbyRelay("https://vm.example/health", bot.engine, _OPTS, probe=lambda u, t: next(answers))
    _run_checks(relay, True, False)
    assert relay.standby.active and bot.engine.kill_switch is True
    assert bot.cycle(0)["order"] is None


def test_relay_never_clears_a_kill_switch_from_the_vm():
    bot = _bot()
    bot.engine.kill_switch = True
    answers = iter([(True, None, {"kill_switch": False}), (False, "VM down")])
    relay = StandbyRelay("https://vm.example/health", bot.engine, _OPTS, probe=lambda u, t: next(answers))
    _run_checks(relay, True, False)
    assert bot.engine.kill_switch is True


def test_health_shows_the_kill_switch_and_the_standby_stays_as_before(monkeypatch):
    bot = _bot()
    monkeypatch.setattr(main, "engine", bot.engine)
    fake = StandbyRelay("https://vm.example/health", bot.engine, _OPTS, probe=lambda u, t: True)
    monkeypatch.setattr(main, "relay", fake)
    with TestClient(main.app) as client:
        assert client.get("/health").json()["kill_switch"] is False
        bot.engine.kill_switch = True
        h = client.get("/health").json()
        assert h["kill_switch"] is True and set(h["standby"]) == {"active", "primary_ok"}


@pytest.mark.parametrize("body,expected", [(b'{"status": "ok", "kill_switch": true}', True),
                                           (b'{"status": "ok", "kill_switch": false}', False),
                                           (b'{"status": "ok"}', None), (b"not json", None),
                                           (b'{"kill_switch": "si"}', None)])
def test_probe_reads_the_kill_switch_from_the_health_body(monkeypatch, body, expected):
    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            return body

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: Resp())
    assert standby_mod.http_check_flags("https://vm.example/health", 1) == (True, None, {"kill_switch": expected})


# ------------------------------------------------------------------ kill_switch: copy only at takeover
def _relay_with(bot, answers, **kw):
    seq = iter(answers)
    return StandbyRelay("https://vm.example/health", bot.engine, kw.get("opts", _OPTS), probe=lambda u, t: next(seq))


def test_relay_copies_the_last_vm_value_only_at_take():
    # VM True, then False (resumed), then down: at takeover Render's kill_switch stays False.
    bot = _bot()
    relay = _relay_with(bot, [(True, None, {"kill_switch": True}), (True, None, {"kill_switch": False}),
                              (False, "VM down")])
    _run_checks(relay, 1, 2, 3)
    assert relay.standby.active and bot.engine.kill_switch is False


def test_resume_on_the_reserve_is_not_undone_by_the_next_checks():
    bot = _bot()
    answers = [(True, None, {"kill_switch": True}), (False, "VM down"), (False, "VM down"), (False, "VM down")]
    relay = _relay_with(bot, answers)

    async def go():
        await relay.check_once()          # VM up with kill_switch
        await relay.check_once()          # VM down: take, copy
        assert bot.engine.kill_switch is True
        bot.engine.resume_buys()          # «Resume» on Render
        await relay.check_once()
        await relay.check_once()
        await bot.engine.stop()

    asyncio.run(go())
    assert bot.engine.kill_switch is False


# ------------------------------------------------------------------ client_id tied to the command
def test_second_flatten_after_resume_and_a_new_position_sells_again(held):
    eng, _, _ = held
    with TestClient(main.app) as client:
        first = _post(client, "/api/bot/flatten", "cmd-a")
        assert first.json()["order"] is not None
        assert client.post("/api/bot/resume", headers=AUTH).status_code == 200
        eng.broker.place_order("X", "BUY", 1.0, eng.broker.last_prices["X"])     # new position, same candle
        second = _post(client, "/api/bot/flatten", "cmd-b")
        third = _post(client, "/api/bot/flatten", None)                          # without a key: command id
    assert second.json()["order"] is not None and second.json()["skipped"] is None
    assert third.json()["order"] is None and "no position" in third.json()["skipped"]
    assert len(_sells(eng)) == 2
    assert first.json()["order"]["client_id"] != second.json()["order"]["client_id"]
    assert "-sell-manual_flatten-cmd-a" in first.json()["order"]["client_id"]


# ------------------------------------------------------------------ backup server while the VM is up
def test_resume_and_unblock_on_the_reserve_with_the_vm_up_are_409(held, monkeypatch):
    from core.standby import StandbyOptions, StandbyRelay

    eng, _, _ = held
    eng.kill_switch = True
    eng.executor.uncertain_symbols["X"] = {"client_id": "c", "side": "BUY", "since": "t"}
    fake = StandbyRelay("http://vm.invalid", eng,
                        StandbyOptions(check_seconds=3600, down_seconds=0, up_seconds=0, timeout_seconds=1),
                        probe=lambda u, t: True)
    monkeypatch.setattr(main, "relay", fake)
    with TestClient(main.app) as client:
        for path in ("/api/bot/resume", "/api/bot/unblock?symbol=X"):
            r = client.post(path, headers=AUTH)
            assert r.status_code == 409 and "VM" in r.json()["detail"], path
    assert eng.kill_switch is True and "X" in eng.executor.uncertain_symbols


def test_flatten_error_response_is_generic_and_the_details_go_to_the_log(held, monkeypatch, caplog):
    eng, _, _ = held

    def boom(*a, **k):
        raise RuntimeError("secret path /srv/qts/state.db")

    monkeypatch.setattr(eng, "flatten", boom)
    with TestClient(main.app) as client, caplog.at_level(logging.ERROR):
        r = _post(client, "/api/bot/flatten")
    assert r.status_code == 502 and "secret path" not in r.text and "/srv" not in r.text
    assert "kill_switch" in r.json()["detail"]
    assert "secret path" in caplog.text
