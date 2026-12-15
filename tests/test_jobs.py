# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
Background computations with status and cancellation.

Waits always have a deadline (`wait_for`), no fixed sleeps; the child processes are
stopped inside every test (cancellation, deadline or the manager's `shutdown`) and at the end it
is checked that no `web.job_worker` stays alive.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import pickle
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from tests import job_helpers
from web import job_worker, studies
from web import jobs as jobs_mod
from web.jobs import JobManager, JobsFull, JobSpec, error_for

ROOT = Path(__file__).resolve().parent.parent
AUTH = {"X-API-Key": "test-key"}
BASE = {"symbol": "SPY", "period": "5y", "short_window": "10", "long_window": "30"}
GET_PATHS = {"backtest": "/api/backtest", "costs": "/api/backtest/costs", "holdout": "/api/backtest/holdout",
             "monte-carlo": "/api/backtest/monte-carlo", "signal-study": "/api/backtest/signal-study",
             "grid": "/api/backtest/grid", "multi": "/api/backtest/multi"}


# ----------------------------------------------------------------------------- helpers
class FakeClock:
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def wait_for(pred, timeout: float = 30.0, step: float = 0.02, what: str = "condition"):
    """Waits until `pred()` is true, with a deadline: no fixed sleeps."""
    deadline = time.monotonic() + timeout
    while True:
        value = pred()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for: {what}")
        time.sleep(step)


def worker_children() -> list[int]:
    """`web.job_worker` child processes still alive (Linux; elsewhere an empty list)."""
    task_dir = Path(f"/proc/{os.getpid()}/task")
    if not task_dir.exists():
        return []
    pids = set()
    for task in task_dir.iterdir():
        try:
            pids |= {int(p) for p in (task / "children").read_text().split()}
        except OSError:
            continue
    alive = []
    for pid in pids:
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ")
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except OSError:
            continue
        if b"web.job_worker" in cmd and state != "Z":
            alive.append(pid)
    return alive


def spec(func: str, *args, what: str = "Test", load=None, finish=None, **kwargs) -> JobSpec:
    return JobSpec(what=what, func=func, load=load or (lambda ctx: (args, kwargs)), finish=finish)


def done(mgr: JobManager, job_id: str, timeout: float = 30.0) -> dict:
    def finished():
        st = mgr.status(job_id)
        return st if st and st["finished_at"] else None
    return wait_for(finished, timeout=timeout, what=f"job end {job_id[:6]}")


def blocking_load(event: threading.Event, started: threading.Event | None = None, result=((1, 2), {})):
    def load(ctx):
        if started is not None:
            started.set()
        assert event.wait(30), "test event never arrived"
        return result
    return load


@pytest.fixture
def mgr_factory():
    made = []

    def make(**kwargs) -> JobManager:
        kwargs.setdefault("runner", "thread")
        kwargs.setdefault("gate", threading.Lock())
        kwargs.setdefault("extra_funcs", job_helpers.FUNCS)
        kwargs.setdefault("poll_seconds", 0.02)
        mgr = JobManager(**kwargs)
        made.append(mgr)
        return mgr

    yield make
    for mgr in made:
        mgr.shutdown()
    assert wait_for(lambda: not worker_children(), timeout=10, what="no child alive") or True


@pytest.fixture
def api_jobs(monkeypatch):
    """main.jobs replaced by a `thread` manager (or the requested one) with the same slot as the studies."""
    import main

    made = []

    def make(**kwargs) -> JobManager:
        kwargs.setdefault("runner", "thread")
        kwargs.setdefault("gate", main._STUDY_GATE)
        kwargs.setdefault("extra_funcs", job_helpers.FUNCS)
        kwargs.setdefault("poll_seconds", 0.02)
        mgr = JobManager(**kwargs)
        monkeypatch.setattr(main, "jobs", mgr)
        made.append(mgr)
        return mgr

    yield make
    for mgr in made:
        mgr.shutdown()
    assert not main._STUDY_GATE.locked()
    assert not worker_children()


def post_job(client, kind: str, params: dict, headers=None):
    return client.post("/api/jobs", params={"kind": kind, **params}, headers=headers or {})


def poll_done(client, job_id: str, timeout: float = 60.0) -> dict:
    def ready():
        body = client.get(f"/api/jobs/{job_id}").json()
        return body if body.get("status") in ("done", "failed", "cancelled") else None
    return wait_for(ready, timeout=timeout, what="job end via API")


# ---------------------------------------------------------------- JobManager (thread)
def test_job_goes_from_queued_to_done_with_its_result(mgr_factory):
    mgr = mgr_factory()
    view = mgr.submit("backtest", spec("tests.job_helpers:add", 2, 3))
    assert tuple(view) == jobs_mod.SUBMIT_KEYS
    assert view["status"] == "queued" and view["queue_position"] == 0 and view["kind"] == "backtest"
    assert view["status_url"] == f"/api/jobs/{view['id']}" and view["cancel_url"] == f"/api/jobs/{view['id']}/cancel"
    assert view["poll_after_seconds"] == 1 and view["timeout_seconds"] == 120
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z", view["created_at"])
    st = done(mgr, view["id"])
    assert tuple(st) == jobs_mod.STATUS_KEYS
    assert st["status"] == "done" and st["result"] == {"sum": 5} and st["error"] is None and st["phase"] is None
    assert st["started_at"] and st["expires_at"] and st["elapsed_seconds"] >= 0 and st["queue_position"] is None


def test_fifo_order_and_queue_position(mgr_factory):
    mgr = mgr_factory()
    release, started = threading.Event(), threading.Event()
    order = []

    def recording(tag):
        def load(ctx):
            order.append(tag)
            return (1, 1), {}
        return load

    first = mgr.submit("holdout", spec("tests.job_helpers:add", load=blocking_load(release, started)))
    assert started.wait(10)
    second = mgr.submit("grid", spec("tests.job_helpers:add", load=recording("b")))
    third = mgr.submit("multi", spec("tests.job_helpers:add", load=recording("c")))
    assert second["queue_position"] == 0 and third["queue_position"] == 1
    st = mgr.status(first["id"])
    assert st["status"] == "running" and st["phase"] == "loading" and st["queue_position"] is None
    assert mgr.status(third["id"])["queue_position"] == 1 and mgr.waiting() == 2
    release.set()
    for view in (first, second, third):
        assert done(mgr, view["id"])["status"] == "done"
    assert order == ["b", "c"] and mgr.waiting() == 0


def test_queue_full_raises_jobs_full(mgr_factory):
    mgr = mgr_factory(max_queued=1)
    release, started = threading.Event(), threading.Event()
    mgr.submit("holdout", spec("tests.job_helpers:add", load=blocking_load(release, started)))
    assert started.wait(10)
    mgr.submit("grid", spec("tests.job_helpers:add", 1, 1))
    with pytest.raises(JobsFull) as exc:
        mgr.submit("grid", spec("tests.job_helpers:add", 1, 1))
    assert str(exc.value) == jobs_mod.full_detail(1) == \
        "Computation queue full (one running and 1 waiting): try again in a few seconds."
    release.set()


def test_finished_jobs_expire_after_the_ttl(mgr_factory):
    clock = FakeClock()
    mgr = mgr_factory(clock=clock)
    view = mgr.submit("backtest", spec("tests.job_helpers:add", 1, 2))
    st = done(mgr, view["id"])
    assert st["expires_at"] == jobs_mod._iso(clock.t + 600)
    clock.advance(599)
    assert mgr.status(view["id"])["status"] == "done"
    clock.advance(2)
    assert mgr.status(view["id"]) is None


def test_only_the_last_finished_jobs_are_kept(mgr_factory):
    mgr = mgr_factory(max_queued=10)
    ids = [mgr.submit("backtest", spec("tests.job_helpers:add", i, 0))["id"] for i in range(jobs_mod.KEEP_FINISHED + 1)]
    for job_id in ids[1:]:
        wait_for(lambda j=job_id: mgr._jobs.get(j) is None or mgr._jobs[j].finished_at, what="fine")
    assert mgr.status(ids[0]) is None
    assert [mgr.status(j)["result"]["sum"] for j in ids[1:]] == list(range(1, jobs_mod.KEEP_FINISHED + 1))


def test_ids_are_22_urlsafe_characters_and_all_different(mgr_factory):
    mgr = mgr_factory(max_queued=10)
    ids = {mgr.submit("backtest", spec("tests.job_helpers:add", 1, 1))["id"] for _ in range(8)}
    assert len(ids) == 8 and all(re.fullmatch(jobs_mod.ID_PATTERN, i) for i in ids)
    assert mgr.status("x" * 22) is None and mgr.status("../../etc") is None and mgr.cancel("nope") is None


def test_function_outside_the_allowed_list_is_refused_by_the_parent(mgr_factory):
    mgr = mgr_factory()
    with pytest.raises(ValueError, match="not allowed"):
        mgr.submit("backtest", spec("os:getcwd"))
    with pytest.raises(ValueError, match="not allowed"):
        mgr_factory(extra_funcs=()).submit("backtest", spec("tests.job_helpers:add", 1, 1))


def test_function_outside_the_allowed_list_is_refused_by_the_child():
    reply = job_worker.execute({"func": "os:getcwd", "args": (), "kwargs": {}, "what": "Test"})
    assert reply["ok"] is False and reply["status_code"] == 502 and "not allowed" in reply["detail"]
    payload = pickle.dumps({"func": "tests.job_helpers:add", "args": (1, 2), "kwargs": {}, "what": "Test"})
    env = {k: v for k, v in os.environ.items() if k != job_worker.EXTRA_FUNCS_ENV}
    out = subprocess.run([sys.executable, "-m", "web.job_worker"], input=payload, capture_output=True,
                         cwd=ROOT, env=env, timeout=60, check=False)
    reply = pickle.loads(out.stdout)
    assert out.returncode == 0 and reply["ok"] is False and "not allowed" in reply["detail"]


def test_value_error_and_unexpected_error_texts_match_run_job(mgr_factory, caplog):
    mgr = mgr_factory()
    bad = done(mgr, mgr.submit("holdout", spec("tests.job_helpers:fail_value", "train_frac out of bounds",
                                               what="Holdout study"))["id"])
    assert bad["status"] == "failed" and bad["error"] == {"status_code": 422, "detail": "train_frac out of bounds"}
    with caplog.at_level(logging.ERROR):
        boom = done(mgr, mgr.submit("grid", spec("tests.job_helpers:fail_runtime", "x" * 300, what="Grid"))["id"])
    assert boom["error"] == {"status_code": 502, "detail": "Grid failed: RuntimeError: " + "x" * 200}
    assert any("Traceback" in r.getMessage() and "RuntimeError" in r.getMessage() for r in caplog.records)


def test_error_for_has_the_rules_of_run_job():
    assert error_for(ValueError("short data"), "Backtest") == (422, "short data")
    assert error_for(HTTPException(status_code=404, detail="dataset gone"), "Backtest") == (404, "dataset gone")
    assert error_for(KeyError("k" * 300), "Monte Carlo") == \
        (502, "Monte Carlo failed: KeyError: " + str(KeyError("k" * 300))[:200])


def test_load_errors_have_the_texts_of_the_get(mgr_factory):
    mgr = mgr_factory()

    def gone(ctx):
        raise HTTPException(status_code=404, detail="Dataset not available")

    st = done(mgr, mgr.submit("backtest", spec("tests.job_helpers:add", load=gone, what="Backtest"))["id"])
    assert st["status"] == "failed" and st["error"] == {"status_code": 404, "detail": "Dataset not available"}


def test_cancel_is_idempotent_and_a_queued_job_never_starts(mgr_factory):
    mgr = mgr_factory()
    release, started = threading.Event(), threading.Event()
    ran = []
    first = mgr.submit("holdout", spec("tests.job_helpers:add", load=blocking_load(release, started)))
    assert started.wait(10)
    second = mgr.submit("grid", spec("tests.job_helpers:add", load=lambda ctx: ran.append(1) or ((1, 1), {})))
    out = mgr.cancel(second["id"])
    assert tuple(out) == jobs_mod.CANCEL_KEYS and out == {"id": second["id"], "status": "cancelled", "cancelled": True}
    assert mgr.cancel(second["id"]) == {"id": second["id"], "status": "cancelled", "cancelled": False}
    release.set()
    assert done(mgr, first["id"])["status"] == "done"
    assert mgr.cancel(first["id"]) == {"id": first["id"], "status": "done", "cancelled": False}
    st = mgr.status(second["id"])
    assert st["status"] == "cancelled" and st["error"] is None and st["started_at"] is None and ran == []


@pytest.mark.parametrize("runner", ["thread", "process"])
def test_cancel_during_loading_answers_at_once_and_never_starts_the_child(mgr_factory, runner):
    mgr = mgr_factory(runner=runner)
    release, started = threading.Event(), threading.Event()
    view = mgr.submit("holdout", spec("tests.job_helpers:sleep", load=blocking_load(release, started,
                                                                                     result=((30,), {}))))
    assert started.wait(10)
    t0 = time.monotonic()
    out = mgr.cancel(view["id"])
    assert time.monotonic() - t0 < 0.5                      # no 3 s wait during the download
    assert out == {"id": view["id"], "status": "running", "cancelled": True}
    assert mgr.status(view["id"])["phase"] == "loading"     # the client keeps polling
    release.set()                                           # the download ends: cancelled at once
    st = done(mgr, view["id"])
    assert st["status"] == "cancelled" and st["error"] is None
    assert mgr._jobs[view["id"]].proc is None and not worker_children()


def test_timeout_during_loading_ends_with_504_without_starting_the_child(mgr_factory):
    clock = FakeClock()
    mgr = mgr_factory(runner="process", clock=clock, timeout_seconds=5)
    release, started = threading.Event(), threading.Event()
    view = mgr.submit("grid", spec("tests.job_helpers:sleep", load=blocking_load(release, started,
                                                                                  result=((30,), {}))))
    assert started.wait(10)
    clock.advance(6)                                        # download longer than the deadline
    assert mgr.status(view["id"])["status"] == "running"    # the download is not interrupted
    release.set()
    st = done(mgr, view["id"])
    assert st["error"] == {"status_code": 504, "detail": jobs_mod.timeout_detail(5)}
    assert mgr._jobs[view["id"]].proc is None and not worker_children()


def test_cancel_while_waiting_for_the_gate(mgr_factory):
    gate = threading.Lock()
    mgr = mgr_factory(gate=gate)
    assert gate.acquire(blocking=False)
    try:
        view = mgr.submit("holdout", spec("tests.job_helpers:add", 1, 1))
        wait_for(lambda: mgr.status(view["id"])["phase"] == "waiting", what="waiting phase")
        st = mgr.status(view["id"])
        assert st["status"] == "queued" and st["queue_position"] == 0 and mgr.waiting() == 1
        assert mgr.cancel(view["id"])["cancelled"] is True
        assert done(mgr, view["id"])["status"] == "cancelled"
    finally:
        gate.release()
    assert mgr.waiting() == 0


def test_unpolled_jobs_are_abandoned_with_410(mgr_factory):
    clock = FakeClock()
    gate = threading.Lock()
    mgr = mgr_factory(clock=clock, gate=gate)
    assert gate.acquire(blocking=False)
    try:
        first = mgr.submit("holdout", spec("tests.job_helpers:add", 1, 1))
        second = mgr.submit("grid", spec("tests.job_helpers:add", 1, 1))
        wait_for(lambda: mgr.status(first["id"])["phase"] == "waiting", what="waiting phase")
        clock.advance(100)
        assert mgr.status(first["id"])["status"] == "queued"      # polled: it stays
        clock.advance(30)                                          # second: 130 s without polling
        st = mgr.status(second["id"])
        assert st["status"] == "cancelled" and st["error"] == {"status_code": 410,
                                                               "detail": jobs_mod.abandoned_detail(120)}
        assert st["error"]["detail"] == "Cancelled: nobody asked for the computation's state for 120 s."
        clock.advance(121)
        st = done(mgr, first["id"])
        assert st["status"] == "cancelled" and st["error"]["status_code"] == 410
    finally:
        gate.release()


def test_multi_progress_is_reported_during_loading(mgr_factory):
    mgr = mgr_factory()
    step = threading.Event()
    seen = threading.Event()

    def load(ctx):
        ctx.progress(1, 3)
        seen.set()
        assert step.wait(10)
        ctx.progress(3, 3)
        return (1, 1), {}

    view = mgr.submit("multi", spec("tests.job_helpers:add", load=load))
    assert seen.wait(10)
    assert mgr.status(view["id"])["progress"] == {"done": 1, "total": 3, "unit": "symbols"}
    step.set()
    assert done(mgr, view["id"])["progress"] == {"done": 3, "total": 3, "unit": "symbols"}


def test_result_is_encoded_once_when_the_job_ends(mgr_factory):
    calls = []

    def encode(result):
        calls.append(1)
        return json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    mgr = mgr_factory(encode_result=encode)
    view = mgr.submit("backtest", spec("tests.job_helpers:add", 2, 3))
    done(mgr, view["id"])
    bodies = [mgr.status_json(view["id"]) for _ in range(5)]
    assert calls == [1] and len(set(bodies)) == 1
    body = json.loads(bodies[0])
    assert tuple(body) == jobs_mod.STATUS_KEYS and body["result"] == {"sum": 5}
    assert mgr.status(view["id"])["result"] == {"sum": 5}
    assert mgr.status_json("x" * 22) is None
    queued = json.loads(mgr.status_json(mgr.submit("grid", spec("tests.job_helpers:add", 1, 1))["id"]))
    assert tuple(queued) == jobs_mod.STATUS_KEYS


def test_encoding_error_is_502_and_does_not_blame_the_client(mgr_factory, caplog):
    def strict(result):
        return json.dumps(result, allow_nan=False)

    mgr = mgr_factory(encode_result=strict)
    with caplog.at_level(logging.ERROR):
        st = done(mgr, mgr.submit("holdout", spec("tests.job_helpers:nan", what="Holdout study"))["id"])
    assert st["status"] == "failed" and st["error"]["status_code"] == 502
    detail = st["error"]["detail"]
    assert detail.startswith("Holdout study failed: result not convertible to JSON (ValueError: ")
    assert detail.endswith("server error, the request was valid.")
    with pytest.raises(ValueError) as exc:
        strict({"x": float("nan")})
    assert detail == jobs_mod.encode_detail("Holdout study", exc.value)
    assert any("Traceback" in (r.exc_text or "") or r.exc_info for r in caplog.records if r.levelno >= logging.ERROR)


def test_stats_have_exact_keys_and_no_ids(mgr_factory):
    mgr = mgr_factory()
    stats = mgr.stats()
    assert tuple(stats) == jobs_mod.STATS_KEYS
    assert stats == {"enabled": True, "runner": "thread", "running": False, "queued": 0, "max_queued": 3,
                     "timeout_seconds": 120, "result_ttl_seconds": 600}


def test_shutdown_restarts_cleanly(mgr_factory):
    mgr = mgr_factory()
    first = mgr.submit("backtest", spec("tests.job_helpers:add", 1, 1))
    done(mgr, first["id"])
    mgr.shutdown()
    assert mgr.status(first["id"]) is None
    assert done(mgr, mgr.submit("backtest", spec("tests.job_helpers:add", 2, 2))["id"])["result"] == {"sum": 4}


def test_runner_and_limits_are_checked():
    with pytest.raises(ValueError):
        JobManager(runner="fork")
    with pytest.raises(ValueError):
        JobManager(max_queued=-1)
    with pytest.raises(ValueError):
        JobManager(timeout_seconds=0)


# ------------------------------------------------------------- runner `process`
def _proc_of(mgr: JobManager, job_id: str):
    return wait_for(lambda: getattr(mgr._jobs[job_id], "proc", None), timeout=30, what="child process")


def test_process_cancel_stops_the_child_and_frees_the_gate(mgr_factory):
    gate = threading.Lock()
    mgr = mgr_factory(runner="process", gate=gate)
    view = mgr.submit("holdout", spec("tests.job_helpers:sleep", 30))
    proc = _proc_of(mgr, view["id"])
    wait_for(lambda: mgr.status(view["id"])["phase"] == "computing", what="computing phase")
    t0 = time.monotonic()
    out = mgr.cancel(view["id"])
    assert out["cancelled"] is True and out["status"] == "cancelled"
    wait_for(lambda: proc.returncode is not None, timeout=3, what="child terminated")
    assert time.monotonic() - t0 < 3
    assert done(mgr, view["id"])["error"] is None
    wait_for(lambda: not gate.locked(), timeout=3, what="free slot")
    assert proc.pid not in worker_children()


def test_process_timeout_gives_504_and_kills_the_child(mgr_factory):
    mgr = mgr_factory(runner="process", timeout_seconds=1)
    view = mgr.submit("grid", spec("tests.job_helpers:sleep", 30))
    proc = _proc_of(mgr, view["id"])
    st = done(mgr, view["id"], timeout=15)
    assert st["status"] == "failed" and st["error"] == {"status_code": 504, "detail": jobs_mod.timeout_detail(1)}
    assert st["error"]["detail"] == "Time expired: the computation exceeded 1 s and was stopped."
    assert proc.returncode is not None


def test_process_crash_gives_502_with_the_exit_code(mgr_factory, caplog):
    mgr = mgr_factory(runner="process")
    with caplog.at_level(logging.WARNING):
        st = done(mgr, mgr.submit("grid", spec("tests.job_helpers:crash", 3))["id"])
    assert st["status"] == "failed" and st["error"] == {"status_code": 502, "detail": jobs_mod.crash_detail(3)}
    assert "code 3" in st["error"]["detail"]
    assert any(r.levelno == logging.WARNING and "code 3" in r.getMessage() for r in caplog.records)


def test_process_exit_0_without_answer_is_not_called_out_of_memory(mgr_factory):
    mgr = mgr_factory(runner="process")
    st = done(mgr, mgr.submit("grid", spec("tests.job_helpers:crash", 0))["id"])
    assert st["error"] == {"status_code": 502, "detail": jobs_mod.garbled_detail(0)}
    assert "memory" not in st["error"]["detail"]


def test_process_stdout_noise_does_not_spoil_the_answer(mgr_factory):
    mgr = mgr_factory(runner="process")
    st = done(mgr, mgr.submit("grid", spec("tests.job_helpers:noisy"))["id"])
    assert st["status"] == "done" and st["result"] == {"ok": True}


def test_process_unpicklable_result_names_the_computation(mgr_factory):
    mgr = mgr_factory(runner="process")
    st = done(mgr, mgr.submit("grid", spec("tests.job_helpers:unpicklable", what="Grid"))["id"])
    assert st["status"] == "failed" and st["error"]["status_code"] == 502
    assert st["error"]["detail"].startswith("Grid failed: ")


def test_process_pipes_are_closed_and_the_reference_dropped(mgr_factory):
    mgr = mgr_factory(runner="process")
    view = mgr.submit("grid", spec("tests.job_helpers:sleep", 0.5))
    proc = _proc_of(mgr, view["id"])
    assert done(mgr, view["id"])["status"] == "done"
    assert mgr._jobs[view["id"]].proc is None
    assert proc.stdout.closed and proc.stderr.closed and proc.stdin.closed and proc.returncode == 0


def _ignores_sigint(pid: int) -> bool:
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("SigIgn:"):
            return bool(int(line.split()[1], 16) & (1 << (signal.SIGINT - 1)))
    return False


@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="needs /proc (Linux)")
def test_ctrl_c_does_not_kill_the_child_and_shutdown_cancels_it(mgr_factory, caplog):
    mgr = mgr_factory(runner="process")
    view = mgr.submit("grid", spec("tests.job_helpers:sleep", 30))
    proc = _proc_of(mgr, view["id"])
    wait_for(lambda: _ignores_sigint(proc.pid), timeout=30, what="SIGINT ignored by the child")
    assert os.getpgid(proc.pid) != os.getpgid(0)           # the terminal's Ctrl-C does not reach the child
    os.kill(proc.pid, signal.SIGINT)                        # and neither does a SIGINT sent to it
    with pytest.raises(subprocess.TimeoutExpired):
        proc.wait(timeout=0.5)
    with caplog.at_level(logging.INFO, logger="quant.jobs"):
        mgr.shutdown()
    assert proc.returncode is not None
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert f"Computation {view['id'][:6]} (grid) finished: cancelled" in text
    assert "Traceback" not in text and "KeyboardInterrupt" not in text


