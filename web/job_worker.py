# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""
web/job_worker.py
=================
Child process of the background computations: `python -m web.job_worker`.

Server only: it is NOT in `PY_FILES`. The parent (`web.jobs.JobManager`) writes a pickle payload on stdin
`{"func": "module:name", "args", "kwargs", "what"}` and reads from stdout the pickle response
`{"ok": True, "result", "log"}` or `{"ok": False, "status_code", "detail", "log"}`, with the error
rules of `main.run_job` (`web.jobs.error_for`). `log` carries the tracebacks of unexpected errors, which
the parent writes to its log (the child's stderr ends up in the log only if the child dies).

The function name never comes from the HTTP request (the parent maps `kind` → function); here the
fixed list `ALLOWED_FUNCS` is rechecked anyway, as defense in depth. The tests add their trial
functions with the `QTS_JOBS_EXTRA_FUNCS` variable, which the parent sets only if it is given them.

The response goes to a copy of descriptor 1, which during the computation points to stderr: a `print` or
a C-level write from a library does not pollute the response.
"""

from __future__ import annotations

import contextvars
import importlib
import os
import pickle
import signal
import sys
import threading
import time
import traceback

from web.jobs import error_for

ALLOWED_FUNCS = frozenset({
    "web.report:backtest_response",
    "strategy.research:cost_sensitivity",
    "web.studies:run_holdout",
    "web.studies:run_monte_carlo",
    "web.studies:run_signal_study",
    "web.studies:run_grid",
    "web.job_worker:run_multi_preloaded",
})
EXTRA_FUNCS_ENV = "QTS_JOBS_EXTRA_FUNCS"
PARENT_PID_ENV = "QTS_JOBS_PARENT_PID"
REFUSED_DETAIL = "Function not allowed in background computations: {func!r}"

_LOG: contextvars.ContextVar[list | None] = contextvars.ContextVar("qts_job_log", default=None)


class PreloadedError(ValueError):
    """
    Error of a symbol already loaded (and already recorded) by the parent, with the final text of the row
    (`studies._error_text`). It is a ValueError: `run_multi` repeats its text as is and does not
    record it a second time.
    """


def preloaded_error(exc: BaseException) -> PreloadedError:
    """The row's text for a symbol the parent failed to load (always picklable)."""
    from web.studies import _error_text

    return PreloadedError(_error_text(exc))


def run_multi_preloaded(params, options: dict, frames: dict) -> dict:
    """
    `studies.run_multi` with the data already loaded by the parent: `frames` = {symbol: (data, bars per year,
    source) or PreloadedError}. Unexpected computation errors end up in the log as in the GET.
    """
    from web.studies import run_multi

    def load(symbol: str):
        entry = frames[symbol]
        if isinstance(entry, BaseException):
            raise entry
        return entry

    def on_error(symbol: str, exc: Exception) -> None:
        log = _LOG.get()
        if log is not None:
            log.append(f"Multi-symbol backtest: {symbol} failed\n{traceback.format_exc()}")

    return run_multi(params, options, load, on_error=on_error)


def execute(payload: dict, extra_allowed=()) -> dict:
    """Runs the payload in this process (`thread` runner, or `main()` in the child) and returns the response."""
    log: list[str] = []
    func = payload.get("func")
    what = str(payload.get("what") or "Computation")
    if func not in ALLOWED_FUNCS and func not in set(extra_allowed):
        return {"ok": False, "status_code": 502, "detail": REFUSED_DETAIL.format(func=func), "log": log}
    token = _LOG.set(log)
    try:
        module, _, name = func.partition(":")
        fn = getattr(importlib.import_module(module), name)
        result = fn(*payload.get("args", ()), **payload.get("kwargs", {}))
        return {"ok": True, "result": result, "log": log}
    except Exception as exc:  # noqa: BLE001 — same rules as main.run_job
        code, detail = error_for(exc, what)
        if code == 502:
            log.append(f"{what} failed\n{traceback.format_exc()}")
        return {"ok": False, "status_code": code, "detail": detail, "log": log}
    finally:
        _LOG.reset(token)


WATCH_OS_NAME = os.name                  # replaceable in the tests to simulate Windows


def _alive(pid: int) -> bool:
    """Does process `pid` exist? (POSIX only: on Windows os.kill(pid, 0) would terminate it)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:                # it exists, but belongs to another user
        return True
    except OSError:
        return False
    return True


def _watch_reference(expected: int | None, start: int, alive=_alive) -> int:
    """
    The pid to watch. `expected` is the pid written by the parent (QTS_JOBS_PARENT_PID), `start` the direct
    parent at startup. Normally they coincide. If the parent was already dead at startup (`expected` no longer exists)
    `expected` is watched, and the child exits at once. If there is a live intermediate launcher (for example a
    shim that relaunches the interpreter) the direct parent is watched, which would otherwise make the child exit
    at every job.
    """
    if expected is None:
        return start
    if start != expected and alive(expected):
        return start
    return expected


def _watch_parent(parent: int, every: float = 1.0) -> None:
    """If the parent dies (SIGKILL, OOM) the child does not stay orphaned consuming CPU: it exits by itself."""
    while True:
        if os.getppid() != parent:
            os._exit(1)
        time.sleep(every)


def _start_parent_watch(os_name: str | None = None) -> threading.Thread | None:
    """
    Starts watching the parent on POSIX only. On Windows `getppid()` does not change when the parent dies
    and, in a venv, the direct parent is the `Scripts\\python.exe` redirector, not the server: the check
    would make the child exit at every job (502). There the parent stops the child (terminate/kill).
    """
    if (os_name or WATCH_OS_NAME) != "posix":
        return None
    try:
        expected = int(os.environ.get(PARENT_PID_ENV, ""))
    except ValueError:
        expected = None
    parent = _watch_reference(expected, os.getppid())
    thread = threading.Thread(target=_watch_parent, args=(parent,), name="qts-job-parent", daemon=True)
    thread.start()
    return thread


def main() -> int:
    # Ctrl-C (or a SIGINT to the group) must not kill the computation with a traceback: the parent stops it,
    # which closes the job as cancelled (lifespan → JobManager.shutdown).
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    _start_parent_watch()
    try:
        os.nice(10)                       # after the bot and the other projects on the 2 shared OCPUs
    except (AttributeError, OSError):     # Windows or permissions
        pass
    data = sys.stdin.buffer.read()
    # The response goes to a copy of descriptor 1; then 1 becomes stderr: a print or a write
    # from a C library during the computation ends up in stderr and does not pollute the pickle response.
    sys.stdout.flush()
    answer = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    extra = [f for f in os.environ.get(EXTRA_FUNCS_ENV, "").split(",") if f]
    what = "Computation"
    try:
        payload = pickle.loads(data)
        what = str(payload.get("what") or what)
        reply = execute(payload, extra_allowed=extra)
    except Exception as exc:  # noqa: BLE001 — unreadable payload
        reply = {"ok": False, "status_code": 502, "detail": f"{what} failed: {type(exc).__name__}",
                 "log": [traceback.format_exc()]}
    try:
        blob = pickle.dumps(reply, protocol=pickle.HIGHEST_PROTOCOL)
    except Exception as exc:  # noqa: BLE001 — result that cannot be serialized
        blob = pickle.dumps({"ok": False, "status_code": 502,
                             "detail": f"{what} failed: {type(exc).__name__}: {str(exc)[:200]}",
                             "log": [f"{what} failed\n{traceback.format_exc()}"]})
    answer.write(blob)
    answer.flush()
    answer.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
