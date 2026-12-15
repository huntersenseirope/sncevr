"""
web/jobs.py
===========
Background computations with status and cancellation.

Server only: it is NOT in `PY_FILES` (tools/build_static_site.py) and imports only the standard
library (no FastAPI, no `config`). The real computation runs in a child process
(`python -m web.job_worker`), one at a time, with a short queue: during the computation cancellation
and timeout stop the child process (SIGTERM, then SIGKILL after 2 s), even inside a long
numpy call, and the async bot, in the same process as the API, does not contend for the GIL with the computation.
Data loading (download from Yahoo, cache) instead runs in the manager's thread and is not
interrupted: cancellation and timeout apply as soon as the download ends, before starting the child. The child runs with `nice 10` and a single
BLAS thread. The studies' GET endpoints stay synchronous and identical and share the same
«slot» (`main._STUDY_GATE`).

Endpoints (main.py). `kind` and parameters travel in the query, as in the GETs: same
validation and same error texts; the POST from GitHub Pages stays a CORS «simple request».

POST /api/jobs?kind=<kind>&<parameters of the corresponding GET>
    kind = backtest | costs | holdout | monte-carlo | signal-study | grid | multi
    (for backtest also engine, trade_quantity and costs_breakdown, checked like GET /api/backtest
    and with the same 422; the other kinds ignore them, like their GETs. Only difference: if a
    common parameter is also malformed, the 422 lists only that one, while the GET would list them together)
    -> 202 {"id", "kind", "status": "queued", "queue_position", "created_at", "timeout_seconds",
            "poll_after_seconds": 1, "status_url": "/api/jobs/<id>", "cancel_url": "/api/jobs/<id>/cancel"}
    id: 22 characters [A-Za-z0-9_-] (`secrets.token_urlsafe(16)`), acts as a capability: whoever knows it
    reads and cancels the computation. queue_position: 0 = the next one. created_at: ISO UTC.
    Errors: 422 wrong kind (`KIND_DETAIL`) or parameters (text identical to the GET);
            503 + Retry-After: 5 queue full (`full_detail`); 404 `JOBS_OFF_DETAIL` with JOBS_ENABLED=false;
            401 only with JOBS_REQUIRE_API_KEY=true (X-API-Key, like the control endpoints);
            503 `KEY_MISSING_DETAIL` with JOBS_REQUIRE_API_KEY=true and CONTROL_API_KEY empty (closed, never open).

GET /api/jobs/{id}
    -> 200 {"id", "kind", "status": "queued"|"running"|"done"|"failed"|"cancelled",
            "phase": "queued"|"waiting"|"loading"|"computing"|null, "queue_position": int|null,
            "created_at", "started_at": ISO|null, "finished_at": ISO|null, "elapsed_seconds": float|null,
            "timeout_seconds", "progress": null | {"done", "total", "unit": "symbols"},
            "error": null | {"status_code", "detail"}, "result": null | <JSON identical to the GET>,
            "expires_at": ISO|null, "poll_after_seconds": 1}
    phase "waiting": the job is next but the slot is held by a GET study (status "queued").
    404 `JOB_UNKNOWN_DETAIL`, also for a malformed id. Every GET counts as «interest»: a job
    queued or running that nobody queries for `ABANDON_SECONDS` is cancelled (error 410).

POST /api/jobs/{id}/cancel
    -> 200 {"id", "status", "cancelled": bool}; idempotent: on a finished job cancelled=false with the
    final status. During data loading it answers at once with cancelled=true and status "running"
    (also "running" during the computation, if the child does not stop within 3 s): the client keeps
    querying GET /api/jobs/{id} until status is "cancelled" (or another final state). 404 as above. Protected like the POST with JOBS_REQUIRE_API_KEY=true.

GET /api/jobs/stats
    -> 200 {"enabled", "runner", "running": bool, "queued": int, "max_queued", "timeout_seconds",
            "result_ttl_seconds"}; no id. It lets the page know whether the server has the jobs.

GET /api/jobs (list) does not exist: 405.

A job's `error` (same code and text as the corresponding GET):
    422 ValueError (the GET's text); 404 HTTPException from `req.load` (missing dataset);
    502 unexpected error: "<what> failed: <Type>: <text, 200 characters>" (like `main.run_job`);
    502 result not convertible to JSON (`encode_detail`, a server error and not the request's);
    502 child exited with code 0 but without a readable response (`garbled_detail`);
    504 timeout (`timeout_detail`): counted from the start of loading, but it stops only the computation
        (the child); a longer download is not interrupted and the job ends 504 right after; 502 child closed without a response (`crash_detail`);
    410 abandonment (`abandoned_detail`, status "cancelled").
A manual cancellation gives status "cancelled" and error null.

Retention: a finished job stays up to `RESULT_TTL_SECONDS` (10 minutes), but only while it is among the
last `KEEP_FINISHED` (5) finished jobs: the oldest go out first (404);
everything lives in the process's memory and is lost at every restart. In the logs only the first 6 characters of the
id (`/api/logs` is public): the whole id would give whoever reads the logs control of the computations.
"""