ORPHAN_SCRIPT = """
import os, pickle, subprocess, sys
from web import job_worker
env = {**os.environ, job_worker.EXTRA_FUNCS_ENV: "tests.job_helpers:sleep",
       job_worker.PARENT_PID_ENV: str(os.getpid())}
p = subprocess.Popen([sys.executable, "-m", "web.job_worker"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, env=env, start_new_session=True)
p.stdin.write(pickle.dumps({"func": "tests.job_helpers:sleep", "args": (30,), "kwargs": {}, "what": "x"}))
p.stdin.close()
print(p.pid, flush=True)
os._exit(9)
"""


@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="needs /proc (Linux)")
def test_child_exits_by_itself_when_the_parent_dies():
    out = subprocess.run([sys.executable, "-c", ORPHAN_SCRIPT], capture_output=True, cwd=ROOT, timeout=60,
                         check=False)
    pid = int(out.stdout.split()[0])
    try:
        wait_for(lambda: not Path(f"/proc/{pid}").exists(), timeout=10, what="orphan child exited")
    finally:
        if Path(f"/proc/{pid}").exists():
            os.kill(pid, signal.SIGKILL)


def test_parent_watch_starts_only_on_posix():
    before = {t.ident for t in threading.enumerate() if t.name == "qts-job-parent"}
    assert job_worker._start_parent_watch("nt") is None
    after = {t.ident for t in threading.enumerate() if t.name == "qts-job-parent"}
    assert after == before


