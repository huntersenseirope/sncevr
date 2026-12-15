# free signals: https://194-242-56-10.sslip.io/m/gh
"""
utils/logger.py
===============
Centralized logging.

Besides the stream to stdout (which Docker collects: `docker logs quanttradingsystem`),
we keep the last N records in memory in a circular buffer, so that
they can be exposed via the API (`GET /logs`) and shown in the web dashboard.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections import deque
from datetime import datetime, timezone

_LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"


class InMemoryLogHandler(logging.Handler):
    """Thread-safe handler that keeps the last `capacity` logs as dicts."""

    def __init__(self, capacity: int = 500) -> None:
        super().__init__()
        self._records: deque[dict] = deque(maxlen=capacity)
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            entry = {
                "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
            }
            with self._lock:
                self._records.append(entry)
        except Exception:  # pragma: no cover - a handler must never raise
            self.handleError(record)

    def get_logs(self, limit: int = 100, level: str | None = None) -> list[dict]:
        with self._lock:
            records = list(self._records)
        if level:
            min_level = logging.getLevelName(level.upper())
            if isinstance(min_level, int):
                records = [r for r in records if logging.getLevelName(r["level"]) >= min_level]
        return records[-limit:]


memory_handler = InMemoryLogHandler()
_configured = False


def setup_logging(level: str = "INFO") -> None:
    """Configures the root logger (idempotent)."""
    global _configured
    if _configured:
        return
    root = logging.getLogger()
    root.setLevel(level)

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(logging.Formatter(_LOG_FORMAT))
    memory_handler.setFormatter(logging.Formatter(_LOG_FORMAT))

    root.addHandler(stream)
    root.addHandler(memory_handler)

    # We reduce the noise of external libraries.
    for noisy in ("urllib3", "yfinance", "peewee"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _configured = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