from __future__ import annotations

import json
import logging
import os
import pickle
import re
import secrets
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------- Public shapes and limits
KINDS = ("backtest", "costs", "holdout", "monte-carlo", "signal-study", "grid", "multi")
STATUSES = ("queued", "running", "done", "failed", "cancelled")
PHASES = ("queued", "waiting", "loading", "computing")

POLL_AFTER_SECONDS = 1
RESULT_TTL_SECONDS = 600
KEEP_FINISHED = 5
ABANDON_SECONDS = 120
TIMEOUT_SECONDS_DEFAULT = 120
MAX_QUEUED_DEFAULT = 3
LOG_ID_CHARS = 6                     # characters of the id in the (public) logs: never the whole id
ID_PATTERN = r"[A-Za-z0-9_-]{22}"

SUBMIT_KEYS = ("id", "kind", "status", "queue_position", "created_at", "timeout_seconds",
               "poll_after_seconds", "status_url", "cancel_url")
STATUS_KEYS = ("id", "kind", "status", "phase", "queue_position", "created_at", "started_at", "finished_at",
               "elapsed_seconds", "timeout_seconds", "progress", "error", "result", "expires_at",
               "poll_after_seconds")
CANCEL_KEYS = ("id", "status", "cancelled")
STATS_KEYS = ("enabled", "runner", "running", "queued", "max_queued", "timeout_seconds", "result_ttl_seconds")

KIND_DETAIL = "kind must be one of " + ", ".join(KINDS) + ", received {received}"
JOBS_OFF_DETAIL = "Background computations are off on this server: use the GET endpoints."
KEY_MISSING_DETAIL = ("Background computations are protected by a key (JOBS_REQUIRE_API_KEY=true), but CONTROL_API_KEY "
                                            "is not set on the server: jobs not available, use the GET endpoints.")
JOB_UNKNOWN_DETAIL = ("Unknown or expired computation: results are kept for 10 minutes and are lost at every "
                                            "server restart.")


def full_detail(max_queued: int = MAX_QUEUED_DEFAULT) -> str:
    """503 of the POST with the queue full (one running and `max_queued` waiting)."""
    return f"Computation queue full (one running and {max_queued} waiting): try again in a few seconds."


def timeout_detail(seconds: int = TIMEOUT_SECONDS_DEFAULT) -> str:
    """504 error of an expired job (the timeout counts from the start of data loading)."""
    return f"Time expired: the computation exceeded {seconds} s and was stopped."


def crash_detail(code) -> str:
    """502 error of a child process that exited without a response (exit code; negative = signal)."""
    return f"The computation process closed without a response (code {code}): maybe out of memory."


def garbled_detail(code=0) -> str:
    """502 error of a child process that exited without errors (code 0) but without a readable response."""
    return (f"The computation process ended (code {code}) without a readable response: "
                        "internal error of the background computations.")


def encode_detail(what: str, exc: BaseException) -> str:
    """502 error of a result that cannot be converted to JSON (for example a NaN): the server's fault."""
    return (f"{what} failed: result not convertible to JSON ({type(exc).__name__}: {str(exc)[:200]}): "
                        "server error, the request was valid.")