def test_parent_watch_reference():
    alive = {10: True, 20: False}.get
    assert job_worker._watch_reference(None, 7, alive) == 7          # no pid from the parent: the one at startup
    assert job_worker._watch_reference(7, 7, alive) == 7             # normal case
    assert job_worker._watch_reference(10, 7, alive) == 7            # intermediate launcher alive: it is the one watched
    assert job_worker._watch_reference(20, 1, alive) == 20           # parent already dead: it exits at once


WRAPPED_WORKER = """
import sys
from web import job_worker
job_worker.WATCH_OS_NAME = sys.argv[1]
sys.exit(job_worker.main())
"""


@pytest.mark.parametrize("os_name", ["nt", "posix"])
def test_child_answers_when_its_parent_is_not_the_pid_it_was_given(os_name):
    """As on Windows in a venv (Scripts\\python.exe relaunches the interpreter): the direct parent is not the server."""
    payload = pickle.dumps({"func": "tests.job_helpers:sleep", "args": (1.5,), "kwargs": {}, "what": "Test"})
    env = {**os.environ, job_worker.EXTRA_FUNCS_ENV: "tests.job_helpers:sleep",
           job_worker.PARENT_PID_ENV: str(os.getppid())}               # alive, but not the direct parent
    out = subprocess.run([sys.executable, "-c", WRAPPED_WORKER, os_name], input=payload, capture_output=True,
                         cwd=ROOT, env=env, timeout=60, check=False)
    assert out.returncode == 0, out.stderr
    assert pickle.loads(out.stdout) == {"ok": True, "result": {"slept": 1.5}, "log": []}


