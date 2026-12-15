"""
Months of the bot's paper account (bot part).

Rule (only one, the same in the JavaScript page): month = `timestamp[:7]` in UTC, month return = equity
at the month's last cycle against the last cycle of the previous month with cycles (the first month against the first
recorded cycle), Buy & Hold the same way on prices, without costs. The first month, the current one and those after a
pause are partial; months with cycles on simulated data are flagged; averages are only over whole months on real data.

* `core.bot_months`: pure functions (`month_digests`, `monthly_from_digests`, `bot_monthly`) and `STAMP_RE`;
* `StateStore.equity_month_digests`: the same summary with an aggregate query (it does not read all the rows);
* `TradingEngine.equity_months`: archive or memory, notes, 60 s cache;
* `GET /api/bot/equity/monthly`: response with `reserve`.

The fixture `tests/fixtures/bot_months.json` is shared with the page: same cases, same numbers.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import core.engine as engine_mod
from core.bot_months import BOT_MONTHS_RULE, STAMP_RE, bot_monthly, month_digests, monthly_from_digests
from core.engine import (BOT_MONTHS_CACHE_SECONDS, BOT_MONTHS_FAILED_WRITES, BOT_MONTHS_MEMORY, EQUITY_HISTORY_MAX,
                         TradingEngine)
from core.state_store import StateStoreError
from tests.test_bot_equity import _cycles, _engine

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "bot_months.json"
FIXTURE_CASES = ("base", "gap", "mock", "invalid", "same_month", "empty", "zero_equity", "formats", "extreme",
                 "extreme_sums")
MONTH_KEYS = {"month", "return_pct", "buy_hold_pct", "start", "end", "cycles", "mock_cycles", "partial", "gap_before",
              "simulated"}
SUMMARY_KEYS = {"months", "full_months", "simulated_months", "mean_full_pct", "buy_hold_mean_full_pct",
                "positive_full_months", "compounded_pct", "buy_hold_compounded_pct", "skipped_rows"}
BOT_MONTHS_KEYS = {"symbol", "initial_capital", "source", "reserve", "rule", "first", "last", "cycles", "months", "summary",
            "notes"}


def row(ts, equity, price, source="yahoo"):
    return {"timestamp": ts, "equity": equity, "price": price, "data_source": source}


def pct(a, b):
    """Hand computation of the return: (b / a − 1)·100."""
    return (b / a - 1) * 100


def fixture_cases() -> dict:
    return {c["name"]: c for c in json.loads(FIXTURE.read_text(encoding="utf-8"))}


# ------------------------------------------------------------------ Compound = total
def _five_months(gap: bool) -> list[dict]:
    months = ["2026-01", "2026-02", "2026-04", "2026-05", "2026-06"] if gap else \
        ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05"]
    out, eq, px = [], 10_000.0, 100.0
    for i, m in enumerate(months):
        for day in ("03", "17", "28"):
            eq *= 1 + ((i * 7 + int(day)) % 11 - 5) / 400
            px *= 1 + ((i * 5 + int(day)) % 13 - 6) / 300
            out.append(row(f"{m}-{day}T14:30:00.{i}{day}+00:00", eq, px))
    return out


@pytest.mark.parametrize("gap", [False, True])
def test_compounded_months_give_the_total_return(gap):
    rows = _five_months(gap)
    out = bot_monthly(rows)
    assert len(out["months"]) == 5
    prod = math.prod(1 + m["return_pct"] / 100 for m in out["months"])
    assert prod - 1 == pytest.approx(rows[-1]["equity"] / rows[0]["equity"] - 1, rel=1e-12)
    bh = math.prod(1 + m["buy_hold_pct"] / 100 for m in out["months"])
    assert bh - 1 == pytest.approx(rows[-1]["price"] / rows[0]["price"] - 1, rel=1e-12)
    assert out["summary"]["compounded_pct"] == pytest.approx((prod - 1) * 100, rel=1e-12)
    assert out["summary"]["buy_hold_compounded_pct"] == pytest.approx((bh - 1) * 100, rel=1e-12)
    assert [m["gap_before"] for m in out["months"]] == ([False, False, True, False, False] if gap else [False] * 5)
    assert [m["partial"] for m in out["months"]] == ([True, False, True, False, True] if gap else
                                                     [True, False, False, False, True])


# ------------------------------------------------------------------ fixture shared with the page
def test_fixture_has_the_cases_of_the_plan():
    assert tuple(fixture_cases()) == FIXTURE_CASES


@pytest.mark.parametrize("name", FIXTURE_CASES)
def test_fixture_case_equals_the_pure_function(name):
    case = fixture_cases()[name]
    out = bot_monthly(case["rows"])
    assert out == case["expected"]
    # exact JSON (the page compares it too): no NaN, no -0
    assert json.loads(json.dumps(out, allow_nan=False)) == case["expected"]
    assert set(out) == {"first", "last", "cycles", "months", "summary"}
    assert set(out["summary"]) == SUMMARY_KEYS and all(set(m) == MONTH_KEYS for m in out["months"])
    for m in out["months"]:
        for k in ("return_pct", "buy_hold_pct"):
            assert m[k] is None or math.copysign(1, m[k]) == 1 or m[k] < 0


def test_fixture_base_checked_by_hand():
    out = fixture_cases()["base"]["expected"]
    jan, feb, apr = out["months"]
    assert [m["month"] for m in out["months"]] == ["2026-01", "2026-02", "2026-04"]
    assert jan["return_pct"] == pct(10000, 10100) and jan["buy_hold_pct"] == pct(100, 101)
    assert feb["return_pct"] == pct(10100, 10302.01) and feb["buy_hold_pct"] == pct(101, 100)
    assert apr["return_pct"] == pct(10302.01, 10404) and apr["buy_hold_pct"] == pct(100, 102)
    assert jan["return_pct"] == pytest.approx(1.0) and feb["return_pct"] == pytest.approx(2.0, abs=1e-3)
    assert feb["buy_hold_pct"] == pytest.approx(-0.990099, abs=1e-6)
    assert (jan["partial"], jan["gap_before"], jan["simulated"]) == (True, False, False)
    assert (feb["partial"], feb["gap_before"], feb["simulated"]) == (False, False, False)
    assert (apr["partial"], apr["gap_before"], apr["simulated"]) == (True, True, True)
    assert (apr["cycles"], apr["mock_cycles"]) == (2, 1)
    assert (jan["start"], jan["end"]) == ("2026-01-15T10:00:00+00:00", "2026-01-31T23:00:00+00:00")
    assert feb["start"] == "2026-02-10T10:00:00Z"
    s = out["summary"]
    assert (s["months"], s["full_months"], s["simulated_months"], s["positive_full_months"]) == (3, 1, 1, 1)
    assert s["mean_full_pct"] == feb["return_pct"] and s["buy_hold_mean_full_pct"] == feb["buy_hold_pct"]
    assert s["compounded_pct"] == pct(10000, 10404) and s["compounded_pct"] == pytest.approx(4.04)
    assert s["buy_hold_compounded_pct"] == pct(100, 102) and s["skipped_rows"] == 0
    assert (out["first"], out["last"], out["cycles"]) == ("2026-01-15T10:00:00+00:00", "2026-04-30T10:00:00+00:00", 6)


def test_fixture_gap_mock_invalid_checked_by_hand():
    cases = fixture_cases()
    gap = cases["gap"]["expected"]
    assert [(m["month"], m["partial"], m["gap_before"]) for m in gap["months"]] == [
        ("2026-01", True, False), ("2026-02", False, False), ("2026-04", True, True), ("2026-05", False, False),
        ("2026-06", True, False)]
    full = [m["return_pct"] for m in gap["months"] if not m["partial"]]
    assert gap["summary"]["full_months"] == 2 and gap["summary"]["mean_full_pct"] == (0.0 + full[0] + full[1]) / 2
    # April covers March (bot off): return against the last February cycle
    feb_end = [r for r in cases["gap"]["rows"] if r["timestamp"].startswith("2026-02")][-1]
    apr_end = [r for r in cases["gap"]["rows"] if r["timestamp"].startswith("2026-04")][-1]
    assert gap["months"][2]["return_pct"] == pct(feb_end["equity"], apr_end["equity"])

    mock = cases["mock"]["expected"]
    mar = mock["months"][2]
    assert mar["month"] == "2026-03" and mar["simulated"] and not mar["partial"] and mar["mock_cycles"] == 1
    assert mock["summary"]["simulated_months"] == 1 and mock["summary"]["full_months"] == 2
    full = [m for m in mock["months"] if not m["partial"] and not m["simulated"]]
    assert [m["month"] for m in full] == ["2026-02", "2026-04"]
    assert mock["summary"]["mean_full_pct"] == (0.0 + full[0]["return_pct"] + full[1]["return_pct"]) / 2

    inv = cases["invalid"]
    assert inv["expected"]["summary"]["skipped_rows"] == 5 and inv["expected"]["cycles"] == 3
    valid = [r for r in inv["rows"] if STAMP_RE.fullmatch(str(r["timestamp"])) and isinstance(r["equity"], float)
             and r["price"] > 0]
    assert inv["expected"]["first"] == valid[0]["timestamp"]           # base = first valid row
    assert inv["expected"]["months"][0]["return_pct"] == pct(valid[0]["equity"], valid[1]["equity"])


def test_fixture_small_cases_checked_by_hand():
    cases = fixture_cases()
    same = cases["same_month"]["expected"]
    rows = cases["same_month"]["rows"]
    assert len(same["months"]) == 1 and same["months"][0]["partial"] and same["summary"]["full_months"] == 0
    assert same["months"][0]["return_pct"] == pct(rows[0]["equity"], rows[-1]["equity"])
    assert same["summary"]["mean_full_pct"] is None and same["summary"]["compounded_pct"] == pct(
        rows[0]["equity"], rows[-1]["equity"])

    empty = cases["empty"]["expected"]
    assert empty == {"first": None, "last": None, "cycles": 0, "months": [], "summary": {
        "months": 0, "full_months": 0, "simulated_months": 0, "mean_full_pct": None, "buy_hold_mean_full_pct": None,
        "positive_full_months": 0, "compounded_pct": None, "buy_hold_compounded_pct": None, "skipped_rows": 0}}

    zero = cases["zero_equity"]["expected"]
    assert [m["return_pct"] for m in zero["months"]] == [0.0, -100.0, None, pct(500, 600)]
    assert zero["summary"]["compounded_pct"] is None and zero["summary"]["full_months"] == 2
    assert zero["summary"]["mean_full_pct"] == -100.0 and zero["summary"]["positive_full_months"] == 0
    assert zero["summary"]["buy_hold_compounded_pct"] is not None

    fmt = cases["formats"]
    assert fmt["expected"]["summary"]["skipped_rows"] == 0 and fmt["expected"]["cycles"] == len(fmt["rows"])
    assert {r["timestamp"][19:20] for r in fmt["rows"]} >= {"Z", "+", "", "."}


def test_fixture_extreme_numbers_become_none_not_infinity():
    """Valid but extreme numbers: every return, average or compound that is not finite is None, like a month without a return."""
    cases = fixture_cases()
    ext = cases["extreme"]["expected"]
    assert [m["return_pct"] for m in ext["months"]] == [0.0, None, pct(10000, 1e308), 0.0, pct(1e308, 1)]
    assert pct(1e-320, 10000) == math.inf                       # 10 000 / 1e-320: beyond the maximum of the doubles
    assert [m["buy_hold_pct"] for m in ext["months"]] == [0.0, pct(100, 1e-308), 0.0, None, pct(1e308, 1)]
    assert pct(1e-308, 1e308) == math.inf
    s = ext["summary"]
    assert s["full_months"] == 3 and s["mean_full_pct"] == (0.0 + pct(10000, 1e308) + 0.0) / 2
    assert s["buy_hold_mean_full_pct"] == (0.0 + pct(100, 1e-308) + 0.0) / 2 and s["positive_full_months"] == 1
    assert s["compounded_pct"] is None and s["buy_hold_compounded_pct"] is None     # broken chain

    sums = cases["extreme_sums"]["expected"]
    assert all(m["return_pct"] is not None and m["buy_hold_pct"] is not None for m in sums["months"])
    s = sums["summary"]
    assert pct(1e-300, 1e10) == math.inf and s["compounded_pct"] is None     # finite months, no compound
    assert s["buy_hold_compounded_pct"] == pct(1.0, 1e306)
    bh = [m["buy_hold_pct"] for m in sums["months"] if not m["partial"]]
    assert math.isinf(0.0 + bh[0] + bh[1] + bh[2]) and s["buy_hold_mean_full_pct"] is None   # sum beyond 1.8e308
    eq = [m["return_pct"] for m in sums["months"] if not m["partial"]]
    assert s["mean_full_pct"] == (0.0 + eq[0] + eq[1] + eq[2]) / 3

    for name in ("extreme", "extreme_sums"):
        text = json.dumps(cases[name]["expected"], allow_nan=False)        # no Infinity or NaN
        assert "Infinity" not in text and "NaN" not in text


def test_fixture_keeps_the_eight_cases_of_the_plan_first():
    """Extreme cases are added at the end: the first 8 stay the same and in the same order."""
    names = [c["name"] for c in json.loads(FIXTURE.read_text(encoding="utf-8"))]
    assert names[:8] == ["base", "gap", "mock", "invalid", "same_month", "empty", "zero_equity", "formats"]


# ------------------------------------------------------------------ shape of the instants (same in SQL and in JS)
VALID_STAMPS = ["2026-01-01T00:00:00", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00.1",
                "2026-01-01T00:00:00.123456789", "2026-01-01T00:00:00.5Z", "2026-01-01T00:00:00.123456+00:00",
                "2026-12-31T99:99:99", "2026-02-30T10:00:00"]
INVALID_STAMPS = ["2026-00-01T00:00:00", "2026-13-01T00:00:00", "2026-19-01T00:00:00", "2026-1-01T00:00:00",
                  "2026-01-01 00:00:00", "2026-01-01T00:00:00+01:00", "2026-01-01T00:00:00-00:00",
                  "2026-01-01T00:00:00Z+00:00", "2026-01-01T00:00:00+00:00Z", "2026-01-01T00:00:00.1234567890",
                  "2026-01-01T00:00:00.", "2026-01-01T00:00:00.Z", "2026-01-01T00:00:00z", "2026-01-01t00:00:00",
                  "２０２６-01-01T00:00:00", "2026-01-01T00:00:00\n", " 2026-01-01T00:00:00", "", "2026-01-01T00:00:00.12a",
                  "2026-01-01T00:00:00ZZ", "2026-01-01T00:00", None, 20260101]


def test_stamp_re_accepts_utc_only():
    assert all(STAMP_RE.fullmatch(s) for s in VALID_STAMPS)
    assert not any(isinstance(s, str) and STAMP_RE.fullmatch(s) for s in INVALID_STAMPS)
    out = bot_monthly([row(s, 1.0, 1.0) for s in INVALID_STAMPS])
    assert out["months"] == [] and out["summary"]["skipped_rows"] == len(INVALID_STAMPS)


def _store(tmp_path, name="bot.db"):
    from core.state_store import StateStore

    store = StateStore(str(tmp_path / name))
    store.open()
    return store


def _insert(store, rows):
    con = store._con
    con.execute("BEGIN")
    con.executemany("INSERT INTO equity_snapshots (timestamp, price, cash, equity, position, action, data_source) "
                    "VALUES (?, ?, 0, ?, 0, 'HOLD', ?)",
                    [(r.get("timestamp"), r.get("price"), r.get("equity"), r.get("data_source")) for r in rows])
    con.execute("COMMIT")


BAD_VALUES = [row("2026-01-05T10:00:00+00:00", None, 100), row("2026-01-05T10:00:00+00:00", 100.0, 0),
              row("2026-01-05T10:00:00+00:00", "abc", 100), row("2026-01-05T10:00:00+00:00", 100.0, "abc"),
              row("2026-01-05T10:00:00+00:00", -1.0, 100), row("2026-01-05T10:00:00+00:00", 100.0, -2.0),
              row("2026-01-05T10:00:00+00:00", float("nan"), 100), row("2026-01-05T10:00:00+00:00", float("inf"), 100),
              row("2026-01-05T10:00:00+00:00", 100.0, float("inf")), row("2026-01-05T10:00:00+00:00", 100.0, None)]


def test_store_sql_rule_equals_the_python_rule(tmp_path):
    rows = [row(s, 1000.0 + i, 10.0 + i, "mock" if i % 3 == 0 else "yahoo")
            for i, s in enumerate(VALID_STAMPS + INVALID_STAMPS)] + BAD_VALUES
    store = _store(tmp_path)
    _insert(store, rows)
    assert store.equity_month_digests() == month_digests(rows)
    digests, skipped = store.equity_month_digests()
    assert skipped == len(INVALID_STAMPS) + len(BAD_VALUES)
    assert sum(d["cycles"] for d in digests) == len(VALID_STAMPS)
    store.close()


def test_store_digests_with_no_rows_and_on_a_closed_store(tmp_path):
    store = _store(tmp_path)
    assert store.equity_month_digests() == ([], 0)
    store.close()
    with pytest.raises(StateStoreError):
        store.equity_month_digests()


@pytest.mark.parametrize("name", ["extreme", "extreme_sums"])
def test_extreme_numbers_are_the_same_from_the_archive_and_from_memory(tmp_path, monkeypatch, name):
    rows = fixture_cases()[name]["rows"]
    db = tmp_path / "bot.db"
    eng, _ = _engine(monkeypatch, db)
    _insert(eng.state_store, rows)
    assert eng.state_store.equity_month_digests() == month_digests(rows)        # 1e-320 and 1e308 intact
    from_db = eng.equity_months()
    eng.equity_history.extend(rows)
    monkeypatch.setattr(eng.state_store, "suspended", True)
    from_memory = eng.equity_months()
    assert (from_db["source"], from_memory["source"]) == ("state_db", "memory")
    keys = ("first", "last", "cycles", "months", "summary")
    assert {k: from_db[k] for k in keys} == {k: from_memory[k] for k in keys} == fixture_cases()[name]["expected"]
    json.dumps(from_db, allow_nan=False)


# ------------------------------------------------------------------ engine: archive = pure function
def _many_rows(n, months=("2026-01", "2026-02", "2026-03", "2026-04")):
    out, eq, px = [], 10_000.0, 100.0
    per = n // len(months)
    for k in range(n):
        m = months[min(k // per, len(months) - 1)]
        day, rest = 1 + (k % per) * 27 // per, k % 3600
        eq = round(eq * (1 + ((k * 37) % 19 - 9) / 10_000), 2)
        px *= 1 + ((k * 53) % 23 - 11) / 20_000
        out.append(row(f"{m}-{day:02d}T{rest // 60 % 24:02d}:{rest % 60:02d}:00.{k:06d}+00:00", eq, px,
                       "mock" if m == months[2] and k % 500 == 0 else "yahoo"))
    return out


def test_engine_months_from_the_archive_equal_the_pure_function(tmp_path, monkeypatch):
    db = tmp_path / "bot.db"
    eng, _ = _engine(monkeypatch, db)
    rows = _many_rows(3_000)
    bad = [row("2026-02-11T10:00:00+01:00", 1.0, 1.0), row("2026-13-01T10:00:00+00:00", 1.0, 1.0),
           row("2026-02-12T10:00:00+00:00", None, 1.0), row("2026-02-12T10:00:00+00:00", 1.0, 0.0),
           row("2026-02-12T10:00:00+00:00", "abc", 1.0)]
    allrows = rows[:1000] + bad + rows[1000:]
    _insert(eng.state_store, allrows)
    assert len(allrows) > EQUITY_HISTORY_MAX and len(allrows) > 1000           # beyond the memory and the page
    out = eng.equity_months()
    pure = bot_monthly(allrows)
    assert out["source"] == "state_db" and out["notes"] == []
    assert out["months"] == pure["months"] and out["summary"] == pure["summary"]
    assert out["summary"]["skipped_rows"] == len(bad) and len(out["months"]) == 4
    assert (out["first"], out["last"], out["cycles"]) == (pure["first"], pure["last"], pure["cycles"])
    assert out["rule"] == BOT_MONTHS_RULE and out["symbol"] == "X"
    assert out["initial_capital"] == eng.equity()["initial_capital"]
    assert any(m["simulated"] for m in out["months"])
    json.dumps(out, allow_nan=False)


def test_engine_months_from_memory(monkeypatch):
    eng, fetcher = _engine(monkeypatch)
    _cycles(eng, fetcher, 3)
    out = eng.equity_months()
    assert out["source"] == "memory" and out["notes"] == [BOT_MONTHS_MEMORY]
    assert {k: out[k] for k in ("first", "last", "cycles", "months", "summary")} == bot_monthly(list(eng.equity_history))
    assert out["cycles"] == 3 and out["last"] == eng.last_signal["evaluated_at"]


def test_unreadable_archive_logs_a_warning_and_uses_memory(tmp_path, monkeypatch, caplog):
    db = tmp_path / "bot.db"
    eng, fetcher = _engine(monkeypatch, db)
    _cycles(eng, fetcher, 2)

    def broken():
        raise StateStoreError(f"archive {db} unreadable: disk I/O error")

    monkeypatch.setattr(eng.state_store, "equity_month_digests", broken)
    with caplog.at_level(logging.WARNING, logger="core.engine"):
        out = eng.equity_months()
    assert out["source"] == "memory" and out["notes"] == [BOT_MONTHS_MEMORY] and out["cycles"] == 2
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("StateStoreError" in w and "months" in w for w in warnings)
    assert not any(str(tmp_path) in w for w in warnings)                  # only the error's type, no paths


def test_suspended_archive_uses_memory(tmp_path, monkeypatch):
    db = tmp_path / "bot.db"
    db.write_bytes(b"")                          # empty file: archive suspended
    eng, fetcher = _engine(monkeypatch, db)
    assert eng.store_block
    _cycles(eng, fetcher, 1)
    assert eng.equity_months()["source"] == "memory"


def test_failed_writes_are_said(tmp_path, monkeypatch):
    db = tmp_path / "bot.db"
    eng, fetcher = _engine(monkeypatch, db)
    _cycles(eng, fetcher, 2)

    def broken(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(eng.state_store, "_insert_equity", broken)
    _cycles(eng, fetcher, 1)
    assert eng.status()["state_db"]["failed_writes"] == 1
    out = eng.equity_months()
    # months do not complete the archive with memory (unlike /api/bot/equity): the note says so
    assert out["source"] == "state_db" and out["notes"] == [BOT_MONTHS_FAILED_WRITES] and out["cycles"] == 2


# ------------------------------------------------------------------ 60 s cache
def test_cache_reads_the_archive_once_per_minute_and_after_each_cycle(tmp_path, monkeypatch):
    db = tmp_path / "bot.db"
    eng, fetcher = _engine(monkeypatch, db)
    _cycles(eng, fetcher, 2)
    now = [1000.0]
    monkeypatch.setattr(engine_mod, "_monotonic", lambda: now[0])
    real, reads = eng.state_store.equity_month_digests, []

    def counted():
        reads.append(1)
        return real()

    monkeypatch.setattr(eng.state_store, "equity_month_digests", counted)
    first = eng.equity_months()
    now[0] += BOT_MONTHS_CACHE_SECONDS - 1
    second = eng.equity_months()
    assert len(reads) == 1 and second == first
    second["months"].clear()                                     # the returned copy does not touch the cache
    assert eng.equity_months() == first and len(reads) == 1
    _cycles(eng, fetcher, 1)                                     # one cycle written: it is read again
    third = eng.equity_months()
    assert len(reads) == 2 and third["cycles"] == 3
    now[0] += BOT_MONTHS_CACHE_SECONDS + 1                       # more than 60 s: it is read again
    eng.equity_months()
    assert len(reads) == 3
    assert BOT_MONTHS_CACHE_SECONDS == 60


def test_memory_months_follow_new_cycles(monkeypatch):
    eng, fetcher = _engine(monkeypatch)
    _cycles(eng, fetcher, 1)
    assert eng.equity_months()["cycles"] == 1
    _cycles(eng, fetcher, 1)
    assert eng.equity_months()["cycles"] == 2


def test_concurrent_requests_with_an_expired_cache_read_the_archive_once(tmp_path, monkeypatch):
    """8 requests together with an expired cache: a single read of the archive, the others get its copy."""
    db = tmp_path / "bot.db"
    eng, fetcher = _engine(monkeypatch, db)
    _cycles(eng, fetcher, 2)
    real, reads = eng.state_store.equity_month_digests, []

    def slow_counted():
        reads.append(threading.current_thread().name)
        time.sleep(0.2)
        return real()

    monkeypatch.setattr(eng.state_store, "equity_month_digests", slow_counted)
    barrier, results, errors = threading.Barrier(8), [], []

    def request():
        barrier.wait()
        try:
            results.append(eng.equity_months())
        except Exception as exc:                                   # pragma: no cover - only for the message
            errors.append(repr(exc))

    threads = [threading.Thread(target=request, name=f"request-{i}") for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors and len(results) == 8
    assert len(reads) == 1, reads
    assert all(r == results[0] for r in results) and results[0]["source"] == "state_db" and results[0]["cycles"] == 2
    results[0]["months"].clear()                                   # each has its own copy
    assert results[1]["months"]
    _cycles(eng, fetcher, 1)                                       # a cycle written: a read again
    assert eng.equity_months()["cycles"] == 3 and len(reads) == 2


def test_memory_fallback_stays_in_cache_with_the_archive_key(tmp_path, monkeypatch, caplog):
    """Unreadable archive: the fallback from memory stays in the cache (60 s or until the next write)."""
    db = tmp_path / "bot.db"
    eng, fetcher = _engine(monkeypatch, db)
    _cycles(eng, fetcher, 2)
    now = [1000.0]
    monkeypatch.setattr(engine_mod, "_monotonic", lambda: now[0])
    calls = []

    def broken():
        calls.append(1)
        raise StateStoreError("archive bot.db unreadable: disk I/O error")

    monkeypatch.setattr(eng.state_store, "equity_month_digests", broken)
    with caplog.at_level(logging.WARNING, logger="core.engine"):
        first = eng.equity_months()
        now[0] += BOT_MONTHS_CACHE_SECONDS - 1
        second = eng.equity_months()
    assert first["source"] == "memory" and second == first and first["cycles"] == 2
    assert len(calls) == 1
    assert len([r for r in caplog.records if "bot months" in r.getMessage()]) == 1
    _cycles(eng, fetcher, 1)                                       # one write: the archive is retried
    assert eng.equity_months()["cycles"] == 3 and len(calls) == 2
    now[0] += BOT_MONTHS_CACHE_SECONDS + 1                         # beyond 60 s: it is retried
    eng.equity_months()
    assert len(calls) == 3


def _store_clock(monkeypatch, wait, read):
    """Fake clock of the archive: request at 100, lock taken after `wait` s, read finished after another `read` s."""
    import core.state_store as store_mod

    ticks = iter([100.0, 100.0 + wait, 100.0 + wait + read])
    monkeypatch.setattr(store_mod, "_monotonic", lambda: next(ticks))


def test_slow_read_warning_counts_only_the_read_with_the_lock_held(tmp_path, monkeypatch, caplog):
    from core.engine import BOT_MONTHS_SLOW_SECONDS

    db = tmp_path / "sub" / "bot.db"
    db.parent.mkdir()
    eng, fetcher = _engine(monkeypatch, db)
    _cycles(eng, fetcher, 1)
    slow = BOT_MONTHS_SLOW_SECONDS
    # long wait for the lock (the cycle was writing), short read: no WARNING (before it gave one on the total)
    _store_clock(monkeypatch, wait=slow + 0.5, read=0.5)
    with caplog.at_level(logging.WARNING, logger="core.engine"):
        assert eng.equity_months()["source"] == "state_db"
    assert not [r for r in caplog.records if "read in" in r.getMessage()]
    assert eng.state_store.last_months_read == (slow + 0.5, 0.5)
    # long read with the lock held: WARNING with the read and, separately, the wait
    _cycles(eng, fetcher, 1)
    _store_clock(monkeypatch, wait=0.375, read=slow + 0.5)
    with caplog.at_level(logging.WARNING, logger="core.engine"):
        assert eng.equity_months()["source"] == "state_db"
    warnings = [r.getMessage() for r in caplog.records if "read in" in r.getMessage()]
    assert len(warnings) == 1
    text = warnings[0]
    assert f"read in {slow + 0.5:.1f} s with the archive lock held" in text
    assert "after 0.4 s waiting for the lock" in text
    assert "Archive bot.db:" in text and str(tmp_path) not in text and "sub" not in text   # name, not path


# ------------------------------------------------------------------ the bot does not change
def test_the_cycle_never_computes_the_months(tmp_path, monkeypatch):
    db = tmp_path / "bot.db"
    eng, fetcher = _engine(monkeypatch, db)

    def boom(*a, **k):
        raise AssertionError("equity_months called by the cycle")

    monkeypatch.setattr(eng, "equity_months", boom)
    monkeypatch.setattr(eng.state_store, "equity_month_digests", boom)
    _cycles(eng, fetcher, 3)
    assert eng.cycles == 3 and eng.status()["state_db"]["failed_writes"] == 0
    assert len(eng.equity()["rows"]) == 3


# ------------------------------------------------------------------ API
def test_endpoint_shape_and_reserve(monkeypatch):
    import main

    with TestClient(main.app) as client:
        r = client.get("/api/bot/equity/monthly")
        body = r.json()
        assert r.status_code == 200 and set(body) == BOT_MONTHS_KEYS
        assert body["reserve"] is False and body["source"] == "memory" and body["symbol"] == main.settings.symbol
        assert body["rule"] == BOT_MONTHS_RULE and set(body["summary"]) == SUMMARY_KEYS
        assert body["notes"] == [BOT_MONTHS_MEMORY]
        monkeypatch.setattr(main, "relay", object())             # reserve server (Render)
        assert client.get("/api/bot/equity/monthly").json()["reserve"] is True
        monkeypatch.setattr(main, "relay", None)
        assert set(client.get("/api/bot/equity", params={"limit": 3}).json()) == {"symbol", "initial_capital",
                                                                                   "source", "rows"}
        assert client.post("/api/bot/equity/monthly").status_code == 405


def test_endpoint_is_in_the_docstring():
    import main

    assert "GET  /api/bot/equity/monthly" in main.__doc__


# ------------------------------------------------------------------ performance
class _CountingCursor:
    def __init__(self, cur, counter):
        self._cur, self._counter = cur, counter

    def fetchall(self):
        out = self._cur.fetchall()
        self._counter.append(len(out))
        return out

    def fetchone(self):
        out = self._cur.fetchone()
        self._counter.append(0 if out is None else 1)
        return out

    def __iter__(self):
        for r in self._cur:
            self._counter.append(1)
            yield r


class _CountingConnection:
    def __init__(self, con, counter):
        self._con, self._counter = con, counter

    def execute(self, *a):
        return _CountingCursor(self._con.execute(*a), self._counter)

    def __getattr__(self, name):
        return getattr(self._con, name)


def test_aggregate_reads_few_rows_and_is_fast(tmp_path, monkeypatch):
    db = tmp_path / "bot.db"
    eng, _ = _engine(monkeypatch, db)
    months = ("2025-09", "2025-10", "2025-11", "2025-12", "2026-01", "2026-02")
    rows = _many_rows(100_000, months)
    _insert(eng.state_store, rows)
    fetched: list[int] = []
    store = eng.state_store
    real_con = store._con
    store._con = _CountingConnection(real_con, fetched)
    try:
        t0 = time.perf_counter()
        out = eng.equity_months()
        elapsed = time.perf_counter() - t0
    finally:
        store._con = real_con                    # only the connection: the replacements of `_engine` stay
    assert out["source"] == "state_db" and out["cycles"] == 100_000 and len(out["months"]) == len(months)
    assert sum(fetched) <= 2 * len(months) + 2
    assert elapsed < 2.0, f"bot months in {elapsed:.2f} s"
    assert eng.strategy.latest_signal.__name__ == "latest"        # the fake signal of `_engine` is still there
