# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
core/telegram_bot.py
====================
Telegram channel of the order approval: sending the messages and reading the commands and the buttons
with long polling (`getUpdates`), no webhook. Standard library only (urllib). NOT part of the static site
(`PY_FILES` of tools/build_static_site.py): it uses the network.

The token (TELEGRAM_BOT_TOKEN) and the chat id (TELEGRAM_CHAT_ID) come from the environment variables and never
appear in logs, messages, errors or /api/status: every error text goes through `_redact` and
of the error only «HTTP <code>» or the name of the type is kept. Plain-text messages (no parse_mode).

Who queries Telegram: only the active bot (`TelegramBot.is_active`): the VM, or Render after taking over the
relay. Two readers on the same bot give HTTP 409: it is reported in the status, without stopping anything.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

logger = logging.getLogger("quant.telegram")

API_BASE = "https://api.telegram.org"
SEND_TIMEOUT = 10.0
POLL_TIMEOUT = 25            # seconds Telegram waits on its side for getUpdates
POLL_HTTP_TIMEOUT = 35.0     # maximum time of the getUpdates HTTP request
BACKOFF_MIN, BACKOFF_MAX = 5.0, 60.0
IDLE_SECONDS = 5.0           # wait when the bot is not the active one
CONFLICT_TEXT = "another reader active (HTTP 409)"
PROCEED, DECLINE = "✅ Proceed", "❌ Leave it"


class TelegramError(RuntimeError):
    """Telegram or network error, already cleaned: the text never contains the token or the URL."""

    def __init__(self, text: str, code: int | None = None) -> None:
        super().__init__(text)
        self.code = code