def test_process_value_error_gives_422(mgr_factory):
    mgr = mgr_factory(runner="process")
    st = done(mgr, mgr.submit("holdout", spec("tests.job_helpers:fail_value", "n must be between 1 and 2000"))["id"])
    assert st["error"] == {"status_code": 422, "detail": "n must be between 1 and 2000"}


def test_process_child_has_one_blas_thread_low_priority_and_no_secrets(mgr_factory, monkeypatch):
    monkeypatch.setenv("STANDBY_PRIMARY_URL", "http://vm.invalid/health")
    mgr = mgr_factory(runner="process")
    st = done(mgr, mgr.submit("backtest", spec("tests.job_helpers:env"))["id"])
    seen = st["result"]
    assert all(seen["env"][k] == "1" for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
                                               "NUMEXPR_NUM_THREADS", "PYTHONDONTWRITEBYTECODE"))
    assert seen["env"]["CONTROL_API_KEY"] is None and seen["env"]["STANDBY_PRIMARY_URL"] is None
    assert seen["pid"] != os.getpid()
    if hasattr(os, "nice"):
        assert seen["nice"] >= 10


# --------------------------------------------------------------------------- API
def _get(client, kind: str, params: dict):
    return client.get(GET_PATHS[kind], params=params)


PARITY = [
    ("backtest", {}),
    ("backtest", {"engine": "events", "trade_quantity": "2", "costs_breakdown": "true"}),
    # Fixed risk per trade: same result as the GET, also with engine=auto.
    ("backtest", {"sizer": "volatility", "risk_pct": "0.5", "atr_mult": "3", "atr_window": "10"}),
    ("backtest", {"sizer": "volatility", "engine": "events", "costs_breakdown": "true", "slippage_bps": "4"}),
    ("costs", {}),
    ("holdout", {"short_windows": "5,10", "long_windows": "30,50"}),
    ("monte-carlo", {"n": "200"}),
    ("signal-study", {}),
    ("grid", {"short_windows": "5,10", "long_windows": "30,50"}),
    ("multi", {"symbols": "SPY,QQQ,BTC-USD"}),
]


