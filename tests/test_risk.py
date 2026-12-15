"""
Bot protections: `ProtectionRisk` and `ChainedRisk` in `core/pipeline.py`.

Pause after a drawdown or a losing close (only for new BUYs, counted in distinct
candles), bot stop at the cycle's market price. The protections never suspend
orders (`blocked`): they only write a `note`, otherwise `blocked_cycles` and exit code 3 of
`tools/bot_once.py` would send false emails. With the default settings they are off and the
bot must stay identical to before (comparison with `tests/fixtures/bot_default_before.json`, recorded
with the code before the protections).
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest

from config import Settings
from execution.broker import PaperBroker
from utils.data_fetcher import DataInfo, generate_mock_ohlcv, utc_now

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "tests" / "fixtures" / "bot_default_before.json"
RISK_ENV = ("RISK_MAX_DRAWDOWN_PCT", "RISK_COOLDOWN_BARS", "RISK_STOP_LOSS_PCT", "RISK_DAILY_LOSS_PCT",
            "RISK_DAILY_PROFIT_PCT", "STATE_DB_PATH")


# ------------------------------------------------ Comparison with the bot from before
class _Walk:
    """Reveals one more candle at every cycle; now and then fallback (7) or stale (11) data."""

    last_source_used = "mock"

    def __init__(self, data, start, bad):
        self.data, self.k, self.bad, self.n = data, start, bad, 0

    def pin(self, *a):
        pass

    def get_ohlcv_with_info(self, symbol, period, interval):
        df = self.data.iloc[: self.k]
        self.k += 1
        self.n += 1
        requested, last = "mock", str(utc_now())
        if self.bad and self.n % 7 == 0:
            requested = "yahoo"
        if self.bad and self.n % 11 == 0:
            last = "2020-01-01 00:00:00"
        return df, DataInfo(symbol=symbol, interval=interval, requested_source=requested, source="mock",
                            rows=len(df), last_bar=last, fetched_at=0.0)


def _series(n, start_price=100.0):
    df = generate_mock_ohlcv("X", "2y", "1d", start_price=start_price, sigma=0.6, seed=1234).iloc[:n].copy()
    df.index = pd.date_range("2024-01-01", periods=len(df), freq="h", name="date")
    return df


# Two configurations: the default one (Settings()) and one with share, slippage, short windows and
# fallback or stale data (orders suspended).
SCENARIOS = {
    "default": dict(cfg={}, broker=None, bad=False, cycles=120),
    "short_windows_bad_data": dict(cfg=dict(short_window=5, long_window=20, position_size_pct=40.0,
                                            slippage_bps=5.0, fee_bps=10.0),
                                   broker=dict(initial_cash=7_777.0, fee_bps=10.0, slippage_bps=5.0),
                                   bad=True, cycles=150),
}

# Signal fields compared (the rest: cycle time, code fingerprint in the key).
_FIELDS = ("timestamp", "close", "signal", "signal_bar_close", "crossover", "action", "skipped",
           "data_source", "orders_blocked", "signal_reused", "sma_short", "sma_long")


def _order(o):
    if o is None:
        return None
    return {k: o[k] for k in ("symbol", "side", "quantity", "price", "status", "reason", "reference_price",
                              "fee_bps")}


def record_default_runs():
    """Signals, orders and final state of N mock cycles with `Settings()` (protections off)."""
    from core.engine import TradingEngine

    out = {}
    for name, sc in SCENARIOS.items():
        cfg = replace(Settings(), data_source="mock", **sc["cfg"])
        data = _series(sc["cycles"] + cfg.long_window + 10)
        broker = PaperBroker(**sc["broker"]) if sc["broker"] else None
        eng = TradingEngine(cfg, fetcher=_Walk(data, cfg.long_window - 5, sc["bad"]), broker=broker)
        cycles = []
        for _ in range(sc["cycles"]):
            s = eng.run_cycle()
            row = {k: s.get(k) for k in _FIELDS}
            if row["orders_blocked"] and "stale data" in row["orders_blocked"]:
                row["orders_blocked"] = "stale data"      # it contains the age, which depends on the clock
            row["order"] = _order(s["order"])
            cycles.append(row)
            keys = sorted(s)
        state = eng.broker.to_state()
        status = eng.status()
        out[name] = {"cycles": cycles, "cash": state["cash"], "positions": state["positions"],
                     "orders": [_order(o) for o in state["orders"]],
                     "rejected_count": state["rejected_count"], "status_keys": sorted(status),
                     "signal_keys": keys, "last_signal_keys": sorted(status["last_signal"]),
                     "data_orders_blocked": (status["data"] or {}).get("orders_blocked")}
    return out


def _same(a, b, path=""):
    """Exact equality, with floats within 1e-12 relative (NumPy of different versions)."""
    if isinstance(a, float) and isinstance(b, float):
        assert math.isclose(a, b, rel_tol=1e-12, abs_tol=0.0) or (a != a and b != b), f"{path}: {a!r} != {b!r}"
    elif isinstance(a, dict) and isinstance(b, dict):
        assert sorted(a) == sorted(b), f"{path}: keys {sorted(a)} != {sorted(b)}"
        for k in a:
            _same(a[k], b[k], f"{path}/{k}")
    elif isinstance(a, list) and isinstance(b, list):
        assert len(a) == len(b), f"{path}: length {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            _same(x, y, f"{path}[{i}]")
    else:
        assert a == b, f"{path}: {a!r} != {b!r}"


if __name__ == "__main__":     # regenerates the fixture: only with the code from before the protections
    import os

    for name in RISK_ENV:
        os.environ.pop(name, None)
    runs = record_default_runs()
    # One row per cycle: readable with a diff, and half the space of indent=1.
    lines = ["{"]
    for i, (name, run) in enumerate(sorted(runs.items())):
        cycles = run.pop("cycles")
        lines.append(f" {json.dumps(name)}: {{\"cycles\": [")
        lines += [f"  {json.dumps(c, sort_keys=True)}{',' if j < len(cycles) - 1 else ''}" for j, c in enumerate(cycles)]
        rest = json.dumps(run, sort_keys=True)[1:-1]
        lines.append(f" ], {rest}}}{',' if i < len(runs) - 1 else ''}")
    lines.append("}")
    GOLDEN.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("written", GOLDEN)


# ------------------------------------------------------------------ Pure units
from core.pipeline import (  # noqa: E402
    AccountView,
    ChainedRisk,
    DataGuard,
    NoRisk,
    ProtectionRisk,
    RiskContext,
    RiskDecision,
    Target,
    find_protection,
)

BUY, FLAT = Target("X", 1.0), Target("X", 0.0)


def _ctx(price=100.0, equity=10_000.0, position=0.0, bar="b0", entry=None, cash=None):
    cash = equity - position * price if cash is None else cash
    return RiskContext(data_info=None, price=price, account=AccountView(cash, position, 5.0, 0.0),
                       bar=bar, equity=equity, entry_price=entry)


def test_protections_are_off_by_default_and_validate_their_values():
    off = ProtectionRisk()
    assert not off.enabled
    assert off.review(BUY, _ctx()) == RiskDecision(BUY, None, None)
    assert ProtectionRisk(cooldown_bars=2).enabled and ProtectionRisk(stop_loss_pct=5).enabled
    for bad in (dict(max_drawdown_pct=-1), dict(max_drawdown_pct=100), dict(max_drawdown_pct=float("nan")),
                dict(stop_loss_pct=100), dict(stop_loss_pct=float("inf")), dict(cooldown_bars=-1),
                dict(cooldown_bars=1.5), dict(cooldown_bars=True), dict(max_drawdown_pct=10, cooldown_bars=0),
                dict(cooldown_bars=10_001)):
        with pytest.raises(ValueError):
            ProtectionRisk(**bad)


def test_drawdown_pauses_only_new_buys_for_cooldown_bars_counted_on_distinct_bars():
    risk = ProtectionRisk(max_drawdown_pct=10, cooldown_bars=2)
    assert risk.review(BUY, _ctx(equity=10_000, bar="b0")).target == BUY          # peak 10,000
    d = risk.review(BUY, _ctx(equity=9_000, bar="b1"))                              # −10%: pause
    assert d.target is None and d.blocked is None and "drawdown" in d.note
    st = risk.status()
    assert st["paused"] and st["pause_reason"] == "drawdown" and st["pause_bars_left"] == 2
    assert st["peak_equity"] == 10_000 and st["drawdown_pct"] == 10.0
    # More cycles on the same candle do not count: the pause is counted in candles, not in cycles.
    for _ in range(5):
        assert risk.review(BUY, _ctx(equity=9_100, bar="b1")).target is None
    assert risk.status()["pause_bars_left"] == 2
    assert risk.review(BUY, _ctx(equity=8_000, bar="b2")).target is None           # 1 candle after
    assert risk.review(BUY, _ctx(equity=8_000, bar="b3")).target is None           # 2 candles after
    assert risk.status()["pause_bars_left"] == 0 and risk.status()["paused"]
    d = risk.review(BUY, _ctx(equity=8_000, bar="b4"))                              # finished
    assert d.target == BUY and d.blocked is None
    # The peak restarts from the equity at the end of the pause (8,000), not from the stale 10,000.
    st = risk.status()
    assert not st["paused"] and st["pause_reason"] is None and st["peak_equity"] == 8_000
    assert st["drawdown_pct"] == 0.0


def test_the_pause_never_sells_an_open_position():
    # The pause stops only new BUYs: with an open position the target stays, a signal at 0 passes.
    risk = ProtectionRisk(max_drawdown_pct=10, cooldown_bars=5)
    risk.review(BUY, _ctx(equity=10_000, position=10, bar="b0"))
    d = risk.review(BUY, _ctx(equity=8_000, position=10, bar="b1"))
    assert risk.status()["paused"] and d.target == BUY and d.blocked is None
    assert risk.review(FLAT, _ctx(equity=8_000, position=10, bar="b1")).target == FLAT


def test_a_closing_trade_at_a_loss_starts_the_same_pause():
    risk = ProtectionRisk(cooldown_bars=1)
    risk.review(BUY, _ctx(equity=10_000, bar="b0"))                     # flat: entry equity
    risk.review(BUY, _ctx(equity=9_990, position=1, bar="b1"))           # bought (commission)
    assert not risk.status()["paused"]
    d = risk.review(BUY, _ctx(equity=9_950, position=0, bar="b2"))      # closed below the entry
    assert d.target is None and "losing close" in d.note and risk.status()["pause_reason"] == "loss"
    assert risk.review(BUY, _ctx(equity=9_950, bar="b3")).target is None
    assert risk.review(BUY, _ctx(equity=9_950, bar="b4")).target == BUY
    # Close in profit: no pause.
    risk.review(BUY, _ctx(equity=9_950, position=1, bar="b5"))
    assert risk.review(BUY, _ctx(equity=10_500, position=0, bar="b6")).target == BUY
    assert not risk.status()["paused"]


def test_stop_loss_sells_at_market_and_waits_for_the_signal_to_return_to_zero():
    risk = ProtectionRisk(stop_loss_pct=5)
    assert risk.review(BUY, _ctx(price=95.01, position=1, entry=100.0)).target == BUY       # above the stop
    d = risk.review(BUY, _ctx(price=95.0, position=1, entry=100.0))                         # = level
    # Reason distinct from the strategy stops' "stop_loss" (inside the candle, at the level).
    assert d.target == Target("X", 0.0, "risk_stop_loss") and d.blocked is None and "stop" in d.note
    assert risk.status()["stopped_out"] is True
    # Sold: no re-entry while the signal stays at 1, even on new candles.
    for bar in ("b1", "b2"):
        d = risk.review(BUY, _ctx(price=90.0, position=0, bar=bar))
        assert d.target is None and "stop" in d.note and d.blocked is None
    assert risk.review(FLAT, _ctx(price=90.0, position=0, bar="b3")).target == FLAT        # signal at 0
    assert risk.status()["stopped_out"] is False
    assert risk.review(BUY, _ctx(price=91.0, position=0, bar="b4")).target == BUY          # re-entry
    # Without a signal (target None: insufficient data, /api/status) the stop does not trigger.
    assert risk.review(None, _ctx(price=1.0, position=1, entry=100.0)).target is None
    assert risk.status()["stopped_out"] is False


def test_review_without_price_or_equity_changes_nothing():
    # /api/status calls review(None, RiskContext(data_info=...)): no state must change.
    risk = ProtectionRisk(max_drawdown_pct=5, cooldown_bars=3, stop_loss_pct=2)
    before = risk.to_state()
    assert risk.review(None, RiskContext(data_info=None)) == RiskDecision(None, None, None)
    assert risk.review(BUY, RiskContext(price=10.0)) == RiskDecision(BUY, None, None)
    assert risk.to_state() == before


def test_chained_risk_stops_at_the_first_block_and_joins_the_notes():
    guard = DataGuard(lambda info: "stale data" if info == "old" else None)
    risk = ProtectionRisk(max_drawdown_pct=10, cooldown_bars=1)
    chain = ChainedRisk(guard, risk)
    assert find_protection(chain) is risk and find_protection(risk) is risk
    assert find_protection(guard) is None and find_protection(NoRisk()) is None
    chain.review(BUY, replace(_ctx(equity=10_000), data_info="new"))
    before = risk.to_state()
    d = chain.review(BUY, replace(_ctx(equity=1_000), data_info="old"))    # stale data: it stops there
    assert d.blocked == "stale data" and d.target == BUY and risk.to_state() == before
    d = chain.review(BUY, replace(_ctx(equity=8_000, bar="b1"), data_info="new"))
    assert d.blocked is None and d.target is None and "drawdown" in d.note


def test_state_round_trip_and_bad_state():
    risk = ProtectionRisk(max_drawdown_pct=10, cooldown_bars=3, stop_loss_pct=5)
    risk.review(BUY, _ctx(equity=10_000, bar="b0"))
    risk.review(BUY, _ctx(equity=8_000, bar="b1"))
    state = json.loads(json.dumps(risk.to_state()))
    again = ProtectionRisk(max_drawdown_pct=10, cooldown_bars=3, stop_loss_pct=5)
    again.load_state(state)
    assert again.to_state() == risk.to_state() and again.status() == risk.status()
    # Configuration changed: pause shortened to the new duration, stop off.
    short = ProtectionRisk(max_drawdown_pct=10, cooldown_bars=1)
    short.load_state({**state, "stopped_out": True})
    assert short.status()["pause_bars_left"] == 1 and short.status()["stopped_out"] is False
    for bad in ([], {"version": 2}, {**state, "pause_bars_left": -1}, {**state, "peak_equity": "x"},
                {**state, "pause_reason": "bogus"}, {**state, "stopped_out": "no"},
                {**state, "peak_equity": float("nan")}):
        fresh = ProtectionRisk(max_drawdown_pct=10, cooldown_bars=3)
        with pytest.raises(ValueError):
            fresh.load_state(bad)
        assert fresh.to_state() == ProtectionRisk(max_drawdown_pct=10, cooldown_bars=3).to_state()


def test_status_has_the_risk_keys():
    st = ProtectionRisk(max_drawdown_pct=10, cooldown_bars=2, stop_loss_pct=3).status()
    assert set(st) == {"max_drawdown_pct", "cooldown_bars", "stop_loss_pct", "peak_equity", "drawdown_pct",
                       "paused", "pause_reason", "pause_bars_left", "stopped_out", "last_note"}
    assert st["peak_equity"] is None and st["drawdown_pct"] is None and st["paused"] is False
    json.dumps(st)


# ------------------------------------------------------------- Configuration
def _settings(monkeypatch, **env):
    for name in RISK_ENV:
        monkeypatch.delenv(name, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings()


def test_settings_read_the_protections(monkeypatch):
    cfg = _settings(monkeypatch)
    assert (cfg.risk_max_drawdown_pct, cfg.risk_cooldown_bars, cfg.risk_stop_loss_pct) == (0.0, 0, 0.0)
    assert cfg.state_db_path == ""
    cfg = _settings(monkeypatch, RISK_MAX_DRAWDOWN_PCT="15", RISK_COOLDOWN_BARS=" 24 ", RISK_STOP_LOSS_PCT="",
                    STATE_DB_PATH=" /data/bot.db ")
    assert (cfg.risk_max_drawdown_pct, cfg.risk_cooldown_bars, cfg.risk_stop_loss_pct) == (15.0, 24, 0.0)
    assert cfg.state_db_path == "/data/bot.db"


@pytest.mark.parametrize("env", [
    dict(RISK_MAX_DRAWDOWN_PCT="nan", RISK_COOLDOWN_BARS="2"),
    dict(RISK_STOP_LOSS_PCT="inf"),
    dict(RISK_STOP_LOSS_PCT="abc"),
    dict(RISK_STOP_LOSS_PCT="-1"),
    dict(RISK_MAX_DRAWDOWN_PCT="100", RISK_COOLDOWN_BARS="2"),
    dict(RISK_COOLDOWN_BARS="1.5"),
    dict(RISK_COOLDOWN_BARS="-3"),
    dict(RISK_COOLDOWN_BARS="10001"),
    dict(RISK_MAX_DRAWDOWN_PCT="10"),                          # drawdown without a pause: it would have no effect
    dict(RISK_MAX_DRAWDOWN_PCT="10", RISK_COOLDOWN_BARS="0"),
])
def test_bad_protection_values_stop_the_start(monkeypatch, env):
    with pytest.raises(ValueError, match="RISK_"):
        _settings(monkeypatch, **env)


# ------------------------------------------------- Bot from before with the protections off
def test_default_settings_keep_the_bot_identical(monkeypatch):
    for name in RISK_ENV:
        monkeypatch.delenv(name, raising=False)
    before = json.loads(GOLDEN.read_text(encoding="utf-8"))
    now = record_default_runs()
    for name in SCENARIOS:
        old, new = before[name], now[name]
        _same(new["cycles"], old["cycles"], name)                 # orders, signal, orders_blocked, skipped
        for key in ("cash", "positions", "orders", "rejected_count", "data_orders_blocked", "signal_keys",
                    "last_signal_keys"):
            _same(new[key], old[key], f"{name}/{key}")
        # In /api/status the only additions: risk and state_db (null: off), strategy_params (leftover 3),
        # rating_filter (null: consensus filter off), strategy_exits (null: bot stops off)
        # and rules (rules file, fingerprint and sources).
        assert set(new["status_keys"]) - set(old["status_keys"]) == {"risk", "state_db", "strategy_params",
                                                                     "rating_filter", "strategy_exits", "rules"}
        assert set(old["status_keys"]) <= set(new["status_keys"])


def test_default_status_has_null_risk_and_state_db(monkeypatch):
    from core.engine import TradingEngine

    for name in RISK_ENV:
        monkeypatch.delenv(name, raising=False)
    eng = TradingEngine(replace(Settings(), data_source="mock"))
    eng.run_cycle()
    status = eng.status()
    assert status["risk"] is None and status["state_db"] is None and eng.protection is None
    assert "risk_note" not in status["last_signal"]
    assert type(eng.risk).__name__ == "DataGuard"                 # same check as before


# ---------------------------------------------------------- Engine with the protections
class _Reveal:
    """Fixed data with one more candle at every `step()`; last candle forming."""

    last_source_used = "mock"

    def __init__(self, full, k):
        # `close`: cycle price (forming candle); `closed_close`: close of the last closed one.
        self.full, self.k, self.close, self.closed_close = full, k, None, None

    def pin(self, *a):
        pass

    def now(self):
        return self.full.index[self.k - 1] + pd.Timedelta(minutes=30)

    def get_ohlcv_with_info(self, symbol, period, interval):
        df = self.full.iloc[: self.k].copy()
        if self.close is not None:
            df.iloc[-1, df.columns.get_loc("close")] = self.close
        if self.closed_close is not None:
            df.iloc[-2, df.columns.get_loc("close")] = self.closed_close
        fetched = (self.now() - pd.Timestamp(0)).total_seconds()
        return df, DataInfo(symbol=symbol, interval=interval, requested_source="mock", source="mock",
                            rows=len(df), last_bar=df.index[-1].isoformat(), fetched_at=fetched)


def _risk_engine(monkeypatch, fee_bps=5.0, **risk):
    from core.engine import TradingEngine

    cfg = replace(Settings(), data_source="mock", symbol="X", data_interval="1h", data_period="60d",
                  fee_bps=fee_bps, slippage_bps=0.0, position_size_pct=100.0, trade_quantity=0.0, **risk)
    full = generate_mock_ohlcv("X", "60d", "1h")
    fetcher = _Reveal(full, cfg.long_window + 5)
    eng = TradingEngine(cfg, fetcher=fetcher, clock=fetcher.now)
    value = {"v": 1}
    monkeypatch.setattr(eng.strategy, "latest_signal",
                        lambda data: {"timestamp": data.index[-1].isoformat(), "close": 1.0,
                                      "signal": value["v"], "action": "HOLD"})

    def sig(v):
        # Same closed candle: without emptying the cache the engine would reuse the signal.
        value["v"] = v
        eng._signal_cache = None
        eng.last_signal = None        # the key saved in last_signal would fill the cache again

    return eng, fetcher, sig


def test_engine_fills_the_risk_context(monkeypatch):
    seen = []

    class Spy:
        def review(self, target, context):
            seen.append(context)
            return RiskDecision(target)

    from core.engine import TradingEngine

    eng, fetcher, sig = _risk_engine(monkeypatch)
    eng = TradingEngine(eng.cfg, fetcher=fetcher, clock=fetcher.now, risk=Spy())
    monkeypatch.setattr(eng.strategy, "latest_signal",
                        lambda data: {"timestamp": "t", "close": 1.0, "signal": 1, "action": "HOLD"})
    fetcher.close = 100.0
    eng.run_cycle()
    ctx = seen[-1]
    assert ctx.bar == fetcher.full.index[fetcher.k - 2].isoformat()          # last candle closed
    assert ctx.price == 100.0 and ctx.equity == eng.broker.initial_cash and ctx.entry_price is None
    assert ctx.account.cash == 10_000 and ctx.account.position == 0
    fetcher.close = 110.0
    eng.run_cycle()
    ctx = seen[-1]
    qty = eng.broker.get_position("X")
    assert ctx.entry_price == eng.broker.orders[-1].price == 100.0
    # Equity (peak and drawdown) on the close of the last closed candle, like the backtest's close[t];
    # the cycle price (forming candle) stays for the stop.
    closed_close = float(fetcher.full["close"].iloc[fetcher.k - 2])
    assert ctx.price == 110.0
    assert ctx.equity == eng.broker.cash + qty * closed_close


def test_engine_stop_loss_sells_with_fee_and_waits_for_a_flat_signal(monkeypatch):
    eng, fetcher, sig = _risk_engine(monkeypatch, risk_stop_loss_pct=5.0)
    fetcher.close = 100.0
    first = eng.run_cycle()
    assert first["action"] == "BUY" and first["risk_note"] is None
    qty = eng.broker.get_position("X")
    fetcher.close = 94.0                                           # below 95 = 100 · (1 − 5%)
    stop = eng.run_cycle()
    assert stop["action"] == "SELL" and stop["orders_blocked"] is None and "stop" in stop["risk_note"]
    sell = eng.broker.orders[-1]
    assert sell.side == "SELL" and sell.quantity == qty and sell.price == 94.0 and sell.fee_bps == 5.0
    # The reason stays on the order (broker.json, orders table), the history distinguishes the stop.
    assert sell.reason == "risk_stop_loss" and stop["order"]["reason"] == "risk_stop_loss"
    assert eng.broker.to_state()["orders"][-1]["reason"] == "risk_stop_loss"
    assert eng.broker.orders[0].reason is None                   # Signal BUY: as always
    assert PaperBroker.from_state(json.loads(json.dumps(eng.broker.to_state()))).orders[-1].reason == "risk_stop_loss"
    assert eng.broker.cash == pytest.approx(qty * 94.0 * (1 - 5 / 10_000) + (10_000 - qty * 100.0 * 1.0005))
    st = eng.status()["risk"]
    assert st["stopped_out"] is True and "stop" in st["last_note"]
    # Signal still at 1: no re-entry, even on a new candle; no suspended order.
    fetcher.k += 1
    held = eng.run_cycle()
    assert held["action"] == "HOLD" and held["order"] is None and held["orders_blocked"] is None
    assert "stop" in held["risk_note"]
    sig(0)
    assert eng.run_cycle()["action"] == "HOLD" and eng.status()["risk"]["stopped_out"] is False
    sig(1)
    assert eng.run_cycle()["action"] == "BUY"


def test_engine_drawdown_pause_counts_candles_not_cycles(monkeypatch):
    eng, fetcher, sig = _risk_engine(monkeypatch, fee_bps=0.0, risk_max_drawdown_pct=10.0,
                                     risk_cooldown_bars=2)
    # The −15% in an hourly candle is also an anomalous candle (no new BUY in that cycle): here only
    # the drawdown pause counts, the anomalous candle has its tests in test_suspicious_bars.py.
    import core.engine as ce

    monkeypatch.setattr(ce, "suspicious_bars", lambda data, *a, **k: [False] * len(data))
    fetcher.close = 100.0
    assert eng.run_cycle()["action"] == "BUY"
    # −15% on the equity, measured on the close of the last closed candle (like the backtest's close[t]).
    fetcher.close = fetcher.closed_close = 85.0
    sig(0)
    out = eng.run_cycle()
    assert out["action"] == "SELL" and "drawdown" in out["risk_note"]    # sells are not stopped
    sig(1)
    for _ in range(4):                                             # same candle, more cycles
        out = eng.run_cycle()
        assert out["action"] == "HOLD" and out["orders_blocked"] is None and "pause" in out["risk_note"]
    assert eng.status()["risk"]["pause_bars_left"] == 2
    for left in (1, 0):
        fetcher.k += 1
        assert eng.run_cycle()["action"] == "HOLD" and eng.status()["risk"]["pause_bars_left"] == left
    fetcher.k += 1
    assert eng.run_cycle()["action"] == "BUY"
    st = eng.status()["risk"]
    assert st["paused"] is False and st["pause_reason"] is None
    assert st["max_drawdown_pct"] == 10.0 and st["cooldown_bars"] == 2 and st["stop_loss_pct"] == 0.0
    assert eng.status()["data"]["orders_blocked"] is None


# ------------------------------------------------------------------ bot_once
@pytest.fixture
def bot_env(monkeypatch, tmp_path):
    for name in RISK_ENV:
        monkeypatch.delenv(name, raising=False)
    for k, v in dict(DATA_SOURCE="mock", SYMBOL="BTC-USD", DATA_INTERVAL="1h", DATA_PERIOD="60d",
                     INITIAL_CAPITAL="10000").items():
        monkeypatch.setenv(k, v)
    return tmp_path / "state"


def _status(state_dir):
    return json.loads((state_dir / "status.json").read_text(encoding="utf-8"))


def test_bot_once_pause_is_never_a_blocked_cycle(bot_env, monkeypatch, capsys):
    from tools import bot_once

    monkeypatch.setenv("RISK_MAX_DRAWDOWN_PCT", "1")
    monkeypatch.setenv("RISK_COOLDOWN_BARS", "1000")
    # Peak at 10,000, then a fake drawdown: the pause stays for all the runs, the orders do not.
    assert bot_once.main(["--state-dir", str(bot_env)]) == 0
    status = _status(bot_env)
    state = status["risk_state"]
    state.update(peak_equity=1e9)
    (bot_env / "status.json").write_text(json.dumps({**status, "risk_state": state}))
    for _ in range(bot_once.BLOCKED_CYCLES_LIMIT + 2):
        assert bot_once.main(["--state-dir", str(bot_env)]) == 0
        status = _status(bot_env)
        assert status["blocked_cycles"] == 0 and status["last_signal"]["orders_blocked"] is None
        assert status["risk"]["paused"] is True and status["risk"]["pause_reason"] == "drawdown"
    assert "::error::" not in capsys.readouterr().out


def test_bot_once_keeps_the_risk_state_between_runs(bot_env, monkeypatch):
    from tools import bot_once

    monkeypatch.setenv("RISK_STOP_LOSS_PCT", "5")
    monkeypatch.setenv("RISK_COOLDOWN_BARS", "3")
    assert bot_once.main(["--state-dir", str(bot_env)]) == 0
    status = _status(bot_env)
    assert status["risk"]["stop_loss_pct"] == 5.0 and status["risk_state"]["version"] == 1
    status["risk_state"]["stopped_out"] = True
    (bot_env / "status.json").write_text(json.dumps(status))
    assert bot_once.main(["--state-dir", str(bot_env)]) == 0
    assert _status(bot_env)["risk"]["stopped_out"] in (True, False)       # loaded, then updated
    assert _status(bot_env)["risk_state"]["version"] == 1


@pytest.mark.parametrize("bad", ["broken", [1], {"version": 9}, {"version": 1, "pause_bars_left": -4}])
def test_bot_once_unreadable_risk_state_restarts_with_a_warning(bot_env, monkeypatch, capsys, bad):
    from tools import bot_once

    monkeypatch.setenv("RISK_STOP_LOSS_PCT", "5")
    assert bot_once.main(["--state-dir", str(bot_env)]) == 0
    status = _status(bot_env)
    (bot_env / "status.json").write_text(json.dumps({**status, "risk_state": bad}))
    capsys.readouterr()
    assert bot_once.main(["--state-dir", str(bot_env)]) == 0
    status = _status(bot_env)
    assert status["risk_state"]["version"] == 1 and status["last_error"] is None and status["cycles"] == 2
    out = capsys.readouterr().out.splitlines()
    assert [line for line in out if line.startswith("::warning::") and "risk_state" in line]
    logs = json.loads((bot_env / "logs.json").read_text())
    assert any("risk_state" in l["message"] and l["level"] == "WARNING" for l in logs)


def test_bot_once_without_protections_writes_no_risk_state(bot_env):
    from tools import bot_once

    assert bot_once.main(["--state-dir", str(bot_env)]) == 0
    status = _status(bot_env)
    assert "risk_state" not in status and status["risk"] is None and status["state_db"] is None


def test_bot_once_bad_protection_values_fail_before_the_cycle(bot_env, monkeypatch):
    from tools import bot_once

    monkeypatch.setenv("RISK_STOP_LOSS_PCT", "nan")
    assert bot_once.main(["--state-dir", str(bot_env)]) == 1
    status = _status(bot_env)
    assert "Invalid configuration" in status["last_error"] and "RISK_STOP_LOSS_PCT" in status["last_error"]
    assert not (bot_env / "broker.json").exists()



# ------------------------------------------------- Fixes after QA and review
def test_loss_pause_with_a_drawdown_becomes_a_drawdown_pause_and_ends():
    # QA reproduction (perma_pause.py): signal SELL with dd 4.985%, the commission takes it
    # beyond 5% and the close is a loss. Before, the pause stayed «loss» and lengthened at every
    # candle forever (equity still, peak never restarted).
    risk = ProtectionRisk(max_drawdown_pct=5, cooldown_bars=2)
    fee = 5.0
    cash, pos = 10_000.0, 0.0

    def step(bar, price, target, entry=None):
        return risk.review(target, _ctx(price=price, equity=cash + pos * price, position=pos, bar=f"b{bar}",
                                        entry=entry, cash=cash))

    assert step(1, 100.0, BUY).target == BUY
    qty = 99.9
    cash -= qty * 100 * (1 + fee / 1e4)
    pos = qty
    step(2, 104.0, BUY, 100.0)
    peak = cash + pos * 104.0
    p3 = (peak * (1 - 0.04985) - cash) / pos
    step(3, p3, FLAT, 100.0)
    cash += pos * p3 * (1 - fee / 1e4)
    pos = 0.0
    blocked = [step(b, 120.0 + b, BUY).target is None for b in range(4, 40)]
    st = risk.status()
    assert blocked[:3] == [True, True, True] and not any(blocked[3:])       # the event's candle + 2
    assert st["paused"] is False and st["peak_equity"] == round(cash, 2) and st["drawdown_pct"] == 0.0


def test_drawdown_while_paused_for_loss_turns_the_pause_into_drawdown():
    risk = ProtectionRisk(max_drawdown_pct=10, cooldown_bars=2)
    risk.review(BUY, _ctx(equity=10_000, bar="b0"))
    risk.review(BUY, _ctx(equity=9_995, position=1, bar="b1"))
    # SELL at 9,002 (dd 9.98%) that becomes 8,997.5 with the commission: loss and drawdown together.
    d = risk.review(BUY, _ctx(equity=8_997.5, position=0, bar="b2"))
    assert d.target is None and risk.status()["pause_reason"] == "drawdown"
    assert risk.status()["pause_bars_left"] == 2
    assert [risk.review(BUY, _ctx(equity=8_997.5, bar=f"b{b}")).target for b in (3, 4, 5)] == [None, None, BUY]
    assert risk.status()["peak_equity"] == 8_997.5


@pytest.mark.parametrize("seed", range(300))
def test_with_constant_equity_no_pause_lasts_more_than_cooldown_plus_one_bars(seed):
    # Property: after any history (buys, sells, stops, drawdown), with the account flat and
    # the equity still, no pause lasts more than cooldown_bars + 1 candles.
    import random

    rnd = random.Random(seed)
    cooldown = rnd.randint(1, 6)
    risk = ProtectionRisk(max_drawdown_pct=rnd.choice([0, 1, 2.5, 5, 10]), cooldown_bars=cooldown,
                          stop_loss_pct=rnd.choice([0, 1, 1.5, 5]))
    equity, pos, entry, bar = 10_000.0, 0.0, None, 0
    for _ in range(rnd.randint(5, 80)):
        bar += 1
        price = 100 * (1 + rnd.uniform(-0.2, 0.2))
        equity *= 1 + rnd.uniform(-0.06, 0.05)
        target = rnd.choice([BUY, FLAT, None])
        d = risk.review(target, _ctx(price=price, equity=equity, position=pos, bar=f"b{bar}", entry=entry))
        if d.target is not None and d.target.weight > 0 and pos == 0:
            pos, entry = 1.0, price
        elif d.target is not None and d.target.weight == 0 and pos > 0:
            pos, entry = 0.0, None
            equity *= 1 - rnd.uniform(0, 0.01)
    if pos > 0:                                  # closing, then flat account and equity stops
        bar += 1
        risk.review(FLAT, _ctx(equity=equity, position=pos, bar=f"b{bar}", entry=entry))
    paused = []
    for _ in range(cooldown + 6):
        bar += 1
        risk.review(BUY, _ctx(equity=equity, position=0.0, bar=f"b{bar}"))
        # The pause, not the stop that triggered (which waits for the signal at 0 by rule, not by candles).
        paused.append(risk.status()["paused"])
    assert sum(paused) <= cooldown + 1 and not any(paused[cooldown + 1:]), (seed, paused, risk.status())


def test_the_loss_is_measured_before_the_buy_commission():
    # Mutation M9: the entry equity after the BUY's commission would not see this loss.
    risk = ProtectionRisk(cooldown_bars=2)
    risk.review(BUY, _ctx(equity=10_000, bar="b0"))                  # flat: before the BUY
    risk.review(BUY, _ctx(equity=9_995, position=1, bar="b1"))       # after the BUY (commission 5)
    d = risk.review(BUY, _ctx(equity=9_998, position=0, bar="b2"))   # above 9 995, below 10 000
    assert d.target is None and risk.status()["pause_reason"] == "loss"


def test_engine_pause_after_a_stop_lets_the_bot_buy_again_on_a_long_gbm_run(monkeypatch):
    # QA scenario: drawdown 2.5%, pause 3, stop 1.5%, GBM with seed 0. Before: after a stop
    # no BUY for hundreds of cycles. Every pause ends within 2·cooldown + 1 candles (a «loss»
    # pause turns at most once into a «drawdown» one, which restarts from the peak at the end of the pause).
    import numpy as np

    from core.engine import TradingEngine

    rng = np.random.default_rng(0)
    n, dt, sigma = 24 * 40, 1 / (252 * 24), 1.5
    c = 60_000 * np.exp(np.cumsum(-0.5 * sigma**2 * dt + sigma * np.sqrt(dt) * rng.standard_normal(n)))
    o = np.r_[c[0], c[:-1]]
    full = pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.001, "low": np.minimum(o, c) * 0.999,
                         "close": c, "volume": 1e6},
                        index=pd.date_range("2026-08-01", periods=n, freq="h", name="date"))
    cfg = replace(Settings(), data_source="mock", symbol="X", data_interval="1h", data_period="60d",
                  short_window=2, long_window=5, risk_max_drawdown_pct=2.5, risk_cooldown_bars=3,
                  risk_stop_loss_pct=1.5)
    fetcher = _Reveal(full, 10)
    eng = TradingEngine(cfg, fetcher=fetcher, clock=fetcher.now)
    episodes, run, stops, buys_after_stop = [], 0, 0, 0
    for _ in range(n - 11):
        sig = eng.run_cycle()
        fetcher.k += 1
        st = eng.status()["risk"]
        assert sig["orders_blocked"] is None
        if st["paused"]:
            run += 1
        elif run:
            episodes.append(run)
            run = 0
        if sig["order"] and sig["order"]["reason"] == "risk_stop_loss":
            stops += 1
        elif stops and sig["action"] == "BUY":
            buys_after_stop += 1
    assert stops and buys_after_stop and episodes
    assert max(episodes + [run]) <= 2 * cfg.risk_cooldown_bars + 1


def test_note_is_a_warning_only_when_it_changes(monkeypatch, caplog):
    import logging

    eng, fetcher, sig = _risk_engine(monkeypatch, fee_bps=0.0, risk_max_drawdown_pct=10.0, risk_cooldown_bars=5)
    fetcher.close = 100.0
    eng.run_cycle()
    fetcher.close = fetcher.closed_close = 85.0
    sig(0)
    eng.run_cycle()
    sig(1)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="core.engine"):
        for _ in range(4):
            eng.run_cycle()
    notes = [r for r in caplog.records if r.getMessage().startswith("Protections")]
    # The first cycle adds the losing close (different note), then the same note repeats.
    assert [r.levelname for r in notes] == ["WARNING", "WARNING", "INFO", "INFO"]
    assert notes[1].getMessage() == notes[2].getMessage() == notes[3].getMessage() != notes[0].getMessage()


def test_bot_once_risk_state_follows_the_saved_broker(bot_env, monkeypatch):
    # Mutation M11: if broker.json is not saved, risk_state stays as before (like last_rejection).
    from core.engine import TradingEngine
    from tools import bot_once

    monkeypatch.setenv("RISK_MAX_DRAWDOWN_PCT", "1")
    monkeypatch.setenv("RISK_COOLDOWN_BARS", "100")
    assert bot_once.main(["--state-dir", str(bot_env)]) == 0
    status = _status(bot_env)
    state = {**status["risk_state"], "peak_equity": 1e9}          # this cycle will start a pause
    (bot_env / "status.json").write_text(json.dumps({**status, "risk_state": state}))
    original = TradingEngine.run_cycle

    def run_then_corrupt(self):
        out = original(self)
        assert self.protection.paused
        self.broker.last_prices["BTC-USD"] = 0.0                    # broker state cannot be reloaded
        return out

    monkeypatch.setattr(TradingEngine, "run_cycle", run_then_corrupt)
    assert bot_once.main(["--state-dir", str(bot_env)]) == 1
    after = _status(bot_env)
    assert after["broker_saved"] is False and after["risk_state"] == state


def test_bot_once_equity_csv_keeps_its_columns_and_records_the_stop(bot_env, monkeypatch):
    # equity.csv: with the protections off the file stays as it was (same columns); the order's reason
    # is added at the end (order_reason) only when needed, rewriting the header.
    import csv

    from tools import bot_once

    assert bot_once.main(["--state-dir", str(bot_env)]) == 0
    header = (bot_env / "equity.csv").read_text().splitlines()[0]
    assert header.split(",") == bot_once.EQUITY_FIELDS
    rows = [{"timestamp": "t", "action": "SELL", "order_reason": "risk_stop_loss"}]
    bot_once._append_equity(bot_env / "equity.csv", rows[0])
    with (bot_env / "equity.csv").open(encoding="utf-8") as fh:
        table = list(csv.DictReader(fh))
    assert list(table[0]) == bot_once.EQUITY_FIELDS + ["order_reason"]
    assert table[0]["order_reason"] == "" and table[-1]["order_reason"] == "risk_stop_loss"
    assert len(table) == 2


def test_drawdown_uses_the_closed_candle_not_the_live_price(monkeypatch):
    # A crash of the forming candle alone does not start the pause (the stop instead
    # looks at the cycle price).
    eng, fetcher, sig = _risk_engine(monkeypatch, fee_bps=0.0, risk_max_drawdown_pct=10.0, risk_cooldown_bars=2)
    fetcher.close = 100.0
    eng.run_cycle()
    fetcher.close = 50.0
    eng.run_cycle()
    assert eng.status()["risk"]["paused"] is False


def test_unreadable_equity_csv_is_a_warning_not_a_red_run(bot_env, capsys):
    from tools import bot_once

    assert bot_once.main(["--state-dir", str(bot_env)]) == 0
    (bot_env / "equity.csv").write_bytes(b"\xff\xfe\x00timestamp,\xc3\x28price\n")      # broken encoding
    capsys.readouterr()
    assert bot_once.main(["--state-dir", str(bot_env)]) == 0
    assert _status(bot_env)["cycles"] == 2 and _status(bot_env)["last_error"] is None   # state saved
    out = capsys.readouterr().out.splitlines()
    assert [line for line in out if line.startswith("::warning::") and "equity.csv" in line]


def test_equity_migration_tolerates_rows_longer_than_the_header(tmp_path):
    from tools import bot_once

    path = tmp_path / "equity.csv"
    path.write_text(",".join(bot_once.EQUITY_FIELDS) + "\n" + ",".join(["x"] * 10) + "\n", encoding="utf-8")
    bot_once._append_equity(path, {"timestamp": "t", "order_reason": "risk_stop_loss"})
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0].split(",") == bot_once.EQUITY_FIELDS + ["order_reason"] and len(lines) == 3
    assert lines[-1].endswith(",risk_stop_loss")


# ------------------------------------------------ Daily loss and gain limits
def _day(hour, day=2):
    return f"2024-01-{day:02d}T{hour:02d}:00:00"


def _daily(**kw):
    return ProtectionRisk(calendar="24/7", **kw)


def test_daily_limits_are_off_by_default_and_keep_the_old_state_and_status():
    risk = ProtectionRisk(max_drawdown_pct=10, cooldown_bars=2, stop_loss_pct=3)
    assert risk.daily_loss_pct == 0.0 and risk.daily_profit_pct == 0.0
    assert not ProtectionRisk().enabled
    assert _daily(daily_loss_pct=2).enabled and _daily(daily_profit_pct=4).enabled
    # Off: same keys as before in status() and in to_state() (state version 1).
    assert set(risk.status()) == {"max_drawdown_pct", "cooldown_bars", "stop_loss_pct", "peak_equity",
                                  "drawdown_pct", "paused", "pause_reason", "pause_bars_left", "stopped_out",
                                  "last_note"}
    assert set(risk.to_state()) == {"version", "peak_equity", "pause_reason", "pause_bars_left", "last_bar",
                                    "stopped_out", "was_long", "entry_equity", "last_equity", "last_note"}
    # With the limits off the day does not count, whatever the candle.
    plain = ProtectionRisk(stop_loss_pct=3)
    for hour, equity in ((10, 10_000.0), (11, 5_000.0)):
        assert plain.review(BUY, _ctx(equity=equity, bar=_day(hour))).target == BUY
    assert set(plain.status()) == set(risk.status())
    # A stale state (without the day's keys) also loads with the limits on.
    old = risk.to_state()
    fresh = _daily(daily_loss_pct=2)
    fresh.load_state(old)
    assert fresh.status()["daily_hit"] is None


@pytest.mark.parametrize("bad", [dict(daily_loss_pct=-1), dict(daily_loss_pct=100), dict(daily_profit_pct=float("nan")),
                                 dict(daily_profit_pct=float("inf")), dict(daily_loss_pct=True),
                                 dict(daily_profit_pct="4")])
def test_daily_limits_validate_their_values(bad):
    with pytest.raises(ValueError):
        ProtectionRisk(**bad)


def test_daily_loss_sells_and_blocks_buys_until_the_next_day():
    risk = _daily(daily_loss_pct=2)
    # First candle of the day: the reference equity is its close.
    assert risk.review(BUY, _ctx(equity=10_000.0, bar=_day(10), position=1, entry=100.0)).target == BUY
    assert risk.review(BUY, _ctx(equity=9_810.0, bar=_day(11), position=1, entry=100.0)).target == BUY   # -1.9%
    d = risk.review(BUY, _ctx(equity=9_700.0, bar=_day(12), position=1, entry=100.0))                   # -3%
    assert d.target == Target("X", 0.0, "risk_daily_loss") and d.blocked is None and "daily" in d.note
    st = risk.status()
    assert st["daily_hit"] == "loss" and st["day"] == "2024-01-02" and st["day_start_equity"] == 10_000.0
    assert st["day_return_pct"] == -3.0 and st["daily_loss_pct"] == 2.0
    # Sold: no BUY for the rest of the day, not even if the equity rises again.
    for hour, equity in ((12, 9_700.0), (13, 9_900.0), (23, 10_100.0)):
        d = risk.review(BUY, _ctx(equity=equity, bar=_day(hour), position=0))
        assert d.target is None and d.blocked is None and "daily" in d.note
    # The signal at 0 passes (there is nothing to buy).
    assert risk.review(FLAT, _ctx(equity=9_900.0, bar=_day(23), position=0)).target == FLAT
    # First candle of the next day: new reference, BUYs possible again.
    d = risk.review(BUY, _ctx(equity=9_900.0, bar=_day(0, day=3), position=0))
    assert d.target == BUY and risk.status()["daily_hit"] is None
    assert risk.status()["day_start_equity"] == 9_900.0


def test_daily_profit_sells_with_its_own_reason():
    risk = _daily(daily_profit_pct=4)
    assert risk.review(BUY, _ctx(equity=10_000.0, bar=_day(10), position=1, entry=100.0)).target == BUY
    assert risk.review(BUY, _ctx(equity=10_390.0, bar=_day(11), position=1, entry=100.0)).target == BUY
    d = risk.review(BUY, _ctx(equity=10_500.0, bar=_day(12), position=1, entry=100.0))                  # +5%
    assert d.target == Target("X", 0.0, "risk_daily_profit")
    assert risk.status()["daily_hit"] == "profit"
    assert risk.review(BUY, _ctx(equity=10_500.0, bar=_day(13), position=0)).target is None
    assert risk.review(BUY, _ctx(equity=10_500.0, bar=_day(0, day=3), position=0)).target == BUY


def test_daily_limit_overrides_a_flat_signal_label_but_never_the_stop():
    risk = _daily(daily_loss_pct=2)
    risk.review(BUY, _ctx(equity=10_000.0, bar=_day(10), position=1, entry=100.0))
    d = risk.review(FLAT, _ctx(equity=9_700.0, bar=_day(11), position=1, entry=100.0))
    assert d.target == Target("X", 0.0, "risk_daily_loss")
    both = ProtectionRisk(stop_loss_pct=5, daily_loss_pct=2, calendar="24/7")
    both.review(BUY, _ctx(equity=10_000.0, bar=_day(10), position=1, entry=100.0))
    d = both.review(BUY, _ctx(price=90.0, equity=9_700.0, bar=_day(11), position=1, entry=100.0))
    assert d.target == Target("X", 0.0, "risk_stop_loss")          # in the same cycle the existing stop wins
    assert both.status()["stopped_out"] is True and both.status()["daily_hit"] == "loss"


def test_daily_limit_on_daily_candles_never_fires():
    # To the letter (equity at the close of the day's first closed candle): with daily candles every candle
    # is a new day and the day's result is always 0.
    risk = _daily(daily_loss_pct=2, daily_profit_pct=4)
    for day, equity in ((2, 10_000.0), (3, 9_000.0), (4, 12_000.0)):
        d = risk.review(BUY, _ctx(equity=equity, bar=f"2024-01-{day:02d}T00:00:00", position=1, entry=100.0))
        assert d.target == BUY
    assert risk.status()["daily_hit"] is None


def test_daily_limit_follows_the_session_of_the_calendar():
    spy = ProtectionRisk(daily_loss_pct=2, calendar="XNYS")
    spy.review(BUY, _ctx(equity=10_000.0, bar="2024-01-02T20:00:00"))          # 15:00 a New York
    d = spy.review(BUY, _ctx(equity=9_700.0, bar="2024-01-03T01:00:00"))       # 20:00 in New York: same session
    assert d.target is None and spy.status()["day"] == "2024-01-02"
    btc = _daily(daily_loss_pct=2)
    btc.review(BUY, _ctx(equity=10_000.0, bar="2024-01-02T20:00:00"))
    assert btc.review(BUY, _ctx(equity=9_700.0, bar="2024-01-03T01:00:00")).target == BUY   # new UTC day


def test_daily_state_round_trip_and_off_limit_clears_the_hit():
    risk = _daily(daily_loss_pct=2)
    risk.review(BUY, _ctx(equity=10_000.0, bar=_day(10), position=1, entry=100.0))
    risk.review(BUY, _ctx(equity=9_700.0, bar=_day(11), position=1, entry=100.0))
    state = risk.to_state()
    assert state["version"] == 1 and state["daily_hit"] == "loss" and state["day"] == "2024-01-02"
    json.dumps(state)
    again = _daily(daily_loss_pct=2)
    again.load_state(state)
    assert again.status()["daily_hit"] == "loss" and again.status()["day_start_equity"] == 10_000.0
    assert again.review(BUY, _ctx(equity=9_700.0, bar=_day(12), position=0)).target is None
    # Limit switched off in the meantime: the block resets.
    off = ProtectionRisk(stop_loss_pct=3)
    off.load_state(state)
    assert set(off.to_state()) == set(ProtectionRisk().to_state())
    for bad in ({**state, "daily_hit": "bogus"}, {**state, "day": 5}, {**state, "day_start_equity": "x"}):
        with pytest.raises(ValueError):
            _daily(daily_loss_pct=2).load_state(bad)


def test_daily_review_without_a_bar_does_nothing():
    risk = _daily(daily_loss_pct=2)
    d = risk.review(BUY, _ctx(equity=10_000.0, bar=None))
    assert d.target == BUY and risk.status()["day"] is None


def test_daily_status_keys_only_with_a_limit_on():
    st = _daily(daily_loss_pct=2).status()
    assert {"daily_loss_pct", "daily_profit_pct", "day", "day_start_equity", "day_return_pct",
            "daily_hit"} <= set(st)
    assert st["day"] is None and st["day_return_pct"] is None and st["daily_hit"] is None
    json.dumps(st)


def test_settings_read_and_validate_the_daily_limits(monkeypatch):
    cfg = _settings(monkeypatch)
    assert (cfg.risk_daily_loss_pct, cfg.risk_daily_profit_pct) == (0.0, 0.0)
    cfg = _settings(monkeypatch, RISK_DAILY_LOSS_PCT=" 2 ", RISK_DAILY_PROFIT_PCT="")
    assert (cfg.risk_daily_loss_pct, cfg.risk_daily_profit_pct) == (2.0, 0.0)
    risk = ProtectionRisk.from_settings(_settings(monkeypatch, RISK_DAILY_LOSS_PCT="2", RISK_DAILY_PROFIT_PCT="4"))
    assert risk is not None and (risk.daily_loss_pct, risk.daily_profit_pct) == (2.0, 4.0)
    assert ProtectionRisk.from_settings(_settings(monkeypatch)) is None
    for env in (dict(RISK_DAILY_LOSS_PCT="due"), dict(RISK_DAILY_PROFIT_PCT="nan"), dict(RISK_DAILY_LOSS_PCT="100"),
                dict(RISK_DAILY_PROFIT_PCT="-1"), dict(RISK_DAILY_LOSS_PCT="inf")):
        with pytest.raises(ValueError, match="RISK_DAILY"):
            _settings(monkeypatch, **env)