def _redact(text: Any, token: str) -> str:
    out = str(text)
    return out.replace(token, "<token>") if token else out


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def make_urllib_transport(token: str, base: str = API_BASE) -> Callable[[str, dict], dict]:
    """Network transport: POST JSON to `{base}/bot{token}/{method}`; raises a cleaned `TelegramError`."""

    def transport(method: str, payload: dict) -> dict:
        timeout = POLL_HTTP_TIMEOUT if method == "getUpdates" else SEND_TIMEOUT
        request = urllib.request.Request(
            f"{base}/bot{token}/{method}", data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:      # noqa: S310 - fixed URL
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise TelegramError(f"HTTP {exc.code}", exc.code) from None
        except Exception as exc:                                  # noqa: BLE001 - network, JSON, timeout
            raise TelegramError(type(exc).__name__) from None

    return transport


class TelegramClient:
    """API calls with state (`ok`, `last_error`, `last_ok_at`) and growing wait after an error."""

    def __init__(self, token: str, *, transport: Callable[[str, dict], dict] | None = None,
                 base: str = API_BASE) -> None:
        self._token = token
        self._transport = transport or make_urllib_transport(token, base)
        self.ok: bool | None = None            # None = no call yet
        self.last_error: str | None = None
        self.last_ok_at: str | None = None
        self._failures = 0

    @property
    def backoff_seconds(self) -> float:
        """0 if the last call succeeded, otherwise 5, 10, 20, 40, 60 seconds."""
        if not self._failures:
            return 0.0
        return min(BACKOFF_MAX, BACKOFF_MIN * 2 ** (self._failures - 1))

    def call(self, method: str, payload: dict | None = None) -> Any:
        try:
            data = self._transport(method, payload or {})
            if not isinstance(data, dict) or not data.get("ok"):
                code = data.get("error_code") if isinstance(data, dict) else None
                raise TelegramError(f"HTTP {code}" if code else "invalid response", code)
        except TelegramError as exc:
            text = _redact(exc, self._token)
            self._fail(text, exc.code)
            raise TelegramError(text, exc.code) from None
        except Exception as exc:                                  # noqa: BLE001 - an injected transport that raises
            self._fail(type(exc).__name__, None)
            raise TelegramError(type(exc).__name__) from None
        self.ok, self.last_error, self.last_ok_at, self._failures = True, None, _utc_iso(), 0
        return data.get("result")

    def _fail(self, text: str, code: int | None) -> None:
        self.ok = False
        self._failures += 1
        self.last_error = CONFLICT_TEXT if code == 409 else text

    def send_message(self, chat_id: str, text: str, buttons: list | None = None) -> Any:
        payload: dict = {"chat_id": chat_id, "text": text}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": [[{"text": label, "callback_data": data}
                                                            for label, data in buttons]]}
        return self.call("sendMessage", payload)

    def answer_callback(self, callback_id: str, text: str) -> Any:
        return self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]})

    def clear_buttons(self, chat_id: str, message_id: int) -> Any:
        return self.call("editMessageReplyMarkup", {"chat_id": chat_id, "message_id": message_id,
                                                    "reply_markup": {"inline_keyboard": []}})

    def get_updates(self, offset: int | None) -> list:
        payload: dict = {"timeout": POLL_TIMEOUT, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = offset
        return self.call("getUpdates", payload) or []


class TelegramBot:
    """
    Outgoing messages (`notify`, never raises) and incoming commands. `engine` is the `TradingEngine`
    (approve, decline, repropose, approval_text, resume_buys); `stop_all(command_id)` is the coroutine of
    «Close everything and stop» (main._flatten); `relay` is the relay or None.
    """

    def __init__(self, client: TelegramClient, chat_id: str, engine, *, relay=None, stop_all=None,
                 ttl_minutes: int = 10, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Any] | None = None) -> None:
        self.client = client
        self.chat_id = str(chat_id)
        self.engine = engine
        self.relay = relay
        self.stop_all = stop_all
        self.ttl_seconds = max(1, int(ttl_minutes)) * 60
        self.clock = clock
        self._sleep = sleep or asyncio.sleep
        self._offset: int | None = None
        self._stop_nonces: dict[str, float] = {}      # nonce of /stop -> expiry (epoch)
        self._task: asyncio.Task | None = None
        self._stopping = False
        self.active_reader = False

    # ------------------------------------------------------------ State
    def is_active(self) -> bool:
        """Only the active bot reads Telegram: the VM (no relay) or Render with the VM down."""
        relay = self.relay
        return relay is None or bool(relay.standby.active and relay.primary_ok is False)

    def status(self) -> dict:
        """For /api/status["approval"]["telegram"]: no token, no chat id."""
        return {"configured": True, "active_reader": self.active_reader, "ok": self.client.ok,
                "last_error": self.client.last_error, "last_ok_at": self.client.last_ok_at}

    # ------------------------------------------------------------ Output
    def notify(self, text: str, *, buttons: list | None = None) -> bool:
        """Sends to TELEGRAM_CHAT_ID. True if sent; never an exception (the error goes to the status and the logs)."""
        try:
            self.client.send_message(self.chat_id, text, buttons)
            return True
        except TelegramError as exc:
            logger.warning("Telegram: message not sent (%s)", _redact(exc, ""))
        except Exception as exc:                                  # noqa: BLE001
            logger.warning("Telegram: message not sent (%s)", type(exc).__name__)
        return False

    # ------------------------------------------------------------ Input
    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._loop(), name="telegram-polling")

    async def stop(self) -> None:
        self._stopping = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):           # noqa: BLE001
                pass

    async def _loop(self) -> None:
        logger.info("Telegram: command reading ready (only the active bot queries Telegram)")
        while not self._stopping:
            if not self.is_active():
                self.active_reader = False
                await self._sleep(IDLE_SECONDS)
                continue
            self.active_reader = True
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:                                      # noqa: BLE001 - the reading does not die silently
                logger.exception("Telegram: unexpected error while reading, retrying in %g seconds", IDLE_SECONDS)
                await self._sleep(IDLE_SECONDS)
                continue
            wait = self.client.backoff_seconds
            if wait:
                await self._sleep(wait)

    async def poll_once(self) -> int:
        """One getUpdates read and the handling of the updates. Returns how many it received."""
        expire = getattr(self.engine, "expire_approvals", None)
        if expire is not None:                                     # the expired ones are closed with their message
            try:
                await asyncio.to_thread(expire)
            except Exception:                                      # noqa: BLE001 - it must not stop the reading
                logger.exception("Telegram: closing the expired orders failed")
        try:
            updates = await asyncio.to_thread(self.client.get_updates, self._offset)
        except TelegramError as exc:
            if exc.code == 409:
                logger.warning("Telegram: HTTP 409, another reader uses the same bot")
            else:
                logger.warning("Telegram: reading failed (%s): no new order in approval "
                               "until it answers, protections active", _redact(exc, ""))
            return 0
        if not isinstance(updates, list):
            logger.warning("Telegram: invalid getUpdates response (%s): ignored", type(updates).__name__)
            return 0
        for update in updates:
            uid = update.get("update_id") if isinstance(update, dict) else None
            if isinstance(uid, int):
                self._offset = uid + 1
            try:
                await self.handle_update(update)
            except Exception:                                      # noqa: BLE001 - a bad command does not stop the reading
                logger.exception("Telegram: error while handling an update")
        return len(updates)

    async def handle_update(self, update: dict) -> None:
        if not isinstance(update, dict):
            return
        uid = update.get("update_id")
        callback = update.get("callback_query")
        message = update.get("message")
        kind = "callback" if isinstance(callback, dict) else "message"
        source = callback.get("message") if kind == "callback" else message
        chat = (source or {}).get("chat") if isinstance(source, dict) else None
        chat_id = str(chat.get("id")) if isinstance(chat, dict) and chat.get("id") is not None else None
        if chat_id != self.chat_id:
            # Never the content nor the chat id: only that it happened.
            logger.info("update ignored from an unauthorized chat (%s, update_id %s)", kind, uid)
            return
        if kind == "callback":
            await self._callback(callback, uid)
        elif isinstance(message, dict):
            date = message.get("date")
            if isinstance(date, (int, float)) and self.clock() - date > self.ttl_seconds:
                logger.info("Telegram command older than %d minutes ignored (update_id %s)",
                            self.ttl_seconds // 60, uid)
                return
            await self._command(str(message.get("text") or ""), uid)

    async def _say(self, text: str, **kw) -> None:
        await asyncio.to_thread(self.notify, text, **kw)

    async def _command(self, text: str, uid) -> None:
        word = text.strip().split()[0].split("@")[0].lower() if text.strip() else ""
        if word == "/status":
            await self._say(await asyncio.to_thread(self.engine.approval_text))
        elif word == "/repropose":
            await self._say(await asyncio.to_thread(self.engine.repropose))
        elif word == "/resume":
            await asyncio.to_thread(self.engine.resume_buys)
            await self._say("Resumed: new BUYs are possible again (the bot was not restarted).")
        elif word == "/stop":
            nonce = secrets.token_hex(4)
            self._stop_nonces[nonce] = self.clock() + self.ttl_seconds
            await self._say("Close everything and stop: sells the position, stops the bot and blocks new BUYs. "
                            "Confirm?", buttons=[("🛑 Confirm stop", f"stop:{nonce}"), (DECLINE, "no:stop")])

    async def _callback(self, callback: dict, uid) -> None:
        data = str(callback.get("data") or "")
        cid = callback.get("id")
        kind, _, arg = data.partition(":")
        if kind == "ok" and arg:
            answer = await asyncio.to_thread(self.engine.approve, arg)
        elif kind == "no" and arg == "stop":
            self._stop_nonces.clear()
            answer = "Stop canceled"
        elif kind == "no" and arg:
            answer = await asyncio.to_thread(self.engine.decline, arg)
        elif kind == "stop" and arg:
            answer = await self._confirm_stop(arg, uid)
        else:
            answer = "command not recognized"
        message = callback.get("message") or {}
        await asyncio.to_thread(self._answer, cid, answer, message.get("message_id"))

    def _answer(self, callback_id, text: str, message_id) -> None:
        try:
            if callback_id is not None:
                self.client.answer_callback(str(callback_id), text)
            if isinstance(message_id, int):
                self.client.clear_buttons(self.chat_id, message_id)
        except TelegramError as exc:
            logger.warning("Telegram: answer to the button not sent (%s)", _redact(exc, ""))

    async def _confirm_stop(self, nonce: str, uid) -> str:
        expires = self._stop_nonces.pop(nonce, None)
        if expires is None or self.clock() > expires:
            return "expired"
        if self.stop_all is None:
            return "Close everything and stop not available"
        code, body = await self.stop_all(f"tg{uid}")
        return str((body or {}).get("detail") or ("done" if code == 200 else f"error {code}"))
