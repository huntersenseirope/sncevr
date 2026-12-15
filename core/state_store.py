"""
core/state_store.py
===================
Optional archive of the bot: a SQLite file (the standard library's `sqlite3`)
with account, orders, equity and signals, so a restart of the process does not reset the paper
broker. It is turned on with `STATE_DB_PATH` (empty = off: state only in memory, as always).

Tables (version 1, in `meta`):

* `meta(key, value)`: `version` = 1.
* `snapshots`: a single row: `broker_state` (JSON of `PaperBroker.to_state()`, rewritten only
  when it changes), `signal_history`, `last_signal`, `risk_state` (protections, or NULL),
  `last_rejection`, `cycles`, `saved_at`.
* `orders`: one order per row (executed and rejected), keyed by the order id. At every write
  all the orders of the account state not yet archived are added: a cycle whose
  write did not succeed does not lose its orders.
* `equity_snapshots`: one row per cycle on real data (like the bot's `equity.csv` without a VM); rows
  older than `EQUITY_KEEP_DAYS` days are deleted (once every `PRUNE_EVERY` writes).
  `order_reason` is the reason of an executed order that does not come from the signal (`risk_stop_loss`):
  in an older archive the column is added on opening (empty in the old rows). It is read with
  `equity_rows` (GET /api/bot/equity).
* `signals`: a row only when the signal key, action, suspended orders or protections
  note change (on the VM, one cycle per minute, it is about one row per candle).

Rules:

* **One transaction per cycle** (`record_cycle`): either the whole cycle is written, or nothing. WAL
  journal with `synchronous=NORMAL`: readers do not block writers; after a power cut
  the last cycles may be lost, but the file is never corrupted. WAL does not work on network
  filesystems (NFS, SMB): the file goes on a local disk. Backup with `sqlite3`'s `.backup`,
  not by copying the file while the bot writes.
* **A single owner**: an exclusive lock (`flock`, or `msvcrt` on Windows) on `<file>.lock`
  for the whole life of the process. A second process on the same archive does not open it: orders
  suspended with the reason.
* **The file is the one that was opened**: before every write the device and inode of the
  path are compared with those at opening. If the file is missing or has been replaced, the write is not done
  (it would go to an unlinked file and the restart would start from a new account): error in the state and
  orders suspended.
* **A write error does not stop the bot**: `record_cycle` raises the real error (the ROLLBACK
  is done only if the transaction is still open), the engine records it in the logs and in
  `/api/status["state_db"]` (`last_error`, `failed_writes`) and the cycle stays valid.
* **An unreadable archive is never replaced with a new account**: `open`/`load` raise
  `StateStoreError` and the engine suspends the orders with that reason, without writing to the file. This also holds
  for an empty file (0 bytes) that already existed and for an archive without a snapshot but with
  orders, equity or signals: only the file created by `open` or an archive with all the
  tables empty (created by the bot, which stopped before the first cycle) is new.

The public texts (`status`, suspension reasons) give only the file name, not the path.
The module imports neither `config` nor the engine; the engine imports it only when the archive is on.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
LOST_ARCHIVE_WARNING = "archive missing but lock present: possible loss of the archive"
EQUITY_KEEP_DAYS = 365          # equity_snapshots rows kept (on the VM ~525,000 rows a year)
PRUNE_EVERY = 1_000             # equity_snapshots cleanup every so many writes (and at the first)
_monotonic = time.monotonic     # clock for the months' read times (the tests replace it)

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS snapshots (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        saved_at TEXT NOT NULL,
        broker_state TEXT NOT NULL,
        signal_history TEXT NOT NULL,
        last_signal TEXT,
        risk_state TEXT,
        last_rejection TEXT,
        cycles INTEGER NOT NULL,
        kill_switch INTEGER NOT NULL DEFAULT 0,
        uncertain_symbols TEXT,
        approvals TEXT)""",
    """CREATE TABLE IF NOT EXISTS orders (
        id TEXT PRIMARY KEY,
        timestamp TEXT, symbol TEXT, side TEXT, quantity REAL, price REAL, status TEXT,
        reason TEXT, reference_price REAL, fee_bps REAL, raw TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS equity_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT, price REAL, cash REAL, equity REAL, position REAL, action TEXT,
        data_source TEXT, orders_blocked TEXT, order_reason TEXT)""",
    "CREATE INDEX IF NOT EXISTS equity_snapshots_timestamp ON equity_snapshots (timestamp)",
    """CREATE TABLE IF NOT EXISTS signals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        evaluated_at TEXT, bar TEXT, signal INTEGER, action TEXT, orders_blocked TEXT,
        risk_note TEXT, payload TEXT NOT NULL)""",
)
_HISTORY_TABLES = ("orders", "equity_snapshots", "signals")
EQUITY_COLUMNS = ("timestamp", "price", "cash", "equity", "position", "action", "data_source", "orders_blocked",
                  "order_reason")


