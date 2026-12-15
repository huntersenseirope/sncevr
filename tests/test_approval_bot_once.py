# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""The GitHub Actions bot (tools/bot_once.py) has no polling: no new order, expired ones closed."""
from __future__ import annotations

import json

from execution.broker import PaperBroker
from tests.test_flatten import _bot_once_env
from tools import bot_once


def _item(expires):
    return {"id": "abcd1234", "client_id": "c1", "symbol": "BTC-USD", "side": "BUY", "quantity": 0.1,
            "bar_price": 100.0, "bar": "2020-01-01T00:00:00", "reason": "signal",
            "created_at": "2020-01-01T00:00:00", "expires_at": expires, "status": "pending_approval"}


def test_bot_once_approval_mode_closes_expired_and_never_orders(tmp_path, monkeypatch):
    _bot_once_env(monkeypatch)
    monkeypatch.setenv("BOT_MODE", "approval")
    state = tmp_path / "state"
    state.mkdir()
    (state / "status.json").write_text(json.dumps({"cycles": 1, "approvals": {
        "pending": [_item("2020-01-01T00:10:00")], "declined": {}}}))
    assert bot_once.main(["--state-dir", str(state)]) == 0
    status = json.loads((state / "status.json").read_text())
    assert status["approvals"]["pending"] == [] and status["approvals"]["declined"] == {"BTC-USD": "BUY"}
    assert status["last_signal"]["order"] is None
    assert PaperBroker.from_state(json.loads((state / "broker.json").read_text())).orders == []


def test_bot_once_auto_mode_has_no_approvals_key(tmp_path, monkeypatch):
    _bot_once_env(monkeypatch)
    state = tmp_path / "state"
    state.mkdir()
    assert bot_once.main(["--state-dir", str(state)]) == 0
    assert "approvals" not in json.loads((state / "status.json").read_text())
