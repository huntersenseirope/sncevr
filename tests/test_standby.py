# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Bot relay between the Oracle VM (primary) and Render (backup), like BoatRadar's standby.js.

Render starts the bot only when the VM has not answered for 3 minutes and stops it when the VM has answered again for
2 minutes: never two bots on together for longer than the time of one check.
"""
import asyncio

import pytest

from core.standby import Standby, StandbyOptions, StandbyRelay

OPTS = StandbyOptions(check_seconds=60, down_seconds=180, up_seconds=120, timeout_seconds=10)


def test_primary_up_no_action():
    s = Standby(OPTS)
    for t in range(0, 1000, 60):
        assert s.check(True, t) is None
    assert s.active is False


def test_takes_the_bot_after_3_minutes_of_failure():
    s = Standby(OPTS)
    assert s.check(False, 0) is None
    assert s.check(False, 60) is None
    assert s.check(False, 179) is None
    assert s.check(False, 180) == "take"
    assert s.active is True
    # a single take per failure
    assert s.check(False, 240) is None


def test_a_successful_check_resets_the_failure_count():
    s = Standby(OPTS)
    s.check(False, 0)
    s.check(False, 120)
    s.check(True, 150)            # the VM answers: counting starts again
    assert s.check(False, 200) is None
    assert s.check(False, 379) is None
    assert s.check(False, 380) == "take"


def test_gives_the_bot_back_after_2_minutes_of_vm_up_again():
    s = Standby(OPTS)
    s.check(False, 0)
    assert s.check(False, 180) == "take"
    assert s.check(True, 300) is None
    assert s.check(True, 360) is None
    assert s.check(True, 420) == "release"
    assert s.active is False
    st = s.stats()
    assert st["takes"] == 1 and st["releases"] == 1


def test_flapping_vm_does_not_give_the_bot_back():
    s = Standby(OPTS)
    s.check(False, 0)
    s.check(False, 180)
    s.check(True, 240)
    s.check(False, 300)           # it goes down again: the 2 minutes restart from scratch
    assert s.check(True, 360) is None
    assert s.check(True, 420) is None
    assert s.check(True, 480) == "release"


def test_invalid_time_ignored():
    s = Standby(OPTS)
    assert s.check(False, float("nan")) is None
    assert s.stats()["checks"] == 0


def test_invalid_options_return_to_the_defaults():
    o = StandbyOptions.from_values(check="x", down="-5", up="", timeout=None)
    assert (o.check_seconds, o.down_seconds, o.up_seconds, o.timeout_seconds) == (60, 180, 120, 10)
    o = StandbyOptions.from_values(check="5", down="30", up="20", timeout="3")
    assert (o.check_seconds, o.down_seconds, o.up_seconds, o.timeout_seconds) == (5, 30, 20, 3)


class FakeEngine:
    def __init__(self):
        self.is_running = False
        self.starts = 0
        self.stops = 0

    async def start(self):
        self.starts += 1
        started = not self.is_running
        self.is_running = True
        return started

    async def stop(self):
        self.stops += 1
        stopped = self.is_running
        self.is_running = False
        return stopped


def _relay(answers, engine, clock):
    """Relay with fake probe and clock: answers is the sequence of the VM's responses."""
    it = iter(answers)
    return StandbyRelay("https://vm.example/health", engine, OPTS, probe=lambda url, timeout: next(it), clock=clock)


def test_relay_starts_and_stops_the_bot():
    engine = FakeEngine()
    now = [0.0]
    relay = _relay([False] * 4 + [True] * 3, engine, lambda: now[0])

    async def run():
        for _ in range(7):
            await relay.check_once()
            now[0] += 60

    asyncio.run(run())
    assert engine.starts == 1 and engine.stops == 1
    assert engine.is_running is False
    st = relay.status()
    assert st["active"] is False and st["takes"] == 1 and st["releases"] == 1
    assert st["primary_ok"] is True
    # the VM's address (with the IP) never leaves the public state
    assert "vm.example" not in repr(st)


def test_relay_probe_error_counts_as_vm_down():
    engine = FakeEngine()
    now = [0.0]

    def probe(url, timeout):
        raise OSError("network")

    relay = StandbyRelay("https://vm.example/health", engine, OPTS, probe=probe, clock=lambda: now[0])

    async def run():
        for _ in range(4):
            await relay.check_once()
            now[0] += 60

    asyncio.run(run())
    assert engine.is_running is True and relay.status()["primary_ok"] is False


def test_relay_loop_stops_cleanly():
    engine = FakeEngine()
    relay = StandbyRelay("https://vm.example/health", engine,
                         StandbyOptions(check_seconds=0.01, down_seconds=0, up_seconds=0, timeout_seconds=1),
                         probe=lambda url, timeout: False)

    async def run():
        relay.start()
        for _ in range(100):
            await asyncio.sleep(0.01)
            if engine.is_running:
                break
        await relay.stop()

    asyncio.run(run())
    assert engine.starts == 1
    assert relay.running is False


