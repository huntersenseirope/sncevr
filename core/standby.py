# free signals: https://194-242-56-10.sslip.io/m/gh
"""
core/standby.py
===============
Bot relay between the main server (Oracle VM) and the backup one (Render), like BoatRadar's standby.js.

On Render the bot does not start at boot (AUTO_START_BOT=false): the relay checks the VM's /health every minute
(STANDBY_PRIMARY_URL, written on Render by the "Render bot relay" workflow from the VM_HOST secret) and starts the bot
when the VM has not answered for 3 minutes; it stops it when the VM has answered again for 2 minutes. So, with the VM down, the bot
keeps running on Render, and with the VM back there is only one. Render stays awake during the outage because the
sentinel (sentinel.yml) calls it every 3 minutes.

The VM's address contains its IP: it never goes in the logs or in the public state (/health, /api/status). Of the
probe's failures only the error type name is written (TimeoutError, URLError(gaierror), HTTP 502).

Double orders: while the bot runs here, before every order the engine calls `gate()`, a fresh and
synchronous probe of the VM; if the VM answers the order does not go out (`signal["skipped"]`), so in the 2 minutes between the
VM's return and the RELEASE (or with a flapping VM) the orders stay only on the VM.

Manual stop during the outage: `hold()` (called by /api/bot/stop) and the reconciliation no longer restarts the bot,
until /api/bot/start arrives (`resume()`) or the VM comes back (RELEASE). It shows in `status()["manual_stop"]`. It lives
only in the process's memory: a restart of the backup server (a Render deploy on every push to main) loses it.

Kill_switch: the VM exposes it in /health (`kill_switch`, outside `standby`); the probe reads it and, at the
take, it is copied into this server's engine (only from off to on, never the reverse). If this server
restarts while the VM is already down, it does not know it.

`status()` (/api/status["standby"]): active, checks, takes, releases, primary_ok, last_error,
check_seconds, down_seconds, up_seconds and:

* `last_check_mono`, `last_ok_mono`, `fail_since_mono`, `ok_since_mono` (float or None): the times of
  `Standby.stats()` on the process's monotonic clock, in seconds; useful only as differences between them. They
  used to be called last_check, last_ok, fail_since and ok_since and were seconds of the system clock;
* `last_check_at`, `last_ok_at`, `fail_since_at`, `ok_since_at` (ISO UTC str or None): the same times as dates;

* `gate_skips` (int): orders not sent because the VM was answering;
* `last_gate_at` (ISO UTC str or None): last probe of the order gate;
* `manual_stop` (bool): bot stopped by hand during the outage, the relay does not restart it;
* `probe_error` (str or None): why the last probe failed, only the error type name;
* `take_in_seconds` (float or None): how long until the bot starts here if the VM stays down (None if it does not count);
* `release_in_seconds` (float or None): how long until the bot stops here if the VM stays up (None if it does not count).
"""

from __future__ import annotations

import asyncio
import json
import math
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Union

from utils.logger import get_logger

logger = get_logger(__name__)

TAKE = "take"
RELEASE = "release"
# Reason written in signal["skipped"] when an order does not go out because the VM answers.
GATE_SKIP = "VM active: orders only on the VM"


@dataclass(frozen=True)
class StandbyOptions:
    check_seconds: float = 60      # how often the VM is checked
    down_seconds: float = 180      # VM down for 3 min → the bot starts here
    up_seconds: float = 120        # VM up again for 2 min → the bot stops here
    timeout_seconds: float = 10    # maximum time of a check

    @classmethod
    def from_values(cls, check=None, down=None, up=None, timeout=None) -> "StandbyOptions":
        """Values from the environment variables: empty, non-numeric or negative → defaults."""
        d = cls()

        def pick(value, default):
            try:
                v = float(value)
            except (TypeError, ValueError):
                return default
            return v if math.isfinite(v) and v >= 0 else default

        return cls(
            # at least 5 s between two checks: with 0 the probe would call the VM with no pause
            check_seconds=max(5.0, pick(check, d.check_seconds)),
            down_seconds=pick(down, d.down_seconds),
            up_seconds=pick(up, d.up_seconds),
            timeout_seconds=pick(timeout, d.timeout_seconds),
        )


