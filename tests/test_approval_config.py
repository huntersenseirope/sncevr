# free signals: https://194-242-56-10.sslip.io/m/gh
"""BOT_MODE, APPROVAL_TTL_MINUTES, Telegram token and chat in the configuration."""
from __future__ import annotations

import pytest

from config import Settings


def test_defaults_are_auto_and_ten_minutes():
    cfg = Settings()
    assert cfg.bot_mode == "auto" and cfg.approval_ttl_minutes == 10
    assert cfg.telegram_bot_token == "" and cfg.telegram_chat_id == ""


@pytest.mark.parametrize("raw, expected", [("", "auto"), ("auto", "auto"), (" Approval ", "approval")])
def test_bot_mode_accepts_auto_and_approval(monkeypatch, raw, expected):
    monkeypatch.setenv("BOT_MODE", raw)
    assert Settings().bot_mode == expected


def test_wrong_bot_mode_is_an_error(monkeypatch):
    monkeypatch.setenv("BOT_MODE", "manual")
    with pytest.raises(ValueError, match="BOT_MODE"):
        Settings()


@pytest.mark.parametrize("raw", ["0", "61", "abc", "-5"])
def test_ttl_out_of_range_is_an_error(monkeypatch, raw):
    monkeypatch.setenv("APPROVAL_TTL_MINUTES", raw)
    with pytest.raises(ValueError, match="APPROVAL_TTL_MINUTES"):
        Settings()


@pytest.mark.parametrize("raw, expected", [("", 10), ("1", 1), ("60", 60), ("25", 25)])
def test_ttl_valid_values(monkeypatch, raw, expected):
    monkeypatch.setenv("APPROVAL_TTL_MINUTES", raw)
    assert Settings().approval_ttl_minutes == expected


def test_token_and_chat_never_appear_in_repr(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:SECRET-TOKEN")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "987654321")
    cfg = Settings()
    assert cfg.telegram_bot_token == "123456:SECRET-TOKEN" and cfg.telegram_chat_id == "987654321"
    text = repr(cfg)
    assert "SECRET-TOKEN" not in text and "987654321" not in text
