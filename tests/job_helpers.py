# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
Test functions for background computations (tests/test_jobs.py).

The child process (`python -m web.job_worker`) runs them only if the tests' JobManager
adds them to the list of allowed functions (`extra_funcs`): in production they are not allowed.
"""

from __future__ import annotations

import os
import time

NAMES = ("add", "sleep", "crash", "env", "fail_value", "fail_runtime", "big", "noisy", "unpicklable", "nan")
FUNCS = tuple(f"tests.job_helpers:{name}" for name in NAMES)


def add(a, b):
    return {"sum": a + b}


def sleep(seconds: float):
    time.sleep(seconds)
    return {"slept": seconds}


def crash(code: int):
    os._exit(code)


def env():
    """Variables and priority seen by the child (nice = None where os.nice does not exist, as on Windows)."""
    keys = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS",
            "PYTHONDONTWRITEBYTECODE", "CONTROL_API_KEY", "STANDBY_PRIMARY_URL")
    return {"env": {k: os.environ.get(k) for k in keys},
            "nice": os.nice(0) if hasattr(os, "nice") else None, "pid": os.getpid()}


def fail_value(text: str):
    raise ValueError(text)


def fail_runtime(text: str):
    raise RuntimeError(text)


def big(n: int):
    """A large result (a few MB of JSON), like an intraday backtest with curve and trades."""
    return {"values": [i * 0.5 for i in range(n)], "note": "it is large"}


def noisy():
    """Writes to stdout from Python and from C (fd 1): the response to the parent must not be polluted."""
    print("noise from print")
    os.write(1, b"noise on descriptor 1\n")
    return {"ok": True}


def unpicklable():
    """A result that pickle cannot serialize: the child answers 502 with the name of the computation."""
    return {"f": lambda: None}


def nan():
    """A result with NaN: the strict JSON encoding (allow_nan=False) rejects it."""
    return {"x": float("nan")}