class Standby:
    """Pure part, with no timer or network: check(ok, now) after each VM check → TAKE, RELEASE or None."""

    def __init__(self, opts: StandbyOptions = StandbyOptions()) -> None:
        self.o = opts
        self.active = False           # True = the bot belongs to Render
        self.ok_since: float | None = None
        self.fail_since: float | None = None
        self.checks = 0
        self.last_check: float | None = None
        self.last_ok: float | None = None
        self.takes = 0
        self.releases = 0

    def check(self, ok: bool, now: float) -> str | None:
        if not isinstance(now, (int, float)) or not math.isfinite(now):
            return None
        self.checks += 1
        self.last_check = now
        if ok:
            self.last_ok = now
            self.fail_since = None
            if self.ok_since is None:
                self.ok_since = now
            if self.active and now - self.ok_since >= self.o.up_seconds:
                self.active = False
                self.releases += 1
                return RELEASE
            return None
        self.ok_since = None
        if self.fail_since is None:
            self.fail_since = now
        if not self.active and now - self.fail_since >= self.o.down_seconds:
            self.active = True
            self.takes += 1
            return TAKE
        return None

    def stats(self) -> dict:
        return {
            "active": self.active, "checks": self.checks, "last_check": self.last_check, "last_ok": self.last_ok,
            "fail_since": self.fail_since, "ok_since": self.ok_since, "takes": self.takes, "releases": self.releases,
        }


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _error_name(exc: BaseException) -> str:
    """Name of the error type, without the message (which may contain the VM's hostname or IP)."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {int(exc.code)}"
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        return f"URLError({type(reason).__name__})" if isinstance(reason, BaseException) else "URLError"
    return type(exc).__name__


def http_check(url: str, timeout: float) -> tuple[bool, str | None]:
    """(True, None) if the VM answers 2xx; otherwise (False, reason) with only the error type name."""
    req = urllib.request.Request(url, headers={"User-Agent": "QuantTradingSystem-standby"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = int(getattr(resp, "status", 0))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, _error_name(exc)
    return (True, None) if 200 <= code < 300 else (False, f"HTTP {code}")


def http_check_flags(url: str, timeout: float) -> tuple[bool, str | None, dict]:
    """
    Like `http_check`, and in addition reads from the body of the VM's /health the `kill_switch` field:
    (ok, reason, {"kill_switch": True | False | None}). None if the body is missing, is not JSON or the field
    is not a boolean: no extra error, the probe stays what it was.
    """
    req = urllib.request.Request(url, headers={"User-Agent": "QuantTradingSystem-standby"})
    flags: dict = {"kill_switch": None}
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = int(getattr(resp, "status", 0))
            if 200 <= code < 300:
                try:
                    value = json.loads(resp.read(65536)).get("kill_switch")
                    flags["kill_switch"] = value if isinstance(value, bool) else None
                except Exception:                 # noqa: BLE001 - body missing or not JSON: no data
                    pass
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, _error_name(exc), flags
    return (True, None, flags) if 200 <= code < 300 else (False, f"HTTP {code}", flags)


def http_probe(url: str, timeout: float) -> bool:
    """True if the VM answers 2xx. Every error (network, timeout, 5xx) counts as VM down."""
    return http_check(url, timeout)[0]


# A probe returns True/False, or (ok, reason) like http_check; if it raises, the VM is down.
Probe = Callable[[str, float], Union[bool, tuple]]


class StandbyRelay:
    """Connects Standby to the engine: starts the bot on TAKE, stops it on RELEASE."""

    def __init__(
        self,
        url: str,
        engine,
        opts: StandbyOptions = StandbyOptions(),
        probe: Probe = http_check_flags,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = url            # contains the VM's IP: never in the logs or in the state
        self.engine = engine
        self.opts = opts
        self.standby = Standby(opts)
        self._probe = probe
        self._clock = clock
        self._task: asyncio.Task | None = None
        self.primary_ok: bool | None = None
        self.last_error: str | None = None
        self.probe_error: str | None = None     # only the error type name, never the address
        self.manual_stop = False                # bot stopped by hand during the outage: it does not restart
        self.vm_kill_switch = False             # last kill_switch seen in the VM's /health
        self.gate_skips = 0
        self.last_gate_at: str | None = None
        # Standby's times as dates (ISO UTC), for /api/status: Standby counts on a monotonic clock.
        self._at: dict[str, str | None] = {"last_check": None, "last_ok": None, "fail_since": None, "ok_since": None}

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def _probe_once(self) -> tuple[bool, str | None]:
        """A synchronous probe of the VM: (does it answer?, reason for the outage). A probe that raises = VM down."""
        try:
            res = self._probe(self._url, self.opts.timeout_seconds)
        except Exception as exc:
            return False, _error_name(exc)
        if isinstance(res, tuple):
            ok = bool(res[0])
            if ok and len(res) > 2 and isinstance(res[2], dict) and isinstance(res[2].get("kill_switch"), bool):
                self.vm_kill_switch = res[2]["kill_switch"]      # always the last value read, even False
            return ok, (None if ok else (str(res[1]) if len(res) > 1 and res[1] else "VM down"))
        return bool(res), (None if res else "VM down")

    async def check_once(self) -> str | None:
        ok, why = await asyncio.to_thread(self._probe_once)
        if ok != self.primary_ok:
            if ok:
                logger.info("Relay: the VM responds")
            else:
                logger.info("Relay: the VM does not respond (%s)", why)
        self.primary_ok = ok
        self.probe_error = why
        mono, wall = self._clock(), _utc_iso()
        action = self.standby.check(ok, mono)
        self._stamp(mono, wall)
        try:
            if action == TAKE:
                logger.warning("Relay: VM down for %ds, the bot starts on this backup server",
                               int(self.opts.down_seconds))
            elif action == RELEASE:
                logger.warning("Relay: VM back up for %ds, the bot stops on this backup server",
                               int(self.opts.up_seconds))
                if self.manual_stop:
                    logger.info("Relay: outage over, manual stop removed")
                self.manual_stop = False
            # reconciliation at every check, not only at changes: a bot started by hand here with the VM up
            # stops, and a bot that died during the outage restarts (not one stopped by hand: manual_stop)
            if action == TAKE:
                self._copy_kill_switch()        # only at the take: «Resume» on this server is not undone
            if self.standby.active and not self.engine.is_running and not self.manual_stop:
                if action != TAKE:
                    logger.warning("Relay: VM still down and bot stopped on this server: restarting it")
                await self.engine.start()
            elif not self.standby.active and self.engine.is_running:
                if action != RELEASE:
                    logger.warning("Relay: the VM has its own bot, stopping the one running here")
                await self.engine.stop()
            self.last_error = None
        except Exception as exc:  # the relay must not die because of an engine error
            self.last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            logger.exception("Relay: action %s failed", action)
        return action

    def _copy_kill_switch(self) -> None:
        """With this server's bot in place of the VM, the VM's kill_switch also applies here."""
        if self.vm_kill_switch and not getattr(self.engine, "kill_switch", True):
            self.engine.kill_switch = True
            logger.warning("Relay: the VM had the kill_switch active (Close everything and stop): no new BUY "
                                                      "on this backup server until Resume is pressed")

    def _stamp(self, mono: float, wall: str) -> None:
        """Dates (ISO UTC) of the Standby times that the check just made has set or removed."""
        st = self.standby
        for name in self._at:
            value = getattr(st, name)
            if value is None:
                self._at[name] = None
            elif value == mono:
                self._at[name] = wall

    # ------------------------------------------------ Order gate and manual stop
    def gate(self) -> str | None:
        """
        To be called (synchronous, in the cycle's thread) right before every order: a fresh probe of the VM.
        If the VM answers it returns `GATE_SKIP` (the order does not go out), otherwise None. It does not change
        `primary_ok` or the relay's timings: take and release stay those of the periodic check.
        """
        self.last_gate_at = _utc_iso()
        ok, _why = self._probe_once()
        if not ok:
            return None
        self.gate_skips += 1
        logger.warning("Relay: the VM responds, order not sent by this backup server")
        return GATE_SKIP

    def hold(self) -> None:
        """Manual stop during the outage: the reconciliation does not restart the bot (until resume or RELEASE)."""
        if self.standby.active and not self.manual_stop:
            self.manual_stop = True
            logger.warning("Relay: bot stopped by hand during the VM outage; not restarting it until "
                                                      "start arrives or the VM returns")

    def resume(self) -> None:
        """Manual start: removes the manual stop."""
        if self.manual_stop:
            logger.info("Relay: bot restarted by hand, manual stop removed")
        self.manual_stop = False

    async def _loop(self) -> None:
        while True:
            await self.check_once()
            await asyncio.sleep(self.opts.check_seconds)

    def start(self) -> None:
        if not self.running:
            self._task = asyncio.create_task(self._loop(), name="standby-relay")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    def _countdowns(self) -> tuple[float | None, float | None]:
        """(seconds to the take, seconds to the release) if the VM stays as it is; None where it does not count."""
        s, now = self.standby, self._clock()
        take = release = None
        if not s.active and s.fail_since is not None:
            take = round(max(0.0, self.opts.down_seconds - (now - s.fail_since)), 1)
        if s.active and s.ok_since is not None:
            release = round(max(0.0, self.opts.up_seconds - (now - s.ok_since)), 1)
        return take, release

    def status(self) -> dict:
        take, release = self._countdowns()
        stats = self.standby.stats()
        times = {}
        for name in self._at:
            times[f"{name}_mono"] = stats.pop(name)
            times[f"{name}_at"] = self._at[name]
        return {**stats, **times, "primary_ok": self.primary_ok, "last_error": self.last_error,
                "check_seconds": self.opts.check_seconds, "down_seconds": self.opts.down_seconds,
                "up_seconds": self.opts.up_seconds, "gate_skips": self.gate_skips,
                "last_gate_at": self.last_gate_at, "manual_stop": self.manual_stop,
                "probe_error": self.probe_error, "take_in_seconds": take, "release_in_seconds": release}
