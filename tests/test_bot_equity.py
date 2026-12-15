# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
Bot account performance (server part): `TradingEngine.equity` and GET /api/bot/equity.

One row per cycle on real data, with the columns of the VM-less bot's equity.csv plus order_reason. Without an archive
the history is in memory (source "memory"); with STATE_DB_PATH it is read from equity_snapshots (source "state_db") and
survives a restart.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace

import pandas as pd
from fastapi.testclient import TestClient

from config import Settings
from core.engine import EQUITY_HISTORY_MAX, EQUITY_ROW_FIELDS, TradingEngine
from utils.data_fetcher import DataInfo, generate_mock_ohlcv

FULL = generate_mock_ohlcv("X", "60d", "1h")


class _Reveal:
    last_source_used = "mock"

    def __init__(self, full, k, fallback_every=0):
        self.full, self.k, self.fallback_every, self.n = full, k, fallback_every, 0

    def pin(self, *a):
        pass

    def now(self):
        return self.full.index[self.k - 1] + pd.Timedelta(minutes=30)

    def get_ohlcv_with_info(self, symbol, period, interval):
        df = self.full.iloc[: self.k].copy()
        self.n += 1
        requested = "yahoo" if self.fallback_every and self.n % self.fallback_every == 0 else "mock"
        fetched = (self.now() - pd.Timestamp(0)).total_seconds()
        return df, DataInfo(symbol=symbol, interval=interval, requested_source=requested, source="mock",
                            rows=len(df), last_bar=df.index[-1].isoformat(), fetched_at=fetched)


def _engine(monkeypatch, db="", signals=(1, 1, 0, 0, 1), k=60, fallback_every=0, **changes):
    cfg = replace(Settings(), data_source="mock", symbol="X", data_interval="1h", data_period="60d",
                  broker="paper", state_db_path=str(db), **changes)
    fetcher = _Reveal(FULL, k, fallback_every)
    eng = TradingEngine(cfg, fetcher=fetcher, clock=fetcher.now)
    seq = list(signals)

    def latest(data):
        value = seq[min(eng.cycles, len(seq) - 1)]
        return {"timestamp": data.index[-1].isoformat(), "close": float(data["close"].iloc[-1]),
                "signal": value, "action": "HOLD"}

    monkeypatch.setattr(eng.strategy, "latest_signal", latest)
    return eng, fetcher


def _cycles(eng, fetcher, n):
    for _ in range(n):
        eng.run_cycle()
        fetcher.k += 1


def test_two_cycles_two_rows_last_equity_is_the_account(monkeypatch):
    eng, fetcher = _engine(monkeypatch)
    _cycles(eng, fetcher, 2)
    out = eng.equity()
    assert out["source"] == "memory" and len(out["rows"]) == 2
    acct = eng.broker.get_account()
    last = out["rows"][-1]
    assert last["equity"] == acct["equity"] and last["cash"] == acct["cash"]
    assert last["position"] == acct["positions"].get("X", 0)
    assert [r["action"] for r in out["rows"]] == ["BUY", "HOLD"]
    assert out["rows"][0]["timestamp"] == eng.signal_history[0]["evaluated_at"]
    # like equity.csv: the reason only when it is not the signal (protections' stop)
    assert [r["order_reason"] for r in out["rows"]] == [None, None]


def test_no_rows_on_fallback_data(monkeypatch):
    eng, fetcher = _engine(monkeypatch, fallback_every=2)
    _cycles(eng, fetcher, 4)
    assert eng.cycles == 4 and len(eng.equity()["rows"]) == 2


def test_memory_is_bounded(monkeypatch):
    eng, _ = _engine(monkeypatch)
    assert eng.equity_history.maxlen == EQUITY_HISTORY_MAX


def test_archive_source_survives_restart(tmp_path, monkeypatch):
    db = tmp_path / "bot.db"
    eng, fetcher = _engine(monkeypatch, db)
    _cycles(eng, fetcher, 3)
    out = eng.equity(10)
    assert out["source"] == "state_db" and len(out["rows"]) == 3
    assert out["rows"][-1]["equity"] == eng.broker.get_account()["equity"]
    assert all(set(r) == set(EQUITY_ROW_FIELDS) for r in out["rows"])
    assert eng.equity(2)["rows"] == out["rows"][-2:]
    eng.state_store.close()
    again, fetcher2 = _engine(monkeypatch, db, k=fetcher.k)
    assert again.equity()["source"] == "state_db" and len(again.equity()["rows"]) == 3
    _cycles(again, fetcher2, 1)
    assert len(again.equity()["rows"]) == 4


def test_risk_stop_reason_in_the_archive(tmp_path, monkeypatch):
    db = tmp_path / "bot.db"
    eng, fetcher = _engine(monkeypatch, db, signals=[1, 1, 1], risk_stop_loss_pct=0.0001)
    _cycles(eng, fetcher, 3)
    reasons = [r["order_reason"] for r in eng.equity()["rows"]]
    assert "risk_stop_loss" in reasons


