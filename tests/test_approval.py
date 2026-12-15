# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Waiting orders (core/approval.py), pure and with an injected clock."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta

import pytest

from core.approval import (CANCELED, EXPIRED, PENDING, SENDING, SENT, Approvals, details_text, parse_approvals,
                           short_text)

T0 = datetime(2026, 1, 5, 10, 0, 0)


def _prep(a, now=T0, side="BUY", symbol="BTC-USD", **kw):
    return a.prepare(symbol=symbol, side=side, quantity=0.5, bar_price=100.0, bar="2026-01-05T09:00:00",
                     reason="signal", client_id=f"cid-{side}", now=now, **kw)


def test_prepare_sets_expiry_from_ttl_and_one_wait_per_symbol():
    a = Approvals(ttl_minutes=7)
    p = _prep(a)
    assert p.status == PENDING and p.expires_at == "2026-01-05T10:07:00" and len(p.id) == 8
    assert _prep(a) is None                         # only one waiting order per symbol
    assert _prep(a, symbol="ETH-USD") is not None


def test_claim_is_atomic_double_tap_only_one_wins():
    a = Approvals()
    p = _prep(a)
    wins = []

    def tap():
        item, why = a.claim(p.id, T0 + timedelta(minutes=1))
        wins.append(why is None)

    threads = [threading.Thread(target=tap) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert wins.count(True) == 1 and p.status == SENDING


def test_claim_after_expiry_says_expired_and_closes():
    a = Approvals(ttl_minutes=10)
    p = _prep(a)
    item, why = a.claim(p.id, T0 + timedelta(minutes=10))
    assert why == "expired" and item.status == EXPIRED and a.pending == {}
    assert a.declined == {"BTC-USD": "BUY"}
    assert a.claim(p.id, T0) == (None, "expired")      # closed by now
    assert a.claim("zzzz", T0) == (None, "expired")


def test_expire_collects_only_the_expired():
    a = Approvals(ttl_minutes=10)
    p = _prep(a)
    assert a.expire(T0 + timedelta(minutes=9)) == []
    assert a.expire(T0 + timedelta(minutes=10)) == [p] and p.status == EXPIRED


def test_decline_cancels_and_blocks_the_same_proposal_until_signal_changes():
    a = Approvals()
    p = _prep(a)
    assert a.decline(p.id).status == CANCELED
    assert a.decline(p.id) is None
    assert _prep(a) is None                            # same proposal: no
    a.sync_declined("BTC-USD", "BUY")
    assert _prep(a) is None
    a.sync_declined("BTC-USD", None)                   # the signal has changed
    assert _prep(a) is not None


def test_forget_declined_allows_repropose():
    a = Approvals()
    a.decline(_prep(a).id)
    assert a.forget_declined("BTC-USD") is True and a.forget_declined("BTC-USD") is False
    assert _prep(a) is not None


def test_release_and_close_and_cancel_all():
    a = Approvals()
    p = _prep(a)
    a.claim(p.id, T0)
    a.release(p.id)
    assert p.status == PENDING
    a.claim(p.id, T0)
    assert a.cancel_all() == []                        # being sent: it is not canceled
    assert a.close(p.id, SENT).status == SENT and a.pending == {}
    q = _prep(a)
    assert a.cancel_all() == [q] and q.status == CANCELED


def test_state_roundtrip_and_sending_returns_pending():
    a = Approvals()
    p = _prep(a)
    a.claim(p.id, T0)
    a.declined["ETH-USD"] = "SELL"
    b = Approvals()
    loaded = b.load_state(a.to_state())
    assert [x.id for x in loaded] == [p.id] and loaded[0].status == PENDING
    assert b.declined == {"ETH-USD": "SELL"}


def test_parse_discards_wrong_shapes_with_warning(caplog):
    good = _prep(Approvals()).to_dict()
    bad = [dict(good, side="HOLD"), dict(good, quantity=-1), "x", dict(good, expires_at="yesterday"),
           dict(good, status="sent")]
    with caplog.at_level(logging.WARNING, logger="quant.approval"):
        out = parse_approvals({"pending": [good] + bad, "declined": {"A": "BUY", "B": "unknown", 3: "BUY"}})
    assert len(out["pending"]) == 1 and out["declined"] == {"A": "BUY"}
    assert len(caplog.records) >= 6
    assert parse_approvals(None) == {"pending": [], "declined": {}}
    assert parse_approvals("unknown") == {"pending": [], "declined": {}}


def test_messages_show_simulation_and_expiry():
    p = _prep(Approvals())
    text = details_text(p, protections="stop 3%", account="cash 1000")
    assert "SIMULATION" in text and "BUY 0.5 BTC-USD" in text and "stop 3%" in text and "cash 1000" in text
    assert "SIMULATION" not in details_text(_prep(Approvals(), simulation=False), protections="-", account="-")
    assert "10:10" in short_text(p) and p.id in short_text(p)


# ------------------------------------------------------------------ archive
def _store(path):
    from core.state_store import StateStore
    store = StateStore(str(path))
    store.open()
    return store


def test_state_store_saves_and_loads_approvals_and_migrates_an_old_archive(tmp_path):
    import sqlite3

    from execution.broker import PaperBroker

    a = Approvals()
    p = _prep(a)
    a.declined["ETH-USD"] = "SELL"
    path = tmp_path / "s.db"
    store = _store(path)
    store.record_controls(broker_state=PaperBroker().to_state(), kill_switch=False, uncertain_symbols=[],
                          approvals=a.to_state())
    store.close()
    store = _store(path)
    snap = store.load()
    assert snap["approvals"]["pending"][0]["id"] == p.id and snap["approvals"]["declined"] == {"ETH-USD": "SELL"}
    store.close()
    # archive from before: without the `approvals` column
    con = sqlite3.connect(path)
    con.execute("ALTER TABLE snapshots DROP COLUMN approvals")
    con.commit()
    con.close()
    store = _store(path)
    assert store.load()["approvals"] is None
    store.close()
    # with BOT_MODE=auto (approvals=None) the column stays as it is
    store = _store(path)
    store.record_controls(broker_state=PaperBroker().to_state(), kill_switch=True, uncertain_symbols=[])
    assert store.load()["approvals"] is None
    store.close()