@pytest.mark.parametrize(("kind", "extra"), PARITY)
def test_job_result_is_identical_to_the_get(kind, extra, api_jobs, monkeypatch):
    import main

    api_jobs()
    q = {**BASE, **extra}
    if kind == "multi":
        real = main.engine.fetcher.get_ohlcv_with_info

        def flaky(symbol, *args, **kwargs):
            if symbol.upper() == "QQQ":
                raise RuntimeError("Yahoo does not respond")
            return real(symbol, *args, **kwargs)

        monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", flaky)
        seen = []
        monkeypatch.setattr(main.logger, "exception", lambda msg, *a, **k: seen.append(msg % a))
    with TestClient(main.app) as client:
        r = post_job(client, kind, q)
        assert r.status_code == 202, r.text
        assert tuple(r.json()) == jobs_mod.SUBMIT_KEYS and r.json()["kind"] == kind
        st = poll_done(client, r.json()["id"])
        get = _get(client, kind, q)
    assert get.status_code == 200, get.text
    assert st["status"] == "done", st
    assert st["result"] == get.json()
    if kind == "multi":
        assert st["result"]["rows"][1]["error"] == "RuntimeError: " + studies.MULTI_UNEXPECTED_ERROR
        assert "Yahoo" not in str(st["result"])
        assert len(seen) == 2 and all("QQQ" in s for s in seen)      # once for the job, once for the GET
        assert st["progress"] == {"done": 3, "total": 3, "unit": "symbols"}


def test_process_runner_holdout_is_identical_to_the_get(api_jobs):
    import main

    api_jobs(runner="process")
    q = {**BASE, "short_windows": "5,10,20", "long_windows": "30,50"}
    with TestClient(main.app) as client:
        st = poll_done(client, post_job(client, "holdout", q).json()["id"], timeout=120)
        get = _get(client, "holdout", q)
    assert st["status"] == "done", st
    assert st["result"] == get.json()


class _Ctx:
    def __init__(self):
        self.seen = []

    def progress(self, done, total):
        self.seen.append((done, total))

    def check(self):
        return None

    def stopped(self):
        return False


@pytest.mark.parametrize(("kind", "extra"), PARITY)
def test_every_kind_survives_the_trip_to_the_child(kind, extra, monkeypatch):
    """What the process runner sends to the child (pickle of the arguments) gives the GET's result."""
    import main

    captured = {}

    def fake_submit(kind_, spec_):
        captured["spec"] = spec_
        return {k: None for k in jobs_mod.SUBMIT_KEYS}

    monkeypatch.setattr(main.jobs, "submit", fake_submit)
    q = {**BASE, **extra}
    with TestClient(main.app) as client:
        assert post_job(client, kind, q).status_code == 202
        get = _get(client, kind, q)
    spec_ = captured["spec"]
    assert spec_.func in job_worker.ALLOWED_FUNCS
    args, kwargs = spec_.load(_Ctx())
    payload = pickle.loads(pickle.dumps({"func": spec_.func, "args": tuple(args), "kwargs": dict(kwargs),
                                         "what": spec_.what}, protocol=pickle.HIGHEST_PROTOCOL))
    reply = job_worker.execute(payload)
    assert reply["ok"], reply
    reply = pickle.loads(pickle.dumps(reply, protocol=pickle.HIGHEST_PROTOCOL))
    result = spec_.finish(reply["result"]) if spec_.finish else reply["result"]
    assert json.loads(main._encode_result(result)) == get.json()


def test_process_runner_multi_is_identical_to_the_get(api_jobs, monkeypatch):
    import main

    api_jobs(runner="process")
    real = main.engine.fetcher.get_ohlcv_with_info

    def flaky(symbol, *args, **kwargs):
        if symbol.upper() == "QQQ":
            raise RuntimeError("Yahoo does not respond")
        return real(symbol, *args, **kwargs)

    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", flaky)
    q = {**BASE, "symbols": "SPY,QQQ,AAPL"}
    with TestClient(main.app) as client:
        st = poll_done(client, post_job(client, "multi", q).json()["id"], timeout=120)
        get = _get(client, "multi", q)
    assert st["status"] == "done", st
    assert st["result"] == get.json() and st["result"]["failed_count"] == 1


BAD = [
    ("backtest", {"short_window": "60", "long_window": "30"}),
    ("backtest", {"engine": "rocket"}),
    ("backtest", {"engine": "vectorized", "trade_quantity": "3"}),
    ("backtest", {"sizer": "volatility", "engine": "vectorized"}),
    ("backtest", {"sizer": "x"}),
    ("backtest", {"risk_pct": "0"}),
    ("backtest", {"atr_window": "501"}),
    ("backtest", {"sizer": "fixed"}),
    ("backtest", {"sizer": "volatility", "trade_quantity": "2"}),
    ("costs", {"period": "9y"}),
    ("holdout", {"train_frac": "0.95"}),
    ("monte-carlo", {"n": "5000"}),
    ("signal-study", {"horizons": "0"}),
    ("grid", {"metric": "calmar"}),
    ("multi", {}),
    ("multi", {"symbols": "SPY,,QQQ"}),
    ("holdout", {"simbol": "SPY"}),
]