# Bot months (rule in core/bot_months.py): valid rows as `STAMP_RE` and the numbers of
# `month_digests`. Timestamp text `YYYY-MM-DDTHH:MM:SS` with month 01-12, then a tail that, once the final `Z` or `+00:00`
# is removed, is empty or a fraction `.` + 1-9 digits; equity a finite number >= 0, price a finite number > 0 (NaN in
# SQLite is NULL, 9e999 is +Inf). For each month the first and last valid row (by id) in a single result row.
_MONTHS_SQL = """
WITH stamped AS (
    SELECT id, timestamp, data_source,
           CASE WHEN substr(timestamp, 20) GLOB '*Z' THEN substr(timestamp, 20, length(timestamp) - 20)
                WHEN substr(timestamp, 20) GLOB '*+00:00' THEN substr(timestamp, 20, length(timestamp) - 25)
                ELSE substr(timestamp, 20) END AS frac
    FROM equity_snapshots
    WHERE typeof(timestamp) = 'text'
      AND timestamp GLOB '[0-9][0-9][0-9][0-9]-[01][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*'
      AND substr(timestamp, 6, 2) BETWEEN '01' AND '12'
      AND typeof(equity) IN ('integer', 'real') AND equity >= 0 AND equity < 9e999
      AND typeof(price) IN ('integer', 'real') AND price > 0 AND price < 9e999
),
months AS (
    SELECT substr(timestamp, 1, 7) AS m, MIN(id) AS lo, MAX(id) AS hi, COUNT(*) AS n,
           SUM(CASE WHEN data_source = 'mock' THEN 1 ELSE 0 END) AS mock
    FROM stamped
    WHERE frac = '' OR (length(frac) BETWEEN 2 AND 10 AND substr(frac, 1, 1) = '.'
                        AND NOT substr(frac, 2) GLOB '*[^0-9]*')
    GROUP BY m
)
SELECT months.m, months.n, months.mock, a.timestamp, a.equity, a.price, b.timestamp, b.equity, b.price
FROM months JOIN equity_snapshots AS a ON a.id = months.lo JOIN equity_snapshots AS b ON b.id = months.hi
ORDER BY months.m"""


class StateStoreError(RuntimeError):
    """Archive that cannot be opened, is unreadable or is no longer the one opened: orders suspended, file untouched."""


def _read_only(exc: BaseException) -> bool:
    """SQLite error for a read-only file (or disk)."""
    name = str(getattr(exc, "sqlite_errorname", "") or "")
    return name.startswith("SQLITE_READONLY") or "readonly database" in str(exc).lower()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dumps(value: Any) -> str:
    # Like the bot's status.json without a VM: default=str for non-JSON types, NaN allowed (json rereads it).
    return json.dumps(value, default=str, ensure_ascii=False)


def _loads(name: str, raw: Any, kind: type | tuple | None = None) -> Any:
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise StateStoreError(f"{name} is not valid JSON ({exc})") from exc
    if kind is not None and value is not None and not isinstance(value, kind):
        raise StateStoreError(f"{name} of type {type(value).__name__}")
    return value


def _lenient_loads(raw: Any) -> Any:
    """JSON of a non-essential field (pending orders): unreadable = absent, never a suspended archive."""
    try:
        return json.loads(raw) if raw is not None else None
    except (TypeError, ValueError):
        logger.warning("the archive's approvals are unreadable: discarded")
        return None