def abandoned_detail(seconds: int = ABANDON_SECONDS) -> str:
    """410 error of a job cancelled because nobody asked for its status for `seconds` seconds."""
    return f"Cancelled: nobody asked for the computation's state for {seconds} s."


# ---------------------------------------------------------------- Implementation
RUNNERS = ("process", "thread")
TIMEOUT_RANGE = (5, 600)             # JOB_TIMEOUT_SECONDS (config.py); the manager accepts from 1 for the tests
MAX_QUEUED_RANGE = (0, 10)
KILL_GRACE_SECONDS = 2.0             # after SIGTERM, SIGKILL
STDERR_TAIL = 2048                   # bytes of the child's stderr kept for the log
ROOT = Path(__file__).resolve().parent.parent
# Child's variables: a single BLAS thread (2 OCPUs shared with the bot and the other projects).
CHILD_ENV = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
             "NUMEXPR_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"}
# The child does not read `config` and needs neither keys nor the VM's address: kept out of its environment.
_SECRET_ENV = re.compile(r"KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|STANDBY_PRIMARY_URL|VM_HOST", re.IGNORECASE)
_ID = re.compile(ID_PATTERN)

logger = logging.getLogger("quant.jobs")


class JobsFull(RuntimeError):
    """The queue is full: the POST answers 503 with Retry-After."""


class JobsOff(RuntimeError):
    """Jobs off (JOBS_ENABLED=false): the POST answers 404."""


class JobStopped(Exception):
    """Raised by `JobContext.check()` inside `load`: job cancelled or expired during loading."""


