# free signals: https://194-242-56-10.sslip.io/m/gh
"""Telegram client (injected transport and urllib on 127.0.0.1), no external network."""
from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from core.telegram_bot import TelegramClient, TelegramError, make_urllib_transport
from tests.fake_telegram import TOKEN, FakeTelegram


def test_send_message_with_buttons_and_state_ok():
    fake = FakeTelegram()
    client = TelegramClient(TOKEN, transport=fake)
    client.send_message("1", "hello", [("Yes", "ok:1"), ("No", "no:1")])
    sent = fake.sent[0]
    assert sent["chat_id"] == "1" and sent["text"] == "hello" and "parse_mode" not in sent
    assert fake.buttons() == ["ok:1", "no:1"]
    assert client.ok is True and client.last_error is None and client.last_ok_at and client.backoff_seconds == 0


def test_errors_use_only_code_or_type_and_backoff_grows_then_resets():
    fake = FakeTelegram()
    client = TelegramClient(TOKEN, transport=fake)
    fake.fail = TelegramError(f"URL https://x/bot{TOKEN}/sendMessage failed", 500)
    waits = []
    for _ in range(6):
        with pytest.raises(TelegramError):
            client.send_message("1", "x")
        waits.append(client.backoff_seconds)
    assert waits == [5, 10, 20, 40, 60, 60]
    assert client.ok is False and TOKEN not in client.last_error
    fake.fail = ConnectionError(f"boom {TOKEN}")
    with pytest.raises(TelegramError) as info:
        client.send_message("1", "x")
    assert client.last_error == "ConnectionError" and TOKEN not in str(info.value)
    fake.fail = None
    client.send_message("1", "x")
    assert client.ok is True and client.backoff_seconds == 0


def test_409_is_reported_as_another_reader():
    client = TelegramClient(TOKEN, transport=lambda m, p: {"ok": False, "error_code": 409})
    with pytest.raises(TelegramError):
        client.get_updates(None)
    assert "another reader" in client.last_error


class _Handler(BaseHTTPRequestHandler):
    seen: list = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        _Handler.seen.append((self.path, body))
        if self.path.endswith("/sendMessage"):
            code, out = 200, {"ok": True, "result": {"message_id": 1}}
        else:
            code, out = 401, {"ok": False, "error_code": 401, "description": "Unauthorized"}
        data = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def test_urllib_transport_on_localhost_builds_url_and_hides_the_token(caplog):
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        client = TelegramClient(TOKEN, transport=make_urllib_transport(TOKEN, base))
        client.send_message("9", "hello")
        assert _Handler.seen[0][0] == f"/bot{TOKEN}/sendMessage" and _Handler.seen[0][1]["text"] == "hello"
        with caplog.at_level(logging.DEBUG), pytest.raises(TelegramError) as info:
            client.get_updates(None)
        assert str(info.value) == "HTTP 401" and client.last_error == "HTTP 401"
        assert TOKEN not in caplog.text and TOKEN not in str(info.value)
        server.shutdown()
        server.server_close()
        with pytest.raises(TelegramError) as info:         # server shut down: network error, without URL
            client.send_message("9", "x")
        assert TOKEN not in str(info.value) and TOKEN not in client.last_error
    finally:
        server.server_close()
