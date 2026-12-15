# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
utils/dataset_store.py
======================
Archive of the data of the latest runs: with `dataset=<fingerprint>` a
backtest or a study repeats the run on the same data without downloading them again.

Server only (not in the static site's `PY_FILES`). One file per fingerprint, `<sha>.npz` in a folder
with 0700 permissions, written with `np.savez_compressed` and read with `np.load(allow_pickle=False)`: no
pickle, so a tampered file cannot run code. Contents:

* `index_ns`: the index as 64-bit integers in nanoseconds (int64);
* the OHLCV columns present, in float64, as `col_<name>` arrays;
* `meta`: JSON string {"v": 1, "sha256", "symbol", "interval", "period", "data_source", "rows",
  "first", "last", "saved_at", "columns", "index_name", "index_unit"}.

The key is the fingerprint (`dataset_sha256`): a file is used only if its metadata has the same
symbol (case-insensitive), interval and period, already resolved, as the request. With different
metadata the file is not used, even if the data would be the same (for example `period=max` against `10y`
when Yahoo gives the same history): it falls through to today's data and, if the fingerprint does not match, to the 404.

Security and limits:

* the archive considers only its own files, `<64 hex>.npz` and `<64 hex>.<16 hex>.tmp`
  (same regex for reading, cleaning and scanning): the other files in the folder are never touched;
* the folder: if it is missing the archive creates it with 0700 permissions; a folder that already exists is used only if
  it is a real folder (not a link), owned by the process's user and without permissions for group and others
  (`mode & 0o077 == 0`), otherwise the archive switches itself off with the reason in the log and the permissions are not changed.
  If the folder disappears while the server runs, the next save recreates it with the same rule;
* the file name comes only from a fingerprint that passes `DATASET_RE` (64 characters 0-9 a-f): no
  path chosen by the caller; the file must be directly in the folder and not be a symbolic link;
* atomic write (`<sha>.<token>.tmp` then `os.replace`) under a lock: backtests run in concurrent
  threads; if the file is already there and reads fine only the time is updated (LRU), otherwise it is rewritten;
* reading: different metadata (symbol, interval, period) → None; recomputed fingerprint different, unreadable
  file or invalid metadata (for example `data_source` is not a text of 1 to 40 characters among
  letters, digits, spaces and `()._-`) → file removed, WARNING, None;
* a folder rejected during a save writes a WARNING only when the reason changes; a
  successful save resets the reason, so a new fault comes back in the log;
* after every save the least recently used files are removed while above `max_files` or
  `max_bytes`; the file just written is not touched. At startup the `*.tmp` older than an hour are removed.

The data is not persistent: the default folder is temporary (`/tmp/qts-datasets` in the container) and
is lost at every deploy. An archive error never makes a request fail: `save` returns False
and `load` None.
"""

from __future__ import annotations

import json
import os
import re
import stat
import secrets
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd

from utils.logger import get_logger
from web.report import DATASET_RE, OHLCV, dataset_sha256

logger = get_logger("quant.datasets")

FORMAT_VERSION = 1
TMP_MAX_AGE_SECONDS = 3600.0
DEFAULT_DIR_NAME = "qts-datasets"
OFF_VALUES = ("", "off")
# Only the archive's files: everything else in the folder is not read, cleaned or counted.
NPZ_NAME = re.compile(r"[0-9a-f]{64}\.npz")
TMP_NAME = re.compile(r"[0-9a-f]{64}\.[0-9a-f]{16}\.tmp")
# A file's `data_source`: it ends up in the response and in the logs, so only a short, plain text.
DATA_SOURCE_RE = re.compile(r"[A-Za-z0-9 ()._-]{1,40}")


class DatasetStore:
    """Archive of the runs' data; `root` None = off (`load` gives None, `save` does not write)."""

    def __init__(self, root: Path | str | None, max_files: int, max_bytes: int, clock=time.time) -> None:
        self.max_files = int(max_files)
        self.max_bytes = int(max_bytes)
        self._clock = clock
        self._lock = threading.Lock()
        self._save_refused: str | None = None           # last reason written to the log (one per reason)
        self.root: Path | None = None
        self.disabled_reason: str | None = "archive off (DATASET_DIR empty or off)"
        if root is None:
            return
        root = Path(root)
        reason = self._prepare(root)
        if reason is None:
            try:
                probe = root / f".probe.{secrets.token_hex(4)}.tmp"
                probe.write_bytes(b"")                  # writable folder? better to know at once
                probe.unlink()
            except OSError as exc:
                reason = f"folder {root} not usable ({type(exc).__name__}: {exc})"
        if reason is not None:
            self.disabled_reason = reason
            logger.warning("Backtest data archive off: %s", reason)
            return
        self.root = root
        self.disabled_reason = None
        self._remove_old_tmp()

    @staticmethod
    def _prepare(root: Path) -> str | None:
        """
        Folder ready: None, otherwise the reason. If missing it creates it (0700); if it already exists it must be a
        real folder, owned by the process's user and without permissions for group and others. It never changes the
        permissions of a folder it did not create.
        """
        try:
            root.parent.mkdir(parents=True, exist_ok=True)
            try:
                root.mkdir(mode=0o700)
                if os.name == "posix":
                    os.chmod(root, 0o700)               # the archive created it: 0700 whatever the umask
                return None
            except FileExistsError:
                pass
            st = os.lstat(root)
        except OSError as exc:
            return f"folder {root} not usable ({type(exc).__name__}: {exc})"
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return f"{root} is not a folder (or is a symbolic link)"
        if os.name == "posix":
            if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
                return f"the folder {root} belongs to another user (uid {st.st_uid})"
            if st.st_mode & 0o077:
                return (f"the folder {root} already exists with permissions {stat.S_IMODE(st.st_mode):04o}: "
                                                "0700 (server user only) is required; fix them or set another DATASET_DIR")
        return None

    @classmethod
    def from_settings(cls, cfg) -> DatasetStore:
        """DATASET_DIR: `auto` = the system's temporary folder + qts-datasets; empty or `off` = off."""
        raw = str(cfg.dataset_dir or "").strip()
        if raw.lower() in OFF_VALUES:
            root = None
        elif raw.lower() == "auto":
            root = Path(tempfile.gettempdir()) / DEFAULT_DIR_NAME
        else:
            root = Path(raw)
        return cls(root, int(cfg.dataset_max_files), int(cfg.dataset_max_mb) * 1024 * 1024)

    @property
    def enabled(self) -> bool:
        return self.root is not None

    def describe(self) -> str:
        """Line for the log at startup."""
        if self.root is None:
            return f"Backtest data not saved: {self.disabled_reason}"
        return (f"Backtest data saved in {self.root} (at most {self.max_files} files and "
                                f"{self.max_bytes / (1024 * 1024):g} MB; not persistent: lost at every deploy)")

    # ------------------------------------------------------------------ paths
    def _path(self, sha) -> Path | None:
        """Path of a valid fingerprint's file, otherwise None (without touching the filesystem)."""
        if self.root is None or not isinstance(sha, str) or not DATASET_RE.fullmatch(sha):
            return None
        path = self.root / f"{sha}.npz"
        if path.parent != self.root:                    # does not happen with DATASET_RE, but it costs nothing
            return None
        return path

    def _own(self, pattern: re.Pattern) -> list[Path]:
        """Files of the folder with an archive name (regex, not glob): the others are not touched."""
        try:
            names = os.listdir(self.root)
        except OSError:
            return []
        return [self.root / name for name in names if pattern.fullmatch(name)]

    def _remove_old_tmp(self) -> None:
        limit = self._clock() - TMP_MAX_AGE_SECONDS
        for tmp in self._own(TMP_NAME):
            try:
                if not tmp.is_symlink() and tmp.is_file() and tmp.stat().st_mtime < limit:
                    tmp.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------ reading
    def load(self, sha, symbol: str, interval: str, period: str) -> tuple[pd.DataFrame, dict] | None:
        """(data, meta) of the fingerprint for that symbol, interval and period; None if missing or not valid."""
        path = self._path(sha)
        if path is None:
            return None
        with self._lock:
            try:
                if path.is_symlink() or not path.is_file():
                    return None
                data, meta = self._read(path)
            except Exception as exc:                    # damaged or non-npz file: removed, and downloaded again
                self._drop(path, sha, f"unreadable ({type(exc).__name__})")
                return None
            if (str(meta.get("symbol", "")).upper() != str(symbol).upper() or meta.get("interval") != interval
                    or meta.get("period") != period):
                return None
            if meta.get("sha256") != sha or dataset_sha256(data) != sha:
                self._drop(path, sha, "fingerprint different from the name's")
                return None
            self._touch(path)
        return data, meta

    @staticmethod
    def _read(path: Path) -> tuple[pd.DataFrame, dict]:
        with np.load(path, allow_pickle=False) as z:
            meta = json.loads(str(z["meta"][()]))
            if not isinstance(meta, dict) or meta.get("v") != FORMAT_VERSION:
                raise ValueError("unknown file version")
            source = meta.get("data_source")
            if not isinstance(source, str) or not source.strip() or not DATA_SOURCE_RE.fullmatch(source):
                raise ValueError("data_source missing or invalid")
            columns = meta["columns"]
            if not isinstance(columns, list) or not set(columns) <= set(OHLCV):
                raise ValueError("invalid columns")
            stamps = z["index_ns"]
            if stamps.dtype != np.int64:
                raise ValueError("invalid index")
            index = pd.DatetimeIndex(stamps.astype("datetime64[ns]"), name=meta.get("index_name"))
            unit = meta.get("index_unit")
            if unit in ("s", "ms", "us", "ns") and unit != "ns":
                index = index.as_unit(unit)
            values = {}
            for name in columns:
                arr = z[f"col_{name}"]
                if arr.dtype != np.float64 or arr.shape != stamps.shape:
                    raise ValueError(f"invalid column {name}")
                values[name] = arr
        if meta.get("rows") != len(index):
            raise ValueError("rows different from the declared ones")
        return pd.DataFrame(values, index=index, columns=columns), meta

    def _drop(self, path: Path, sha: str, why: str) -> None:
        logger.warning("Data archive: file %s… %s, removed", sha[:12], why)
        try:
            path.unlink()
        except OSError:
            pass

    def _touch(self, path: Path) -> None:
        now = self._clock()
        try:
            os.utime(path, (now, now))
        except OSError:
            pass

    # ------------------------------------------------------------------ writing
    def save(self, data: pd.DataFrame, sha, meta: dict) -> bool:
        """
        Saves the data with its fingerprint `sha` (= `dataset_sha256(data)`) and the request's metadata
        (`symbol`, `interval`, `period`, `data_source`). True if the file exists after the call.
        Data that would not come back identical (non-temporal or time-zoned index, columns outside OHLCV)
        is not saved.
        """
        path = self._path(sha)
        if path is None:
            return False
        if not self._storable(data):
            logger.debug("Data archive: %s… not saved (non-time index or with time zone, or columns "
                                                  "other than float64 OHLCV: it would not come back identical)", sha[:12])
            return False
        with self._lock:
            # Same rule as at startup on every save: if the folder has disappeared it is recreated (0700); if it was
            # remade by others, opened up or replaced by a link, nothing is written.
            # WARNING only when the reason changes: /api/logs is public and must not be filled at every backtest.
            reason = self._prepare(self.root)
            if reason is not None:
                if reason != self._save_refused:
                    self._save_refused = reason
                    logger.warning("Data archive: saves suspended: %s (warning written once per "
                                                                      "reason)", reason)
                return False
            if not path.is_symlink() and path.is_file() and self._valid(path, sha):
                self._touch(path)                       # already saved and readable: only more recent
                self._save_refused = None
                return True
            tmp = self.root / f"{sha}.{secrets.token_hex(8)}.tmp"
            try:
                self._write(tmp, data, sha, meta)
                os.replace(tmp, path)                   # on a symbolic link it replaces the link, not the target
                self._touch(path)
            except Exception:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            self._evict(keep=path)
            self._save_refused = None                   # fine again: a new fault comes back in the log
        return True

    def _valid(self, path: Path, sha: str) -> bool:
        """Does the existing file read correctly and have the fingerprint of its name? Otherwise `save` rewrites it."""
        try:
            data, meta = self._read(path)
        except Exception:
            return False
        return meta.get("sha256") == sha and dataset_sha256(data) == sha

    @staticmethod
    def _storable(data: pd.DataFrame) -> bool:
        index = data.index
        return (isinstance(index, pd.DatetimeIndex) and index.tz is None and len(data) > 0
                and list(data.columns) == [c for c in OHLCV if c in data.columns]
                and all(data[c].dtype == np.float64 for c in data.columns))

    def _write(self, tmp: Path, data: pd.DataFrame, sha: str, meta: dict) -> None:
        index = data.index
        info = {
            "v": FORMAT_VERSION, "sha256": sha, "symbol": str(meta.get("symbol", "")).upper(),
            "interval": meta.get("interval"), "period": meta.get("period"),
            "data_source": meta.get("data_source"), "rows": int(len(data)),
            "first": index[0].isoformat(), "last": index[-1].isoformat(), "saved_at": self._clock(),
            "columns": list(data.columns), "index_name": index.name if isinstance(index.name, str) else None,
            "index_unit": getattr(index, "unit", "ns"),
        }
        arrays = {"index_ns": np.asarray(index.as_unit("ns").asi8, dtype=np.int64),
                  "meta": np.array(json.dumps(info, ensure_ascii=False))}
        for name in data.columns:
            arrays[f"col_{name}"] = data[name].to_numpy(dtype=np.float64, copy=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            np.savez_compressed(fh, **arrays)

    def _evict(self, keep: Path) -> None:
        """Remove the least recently used files while above the limits; `keep` stays."""
        files = []
        for p in self._own(NPZ_NAME):
            try:
                if p.is_symlink() or not p.is_file():
                    continue
                st = p.stat()
            except OSError:
                continue
            files.append((st.st_mtime, p.name, p, st.st_size))
        files.sort()
        count, total = len(files), sum(f[3] for f in files)
        for _, _, p, size in files:
            if count <= self.max_files and total <= self.max_bytes:
                break
            if p == keep:
                continue
            try:
                p.unlink()
            except OSError:
                continue
            count, total = count - 1, total - size
