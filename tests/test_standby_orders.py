# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
Relay without double orders.

On the backup server (Render) the bot must never send orders while the VM answers:

* /api/bot/run-once answers 409 with the VM up, before looking at the Idempotency-Key, without a cycle;
* `TradingEngine.order_gate` (on the backup `StandbyRelay.gate`) is checked right before every order
  (BUY, SELL, `risk_stop_loss`): VM up → no order and `signal["skipped"]`, never `orders_blocked`;
* /api/bot/stop during the failover: manual stop respected by the relay until start arrives;
* the VM's address never appears in responses and logs.
"""

from __future__ import annotations

import asyncio
import io
import logging
import socket
import urllib.error
import urllib.request
from dataclasses import replace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from config import Settings
from core import standby
from core.engine import TradingEngine
from core.standby import GATE_SKIP, StandbyOptions, StandbyRelay
from strategy.quant_model import StrategyParams
from tests.conftest import FixedSignal
from utils.data_fetcher import DataInfo, generate_mock_ohlcv

HOST = "vm-secret-host.example"
URL = f"https://{HOST}/health"
KEY = {"X-API-Key": "test-key"}


# ------------------------------------------------------------------ engine with the gate
class _Reveal:
    """Fixed data with one more candle at every cycle; the last is forming."""

    last_source_used = "mock"

    def __init__(self, full, k):
        self.full, self.k = full, k

    def pin(self, *a):
        pass

    def now(self):
        return self.full.index[self.k - 1] + pd.Timedelta(minutes=30)

    def get_ohlcv_with_info(self, symbol, period, interval):
        df = self.full.iloc[: self.k].copy()
        self.k += 1
        fetched = (self.now() - pd.Timestamp(0)).total_seconds()
        return df, DataInfo(symbol=symbol, interval=interval, requested_source="mock", source="mock",
                            rows=len(df), last_bar=df.index[-1].isoformat(), fetched_at=fetched)


def _engine(signals, **cfg_changes):
    """Engine with FixedSignal: `signals` is the signal of every candle (the `sig` column)."""
    full = generate_mock_ohlcv("X", "60d", "1h").iloc[: len(signals)].copy()
    full["sig"] = signals
    cfg = replace(Settings(), symbol="X", data_interval="1h", data_period="60d", broker="paper",
                  state_db_path="", **cfg_changes)
    fetcher = _Reveal(full, 4)
    strategy = FixedSignal(StrategyParams(short_window=1, long_window=2, fee_bps=cfg.fee_bps))
    return TradingEngine(cfg, strategy=strategy, fetcher=fetcher, clock=lambda: fetcher.now()), fetcher


def _relay(probe):
    return StandbyRelay(URL, object(), StandbyOptions(), probe=probe)


def test_vm_up_no_buy_and_skipped_written():
    eng, _ = _engine([1] * 10)
    relay = _relay(lambda u, t: True)
    eng.order_gate = relay.gate
    sig = eng.run_cycle()
    assert sig["signal"] == 1 and sig["action"] == "HOLD" and sig["order"] is None
    assert sig["skipped"] == GATE_SKIP and sig["orders_blocked"] is None
    assert eng.broker.orders == [] and eng.broker.get_position("X") == 0
    assert relay.status()["gate_skips"] == 1


def test_vm_down_buy_sent():
    eng, _ = _engine([1] * 10)
    eng.order_gate = _relay(lambda u, t: False).gate
    sig = eng.run_cycle()
    assert sig["action"] == "BUY" and sig["skipped"] is None and eng.broker.get_position("X") > 0


def test_probe_that_raises_counts_as_vm_down():
    def probe(url, timeout):
        raise OSError(f"connect to {HOST} failed")

    eng, _ = _engine([1] * 10)
    relay = _relay(probe)
    eng.order_gate = relay.gate
    assert eng.run_cycle()["action"] == "BUY"
    assert relay.status()["gate_skips"] == 0


def test_vm_up_blocks_the_sell_too():
    eng, _ = _engine([1, 1, 1, 1, 0, 0, 0, 0, 0, 0])
    assert eng.run_cycle()["action"] == "BUY"           # Render's bot during the failover
    eng.order_gate = _relay(lambda u, t: True).gate      # the VM comes back before the RELEASE
    sig = eng.run_cycle()
    assert sig["signal"] == 0 and sig["action"] == "HOLD" and sig["skipped"] == GATE_SKIP
    assert sig["orders_blocked"] is None and eng.broker.get_position("X") > 0
    assert [o.side for o in eng.broker.orders] == ["BUY"]


def test_vm_up_blocks_the_protections_stop_too():
    eng, fetcher = _engine([1] * 12, risk_stop_loss_pct=0.0001)
    first = eng.run_cycle()
    assert first["action"] == "BUY"
    eng.order_gate = _relay(lambda u, t: True).gate
    # price down: the protections' stop would ask for a "risk_stop_loss" SELL
    fetcher.full.iloc[fetcher.k - 1:, fetcher.full.columns.get_loc("close")] = first["close"] * 0.5
    sig = eng.run_cycle()
    assert sig["action"] == "HOLD" and sig["skipped"] == GATE_SKIP and sig["orders_blocked"] is None
    assert [o.side for o in eng.broker.orders] == ["BUY"]
    # VM down again: the stop goes out
    eng.order_gate = _relay(lambda u, t: False).gate
    sig = eng.run_cycle()
    assert sig["action"] == "SELL" and sig["order"]["reason"] == "risk_stop_loss"


def test_gate_off_on_the_vm():
    eng, _ = _engine([1] * 10)
    assert eng.order_gate is None
    assert eng.run_cycle()["action"] == "BUY"


def test_gate_that_raises_does_not_stop_the_cycle():
    eng, _ = _engine([1] * 10)

    def broken():
        raise RuntimeError("bug")

    eng.order_gate = broken
    assert eng.run_cycle()["action"] == "BUY"


def test_gate_only_when_there_is_an_order():
    calls = []
    eng, _ = _engine([0] * 10)
    eng.order_gate = lambda: calls.append(1)
    eng.run_cycle()
    eng.run_cycle()
    assert calls == []          # no order due, no probe


# ------------------------------------------------------------------ API on the backup server
@pytest.fixture
def reserve(monkeypatch):
    """main with a fake relay: `state["ok"]` is the VM's response."""
    import main

    state = {"ok": True}
    fake = StandbyRelay(URL, main.engine,
                        StandbyOptions(check_seconds=3600, down_seconds=0, up_seconds=0, timeout_seconds=1),
                        probe=lambda u, t: state["ok"])
    monkeypatch.setattr(main, "relay", fake)
    return main, fake, state