@pytest.mark.parametrize(("kind", "extra"), BAD)
def test_bad_parameters_get_the_same_422_as_the_get(kind, extra, api_jobs):
    import main

    api_jobs()
    q = {**BASE, **extra}
    with TestClient(main.app) as client:
        r = post_job(client, kind, q)
        get = _get(client, kind, q)
    assert get.status_code == 422, get.text
    assert r.status_code == 422 and r.json()["detail"] == get.json()["detail"]
    assert main.jobs.stats()["queued"] == 0


BACKTEST_ONLY_BAD = [
    {"engine": "e" * 25},
    {"trade_quantity": "abc"},
    {"trade_quantity": ""},
    {"trade_quantity": "nan"},
    {"trade_quantity": "-1"},
    {"costs_breakdown": "maybe"},
    {"costs_breakdown": ""},
    {"engine": "e" * 25, "trade_quantity": "abc", "costs_breakdown": "maybe"},
    {"sizer": "s" * 25},
    {"risk_pct": "one"},
    {"atr_mult": ""},
    {"atr_window": "2.5"},
    {"atr_window": "x"},
    {"engine": "e" * 25, "trade_quantity": "abc", "costs_breakdown": "maybe", "sizer": "s" * 25, "risk_pct": "a",
     "atr_mult": "b", "atr_window": "c"},
]


@pytest.mark.parametrize("extra", BACKTEST_ONLY_BAD)
def test_backtest_only_parameters_are_checked_like_the_get(extra, api_jobs):
    import main

    api_jobs()
    q = {**BASE, **extra}
    with TestClient(main.app) as client:
        r = post_job(client, "backtest", q)
        get = _get(client, "backtest", q)
    assert get.status_code == 422, get.text
    assert r.status_code == 422 and r.json() == get.json()


@pytest.mark.parametrize("kind", ["costs", "holdout", "grid"])
@pytest.mark.parametrize("extra", BACKTEST_ONLY_BAD[-1:])
def test_backtest_only_parameters_are_ignored_by_the_other_kinds(kind, extra, api_jobs):
    import main

    api_jobs()
    q = {**BASE, **extra, "short_windows": "5,10", "long_windows": "30,50"}
    with TestClient(main.app) as client:
        r = post_job(client, kind, q)
        assert r.status_code == 202, r.text
        st = poll_done(client, r.json()["id"])
        get = _get(client, kind, q)
    assert get.status_code == 200 and st["result"] == get.json()


def test_repeated_backtest_parameters_take_the_last_value_like_the_get(api_jobs):
    import main

    api_jobs()
    params = [*BASE.items(), ("engine", "rocket"), ("engine", "events"), ("trade_quantity", "x"),
              ("trade_quantity", "2"), ("costs_breakdown", "maybe"), ("costs_breakdown", "true")]
    with TestClient(main.app) as client:
        r = client.post("/api/jobs", params=[("kind", "backtest"), *params])
        assert r.status_code == 202, r.text
        st = poll_done(client, r.json()["id"])
        get = client.get("/api/backtest", params=params)
    assert get.status_code == 200 and st["result"] == get.json()
    assert st["result"]["costs_breakdown"] is not None


def test_bad_kind_is_422_with_the_list():
    import main

    with TestClient(main.app) as client:
        r = post_job(client, "rocket", BASE)
        assert r.status_code == 422
        assert r.json()["detail"] == ("kind must be one of backtest, costs, holdout, monte-carlo, signal-study, "
                                      "grid, multi, received 'rocket'")
        missing = client.post("/api/jobs", params=BASE)
        assert missing.status_code == 422 and missing.json()["detail"].endswith("received None")
        long = post_job(client, "k" * 500, BASE)
        assert long.status_code == 422 and len(long.json()["detail"]) < 200


def test_kind_is_not_flagged_by_check_query():
    assert studies.check_query({"kind": "holdout", **BASE})["kind"] == "holdout"


def test_queue_full_is_503_with_retry_after(api_jobs):
    import main

    api_jobs(max_queued=0)
    assert main._STUDY_GATE.acquire(blocking=False)
    try:
        with TestClient(main.app) as client:
            first = post_job(client, "holdout", BASE)
            assert first.status_code == 202
            r = post_job(client, "holdout", BASE)
            assert r.status_code == 503 and r.headers["retry-after"] == "5"
            assert r.json()["detail"] == jobs_mod.full_detail(0)
            assert client.post(f"/api/jobs/{first.json()['id']}/cancel").json()["status"] == "cancelled"
    finally:
        main._STUDY_GATE.release()


def test_jobs_disabled_is_404(api_jobs):
    import main

    api_jobs(enabled=False)
    with TestClient(main.app) as client:
        r = post_job(client, "holdout", BASE)
        assert r.status_code == 404 and r.json()["detail"] == jobs_mod.JOBS_OFF_DETAIL
        assert client.get("/api/jobs/stats").json()["enabled"] is False


def test_api_key_is_required_only_when_configured(api_jobs, monkeypatch):
    import main

    api_jobs()
    with TestClient(main.app) as client:
        assert post_job(client, "backtest", BASE).status_code == 202        # default: public like the GETs
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, jobs_require_api_key=True))
    with TestClient(main.app) as client:
        r = post_job(client, "backtest", BASE)
        assert r.status_code == 401
        ok = post_job(client, "backtest", BASE, headers=AUTH)
        assert ok.status_code == 202
        job_id = ok.json()["id"]
        assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 401
        assert client.get(f"/api/jobs/{job_id}").status_code == 200          # the status is read with the id
        assert client.post(f"/api/jobs/{job_id}/cancel", headers=AUTH).status_code == 200


def test_study_get_is_503_while_a_job_holds_the_gate(api_jobs, monkeypatch):
    import main

    api_jobs()
    release, started = threading.Event(), threading.Event()
    real = main.engine.fetcher.get_ohlcv_with_info

    def slow(*args, **kwargs):
        started.set()
        assert release.wait(30)
        return real(*args, **kwargs)

    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", slow)
    with TestClient(main.app) as client:
        job_id = post_job(client, "holdout", BASE).json()["id"]
        assert started.wait(10)
        r = client.get("/api/backtest/holdout", params=BASE)
        assert r.status_code == 503 and r.json()["detail"] == main.STUDY_BUSY_DETAIL
        assert r.headers["retry-after"] == "5"
        release.set()
        assert poll_done(client, job_id)["status"] == "done"