@pytest.mark.parametrize("code,ok", [(200, True), (204, True), (301, False), (502, False)])
def test_http_probe(monkeypatch, code, ok):
    import urllib.error
    import urllib.request

    from core import standby

    class Resp:
        status = code

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout):
        if code >= 400:
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)
        return Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert standby.http_probe("https://vm.example/health", 5) is ok


def test_make_relay_only_on_the_backup_server():
    import dataclasses

    import main
    from config import Settings

    base = Settings()
    assert main.make_relay(dataclasses.replace(base, standby_primary_url="", auto_start_bot=False), main.engine) is None
    # on the VM (bot always on) the relay makes no sense: ignored
    assert main.make_relay(dataclasses.replace(base, standby_primary_url="https://vm.example/health",
                                               auto_start_bot=True), main.engine) is None
    r = main.make_relay(dataclasses.replace(base, standby_primary_url="https://vm.example/health",
                                            auto_start_bot=False, standby_down_seconds="30"), main.engine)
    assert isinstance(r, StandbyRelay) and r.opts.down_seconds == 30 and r.opts.check_seconds == 60


def test_api_shows_the_relay_without_an_address(monkeypatch):
    from fastapi.testclient import TestClient

    import main

    fake = StandbyRelay("https://vm.example/health", main.engine,
                        StandbyOptions(check_seconds=3600, down_seconds=0, up_seconds=0, timeout_seconds=1),
                        probe=lambda url, timeout: False)
    monkeypatch.setattr(main, "relay", fake)
    with TestClient(main.app) as client:
        # the first check (VM down, down 0 s) starts the bot on this server
        for _ in range(50):
            h = client.get("/health").json()
            if h["bot_running"]:
                break
            import time
            time.sleep(0.02)
        assert h["bot_running"] is True
        assert h["standby"] == {"active": True, "primary_ok": False}
        st = client.get("/api/status").json()
        assert st["standby"]["takes"] == 1
        assert "vm.example" not in client.get("/api/status").text + client.get("/health").text
    assert fake.running is False


def test_without_relay_health_unchanged():
    from fastapi.testclient import TestClient

    import main

    assert main.relay is None
    with TestClient(main.app) as client:
        assert "standby" not in client.get("/health").json()
        assert "standby" not in client.get("/api/status").json()


def test_reconciliation_stops_a_bot_started_by_hand_with_the_vm_up():
    engine = FakeEngine()
    now = [0.0]
    relay = _relay([True, True], engine, lambda: now[0])
    engine.is_running = True                     # started by hand on Render while the VM is running
    asyncio.run(relay.check_once())
    assert engine.is_running is False and engine.stops == 1


def test_reconciliation_restarts_the_bot_stopped_during_the_failure():
    engine = FakeEngine()
    now = [0.0]
    relay = _relay([False] * 6, engine, lambda: now[0])

    async def run():
        for _ in range(4):                       # t=0..180: take
            await relay.check_once()
            now[0] += 60
        engine.is_running = False                # stopped by hand or dead
        await relay.check_once()

    asyncio.run(run())
    assert engine.is_running is True and engine.starts == 2


def test_minimum_check_5_seconds():
    assert StandbyOptions.from_values(check="0").check_seconds == 5


def test_manual_start_refused_on_the_backup_server_with_the_vm_up(monkeypatch):
    from fastapi.testclient import TestClient

    import main

    fake = StandbyRelay("https://vm.example/health", main.engine, OPTS, probe=lambda url, timeout: True)
    monkeypatch.setattr(main, "relay", fake)
    with TestClient(main.app) as client:
        r = client.post("/api/bot/start", headers={"X-API-Key": "test-key"})
        assert r.status_code == 409 and "VM" in r.json()["detail"]
        assert client.get("/health").json()["bot_running"] is False


def test_stop_does_not_lose_a_task_started_in_the_meantime():
    import main
    from core.engine import TradingEngine

    eng = TradingEngine(main.settings)

    async def run():
        old = asyncio.get_running_loop().create_future()   # the task is stale, not yet finished
        eng._task, eng._stop_event = old, asyncio.Event()
        stop = asyncio.create_task(eng.stop())
        await asyncio.sleep(0)                               # stop waits for the stale task
        new = asyncio.create_task(asyncio.sleep(10))         # start started in the meantime
        eng._task = new
        old.set_result(None)
        await stop
        assert eng._task is new, "stop lost the new task: a bot that can no longer be stopped"
        new.cancel()

    asyncio.run(run())