def test_run_once_409_with_the_vm_up_without_a_cycle(reserve):
    main, fake, _ = reserve
    with TestClient(main.app) as client:
        before = main.engine.cycles
        for headers in (KEY, {**KEY, "Idempotency-Key": "abc-1"}, {**KEY, "Idempotency-Key": "not valid!"}):
            r = client.post("/api/bot/run-once", headers=headers)
            assert r.status_code == 409 and "VM" in r.json()["detail"], r.text
        assert main.engine.cycles == before
        # the key is not remembered: no entry in the Idempotency-Key memory
        assert "abc-1" not in main._idempotency
        # the API key stays the first check
        assert client.post("/api/bot/run-once").status_code == 401


def test_lifespan_connects_the_gate(reserve):
    main, fake, _ = reserve
    with TestClient(main.app):
        assert main.engine.order_gate == fake.gate
    assert main.engine.order_gate is None


def test_stop_during_the_failure_respected_until_start_arrives(reserve):
    main, fake, state = reserve
    state["ok"] = False
    with TestClient(main.app) as client:
        for _ in range(100):                     # first check: VM down, down 0 s → the bot starts
            if client.get("/health").json()["bot_running"]:
                break
            asyncio.run(asyncio.sleep(0.01))
        assert fake.standby.active and main.engine.is_running
        r = client.post("/api/bot/stop", headers=KEY)
        assert r.status_code == 200 and r.json()["stopped"] is True
        assert "relay" in r.json()["detail"].lower()
        assert client.get("/api/status").json()["standby"]["manual_stop"] is True
        # another relay check (VM still down) does not restart it
        client.portal.call(fake.check_once)
        assert main.engine.is_running is False
        assert client.get("/health").json()["standby"] == {"active": True, "primary_ok": False}
        # start restarts it and removes the manual stop
        r = client.post("/api/bot/start", headers=KEY)
        assert r.status_code == 200 and main.engine.is_running
        assert client.get("/api/status").json()["standby"]["manual_stop"] is False