def test_study_get_is_503_while_a_job_waits_in_queue(api_jobs, monkeypatch):
    import main

    mgr = api_jobs()
    monkeypatch.setattr(mgr, "waiting", lambda: 1)
    with TestClient(main.app) as client:
        r = client.get("/api/backtest/grid", params=BASE)
        assert r.status_code == 503 and r.json()["detail"] == main.STUDY_BUSY_DETAIL
        assert client.get("/api/backtest", params=BASE).status_code == 200    # the GET backtest stays out
    assert not main._STUDY_GATE.locked()


def test_job_waits_while_a_get_holds_the_gate_then_runs(api_jobs):
    import main

    api_jobs()
    assert main._STUDY_GATE.acquire(blocking=False)
    held = True
    try:
        with TestClient(main.app) as client:
            job_id = post_job(client, "monte-carlo", BASE).json()["id"]
            wait_for(lambda: client.get(f"/api/jobs/{job_id}").json()["phase"] == "waiting", what="waiting")
            assert client.get("/api/jobs/stats").json()["queued"] == 1
            main._STUDY_GATE.release()
            held = False
            assert poll_done(client, job_id)["status"] == "done"
    finally:
        if held:
            main._STUDY_GATE.release()


def test_bot_keeps_running_during_a_job(api_jobs):
    import main

    mgr = api_jobs(runner="process")
    with TestClient(main.app) as client:
        view = mgr.submit("holdout", spec("tests.job_helpers:sleep", 30))
        proc = _proc_of(mgr, view["id"])
        wait_for(lambda: client.get(f"/api/jobs/{view['id']}").json()["phase"] == "computing", what="computing")
        before = main.engine.cycles
        r = client.post("/api/bot/run-once", headers=AUTH)
        assert r.status_code == 200, r.text
        assert main.engine.cycles == before + 1
        t0 = time.monotonic()
        assert client.get("/api/status").status_code == 200
        assert time.monotonic() - t0 < 1
        out = client.post(f"/api/jobs/{view['id']}/cancel")
        assert out.status_code == 200 and out.json() == {"id": view["id"], "status": "cancelled", "cancelled": True}
        wait_for(lambda: proc.returncode is not None, timeout=3, what="child terminated")


def test_big_result_is_not_reencoded_and_the_event_loop_stays_free(api_jobs, monkeypatch):
    import main

    calls = []
    real = main._encode_result
    monkeypatch.setattr(main, "_encode_result", lambda r: calls.append(1) or real(r))
    mgr = api_jobs(encode_result=main._encode_result)
    with TestClient(main.app) as client:
        view = mgr.submit("backtest", spec("tests.job_helpers:big", 400_000))
        st = poll_done(client, view["id"])
        assert st["status"] == "done" and len(st["result"]["values"]) == 400_000
        assert st["result"]["note"] == "it is large"
        stop = threading.Event()

        def hammer():
            while not stop.is_set():
                assert client.get(f"/api/jobs/{view['id']}").status_code == 200

        t = threading.Thread(target=hammer, daemon=True)
        t.start()
        try:
            for _ in range(5):
                t0 = time.monotonic()
                assert client.get("/api/status").status_code == 200
                assert time.monotonic() - t0 < 1
        finally:
            stop.set()
            t.join(30)
    assert calls == [1]


def test_status_json_matches_fastapi_encoding_of_the_get(api_jobs):
    import main

    api_jobs(encode_result=main._encode_result)
    with TestClient(main.app) as client:
        job_id = post_job(client, "monte-carlo", BASE).json()["id"]
        poll_done(client, job_id)
        raw = client.get(f"/api/jobs/{job_id}")
        get = client.get("/api/backtest/monte-carlo", params=BASE)
    assert raw.headers["content-type"] == "application/json"
    assert json.dumps(raw.json()["result"], sort_keys=True) == json.dumps(get.json(), sort_keys=True)
    assert get.text in raw.text                          # same bytes as the GET inside "result"


def test_cancel_api_is_idempotent_and_unknown_is_404(api_jobs):
    import main

    api_jobs()
    with TestClient(main.app) as client:
        job_id = post_job(client, "backtest", BASE).json()["id"]
        assert poll_done(client, job_id)["status"] == "done"
        r = client.post(f"/api/jobs/{job_id}/cancel")
        assert r.status_code == 200 and r.json() == {"id": job_id, "status": "done", "cancelled": False}
        for bad in ("x" * 22, "abc", "%2e%2e"):
            assert client.post(f"/api/jobs/{bad}/cancel").status_code == 404
            g = client.get(f"/api/jobs/{bad}")
            assert g.status_code == 404 and g.json()["detail"] == jobs_mod.JOB_UNKNOWN_DETAIL


def test_abandoned_job_via_api(api_jobs):
    import main

    clock = FakeClock()
    api_jobs(clock=clock)
    assert main._STUDY_GATE.acquire(blocking=False)
    try:
        with TestClient(main.app) as client:
            job_id = post_job(client, "holdout", BASE).json()["id"]
            clock.advance(121)
            st = client.get(f"/api/jobs/{job_id}").json()
            assert st["status"] == "cancelled" and st["error"] == {"status_code": 410,
                                                                   "detail": jobs_mod.abandoned_detail()}
    finally:
        main._STUDY_GATE.release()


def test_there_is_no_list_of_jobs_and_stats_have_no_ids(api_jobs):
    import main

    api_jobs()
    with TestClient(main.app) as client:
        job_id = post_job(client, "backtest", BASE).json()["id"]
        assert client.get("/api/jobs").status_code == 405
        stats = client.get("/api/jobs/stats")
        assert stats.status_code == 200 and tuple(stats.json()) == jobs_mod.STATS_KEYS
        assert job_id not in stats.text and job_id[:6] not in stats.text
        poll_done(client, job_id)


def test_logs_have_only_the_id_prefix(api_jobs):
    import main

    api_jobs()
    with TestClient(main.app) as client:
        job_id = post_job(client, "holdout", BASE).json()["id"]
        assert poll_done(client, job_id)["status"] == "done"
        entries = client.get("/api/logs", params={"limit": 500}).json()
    # The «HTTP Request» lines are from the tests' client (httpx); in production the requests go to uvicorn's
    # access log, which does not reach the in-memory registry of /api/logs (propagate False).
    logs = json.dumps([e for e in entries if not e["logger"].startswith("httpx")])
    assert job_id not in logs
    assert job_id[:jobs_mod.LOG_ID_CHARS] in logs
    import uvicorn.config

    assert uvicorn.config.LOGGING_CONFIG["loggers"]["uvicorn.access"]["propagate"] is False


def test_leaving_the_test_client_kills_a_running_child(api_jobs):
    import main

    mgr = api_jobs(runner="process")
    with TestClient(main.app) as client:
        view = mgr.submit("grid", spec("tests.job_helpers:sleep", 30))
        proc = _proc_of(mgr, view["id"])
        assert client.get("/health").status_code == 200
    assert proc.returncode is not None
    assert not worker_children()
    assert not main._STUDY_GATE.locked()


def test_default_manager_follows_the_settings():
    import main

    assert main.jobs.runner == main.settings.jobs_runner
    assert main.jobs.timeout_seconds == main.settings.job_timeout_seconds
    assert main.jobs.gate is main._STUDY_GATE
    assert main.jobs.encode_result is main._encode_result


