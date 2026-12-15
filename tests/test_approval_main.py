"""Wiring in main.py (make_telegram, /api/status["approval"], start and stop), no network."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import replace

from fastapi.testclient import TestClient

import main
from config import Settings
from core.engine import TradingEngine
from core.telegram_bot import TelegramBot, TelegramClient
from tests.fake_telegram import CHAT, TOKEN, FakeTelegram

AUTH = {"X-API-Key": "test-key"}


def _cfg(**kw):
    return replace(Settings(), data_source="mock", **kw)


def test_without_telegram_the_status_is_unchanged_and_nothing_is_created(caplog):
    cfg = _cfg()
    eng = TradingEngine(cfg)
    assert main.make_telegram(cfg, eng, None) is None and eng.notify is None
    assert main.approval_block(eng, None, cfg) is None
    with TestClient(main.app) as client:
        assert "approval" not in client.get("/api/status").json()


def test_approval_mode_without_token_logs_an_error_and_never_orders(caplog):
    cfg = _cfg(bot_mode="approval")
    eng = TradingEngine(cfg)
    with caplog.at_level(logging.ERROR):
        assert main.make_telegram(cfg, eng, None) is None
    assert "BOT_MODE=approval without TELEGRAM_BOT_TOKEN" in caplog.text
    block = main.approval_block(eng, None, cfg)
    assert block["mode"] == "approval" and block["telegram"]["configured"] is False and block["pending"] == []
    eng.run_cycle()
    assert eng.broker.orders == []


def test_make_telegram_connects_notify_and_status_has_no_secrets():
    cfg = _cfg(bot_mode="approval", telegram_bot_token=TOKEN, telegram_chat_id=CHAT, approval_ttl_minutes=7)
    eng = TradingEngine(cfg)
    tg = main.make_telegram(cfg, eng, None)
    assert isinstance(tg, TelegramBot) and eng.notify == tg.notify
    block = main.approval_block(eng, tg, cfg)
    assert block["mode"] == "approval" and block["ttl_minutes"] == 7
    assert set(block["telegram"]) == {"configured", "active_reader", "ok", "last_error", "last_ok_at"}
    assert TOKEN not in json.dumps(block) and CHAT not in json.dumps(block)
    # token without chat: Telegram does not activate
    assert main.make_telegram(_cfg(telegram_bot_token=TOKEN), eng, None) is None


def test_status_api_shows_the_approval_block_and_lifespan_starts_and_stops_polling(monkeypatch):
    cfg = _cfg(bot_mode="approval", telegram_bot_token=TOKEN, telegram_chat_id=CHAT)
    eng = TradingEngine(cfg)
    fake = FakeTelegram()
    tg = TelegramBot(TelegramClient(TOKEN, transport=fake), CHAT, eng)
    eng.notify = tg.notify
    monkeypatch.setattr(main, "engine", eng)
    monkeypatch.setattr(main, "telegram", tg)
    with TestClient(main.app) as client:
        for _ in range(100):                                # the polling starts with the lifespan
            if any(c[0] == "getUpdates" for c in fake.calls):
                break
            time.sleep(0.02)
        assert any(c[0] == "getUpdates" for c in fake.calls)
        body = client.get("/api/status").json()
        assert body["approval"]["mode"] == "approval" and body["approval"]["telegram"]["ok"] is True
        assert TOKEN not in json.dumps(body) and CHAT not in json.dumps(body)
    assert tg._task is None                                 # stopped with the lifespan


# ------------------------------------------------------------------ backtest assumptions and static site
def test_backtest_assumptions_say_the_approvals_are_all_given_on_the_api():
    from web.report import APPROVALS_ASSUMPTION
    with TestClient(main.app) as client:
        api = client.get("/api/backtest", params={"symbol": "SPY", "interval": "1d", "period": "1y"}).json()
    assert api["assumptions"]["approvals"] == APPROVALS_ASSUMPTION
    assert "all approvals are given" in APPROVALS_ASSUMPTION


def test_static_site_serves_no_telegram_module():
    from tools.build_static_site import PY_FILES
    assert not [f for f in PY_FILES if "telegram" in f or "approval" in f]