# Lock errors that mean «busy» (the others: the filesystem does not support it, ENOLCK...).
_BUSY = {errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES, getattr(errno, "EDEADLOCK", errno.EDEADLK)}


def _lock_file(fh) -> str | None:
    """
    Exclusive non-blocking lock on `fh`: None if taken, "busy" if someone else already holds it,
    otherwise the error text (filesystem without locks: ENOLCK, ENOTSUP, ...).
    """
    try:
        import fcntl
    except ImportError:                                   # Windows
        import msvcrt
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return None
        except OSError as exc:
            return "busy" if exc.errno in _BUSY else f"{exc.strerror or exc} (errno {exc.errno})"
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return None
    except OSError as exc:
        # On Linux flock gives EWOULDBLOCK (= EAGAIN) even for another descriptor of the same process.
        return "busy" if exc.errno in _BUSY else f"{exc.strerror or exc} (errno {exc.errno})"


def _signal_mark(signal: dict) -> str:
    """What makes a signal «new» for the `signals` table."""
    return _dumps([signal.get("signal_key"), signal.get("action"), signal.get("orders_blocked"),
                   signal.get("risk_note")])


class StateStore:
    """
    A SQLite file for the bot. `open` takes the lock, creates the tables if the file is new and checks
    the version; `load` returns the last snapshot (None if the archive is new); `record_cycle`
    writes a cycle in one transaction. The state (`status`) is read without touching the file.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self.name = os.path.basename(path) or path
        self._con: Any = None
        self._lock = threading.Lock()
        self._lock_fh = None
        self._identity: tuple[int, int] | None = None
        self._created = False
        self._known_orders: set[str] = set()
        self._last_broker_json: str | None = None
        self._last_signal_mark: str | None = None
        self.loaded = False
        self.loaded_cycles: int | None = None
        self.writes = 0
        self.broker_writes = 0
        self.failed_writes = 0
        # (lock wait, read with the lock held) in seconds of the last successful equity_month_digests
        self.last_months_read: tuple[float, float] | None = None
        self.last_write_at: str | None = None
        self.last_error: str | None = None
        self.suspended: str | None = None
        self.warning: str | None = None          # warning that does not suspend the orders

    def public(self, exc: BaseException | str) -> str:
        """
        Text for /api/status: the archive's path (as written or absolute) becomes the file
        name and its folder followed by the separator disappears. The folder alone is never touched: with
        `./bot.db` all the dots would disappear, with `data/bot.db` «database» would become «base».
        """
        text = str(exc)
        for whole in sorted({os.path.abspath(self.path), self.path}, key=len, reverse=True):
            text = text.replace(whole, self.name)
        folder = os.path.dirname(self.path)
        if folder not in ("", "."):
            for sep in {os.sep, os.altsep or os.sep}:   # on Windows also «/»
                text = text.replace(folder + sep, "")
        return text

    # ------------------------------------------------------------ Opening
    def open(self) -> None:
        """
        Opens (or creates) the file. `StateStoreError` if it cannot, if another process is using it, if it is
        empty without having just been created or if it is not an archive of the bot of this version.
        """
        existed = os.path.exists(self.path)
        lock_path = self.path + ".lock"
        if not existed and os.path.exists(lock_path):
            # The lock stays after every start: lock without an archive = the archive was there and has vanished
            # (deleted or moved). The new file is legitimate, so the orders do not stop,
            # but it must be said: the account restarts from the initial capital.
            self.warning = LOST_ARCHIVE_WARNING
            logger.warning("Archive %s: %s (starting from a new account).", self.name, LOST_ARCHIVE_WARNING)
        if existed and os.path.isfile(self.path) and os.path.getsize(self.path) == 0:
            raise StateStoreError(f"the file {self.name} exists but is empty (0 bytes): it is not an archive "
                                                                    "just created by the bot, it may be a lost account")
        folder = os.path.dirname(self.path) or "."
        if not os.path.isdir(folder):
            raise StateStoreError(f"the folder of {self.name} does not exist")
        # A single owner: exclusive lock on a file next to the archive (not on the
        # database file: SQLite uses POSIX locks, which would be lost by closing another descriptor).
        try:
            fh = open(lock_path, "a+b")
        except OSError as exc:
            raise StateStoreError(f"lock of {self.name} cannot be opened: {self.public(exc)}") from exc
        problem = _lock_file(fh)
        if problem == "busy":
            fh.close()
            raise StateStoreError(f"archive {self.name} already in use by another process or by another engine "
                                                                    "of this process (exclusive lock taken): only one bot per archive")
        if problem is not None:
            fh.close()
            raise StateStoreError(f"the filesystem does not support the lock: {self.public(problem)}; without a lock two "
                                                                    f"bots could write to {self.name} (a local disk is required)")
        try:
            self._open_db(existed)
        except BaseException:
            fh.close()
            raise
        self._lock_fh = fh
        st = os.stat(self.path)
        self._identity = (st.st_dev, st.st_ino)

    def _open_db(self, existed: bool) -> None:
        try:
            # The cycle runs in an asyncio.to_thread thread, not always the same one: the lock is enough.
            con = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        except sqlite3.Error as exc:
            raise StateStoreError(f"archive {self.name} cannot be opened: {self.public(exc)}") from exc
        try:
            # First look at what is there (a non-SQLite file already raises here), then switch to WAL:
            # a SQLite file that is not the bot's must not change even in the header.
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "meta" in tables:
                row = con.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
                if row is None or row[0] != str(SCHEMA_VERSION):
                    raise StateStoreError(f"archive of an unsupported version: {row[0] if row else None!r} "
                                                                                    f"(expected {SCHEMA_VERSION})")
            elif tables:
                raise StateStoreError(f"the file {self.name} is not a bot archive (tables {sorted(tables)})")
            mode = con.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                raise StateStoreError(f"archive {self.name} without a WAL journal (mode {mode!r})")
            con.execute("PRAGMA synchronous=NORMAL")
            if not tables:
                con.execute("BEGIN")
                for sql in _SCHEMA:
                    con.execute(sql)
                con.execute("INSERT INTO meta (key, value) VALUES ('version', ?)", (str(SCHEMA_VERSION),))
                con.execute("COMMIT")
                self._created = not existed
            else:
                # Archives from before: kill_switch and uncertain_symbols columns added
                # (kill_switch 0 and no blocked symbol in the older rows).
                snap_cols = {r[1] for r in con.execute("PRAGMA table_info(snapshots)")}
                if "snapshots" in tables and "kill_switch" not in snap_cols:
                    con.execute("ALTER TABLE snapshots ADD COLUMN kill_switch INTEGER NOT NULL DEFAULT 0")
                if "snapshots" in tables and "uncertain_symbols" not in snap_cols:
                    con.execute("ALTER TABLE snapshots ADD COLUMN uncertain_symbols TEXT")
                # Archives from before: approvals column (waiting orders), empty in the earlier rows.
                if "snapshots" in tables and "approvals" not in snap_cols:
                    con.execute("ALTER TABLE snapshots ADD COLUMN approvals TEXT")
            if tables and "equity_snapshots" in tables:
                # Older archive: order_reason column added (empty in the older rows).
                columns = {r[1] for r in con.execute("PRAGMA table_info(equity_snapshots)")}
                if "order_reason" not in columns:
                    con.execute("ALTER TABLE equity_snapshots ADD COLUMN order_reason TEXT")
        except StateStoreError:
            con.close()
            raise
        except sqlite3.Error as exc:
            con.close()
            if _read_only(exc):
                # For example an older archive that has to be upgraded (order_reason column) on a read-only file or
                # disk: it can be read, but the bot could not write to it.
                raise StateStoreError(f"archive {self.name} read-only: the bot must be able to write to it "
                                                                            f"({self.public(exc)})") from exc
            raise StateStoreError(f"archive {self.name} unreadable: {self.public(exc)}") from exc
        self._con = con

    def close(self) -> None:
        with self._lock:
            if self._con is not None:
                self._con.close()
                self._con = None
            if self._lock_fh is not None:
                self._lock_fh.close()                     # releases the lock
                self._lock_fh = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    # ------------------------------------------------------------ Reading
    def load(self) -> dict | None:
        """
        Last snapshot: {broker_state, signal_history, last_signal, risk_state, last_rejection,
        cycles, saved_at}, or None if the archive is new. `StateStoreError` if it is unreadable or if
        the snapshot is missing but there are orders, equity or signals. The account is verified with
        `PaperBroker.from_state` (the caller does it).
        """
        if self._con is None:
            raise StateStoreError("archive not open")
        try:
            row = self._con.execute(
                "SELECT broker_state, signal_history, last_signal, risk_state, last_rejection, cycles, saved_at, "
                "kill_switch, uncertain_symbols, approvals FROM snapshots WHERE id = 1").fetchone()
            history = {t: self._con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in _HISTORY_TABLES}
            known = {r[0] for r in self._con.execute("SELECT id FROM orders")}
        except sqlite3.Error as exc:
            raise StateStoreError(f"archive {self.name} unreadable: {self.public(exc)}") from exc
        if row is None:
            if any(history.values()):
                raise StateStoreError(f"archive {self.name} without an account snapshot but with history "
                                                                            f"({', '.join(f'{t}: {n}' for t, n in history.items())}): it is not a "
                                                                            "new archive")
            return None
        broker_state, hist, last_signal, risk_state, rejection, cycles, saved_at, kill_switch, uncertain, approvals = row
        if isinstance(cycles, bool) or not isinstance(cycles, int) or cycles < 0:
            raise StateStoreError(f"archive unreadable: cycles={cycles!r}")
        if kill_switch not in (0, 1) or isinstance(kill_switch, bool):
            raise StateStoreError(f"archive unreadable: kill_switch={kill_switch!r}")
        try:
            snap = {
                "broker_state": _loads("broker_state", broker_state, dict),
                "signal_history": _loads("signal_history", hist, list),
                "last_signal": _loads("last_signal", last_signal, dict),
                "risk_state": _loads("risk_state", risk_state, dict),
                "last_rejection": _loads("last_rejection", rejection, list),
                "cycles": cycles,
                "saved_at": saved_at,
                "kill_switch": bool(kill_switch),
                "uncertain_symbols": _loads("uncertain_symbols", uncertain, list) or [],
                "approvals": _lenient_loads(approvals),               # None if never written or unreadable
            }
        except StateStoreError as exc:
            raise StateStoreError(f"archive unreadable: {exc}") from exc
        if snap["broker_state"] is None or snap["signal_history"] is None:
            raise StateStoreError("archive unreadable: snapshot without account or without signal history")
        if not all(isinstance(s, dict) for s in snap["signal_history"]):
            raise StateStoreError("archive unreadable: signal_history with items that are not objects")
        self._known_orders = known
        self._last_broker_json = _dumps(snap["broker_state"])
        if snap["last_signal"] is not None:
            self._last_signal_mark = _signal_mark(snap["last_signal"])
        return snap

    # ------------------------------------------------------------ Writing
    def _check_identity(self) -> None:
        """The path must still be the opened file (same device and inode)."""
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            problem = "the file is missing (deleted or moved while the bot was running)"
        except OSError as exc:
            problem = f"the file cannot be read ({self.public(exc)})"
        else:
            if (st.st_dev, st.st_ino) == self._identity:
                return
            problem = "the file changed (replaced by another while the bot was running)"
        self.suspended = (f"archive {self.name}: {problem}; orders suspended until the archive is checked "
                                                    "and the bot is restarted")
        raise StateStoreError(problem)

    def record_cycle(self, *, broker_state: dict, signal: dict, signal_history: list, risk_state: dict | None,
                     last_rejection: tuple | None, cycles: int, symbol: str, account: dict | None,
                     equity_row: bool, kill_switch: bool = False, uncertain_symbols: list | None = None,
                     approvals: dict | None = None) -> None:
        """
        Writes a cycle in one transaction: snapshot (the account only if it changed), orders not
        yet archived, equity (if `equity_row`: only on real data) and signal (if it changed).
        Raises SQLite's (or JSON's) real error; the caller records it (`failed`) without
        stopping the cycle. If the file is no longer the opened one, it suspends the orders (`suspended`).
        """
        if self._con is None:
            raise StateStoreError("archive not open")
        broker_json = _dumps(broker_state)
        mark = _signal_mark(signal)
        orders = [o for o in list(broker_state.get("orders", [])) + list(broker_state.get("rejected_orders", []))
                  if isinstance(o, dict) and o.get("id") and o["id"] not in self._known_orders]
        with self._lock:
            self._check_identity()
            con = self._con
            con.execute("BEGIN IMMEDIATE")
            try:
                self._write_snapshot(con, None if broker_json == self._last_broker_json else broker_json,
                                     signal_history, signal, risk_state, last_rejection, cycles,
                                     kill_switch, uncertain_symbols)
                self._write_approvals(con, approvals)
                for order in orders:
                    self._insert_order(con, order)
                if equity_row and account is not None:
                    self._insert_equity(con, signal, account, symbol)
                if mark != self._last_signal_mark:
                    self._insert_signal(con, signal)
                if self.writes % PRUNE_EVERY == 0:
                    self._prune(con, _now())
                con.execute("COMMIT")
            except BaseException:
                # After a failed COMMIT (disk full) SQLite may have already rolled the transaction back:
                # a ROLLBACK without a transaction would raise and cover the real error.
                if con.in_transaction:
                    con.execute("ROLLBACK")
                raise
        if broker_json != self._last_broker_json:
            self.broker_writes += 1
        self._last_broker_json = broker_json
        self._last_signal_mark = mark
        self._known_orders.update(o["id"] for o in orders)
        self.writes += 1
        self.last_write_at = _now()
        self.last_error = None

    def record_controls(self, *, broker_state: dict, kill_switch: bool, uncertain_symbols: list,
                        approvals: dict | None = None) -> None:
        """
        Write outside a cycle (unblock, emergency sale, resume): in one
        transaction it updates the snapshot's `kill_switch` and `uncertain_symbols` and, if it changed, the account with the
        new orders. The rest of the snapshot (signals, cycles) stays as it is; without a snapshot it creates an empty one.
        """
        if self._con is None:
            raise StateStoreError("archive not open")
        broker_json = _dumps(broker_state)
        orders = [o for o in list(broker_state.get("orders", [])) + list(broker_state.get("rejected_orders", []))
                  if isinstance(o, dict) and o.get("id") and o["id"] not in self._known_orders]
        flags = (int(bool(kill_switch)), _dumps(list(uncertain_symbols)))
        with self._lock:
            self._check_identity()
            con = self._con
            con.execute("BEGIN IMMEDIATE")
            try:
                if broker_json != self._last_broker_json or not self._has_snapshot(con):
                    if self._has_snapshot(con):
                        con.execute("UPDATE snapshots SET saved_at = ?, broker_state = ?, kill_switch = ?, "
                                    "uncertain_symbols = ? WHERE id = 1", (_now(), broker_json) + flags)
                    else:
                        con.execute("INSERT INTO snapshots (id, saved_at, broker_state, signal_history, cycles, "
                                    "kill_switch, uncertain_symbols) VALUES (1, ?, ?, '[]', 0, ?, ?)",
                                    (_now(), broker_json) + flags)
                else:
                    con.execute("UPDATE snapshots SET saved_at = ?, kill_switch = ?, uncertain_symbols = ? "
                                "WHERE id = 1", (_now(),) + flags)
                self._write_approvals(con, approvals)
                for order in orders:
                    self._insert_order(con, order)
                con.execute("COMMIT")
            except BaseException:
                if con.in_transaction:
                    con.execute("ROLLBACK")
                raise
        if broker_json != self._last_broker_json:
            self.broker_writes += 1
        self._last_broker_json = broker_json
        self._known_orders.update(o["id"] for o in orders)
        self.writes += 1
        self.last_write_at = _now()
        self.last_error = None

    @staticmethod
    def _write_approvals(con, approvals: dict | None) -> None:
        """Waiting orders, in the same transaction; with BOT_MODE=auto (None) the column is not touched."""
        if approvals is not None:
            con.execute("UPDATE snapshots SET approvals = ? WHERE id = 1", (_dumps(approvals),))

    @staticmethod
    def _has_snapshot(con) -> bool:
        return con.execute("SELECT 1 FROM snapshots WHERE id = 1").fetchone() is not None

    def failed(self, exc: BaseException) -> None:
        """Records a failed write (visible in `status`)."""
        self.failed_writes += 1
        self.last_error = f"{type(exc).__name__}: {self.public(exc)}"

    def prune_equity(self, now: str | None = None) -> int:
        """Deletes the equity rows older than `EQUITY_KEEP_DAYS` days; returns how many."""
        with self._lock:
            self._check_identity()
            con = self._con
            con.execute("BEGIN IMMEDIATE")
            try:
                removed = self._prune(con, now or _now())
                con.execute("COMMIT")
            except BaseException:
                if con.in_transaction:
                    con.execute("ROLLBACK")
                raise
        return removed

    @staticmethod
    def _prune(con, now: str) -> int:
        cutoff = (datetime.fromisoformat(now) - timedelta(days=EQUITY_KEEP_DAYS)).isoformat()
        return con.execute("DELETE FROM equity_snapshots WHERE timestamp < ?", (cutoff,)).rowcount

    @staticmethod
    def _write_snapshot(con, broker_json, history, last_signal, risk_state, rejection, cycles,
                        kill_switch=False, uncertain_symbols=None) -> None:
        values = (_now(), _dumps(list(history)), _dumps(last_signal),
                  None if risk_state is None else _dumps(risk_state),
                  None if rejection is None else _dumps(list(rejection)), int(cycles),
                  int(bool(kill_switch)), _dumps(list(uncertain_symbols or [])))
        if broker_json is None:            # account unchanged: the larger JSON is not rewritten
            cur = con.execute("UPDATE snapshots SET saved_at = ?, signal_history = ?, last_signal = ?, "
                              "risk_state = ?, last_rejection = ?, cycles = ?, kill_switch = ?, "
                              "uncertain_symbols = ? WHERE id = 1", values)
            if cur.rowcount == 1:
                return
            raise sqlite3.DatabaseError("snapshot missing in the archive")
        con.execute(
            "INSERT INTO snapshots (id, saved_at, broker_state, signal_history, last_signal, risk_state, "
            "last_rejection, cycles, kill_switch, uncertain_symbols) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET saved_at = excluded.saved_at, broker_state = excluded.broker_state, "
            "signal_history = excluded.signal_history, last_signal = excluded.last_signal, "
            "risk_state = excluded.risk_state, last_rejection = excluded.last_rejection, cycles = excluded.cycles, "
            "kill_switch = excluded.kill_switch, uncertain_symbols = excluded.uncertain_symbols",
            (values[0], broker_json) + values[1:])

    @staticmethod
    def _insert_order(con, order: dict) -> None:
        con.execute(
            "INSERT OR IGNORE INTO orders (id, timestamp, symbol, side, quantity, price, status, reason, "
            "reference_price, fee_bps, raw) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (order.get("id"), order.get("timestamp"), order.get("symbol"), order.get("side"), order.get("quantity"),
             order.get("price"), order.get("status"), order.get("reason"), order.get("reference_price"),
             order.get("fee_bps"), _dumps(order)))

    @staticmethod
    def _insert_equity(con, signal: dict, account: dict, symbol: str) -> None:
        position = (account.get("positions") or {}).get(symbol, 0)
        order = signal.get("order") or {}
        # Only the reason of an executed order (a rejection's is an error message), like equity.csv.
        reason = order.get("reason") if order.get("status") == "filled" else None
        con.execute(
            "INSERT INTO equity_snapshots (timestamp, price, cash, equity, position, action, data_source, "
            "orders_blocked, order_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (signal.get("evaluated_at"), signal.get("close"), account.get("cash"), account.get("equity"), position,
             signal.get("action"), signal.get("data_source"), signal.get("orders_blocked"), reason))

    def equity_rows(self, limit: int) -> list[dict]:
        """Last `limit` rows of equity_snapshots, from the oldest (StateStoreError if it cannot be read)."""
        if self._con is None:
            raise StateStoreError("archive not open")
        try:
            with self._lock:
                rows = self._con.execute(
                    f"SELECT {', '.join(EQUITY_COLUMNS)} FROM equity_snapshots ORDER BY id DESC LIMIT ?",
                    (max(int(limit), 1),)).fetchall()
        except sqlite3.Error as exc:
            raise StateStoreError(f"archive {self.name} unreadable: {self.public(exc)}") from exc
        return [dict(zip(EQUITY_COLUMNS, r)) for r in reversed(rows)]

    def equity_rows_after(self, last_id: int, limit: int = 5000) -> list[tuple[int, dict]]:
        """Up to `limit` rows of equity_snapshots after `last_id`, as (id, row), from the oldest."""
        if self._con is None:
            raise StateStoreError("archive not open")
        try:
            with self._lock:
                rows = self._con.execute(
                    f"SELECT id, {', '.join(EQUITY_COLUMNS)} FROM equity_snapshots WHERE id > ? ORDER BY id LIMIT ?",
                    (int(last_id), max(int(limit), 1))).fetchall()
        except sqlite3.Error as exc:
            raise StateStoreError(f"archive {self.name} unreadable: {self.public(exc)}") from exc
        return [(r[0], dict(zip(EQUITY_COLUMNS, r[1:]))) for r in rows]

    def filled_orders(self) -> list[dict]:
        """Every executed order of the archive, in the order it was written."""
        if self._con is None:
            raise StateStoreError("archive not open")
        try:
            with self._lock:
                rows = self._con.execute("SELECT raw FROM orders WHERE status = 'filled' ORDER BY rowid").fetchall()
        except sqlite3.Error as exc:
            raise StateStoreError(f"archive {self.name} unreadable: {self.public(exc)}") from exc
        return [_loads("order", r[0], dict) for r in rows]

    def equity_month_digests(self) -> tuple[list[dict], int]:
        """
        Per-month summary of equity_snapshots for the bot months: same shape and same rule as
        `core.bot_months.month_digests` over all the rows, but with an aggregate query (on the VM ~525,000 rows
        a year): one row per month with the first and last valid row (by id) plus the total count, under the
        archive's lock. The GLOB does not discard impossible dates (2026-02-30): the engine does not write them.
        `last_months_read` = (lock wait, read with the lock held) in seconds: only the second blocks
        the cycle that writes. StateStoreError if it cannot be read.
        """
        if self._con is None:
            raise StateStoreError("archive not open")
        try:
            asked = _monotonic()
            with self._lock:
                started = _monotonic()
                months = self._con.execute(_MONTHS_SQL).fetchall()
                total = self._con.execute("SELECT COUNT(*) FROM equity_snapshots").fetchone()[0]
                ended = _monotonic()
        except sqlite3.Error as exc:
            raise StateStoreError(f"archive {self.name} unreadable: {self.public(exc)}") from exc
        self.last_months_read = (started - asked, ended - started)
        digests = [{"month": m, "cycles": int(n), "mock_cycles": int(mock),
                    "first": {"timestamp": t0, "equity": float(e0), "price": float(p0)},
                    "last": {"timestamp": t1, "equity": float(e1), "price": float(p1)}}
                   for m, n, mock, t0, e0, p0, t1, e1, p1 in months]
        return digests, int(total) - sum(d["cycles"] for d in digests)

    @staticmethod
    def _insert_signal(con, signal: dict) -> None:
        value = signal.get("signal")
        con.execute(
            "INSERT INTO signals (evaluated_at, bar, signal, action, orders_blocked, risk_note, payload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (signal.get("evaluated_at"), signal.get("timestamp"),
             value if isinstance(value, int) and not isinstance(value, bool) else None,
             signal.get("action"), signal.get("orders_blocked"), signal.get("risk_note"), _dumps(signal)))

    # ------------------------------------------------------------ State
    def status(self) -> dict:
        """For `/api/status["state_db"]`: file name, loading, successful and failed writes."""
        return {"enabled": True, "path": self.name, "loaded": self.loaded, "loaded_cycles": self.loaded_cycles,
                "writes": self.writes, "failed_writes": self.failed_writes, "last_write_at": self.last_write_at,
                "last_error": self.last_error, "suspended": self.suspended, "warning": self.warning}