def test_run_job_502_text_is_unchanged(monkeypatch):
    import main

    def broken(*args, **kwargs):
        raise RuntimeError("broken")

    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", broken)
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=BASE)
    assert r.status_code == 502 and r.json()["detail"] == "Backtest failed: RuntimeError: broken"


# ------------------------------------------------------------------------ config
JOB_ENV = ("JOBS_ENABLED", "JOBS_RUNNER", "JOB_TIMEOUT_SECONDS", "JOBS_MAX_QUEUED", "JOBS_REQUIRE_API_KEY")


def test_settings_defaults_are_the_production_values(monkeypatch):
    import config

    for name in JOB_ENV:
        monkeypatch.setenv(name, "")
    s = config.Settings()
    assert (s.jobs_enabled, s.jobs_runner, s.job_timeout_seconds, s.jobs_max_queued, s.jobs_require_api_key) == \
        (True, "process", 120, 3, False)
    for name in JOB_ENV:
        monkeypatch.delenv(name)
    s = config.Settings()
    assert (s.jobs_enabled, s.jobs_runner, s.job_timeout_seconds, s.jobs_max_queued, s.jobs_require_api_key) == \
        (True, "process", 120, 3, False)


@pytest.mark.parametrize(("name", "value"), [
    ("JOBS_ENABLED", "si"), ("JOBS_ENABLED", "2"), ("JOBS_REQUIRE_API_KEY", "ture"),
    ("JOBS_REQUIRE_API_KEY", "enabled"), ("JOBS_RUNNER", "fork"), ("JOB_TIMEOUT_SECONDS", "4"), ("JOB_TIMEOUT_SECONDS", "601"),
    ("JOB_TIMEOUT_SECONDS", "ten"), ("JOBS_MAX_QUEUED", "11"), ("JOBS_MAX_QUEUED", "-1"),
    ("JOBS_MAX_QUEUED", "1.5"),
])
def test_bad_settings_fail_at_startup(monkeypatch, name, value):
    import config

    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        config.Settings()


def test_settings_accept_the_other_values(monkeypatch):
    import config

    for name, value in (("JOBS_ENABLED", "false"), ("JOBS_RUNNER", "Thread"), ("JOB_TIMEOUT_SECONDS", "600"),
                        ("JOBS_MAX_QUEUED", "0"), ("JOBS_REQUIRE_API_KEY", "true")):
        monkeypatch.setenv(name, value)
    s = config.Settings()
    assert (s.jobs_enabled, s.jobs_runner, s.job_timeout_seconds, s.jobs_max_queued, s.jobs_require_api_key) == \
        (False, "thread", 600, 0, True)


def test_jobs_modules_are_server_only():
    """web/jobs.py and web/job_worker.py do not go in the static site and jobs.py imports only the standard library."""
    from tools.build_static_site import PY_FILES

    assert "web/jobs.py" not in PY_FILES and "web/job_worker.py" not in PY_FILES
    src = (ROOT / "web" / "jobs.py").read_text(encoding="utf-8")
    imported = set(re.findall(r"^\s*(?:from|import)\s+([A-Za-z_][\w.]*)", src, re.M))
    assert imported <= {"__future__", "json", "logging", "os", "pickle", "re", "secrets", "subprocess", "sys", "threading",
                        "time", "dataclasses", "datetime", "collections", "pathlib", "web.job_worker"}, imported


@pytest.mark.parametrize(("value", "expected"), [
    ("1", True), ("TRUE", True), (" yes ", True), ("On", True),
    ("0", False), ("false", False), ("No", False), (" off", False), ("", None), ("   ", None),
])
def test_jobs_booleans_accept_only_known_words(monkeypatch, value, expected):
    import config

    monkeypatch.setenv("JOBS_ENABLED", value)
    monkeypatch.setenv("JOBS_REQUIRE_API_KEY", value)
    s = config.Settings()
    assert s.jobs_enabled is (True if expected is None else expected)
    assert s.jobs_require_api_key is (False if expected is None else expected)


def test_blank_runner_is_the_default(monkeypatch):
    import config

    monkeypatch.setenv("JOBS_RUNNER", "   ")
    assert config.Settings().jobs_runner == "process"


def test_key_required_without_control_key_closes_jobs_with_503(api_jobs, monkeypatch, caplog):
    import main

    api_jobs()
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, jobs_require_api_key=True,
                                                              control_api_key=""))
    with caplog.at_level(logging.ERROR), TestClient(main.app) as client:
        r = post_job(client, "backtest", BASE, headers=AUTH)
        assert r.status_code == 503 and r.json()["detail"] == jobs_mod.KEY_MISSING_DETAIL
        c = client.post(f"/api/jobs/{'a' * 22}/cancel", headers=AUTH)
        assert c.status_code == 503 and c.json()["detail"] == jobs_mod.KEY_MISSING_DETAIL
        assert client.get("/api/jobs/stats").status_code == 200
        assert client.get("/api/status").status_code == 200          # the bot and the rest of the API stay up
    assert any("JOBS_REQUIRE_API_KEY" in r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR)



# ------------------------------------------- Explicit quantity with a volatility bot
@pytest.mark.parametrize("engine", ["events", "auto"])
def test_explicit_quantity_wins_over_a_volatility_bot(engine, api_jobs, monkeypatch):
    # The dashboard with the «Event-driven» engine and a fixed quantity sends engine=events&trade_quantity=2 without sizer:
    # with a bot at SIZER=volatility on the same market the requested quantity applies (sizer auto → fixed), not the 422.
    import dataclasses as dc

    import main
    from web import static_api

    api_jobs()
    bot = dc.replace(main.settings, symbol="SPY", data_interval="1d", data_period="5y", sizer="volatility",
                     sizer_risk_pct=0.5, sizer_atr_mult=3.0, sizer_atr_window=10, trade_quantity=0.0)
    monkeypatch.setattr(main, "settings", bot)
    q = {**BASE, "engine": engine, "trade_quantity": "2"}
    with TestClient(main.app) as client:
        get = _get(client, "backtest", q)
        r = post_job(client, "backtest", q)
        assert r.status_code == 202, r.text
        st = poll_done(client, r.json()["id"])
        # Without a quantity (or with 0) the bot's sizing stays, with engine=events.
        own = _get(client, "backtest", {**BASE, "engine": "events"})
        zero = _get(client, "backtest", {**BASE, "engine": "events", "trade_quantity": "0"})
    assert get.status_code == 200, get.text
    body = get.json()
    assert body["assumptions"]["sizing"]["sizer"] == "fixed" and body["assumptions"]["sizing"]["trade_quantity"] == 2.0
    assert st["status"] == "done" and st["result"] == body
    assert static_api.backtest(q, None) == body
    assert own.json()["assumptions"]["sizing"]["sizer"] == "volatility"
    assert zero.json()["assumptions"]["sizing"]["sizer"] == "volatility"