def test_old_archive_without_the_column_is_upgraded(tmp_path, monkeypatch):
    """Older archive (equity_snapshots without order_reason): the column is added, the rows stay."""
    db = tmp_path / "bot.db"
    eng, fetcher = _engine(monkeypatch, db)
    _cycles(eng, fetcher, 2)
    eng.state_store.close()
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE old_equity (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT, price REAL, cash REAL,
            equity REAL, position REAL, action TEXT, data_source TEXT, orders_blocked TEXT);
        INSERT INTO old_equity SELECT id, timestamp, price, cash, equity, position, action, data_source,
            orders_blocked FROM equity_snapshots;
        DROP TABLE equity_snapshots;
        ALTER TABLE old_equity RENAME TO equity_snapshots;
    """)
    assert "order_reason" not in [r[1] for r in con.execute("PRAGMA table_info(equity_snapshots)")]
    con.close()
    again, fetcher2 = _engine(monkeypatch, db, k=fetcher.k)
    assert again.store_block is None
    rows = again.equity()["rows"]
    assert len(rows) == 2 and all(r["order_reason"] is None for r in rows)
    _cycles(again, fetcher2, 1)
    assert len(again.equity()["rows"]) == 3


def test_unreadable_archive_falls_back_to_memory(tmp_path, monkeypatch):
    db = tmp_path / "bot.db"
    db.write_bytes(b"")                          # empty file: archive suspended
    eng, fetcher = _engine(monkeypatch, db)
    assert eng.store_block
    _cycles(eng, fetcher, 1)
    assert eng.equity()["source"] == "memory"


def test_endpoint_limit_and_shape():
    import main

    with TestClient(main.app) as client:
        r = client.get("/api/bot/equity")
        body = r.json()
        assert r.status_code == 200 and body["source"] == "memory" and body["symbol"] == main.settings.symbol
        assert client.get("/api/bot/equity", params={"limit": 5001}).status_code == 422


def test_old_archive_on_a_read_only_file_says_read_only(tmp_path, monkeypatch):
    """Older archive that cannot be upgraded (read-only): orders suspended, and the reason says so."""
    import core.state_store as ss

    db = tmp_path / "bot.db"
    eng, fetcher = _engine(monkeypatch, db)
    _cycles(eng, fetcher, 1)
    eng.state_store.close()
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE old_equity (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT, price REAL, cash REAL,
            equity REAL, position REAL, action TEXT, data_source TEXT, orders_blocked TEXT);
        INSERT INTO old_equity SELECT id, timestamp, price, cash, equity, position, action, data_source,
            orders_blocked FROM equity_snapshots;
        DROP TABLE equity_snapshots;
        ALTER TABLE old_equity RENAME TO equity_snapshots;
    """)
    con.close()
    real = sqlite3.connect
    monkeypatch.setattr(ss.sqlite3, "connect",
                        lambda path, **kw: real(f"file:{path}?mode=ro", uri=True, **kw))
    again, _ = _engine(monkeypatch, db, k=fetcher.k)
    assert again.store_block and "read-only" in again.store_block
    assert "unreadable" not in again.store_block


def test_failed_writes_are_filled_from_memory(tmp_path, monkeypatch):
    """With failed writes the archive is behind: the missing rows come from memory."""
    db = tmp_path / "bot.db"
    eng, fetcher = _engine(monkeypatch, db)
    _cycles(eng, fetcher, 2)

    def broken(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(eng.state_store, "_insert_equity", broken)
    _cycles(eng, fetcher, 1)                         # valid cycle, failed write
    assert eng.status()["state_db"]["failed_writes"] == 1
    out = eng.equity()
    assert out["source"] == "state_db+memory" and len(out["rows"]) == 3
    assert out["rows"][-1]["equity"] == eng.broker.get_account()["equity"]
    assert out["rows"][-1]["timestamp"] == eng.last_signal["evaluated_at"]
    monkeypatch.undo()
    _cycles(eng, fetcher, 1)                         # write succeeded again: the gap stays filled
    out = eng.equity()
    assert len(out["rows"]) == 4 and [r["timestamp"] for r in out["rows"]] == sorted(r["timestamp"] for r in out["rows"])
    assert eng.equity(2)["rows"] == out["rows"][-2:]


def test_small_limit_without_failed_writes_is_state_db(tmp_path, monkeypatch):
    """limit smaller than the rows in memory: the stale rows are not «missing» from the archive."""
    db = tmp_path / "bot.db"
    eng, fetcher = _engine(monkeypatch, db)
    _cycles(eng, fetcher, 5)
    assert eng.status()["state_db"]["failed_writes"] == 0
    out = eng.equity(2)
    assert out["source"] == "state_db" and len(out["rows"]) == 2
    assert out["rows"] == eng.equity(10)["rows"][-2:]
    assert out["rows"][-1]["equity"] == eng.broker.get_account()["equity"]