def _iso(t: float | None) -> str | None:
    if t is None:
        return None
    return datetime.fromtimestamp(t, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def short_id(job_id: str) -> str:
    """The id in the logs: only the prefix (`/api/logs` is public and the whole id acts as a capability)."""
    return job_id[:LOG_ID_CHARS]


def error_for(exc: BaseException, what: str) -> tuple[int, str]:
    """
    (status, detail) of an error, with the rules of `main.run_job`: HTTPException → its status and
    detail (recognized without importing FastAPI: integer `status_code` and `detail`); ValueError → 422 with
    the text; any other error → 502 "<what> failed: <Type>: <text, 200 characters>".
    """
    code = getattr(exc, "status_code", None)
    if isinstance(code, int) and not isinstance(code, bool) and hasattr(exc, "detail"):
        return code, exc.detail
    if isinstance(exc, ValueError):
        return 422, str(exc)
    return 502, f"{what} failed: {type(exc).__name__}: {str(exc)[:200]}"


@dataclass
class JobSpec:
    """
    A computation: `load(ctx)` runs in the manager's thread (data, network, cache) and returns
    (args, kwargs) for `func`; `func` ("module:name") runs in the child process and must be among the
    allowed functions (the name never comes from the request: `main.JOB_KINDS` maps kind → function);
    `finish(result)`, in the manager's thread, completes the result (for example the common fields).
    `what` is the computation's name in the error texts, the same as the GET.
    """

    what: str
    func: str
    load: object
    finish: object = None


class JobContext:
    """Passed to `JobSpec.load`: progress (symbols loaded) and check of cancellation and deadline."""

    def __init__(self, manager: JobManager, job: Job) -> None:
        self._manager, self._job = manager, job

    def progress(self, done: int, total: int) -> None:
        with self._manager._cond:
            self._job.progress = {"done": int(done), "total": int(total), "unit": "symbols"}

    def stopped(self) -> bool:
        return self._job.cancel_event.is_set() or self._manager._expired(self._job)

    def check(self) -> None:
        if self.stopped():
            raise JobStopped()


class Job:
    __slots__ = ("id", "kind", "spec", "status", "phase", "created_at", "started_at", "finished_at",
                 "last_seen", "progress", "error", "result", "result_json", "cancel_event", "cancel_reason", "done_event", "proc")

    def __init__(self, job_id: str, kind: str, spec: JobSpec, now: float) -> None:
        self.id, self.kind, self.spec = job_id, kind, spec
        self.status, self.phase = "queued", "queued"
        self.created_at, self.started_at, self.finished_at = now, None, None
        self.last_seen = now
        self.progress = self.error = self.result = None
        self.result_json: str | None = None
        self.cancel_event, self.done_event = threading.Event(), threading.Event()
        self.cancel_reason: str | None = None
        self.proc: subprocess.Popen | None = None


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ValueError(f"{name} must be an integer between {lo} and {hi}, received {value!r}")
    return value


class JobManager:
    """
    FIFO queue of computations with a single thread («qts-jobs», started at the first `submit`): one job at a
    time, at most `max_queued` waiting. The thread takes the studies' slot (`gate`, the same
    lock as `main._gated`) with short waits, so it responds to cancellation even while waiting.

    runner "process" (default): `func` runs in `python -m web.job_worker` with nice 10 and one
    BLAS thread; cancellation, timeout, abandonment and shutdown stop the child (SIGTERM, SIGKILL after 2 s).
    runner "thread" (tests, development, `JOBS_RUNNER=thread`): `func` runs in the manager's thread; a
    cancellation during the computation discards the result but the CPU still goes to the end (known limit).
    `clock` (seconds since the epoch) is injectable in the tests: it measures TTL, abandonment, timeout and ISO dates.
    """

    def __init__(self, *, gate=None, runner: str = "process", timeout_seconds: int = TIMEOUT_SECONDS_DEFAULT,
                 max_queued: int = MAX_QUEUED_DEFAULT, enabled: bool = True, clock=time.time,
                 result_ttl_seconds: int = RESULT_TTL_SECONDS, keep_finished: int = KEEP_FINISHED,
                 abandon_seconds: int = ABANDON_SECONDS, poll_seconds: float = 0.2, extra_funcs=(),
                 encode_result=None) -> None:
        if runner not in RUNNERS:
            raise ValueError(f"runner must be one of {list(RUNNERS)}, received {runner!r}")
        self.runner = runner
        self.timeout_seconds = _check_int("timeout_seconds", timeout_seconds, 1, TIMEOUT_RANGE[1])
        self.max_queued = _check_int("max_queued", max_queued, *MAX_QUEUED_RANGE)
        self.enabled = bool(enabled)
        self.gate = gate
        self.result_ttl_seconds = result_ttl_seconds
        self.keep_finished = keep_finished
        self.abandon_seconds = abandon_seconds
        self.poll_seconds = poll_seconds
        self.extra_funcs = tuple(extra_funcs)
        # JSON encoding of the result, done once in the manager's thread when the job finishes:
        # GET /api/jobs/{id} (`status_json`) does not re-encode a few MB at every query.
        self.encode_result = encode_result
        from web.job_worker import ALLOWED_FUNCS

        self.allowed_funcs = frozenset(ALLOWED_FUNCS) | frozenset(self.extra_funcs)
        self._clock = clock
        self._cond = threading.Condition()
        self._jobs: dict[str, Job] = {}
        self._queue: deque[Job] = deque()
        self._current: Job | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------ Public API
    def submit(self, kind: str, spec: JobSpec) -> dict:
        """Queues a computation and returns the 202 response (`SUBMIT_KEYS`). JobsOff, JobsFull, ValueError."""
        if not self.enabled:
            raise JobsOff(JOBS_OFF_DETAIL)
        if spec.func not in self.allowed_funcs:
            raise ValueError(f"Function not allowed in background computations: {spec.func!r}")
        with self._cond:
            now = self._clock()
            self._sweep(now)
            active = (self._current is not None) + len(self._queue)
            if active >= self.max_queued + 1:
                raise JobsFull(full_detail(self.max_queued))
            job_id = secrets.token_urlsafe(16)
            while job_id in self._jobs:          # pragma: no cover - 128 random bits
                job_id = secrets.token_urlsafe(16)
            job = Job(job_id, kind, spec, now)
            self._jobs[job_id] = job
            self._queue.append(job)
            position = self._position(job)
            self._ensure_thread()
            self._cond.notify_all()
        logger.info("Computation %s (%s) queued, position %d", short_id(job_id), kind, position)
        return {"id": job_id, "kind": kind, "status": "queued", "queue_position": position,
                "created_at": _iso(job.created_at), "timeout_seconds": self.timeout_seconds,
                "poll_after_seconds": POLL_AFTER_SECONDS, "status_url": f"/api/jobs/{job_id}",
                "cancel_url": f"/api/jobs/{job_id}/cancel"}

    def status(self, job_id: str) -> dict | None:
        """The job's status (`STATUS_KEYS`), or None if unknown or expired. Counts as interest (abandonment)."""
        if not isinstance(job_id, str) or not _ID.fullmatch(job_id):
            return None
        with self._cond:
            now = self._clock()
            self._sweep(now)
            job = self._jobs.get(job_id)
            if job is None:
                return None
            job.last_seen = now
            return self._view(job, now)

    def status_json(self, job_id: str) -> str | None:
        """
        The status as JSON text (keys of `STATUS_KEYS`, in order), with the result already encoded by
        `encode_result`; None if unknown. Counts as interest, like `status`.
        """
        if not isinstance(job_id, str) or not _ID.fullmatch(job_id):
            return None
        with self._cond:
            now = self._clock()
            self._sweep(now)
            job = self._jobs.get(job_id)
            if job is None:
                return None
            job.last_seen = now
            view = self._view(job, now, decode=False)
            encoded = job.result_json
        parts = []
        for key, value in view.items():
            text = encoded if key == "result" and encoded is not None else _dumps(value)
            parts.append(f"{_dumps(key)}:{text}")
        return "{" + ",".join(parts) + "}"

    def cancel(self, job_id: str, wait: float = 3.0) -> dict | None:
        """
        Cancels the job (`CANCEL_KEYS`); idempotent. Queued or waiting for the slot it ends at once.
        During the computation (process runner) it waits up to `wait` seconds for the child to be stopped. During
        data loading it is marked and answers at once with status "running": the download is not
        interrupted and the job becomes "cancelled" as soon as it ends, without starting the child. None if unknown.
        """
        if not isinstance(job_id, str) or not _ID.fullmatch(job_id):
            return None
        with self._cond:
            now = self._clock()
            self._sweep(now)
            job = self._jobs.get(job_id)
            if job is None:
                return None
            job.last_seen = now
            if job.finished_at is not None:
                return {"id": job.id, "status": job.status, "cancelled": False}
            self._request_cancel(job, "manual", now)
            if self.runner == "thread" and job.phase == "computing" and job.finished_at is None:
                self._finish(job, "cancelled", now=now)     # the in-process computation does not stop: its result is discarded
            stopping_child = job.finished_at is None and job.phase == "computing"
        if stopping_child:                                  # SIGTERM and, after 2 s, SIGKILL: usually immediate
            job.done_event.wait(wait)
        with self._cond:
            return {"id": job.id, "status": job.status, "cancelled": True}

    def stats(self) -> dict:
        """Queue numbers (`STATS_KEYS`), without an id."""
        with self._cond:
            self._sweep(self._clock())
            running = self._current is not None and self._current.status == "running"
            return {"enabled": self.enabled, "runner": self.runner, "running": running,
                    "queued": self._waiting(), "max_queued": self.max_queued,
                    "timeout_seconds": self.timeout_seconds, "result_ttl_seconds": self.result_ttl_seconds}

    def waiting(self) -> int:
        """Jobs waiting (queued or waiting for the slot): `main._gated` gives 503 to the GETs if > 0."""
        with self._cond:
            return self._waiting()

    def shutdown(self, timeout: float = 5.0) -> None:
        """Cancels everything, stops the child and closes the thread (lifespan). Afterwards the manager restarts empty."""
        with self._cond:
            stop, thread = self._stop, self._thread
            stop.set()
            now = self._clock()
            for job in list(self._jobs.values()):
                if job.finished_at is None:
                    self._request_cancel(job, "shutdown", now)
            self._cond.notify_all()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
            if thread.is_alive():                    # thread runner in mid-computation: it is not interrupted
                logger.warning("Background computations: the thread did not stop within %.0f s", timeout)
        with self._cond:
            current = self._current
            if current is not None and current.proc is not None and current.proc.poll() is None:
                _stop_process(current.proc)
            self._jobs.clear()
            self._queue.clear()
            if thread is None or not thread.is_alive():
                self._current = None
            self._thread = None
            self._stop = threading.Event()

    # ------------------------------------------------------------------ internals
    def _waiting(self) -> int:
        current = self._current
        return len(self._queue) + (1 if current is not None and current.status == "queued" else 0)

    def _position(self, job: Job) -> int | None:
        if job.status != "queued":
            return None
        if job is self._current:
            return 0
        offset = 1 if self._current is not None and self._current.status == "queued" else 0
        try:
            return self._queue.index(job) + offset
        except ValueError:
            return None

    def _elapsed(self, job: Job, now: float) -> float | None:
        if job.started_at is None:
            return None
        end = job.finished_at if job.finished_at is not None else now
        return round(max(end - job.started_at, 0.0), 3)

    def _expired(self, job: Job) -> bool:
        return job.started_at is not None and self._clock() - job.started_at > self.timeout_seconds

    def _view(self, job: Job, now: float, decode: bool = True) -> dict:
        expires = job.finished_at + self.result_ttl_seconds if job.finished_at is not None else None
        return {"id": job.id, "kind": job.kind, "status": job.status, "phase": job.phase,
                "queue_position": self._position(job), "created_at": _iso(job.created_at),
                "started_at": _iso(job.started_at), "finished_at": _iso(job.finished_at),
                "elapsed_seconds": self._elapsed(job, now), "timeout_seconds": self.timeout_seconds,
                "progress": dict(job.progress) if job.progress else None,
                "error": dict(job.error) if job.error else None,
                "result": json.loads(job.result_json) if decode and job.result_json is not None else job.result,
                "expires_at": _iso(expires), "poll_after_seconds": POLL_AFTER_SECONDS}

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, args=(self._stop,), name="qts-jobs", daemon=True)
            self._thread.start()

    def _request_cancel(self, job: Job, reason: str, now: float) -> None:
        """Marks the cancellation; a job that does not yet have the slot (queued or waiting) ends at once."""
        if job.cancel_event.is_set():
            return
        job.cancel_reason = reason
        job.cancel_event.set()
        if job.status == "queued":
            if job in self._queue:
                self._queue.remove(job)
            self._finish_cancelled(job, now)

    def _finish_cancelled(self, job: Job, now: float) -> None:
        error = None
        if job.cancel_reason == "abandoned":
            error = {"status_code": 410, "detail": abandoned_detail(self.abandon_seconds)}
        self._finish(job, "cancelled", error=error, now=now)

    def _finish(self, job: Job, status: str, *, error: dict | None = None, result=None,
                now: float | None = None) -> None:
        """Closes the job (under `_cond`); a second call changes nothing."""
        if job.finished_at is not None:
            return
        job.status, job.phase, job.error, job.result = status, None, error, result
        job.finished_at = self._clock() if now is None else now
        job.done_event.set()
        elapsed = self._elapsed(job, job.finished_at)
        outcome = status if error is None else f"{status} {error['status_code']}"
        logger.info("Computation %s (%s) finished: %s%s", short_id(job.id), job.kind, outcome,
                    "" if elapsed is None else f" in {elapsed:.1f} s")
        self._cond.notify_all()

    def _sweep(self, now: float) -> None:
        """Under `_cond`: abandonment of jobs not queried, expiry of finished ones, cap on finished ones."""
        for job in list(self._jobs.values()):
            if job.finished_at is None:
                if now - job.last_seen > self.abandon_seconds and not job.cancel_event.is_set():
                    logger.warning("Computation %s (%s) cancelled: no status request for %d s",
                                   short_id(job.id), job.kind, self.abandon_seconds)
                    self._request_cancel(job, "abandoned", now)
            elif now - job.finished_at > self.result_ttl_seconds:
                del self._jobs[job.id]
        finished = sorted((j for j in self._jobs.values() if j.finished_at is not None), key=lambda j: j.finished_at)
        for job in finished[:max(len(finished) - self.keep_finished, 0)]:
            del self._jobs[job.id]

    # ------------------------------------------------------------------ the thread
    def _loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            with self._cond:
                self._sweep(self._clock())
                if not self._queue:
                    self._cond.wait(self.poll_seconds)
                    continue
                job = self._queue.popleft()
                self._current = job
                job.phase = "waiting"
            try:
                self._process(job, stop)
            except Exception:                     # pragma: no cover - a bug must not stop the queue
                logger.exception("Computation %s (%s): internal error of the background computations",
                                 short_id(job.id), job.kind)
                with self._cond:
                    self._finish(job, "failed", error={"status_code": 502, "detail": crash_detail("internal")})
            finally:
                with self._cond:
                    if self._current is job:
                        self._current = None

    def _stopping(self, job: Job, stop: threading.Event) -> bool:
        return stop.is_set() or job.cancel_event.is_set() or job.finished_at is not None

    def _wait_gate(self, job: Job, stop: threading.Event) -> bool:
        """Takes the studies' slot; False if the job was cancelled in the meantime."""
        while True:
            if self._stopping(job, stop):
                return False
            if self.gate is None or self.gate.acquire(timeout=self.poll_seconds):
                with self._cond:
                    if job.finished_at is None and not job.cancel_event.is_set() and not stop.is_set():
                        return True
                if self.gate is not None:
                    self.gate.release()
                return False
            with self._cond:
                self._sweep(self._clock())

    def _process(self, job: Job, stop: threading.Event) -> None:
        if not self._wait_gate(job, stop):
            with self._cond:
                self._finish_cancelled(job, self._clock())
            return
        try:
            with self._cond:
                job.status, job.phase, job.started_at = "running", "loading", self._clock()
            logger.info("Computation %s (%s) started", short_id(job.id), job.kind)
            self._run(job, stop)
        finally:
            if self.gate is not None:
                self.gate.release()

    def _stop_outcome(self, job: Job) -> None:
        """Cancelled or expired: closes the job with the right outcome (under `_cond`)."""
        if job.cancel_event.is_set():
            self._finish_cancelled(job, self._clock())
        else:
            logger.warning("Computation %s (%s) stopped: exceeded %d s", short_id(job.id), job.kind,
                           self.timeout_seconds)
            self._finish(job, "failed", error={"status_code": 504, "detail": timeout_detail(self.timeout_seconds)})

    def _fail(self, job: Job, exc: BaseException) -> None:
        code, detail = error_for(exc, job.spec.what)
        if code == 502:
            logger.error("%s failed [computation %s]", job.spec.what, short_id(job.id), exc_info=exc)
        with self._cond:
            self._finish(job, "failed", error={"status_code": code, "detail": detail})

    def _run(self, job: Job, stop: threading.Event) -> None:
        ctx = JobContext(self, job)
        try:
            args, kwargs = job.spec.load(ctx)
        except JobStopped:
            with self._cond:
                self._stop_outcome(job)
            return
        except Exception as exc:  # noqa: BLE001 — same treatment as main.run_job
            self._fail(job, exc)
            return
        with self._cond:
            if self._stopping(job, stop) or self._expired(job):
                if job.finished_at is None:
                    self._stop_outcome(job)
                return
            job.phase = "computing"
        payload = {"func": job.spec.func, "args": tuple(args), "kwargs": dict(kwargs), "what": job.spec.what}
        if self.runner == "thread":
            from web.job_worker import execute

            reply = execute(payload, extra_allowed=self.extra_funcs)
        else:
            reply = self._run_child(job, payload, stop)
            if reply is None:                     # cancelled, expired or child without a response: already closed
                return
        for text in reply.get("log") or ():
            logger.error("%s [computation %s]\n%s", job.spec.what, short_id(job.id), text)
        with self._cond:
            if job.finished_at is not None:       # thread runner: cancelled during the computation, discarded
                return
            if job.cancel_event.is_set():
                self._finish_cancelled(job, self._clock())
                return
        if not reply.get("ok"):
            with self._cond:
                self._finish(job, "failed", error={"status_code": reply["status_code"], "detail": reply["detail"]})
            return
        result, encoded = reply["result"], None
        try:
            if job.spec.finish is not None:
                result = job.spec.finish(result)
        except Exception as exc:  # noqa: BLE001
            self._fail(job, exc)
            return
        if self.encode_result is not None:
            try:
                encoded, result = self.encode_result(result), None
            except Exception as exc:  # noqa: BLE001 — a NaN or a strange type is a server defect: 502, never 422
                logger.error("%s: result not convertible to JSON [computation %s]", job.spec.what,
                             short_id(job.id), exc_info=exc)
                with self._cond:
                    self._finish(job, "failed", error={"status_code": 502,
                                                       "detail": encode_detail(job.spec.what, exc)})
                return
        with self._cond:
            job.result_json = encoded
            self._finish(job, "done", result=result)

    def _child_env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
        env.update(CHILD_ENV)
        env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        from web.job_worker import EXTRA_FUNCS_ENV, PARENT_PID_ENV

        env.pop(EXTRA_FUNCS_ENV, None)
        env[PARENT_PID_ENV] = str(os.getpid())
        if self.extra_funcs:
            env[EXTRA_FUNCS_ENV] = ",".join(self.extra_funcs)
        return env

    def _run_child(self, job: Job, payload: dict, stop: threading.Event) -> dict | None:
        """Runs the payload in `python -m web.job_worker`; None if the job has already been closed here."""
        data = pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL)
        # On POSIX in a session of its own: the terminal's Ctrl-C (SIGINT to the group) does not reach the child, which
        # ignores it anyway; the parent stops it with SIGTERM/SIGKILL and, if the parent dies, it exits by itself.
        proc = subprocess.Popen([sys.executable, "-m", "web.job_worker"], cwd=str(ROOT), env=self._child_env(),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=os.name == "posix")
        with self._cond:
            job.proc = proc
        out: list[bytes] = []
        err = bytearray()

        def write() -> None:
            try:
                proc.stdin.write(data)
                proc.stdin.close()
            except (BrokenPipeError, OSError, ValueError):
                pass

        def read_out() -> None:
            out.append(proc.stdout.read())

        def read_err() -> None:
            for chunk in iter(lambda: proc.stderr.read(4096), b""):
                err.extend(chunk)
                del err[:-STDERR_TAIL]

        threads = [threading.Thread(target=f, name=f"qts-jobs-{f.__name__}", daemon=True)
                   for f in (write, read_out, read_err)]
        for t in threads:
            t.start()
        stopped = False
        while proc.poll() is None:
            if self._stopping(job, stop) or self._expired(job):
                stopped = True
                _stop_process(proc)
                break
            job.cancel_event.wait(self.poll_seconds)
            with self._cond:
                self._sweep(self._clock())
        for t in threads:
            t.join(5)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try:
                pipe.close()
            except (OSError, ValueError):         # pragma: no cover - already closed
                pass
        with self._cond:
            job.proc = None                       # no references to the finished process in the jobs kept
        tail = bytes(err).decode("utf-8", "replace").strip()
        code = proc.returncode
        if stopped:
            logger.warning("Computation %s (%s): child process stopped (code %s)", short_id(job.id), job.kind, code)
            with self._cond:
                if job.finished_at is None:
                    self._stop_outcome(job)
            return None
        try:
            reply = pickle.loads(out[0]) if out and out[0] else None
        except Exception:  # noqa: BLE001 — truncated or unreadable response
            reply = None
        if not isinstance(reply, dict) or "ok" not in reply:
            logger.warning("Computation %s (%s): child process exited with code %s without a response; stderr: %s",
                           short_id(job.id), job.kind, code, tail[-STDERR_TAIL:] or "(empty)")
            detail = garbled_detail(code) if code == 0 else crash_detail(code)
            with self._cond:
                self._finish(job, "failed", error={"status_code": 502, "detail": detail})
            return None
        if code != 0:
            logger.warning("Computation %s (%s): child process exited with code %s; stderr: %s",
                           short_id(job.id), job.kind, code, tail[-STDERR_TAIL:] or "(empty)")
        return reply


def _dumps(value) -> str:
    """JSON like FastAPI's response (starlette JSONResponse): UTF-8, no NaN, compact separators."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=None, separators=(",", ":"))


def _stop_process(proc: subprocess.Popen) -> None:
    """SIGTERM, then SIGKILL after `KILL_GRACE_SECONDS`; always waits for the end (no zombies)."""
    try:
        proc.terminate()
        try:
            proc.wait(KILL_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    except OSError:                               # pragma: no cover - already finished
        pass
