# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""QA: edge cases not covered (corrupted archive, double unblock, two flattens, pure imports)."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
from tests.test_flatten import AUTH, _post, _sells, held  # noqa: F401  (held is a fixture)
from tests.test_state_db import _cycles, _engine

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("column,value", [("kill_switch", 7), ("uncertain_symbols", "not json"),
                                          ("uncertain_symbols", '{"a": 1}'),
                                          ("uncertain_symbols", '[{"symbol": "X"}]')])
def test_corrupt_new_snapshot_columns_suspend_orders_never_buy(tmp_path, monkeypatch, column, value):
    path = tmp_path / "state.db"
    eng, fetcher = _engine(path, monkeypatch, signals=[0])
    _cycles(eng, fetcher, 1)
    eng.state_store.close()
    con = sqlite3.connect(path)
    con.execute(f"UPDATE snapshots SET {column} = ?", (value,))
    con.commit()
    con.close()
    again, f2 = _engine(path, monkeypatch, signals=[1])
    out = _cycles(again, f2, 2)
    assert all(s["order"] is None for s in out) and again.broker.orders == []


def test_double_unblock_second_is_404_and_changes_nothing(tmp_path, monkeypatch):
    eng, fetcher = _engine(tmp_path / "state.db", monkeypatch, signals=[0])
    _cycles(eng, fetcher, 1)
    eng.executor.uncertain_symbols["X"] = {"client_id": "c", "side": "BUY", "since": "t"}
    monkeypatch.setattr(main, "engine", eng)
    with TestClient(main.app) as client:
        assert client.post("/api/bot/unblock", params={"symbol": "X"}, headers=AUTH).status_code == 200
        assert client.post("/api/bot/unblock", params={"symbol": "X"}, headers=AUTH).status_code == 404
        assert client.get("/api/status").json()["uncertain_symbols"] == []


def test_resume_twice_and_flatten_resume_flatten_sells_again(held):  # noqa: F811
    eng, fetcher, _ = held
    with TestClient(main.app) as client:
        assert _post(client, "/api/bot/flatten", "a-1").json()["order"] is not None
        assert client.post("/api/bot/resume", headers=AUTH).json()["was_active"] is True
        assert client.post("/api/bot/resume", headers=AUTH).json()["was_active"] is False
        fetcher.k += 1
        assert eng.run_cycle()["action"] == "BUY"          # new candle: BUY possible again
        assert eng.broker.get_position("X") > 0
        r = _post(client, "/api/bot/flatten", "b-2")        # second flatten, another candle: it really sells
        assert r.status_code == 200 and r.json()["order"] is not None
    assert len(_sells(eng)) == 2 and eng.broker.get_position("X") == 0


def test_flatten_without_state_store_still_sets_kill_switch(monkeypatch):
    from tests.test_flatten import _bot
    bot = _bot()
    bot.cycle(0)
    eng = bot.engine
    assert eng.state_store is None
    out = eng.flatten(timeout=1)
    assert out["kill_switch"] is True and out["saved"] is False and eng.kill_switch is True
    assert eng.resume_buys()["saved"] is False


def test_pure_modules_do_not_import_network_or_config():
    code = (f"import sys; sys.path.insert(0, {str(ROOT)!r})\nimport core.pipeline, execution.broker\n"
            "bad = [m for m in ('fastapi', 'config', 'requests', 'urllib.request') if m in sys.modules]\n"
            "print(bad)\nsys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT, capture_output=True, text=True,
                       env={"PATH": ""})
    assert r.returncode == 0, r.stdout + r.stderr


# ------------------------------------------------------------------ relay
def test_relay_vm_true_then_false_then_down_does_not_copy_kill_switch():
    import asyncio

    from core.standby import StandbyOptions, StandbyRelay
    from tests.test_flatten import _bot

    bot = _bot()
    answers = iter([(True, None, {"kill_switch": True}), (True, None, {"kill_switch": False}),
                    (False, "VM down")])
    opts = StandbyOptions(check_seconds=3600, down_seconds=0, up_seconds=0, timeout_seconds=1)
    relay = StandbyRelay("https://vm.example/health", bot.engine, opts, probe=lambda u, t: next(answers))

    async def go():
        for _ in range(3):
            await relay.check_once()
        await relay.engine.stop()

    asyncio.run(go())
    assert relay.standby.active and bot.engine.kill_switch is False


def test_flatten_client_id_fits_the_stored_limit_with_a_64_char_key_and_long_symbol():
    from core.pipeline import make_client_id
    cid = make_client_id("2024-01-01T00:00:00", "A" * 32, "SELL", "manual_flatten-" + "k" * 64)
    assert len(cid) <= 128, len(cid)      # beyond 128 broker.from_state rejects the state at restart



def test_long_client_ids_stay_distinct_and_stable_and_short_ones_are_unchanged():
    from core.pipeline import make_client_id
    bar = "2024-01-01T00:00:00"
    a = make_client_id(bar, "A" * 32, "SELL", "manual_flatten-" + "k" * 64)
    b = make_client_id(bar, "A" * 32, "SELL", "manual_flatten-" + "k" * 63 + "j")
    assert a != b and len(a) == len(b) == 128
    assert a == make_client_id(bar, "A" * 32, "SELL", "manual_flatten-" + "k" * 64)
    assert make_client_id(bar, "BTC-USD", "BUY", "signal") == "20240101-0000-BTC-USD-buy-signal"