def test_manual_stop_ends_when_the_vm_returns():
    class Eng:
        is_running = True

        async def start(self):
            self.is_running = True

        async def stop(self):
            self.is_running = False

    answers = iter([False, False, True, False])
    eng = Eng()
    relay = StandbyRelay(URL, eng, StandbyOptions(check_seconds=60, down_seconds=0, up_seconds=0),
                         probe=lambda u, t: next(answers))
    asyncio.run(relay.check_once())           # take
    asyncio.run(eng.stop())
    relay.hold()
    asyncio.run(relay.check_once())           # VM down: it does not restart
    assert eng.is_running is False and relay.manual_stop
    asyncio.run(relay.check_once())           # VM up: release, manual stop finished
    assert relay.manual_stop is False
    asyncio.run(relay.check_once())           # new failover: the bot restarts
    assert eng.is_running is True


def test_hold_with_the_vm_up_does_nothing():
    relay = _relay(lambda u, t: True)
    relay.hold()
    assert relay.manual_stop is False


# ------------------------------------------------------------------ HTTP probe
def _urlopen_raising(exc):
    def fake(req, timeout):
        raise exc
    return fake


@pytest.mark.parametrize("exc,name", [
    (socket.timeout(f"timed out {HOST}"), "TimeoutError"),
    (TimeoutError(f"timed out {HOST}"), "TimeoutError"),
    (urllib.error.URLError(socket.gaierror(-2, f"Name or service not known: {HOST}")), "URLError(gaierror)"),
    (urllib.error.URLError(f"no host {HOST}"), "URLError"),
    (ConnectionRefusedError(111, f"refused {HOST}"), "ConnectionRefusedError"),
    (urllib.error.HTTPError(URL, 503, f"down {HOST}", {}, None), "HTTP 503"),
])
def test_probe_timeout_and_urlerror(monkeypatch, exc, name):
    monkeypatch.setattr(urllib.request, "urlopen", _urlopen_raising(exc))
    assert standby.http_probe(URL, 1) is False
    ok, why = standby.http_check(URL, 1)
    assert ok is False and why == name and HOST not in why


def test_probe_passes_the_timeout(monkeypatch):
    seen = {}

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake(req, timeout):
        seen["timeout"] = timeout
        return Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    assert standby.http_check(URL, 7) == (True, None) and seen["timeout"] == 7


# ------------------------------------------------------------------ no VM address
def test_no_vm_address_in_responses_and_logs(monkeypatch, caplog):
    import main
    from utils.logger import memory_handler

    def probe(url, timeout):
        raise urllib.error.URLError(socket.gaierror(-2, f"Name or service not known: {url}"))

    fake = StandbyRelay(URL, main.engine,
                        StandbyOptions(check_seconds=3600, down_seconds=0, up_seconds=0, timeout_seconds=1),
                        probe=probe)
    monkeypatch.setattr(main, "relay", fake)
    caplog.set_level(logging.DEBUG)
    with TestClient(main.app) as client:
        for _ in range(100):
            if client.get("/health").json()["bot_running"]:
                break
            asyncio.run(asyncio.sleep(0.01))
        fake.gate()
        client.post("/api/bot/stop", headers=KEY)
        client.post("/api/bot/run-once", headers=KEY)
        texts = [client.get(p).text for p in ("/health", "/api/status", "/api/logs?limit=500",
                                               "/api/signals", "/api/bot/equity")]
        assert client.get("/api/status").json()["standby"]["probe_error"] == "URLError(gaierror)"
    texts.append(caplog.text)
    texts.append(repr(memory_handler.get_logs(limit=500)))
    for text in texts:
        assert HOST not in text


