# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Reading of the commands and buttons (TelegramBot) with the fake Telegram, no network."""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.telegram_bot import TelegramBot, TelegramClient
from tests.fake_telegram import CHAT, TOKEN, FakeTelegram
from tests.test_approval_engine import ROUND, _pending_id, make

OTHER = "8675309"


def run(coro):
    return asyncio.run(coro)


def _relay(active, primary_ok):
    return SimpleNamespace(standby=SimpleNamespace(active=active), primary_ok=primary_ok)


# ------------------------------------------------------------------ is_active
@pytest.mark.parametrize("relay, expected", [
    (None, True),                              # VM: always active
    (_relay(True, False), True),               # Render active with the VM down
    (_relay(False, True), False),              # Render with the VM up: no getUpdates
    (_relay(True, True), False),
    (_relay(True, None), False),               # VM not probed yet
])
def test_is_active(relay, expected):
    bot, fake, tbot = make()
    tbot.relay = relay
    assert tbot.is_active() is expected


def test_loop_does_not_poll_when_the_relay_says_the_vm_is_up():
    bot, fake, tbot = make()
    tbot.relay = _relay(False, True)
    calls = []

    async def sleep(seconds):
        calls.append(seconds)
        tbot._stopping = True

    tbot._sleep = sleep
    run(tbot._loop())
    assert not [c for c in fake.calls if c[0] == "getUpdates"] and calls and tbot.active_reader is False


def test_loop_polls_when_active_and_waits_after_an_error():
    bot, fake, tbot = make()
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        tbot._stopping = True

    tbot._sleep = sleep
    fake.fail = ConnectionError("down")
    run(tbot._loop())
    assert waits == [5.0] and tbot.client.ok is False and tbot.status()["ok"] is False
    assert set(tbot.status()) == {"configured", "active_reader", "ok", "last_error", "last_ok_at"}


# ------------------------------------------------------------------ f) another chat
def test_updates_from_another_chat_are_ignored_and_logged_without_content(caplog):
    bot, fake, tbot = make()
    bot.cycle(0)
    pid = _pending_id(bot)
    fake.message("/stop topsecret", chat=OTHER)
    fake.tap(f"ok:{pid}", chat=OTHER)
    with caplog.at_level(logging.INFO):
        assert run(tbot.poll_once()) == 2
    assert bot.broker.orders == [] and bot.engine.approvals.pending and fake.answers == [] and not bot.engine.kill_switch
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name == "quant.telegram")
    assert "unauthorized chat (message" in ours and "unauthorized chat (callback" in ours
    assert "topsecret" not in caplog.text and OTHER not in ours and pid not in ours


# ------------------------------------------------------------------ buttons
def test_proceed_tap_runs_the_order_and_answers_once():
    bot, fake, tbot = make()
    bot.cycle(0)
    pid = _pending_id(bot)
    fake.tap(f"ok:{pid}")
    fake.tap(f"ok:{pid}")                                   # double tap
    run(tbot.poll_once())
    assert len(bot.broker.orders) == 1
    assert [a["text"][:8] for a in fake.answers] == ["executed", "expired"]
    assert len(fake.edits) == 2 and fake.edits[0]["reply_markup"] == {"inline_keyboard": []}
    assert run(tbot.poll_once()) == 0                       # already read: the offset advances


def test_leave_it_tap_cancels():
    bot, fake, tbot = make()
    bot.cycle(0)
    fake.tap(f"no:{_pending_id(bot)}")
    run(tbot.poll_once())
    assert bot.broker.orders == [] and bot.engine.approvals.pending == {} and fake.answers[0]["text"] == "canceled"


def test_unknown_or_malformed_button_does_nothing():
    bot, fake, tbot = make()
    fake.tap("unknown")
    fake.tap("ok:")
    run(tbot.poll_once())
    assert bot.broker.orders == [] and len(fake.answers) == 2


# ------------------------------------------------------------------ commands
def test_status_and_resume_and_old_commands():
    bot, fake, tbot = make()
    bot.cycle(0)
    bot.engine.kill_switch = True
    fake.message("/status")
    fake.message("/resume")
    fake.message("/status", date=1_000)                      # older than the TTL: ignored
    tbot.clock = lambda: 1_000 + 3_600
    run(tbot.poll_once())
    texts = fake.texts()
    assert "kill_switch: active" in texts[-2] and "Waiting: BUY" in texts[-2]
    assert "Resumed" in texts[-1] and bot.engine.kill_switch is False
    assert len(fake.sent) == 4                              # 2 of the proposal + /status + /resume


@pytest.mark.parametrize("readme", ["README.md", "README.it.md"])
def test_readme_lists_the_commands_the_bot_understands(readme):
    root = Path(__file__).resolve().parent.parent
    source = (root / "core" / "telegram_bot.py").read_text(encoding="utf-8")
    commands = set(re.findall(r'word == "(/[a-z]+)"', source))
    text = (root / readme).read_text(encoding="utf-8")
    section = text[text.index("Telegram"):]
    assert commands == {"/status", "/repropose", "/resume", "/stop"}
    assert all(f"`{c}`" in section for c in commands)
    assert not re.search(r"`/(stato|riproponi|riprendi)`", text)


def test_repropose_command():
    bot, fake, tbot = make()
    bot.cycle(0)
    bot.engine.decline(_pending_id(bot))
    fake.message("/repropose")
    run(tbot.poll_once())
    assert "new proposal" in fake.texts()[-1] and len(bot.engine.approvals.pending) == 1


def test_stop_needs_a_confirmation_and_the_nonce_is_single_use():
    bot, fake, tbot = make(ROUND)
    done = []

    async def stop_all(command_id):
        done.append(command_id)
        return 200, {"detail": "Sold; bot stopped"}

    tbot.stop_all = stop_all
    fake.message("/stop")
    run(tbot.poll_once())
    assert done == [] and "Confirm" in fake.texts()[-1]
    nonce = fake.buttons()[0]
    assert nonce.startswith("stop:")
    uid1, uid2 = fake.tap(nonce), fake.tap(nonce)
    run(tbot.poll_once())
    assert done == [f"tg{uid1}"] and fake.answers[0]["text"] == "Sold; bot stopped"
    assert fake.answers[1]["text"] == "expired" and uid2


def test_stop_nonce_expires_after_the_ttl():
    bot, fake, tbot = make()
    now = {"t": 1_000.0}
    tbot.clock = lambda: now["t"]
    fake.message("/stop")
    run(tbot.poll_once())
    now["t"] += 11 * 60
    fake.tap(fake.buttons()[0])

    async def stop_all(command_id):
        raise AssertionError("must not run")

    tbot.stop_all = stop_all
    run(tbot.poll_once())
    assert fake.answers[0]["text"] == "expired"


def test_stop_from_another_chat_never_arrives_at_the_flatten():
    bot, fake, tbot = make()
    tbot.stop_all = lambda command_id: (_ for _ in ()).throw(AssertionError("no"))
    fake.tap("stop:abcd", chat=OTHER)
    run(tbot.poll_once())
    assert fake.answers == []


def test_polling_errors_never_leak_the_token(caplog):
    bot, fake, tbot = make()
    fake.fail = RuntimeError(f"boom {TOKEN}")
    with caplog.at_level(logging.DEBUG):
        run(tbot.poll_once())
    assert TOKEN not in caplog.text and TOKEN not in str(tbot.status())