# ------------------------------------------------------------------ warning on Render
def test_warning_if_the_vm_address_is_missing_on_render(caplog):
    import main

    base = Settings()
    caplog.set_level(logging.WARNING)
    assert main.make_relay(replace(base, standby_primary_url="", auto_start_bot=False, render=True),
                           main.engine) is None
    assert "STANDBY_PRIMARY_URL" in caplog.text
    caplog.clear()
    # on the VM or locally no warning
    main.make_relay(replace(base, standby_primary_url="", auto_start_bot=True, render=True), main.engine)
    main.make_relay(replace(base, standby_primary_url="", auto_start_bot=False, render=False), main.engine)
    assert "STANDBY_PRIMARY_URL" not in caplog.text


def test_render_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    assert Settings().render is True
    monkeypatch.delenv("RENDER")
    assert Settings().render is False


def test_monotonic_clock():
    import inspect
    import time

    assert inspect.signature(StandbyRelay).parameters["clock"].default is time.monotonic
    assert "time.time" not in inspect.getsource(standby)


def test_failure_log_only_with_the_type(caplog):
    def probe(url, timeout):
        raise TimeoutError(f"timed out {url}")

    relay = StandbyRelay(URL, type("E", (), {"is_running": False})(), StandbyOptions(down_seconds=3600),
                         probe=probe)
    caplog.set_level(logging.INFO)
    asyncio.run(relay.check_once())
    assert "does not respond (TimeoutError)" in caplog.text and HOST not in caplog.text
    stream = io.StringIO()
    stream.write(repr(relay.status()))
    assert HOST not in stream.getvalue()


# ------------------------------------------------------------------ parity with the event-driven backtest
def test_buy_removed_by_the_protections_also_written_in_skipped():
    """Like backtest/event_driven.py: a BUY removed by the protections is «skipped» with the note, not a block."""
    eng, fetcher = _engine([1] * 12, risk_stop_loss_pct=0.0001)
    assert eng.run_cycle()["action"] == "BUY"
    fetcher.full.iloc[fetcher.k - 1:, fetcher.full.columns.get_loc("close")] = 1.0
    assert eng.run_cycle()["action"] == "SELL"            # protections' stop
    sig = eng.run_cycle()                                  # signal still at 1: no re-entry after the stop
    assert sig["action"] == "HOLD" and sig["orders_blocked"] is None
    assert sig["skipped"] == sig["risk_note"] and "BUY not sent" in sig["skipped"]


# ------------------------------------------------------------------ entry only after a new cross
def test_entry_after_new_cross_off_by_default():
    assert Settings().entry_after_new_cross is False
    eng, _ = _engine([1] * 10)
    assert eng.run_cycle()["action"] == "BUY"


def test_entry_only_after_a_new_cross():
    eng, _ = _engine([1, 1, 1, 1, 1, 0, 1, 1, 1, 1], entry_after_new_cross=True)
    first = eng.run_cycle()
    assert first["signal"] == 1 and first["action"] == "HOLD" and first["orders_blocked"] is None
    assert "new cross" in first["skipped"]
    cycles = [first] + [eng.run_cycle() for _ in range(5)]
    signals = [s["signal"] for s in cycles]
    assert 0 in signals and signals[0] == 1
    zero = signals.index(0)
    # no BUY before the 0; the first 1 after the 0 is the new cross and buys
    assert all(s["action"] == "HOLD" for s in cycles[: zero + 1])
    assert cycles[zero + 1]["signal"] == 1 and cycles[zero + 1]["action"] == "BUY"


def test_entry_after_new_cross_rearms_on_every_start():
    eng, _ = _engine([1, 1, 1, 0, 1, 1, 1, 1, 1, 1], entry_after_new_cross=True)
    eng.run_cycle()
    eng.run_cycle()                                   # signal 0: crossover possible
    assert eng._await_cross is False

    async def restart():
        await eng.start()
        await eng.stop()

    asyncio.run(restart())                            # start (or takeover of the relay): it re-arms
    assert eng._await_cross is True


def test_stop_response_says_a_restart_loses_it(reserve):
    main, fake, state = reserve
    state["ok"] = False
    with TestClient(main.app) as client:
        for _ in range(100):
            if client.get("/health").json()["bot_running"]:
                break
            asyncio.run(asyncio.sleep(0.01))
        detail = client.post("/api/bot/stop", headers=KEY).json()["detail"]
        assert "Render restarts" in detail and "push to main" in detail
