# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
Optional bot filter on the daily technical consensus:
`RATING_FILTER` (off/not_sell/buy), `RatingFilter` in `core/pipeline.py`, provider and cache in
`core/engine.py`. Off by default: no download and identical bot. It acts only on new
BUYs: sales and stops always pass. Only constructed data: no network calls.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from config import Settings
from core.pipeline import (
    AccountView,
    RatingFilter,
    RiskContext,
    RiskDecision,
    Target,
)
from execution.broker import PaperBroker
from tests.conftest import FixedSignal
from utils.data_fetcher import DataInfo

SELL_RATING = {"label": "sell", "label_text": "sell", "score": -0.238095, "bar": "2026-12-08T00:00:00",
               "close": 100.0, "buy": 4, "sell": 9, "neutral": 8, "total": 21, "missing": 0}
SELL_NOTE = "BUY not sent: 1d technical consensus “sell” (balance −0.238) with RATING_FILTER=not_sell"


def _hourly(sig, n=60, price=100.0):
    idx = pd.date_range("2026-12-01", periods=n, freq="h", name="date")
    close = np.full(n, price)
    return pd.DataFrame({"open": close, "high": close + 0.5, "low": close - 0.5, "close": close,
                         "volume": 1000.0, "sig": sig}, index=idx)


def _daily(close, end):
    close = np.asarray(close, dtype=float)
    idx = pd.date_range(end=end, periods=len(close), freq="D", name="date")
    return pd.DataFrame({"open": close, "high": close + 0.5, "low": close - 0.5, "close": close,
                         "volume": 1000.0}, index=idx)


class _Bot:
    """Fixed bot data (modifiable), downloaded «now» for the engine's clock."""

    last_source_used = "mock"

    def __init__(self, data, clock):
        self.data, self.clock = data, clock

    def pin(self, *a):
        pass

    def get_ohlcv_with_info(self, symbol, period, interval):
        df = self.data.copy()
        return df, DataInfo(symbol=symbol, interval=interval, requested_source="mock", source="mock",
                            rows=len(df), last_bar=df.index[-1].isoformat(),
                            fetched_at=(self.clock() - pd.Timestamp(0)).total_seconds())


class _Daily:
    """The filter's daily candles: counts the downloads; `data` may be an exception."""

    def __init__(self, data, clock, source="mock", requested="mock"):
        self.data, self.clock, self.source, self.requested = data, clock, source, requested
        self.calls = []

    def get_ohlcv_with_info(self, symbol, period, interval):
        self.calls.append((symbol, period, interval))
        if isinstance(self.data, Exception):
            raise self.data
        df = self.data.copy()
        return df, DataInfo(symbol=symbol, interval=interval, requested_source=self.requested, source=self.source,
                            rows=len(df), last_bar=df.index[-1].isoformat(),
                            fetched_at=(self.clock() - pd.Timestamp(0)).total_seconds())


def _engine(mode="not_sell", sig=1, daily=None, source="mock", requested="mock", **cfg_changes):
    from core.engine import TradingEngine

    data = _hourly(sig)
    clock = {"now": data.index[-1] + pd.Timedelta(minutes=30)}
    now = lambda: clock["now"]  # noqa: E731
    if daily is None:
        daily = _daily(np.full(300, 100.0), clock["now"].normalize())           # flat: «neutral»
    cfg = replace(Settings(), data_source="mock", symbol="SPY", data_interval="1h", data_period="60d",
                  rating_filter=mode, **cfg_changes)
    rating_fetcher = _Daily(daily, now, source=source, requested=requested)
    eng = TradingEngine(cfg, strategy=FixedSignal(), fetcher=_Bot(data, now),
                        broker=PaperBroker(initial_cash=10_000, fee_bps=0), clock=now,
                        rating_fetcher=rating_fetcher)
    return eng, clock, rating_fetcher


def _sell(monkeypatch, out=None):
    import core.engine

    monkeypatch.setattr(core.engine, "technical_rating", lambda data: dict(out or SELL_RATING))


# ------------------------------------------------------------ 11. Settings
@pytest.mark.parametrize("raw,mode", [("", "off"), ("off", "off"), ("not_sell", "not_sell"), ("buy", "buy"),
                                      (" BUY ", "buy"), (" Not_Sell", "not_sell")])
def test_settings_read_rating_filter(monkeypatch, raw, mode):
    monkeypatch.setenv("RATING_FILTER", raw)
    assert Settings().rating_filter == mode


def test_settings_default_is_off(monkeypatch):
    monkeypatch.delenv("RATING_FILTER", raising=False)
    assert Settings().rating_filter == "off"


@pytest.mark.parametrize("raw", ["sell", "on", "1", " Sell ", "BUY!"])
def test_bad_rating_filter_stops_the_start(monkeypatch, raw):
    monkeypatch.setenv("RATING_FILTER", raw)
    with pytest.raises(ValueError) as e:
        Settings()
    assert str(e.value) == f"RATING_FILTER must be off, not_sell or buy (empty = off), received {raw!r}"


# ------------------------------------------------------------ RatingFilter alone
def _ctx(position):
    return RiskContext(price=100.0, account=AccountView(10_000.0, position, 0.0, 0.0), bar="b", equity=10_000.0)


def test_rating_filter_only_looks_at_new_buys():
    calls = []

    def provider():
        calls.append(1)
        return dict(SELL_RATING)

    flt = RatingFilter("not_sell", provider)
    buy, flat = Target("SPY", 1.0), Target("SPY", 0.0)
    assert flt.review(None, _ctx(0.0)) == RiskDecision(None, None, None)
    assert flt.review(flat, _ctx(5.0)) == RiskDecision(flat, None, None)
    assert flt.review(buy, _ctx(5.0)) == RiskDecision(buy, None, None)           # already in: nothing
    assert flt.review(buy, RiskContext()) == RiskDecision(buy, None, None)       # unknown position
    assert flt.review(None, RiskContext()) == RiskDecision(None, None, None)     # /api/status
    assert calls == [] and flt.last_check is None
    d = flt.review(buy, _ctx(0.0))
    assert d == RiskDecision(None, None, SELL_NOTE) and calls == [1]
    assert flt.last_check == {"label": "sell", "score": -0.238095, "bar": "2026-12-08T00:00:00", "allowed": False}
    st = flt.status()
    assert st["mode"] == "not_sell" and st["timeframe"] == "1d" and st["last_note"] == SELL_NOTE
    assert st["error"] is None and st["last"]["label"] == "sell" and st["last"]["label_text"] == "sell"


@pytest.mark.parametrize("mode,label,allowed", [
    ("not_sell", "strong_buy", True), ("not_sell", "buy", True), ("not_sell", "neutral", True),
    ("not_sell", "sell", False), ("not_sell", "strong_sell", False), ("not_sell", None, False),
    ("buy", "strong_buy", True), ("buy", "buy", True), ("buy", "neutral", False), ("buy", "sell", False),
    ("buy", None, False),
])
def test_rating_filter_rules(mode, label, allowed):
    texts = {"strong_buy": "strong buy", "buy": "buy", "neutral": "neutral", "sell": "sell",
             "strong_sell": "strong sell", None: "insufficient data"}
    out = {**SELL_RATING, "label": label, "label_text": texts[label], "score": 0.0 if label else None}
    if label is None:
        out["reason"] = "insufficient data: 5 computable indicators out of 21, at least 8"
    flt = RatingFilter(mode, lambda: dict(out))
    d = flt.review(Target("SPY", 1.0), _ctx(0.0))
    assert d.blocked is None and (d.target is not None) == allowed and (d.note is None) == allowed
    if label is None:
        assert d.note == ("BUY not sent: 1d technical consensus not available (insufficient data: 5 computable "
                          f"indicators out of 21, at least 8) with RATING_FILTER={mode}")
        assert flt.status()["error"].startswith("insufficient data")


def test_rating_filter_provider_error_is_unavailable():
    def boom():
        raise OSError("network down")

    flt = RatingFilter("buy", boom)
    d = flt.review(Target("SPY", 1.0), _ctx(0.0))
    assert d.target is None and d.blocked is None
    assert d.note == "BUY not sent: 1d technical consensus not available (OSError: network down) with RATING_FILTER=buy"
    assert flt.status()["error"] == "OSError: network down" and flt.status()["last"] is None
    assert flt.last_check == {"label": None, "score": None, "bar": None, "allowed": False}


def test_rating_filter_rejects_unknown_modes():
    for bad in ("off", "sell", "", None):
        with pytest.raises(ValueError):
            RatingFilter(bad, lambda: {})


# ------------------------------------------------------------ 10. In the engine
def test_filter_off_downloads_nothing_and_keeps_the_signal(monkeypatch):
    eng, _, daily = _engine(mode="off")
    assert eng.rating_filter is None
    s = eng.run_cycle()
    assert s["order"]["side"] == "BUY" and s["order"]["status"] == "filled"
    assert "rating_filter" not in s and "risk_note" not in s
    assert eng.status()["rating_filter"] is None and daily.calls == []


def test_not_sell_with_sell_skips_the_buy(monkeypatch):
    _sell(monkeypatch)
    eng, _, daily = _engine()
    s = eng.run_cycle()
    assert s["order"] is None and s["action"] == "HOLD" and s["orders_blocked"] is None
    assert s["skipped"].startswith("BUY not sent: 1d technical consensus “sell”") and s["skipped"] == SELL_NOTE
    assert s["risk_note"] == SELL_NOTE
    assert s["rating_filter"] == {"label": "sell", "score": -0.238095, "bar": "2026-12-08T00:00:00",
                                  "allowed": False}
    assert daily.calls == [("SPY", "2y", "1d")]
    st = eng.status()["rating_filter"]
    assert st["mode"] == "not_sell" and st["last_note"] == SELL_NOTE and st["error"] is None
    assert st["last"]["label"] == "sell" and st["last"]["data_source"] == "mock"
    assert st["last"]["checked_at"] == eng._now().isoformat()
    assert eng.broker.get_position("SPY") == 0
    assert len(daily.calls) == 1                         # /api/status downloads nothing


def test_real_daily_rating_neutral_lets_the_buy_through_and_buy_mode_does_not():
    eng, clock, daily = _engine()
    s = eng.run_cycle()
    assert s["order"]["side"] == "BUY" and s["skipped"] is None
    assert s["rating_filter"]["label"] == "neutral" and s["rating_filter"]["allowed"] is True
    # The daily candle being formed (today's) does not vote.
    assert s["rating_filter"]["bar"] == (clock["now"].normalize() - pd.Timedelta(days=1)).isoformat()
    assert eng.status()["rating_filter"]["last"]["label_text"] == "neutral"
    eng2, _, _ = _engine(mode="buy")
    s2 = eng2.run_cycle()
    assert s2["order"] is None
    # Flat with highs and lows at ±0.5: PSAR and ATR stop stay long below the close (2 votes out of 21 = 0.095:
    # neutral). With 3 decimals the balance does not look on the 0.1 threshold.
    assert s2["skipped"] == "BUY not sent: 1d technical consensus “neutral” (balance +0.095) with RATING_FILTER=buy"


def test_real_daily_strong_sell_is_denied():
    end = pd.Timestamp("2026-12-03")
    eng, _, _ = _engine(daily=_daily(400.0 - np.arange(300.0), end))
    s = eng.run_cycle()
    assert s["order"] is None and s["skipped"].startswith("BUY not sent: 1d technical consensus “strong sell” (balance −")


@pytest.mark.parametrize("case", ["fallback", "short", "error"])
def test_unavailable_rating_skips_the_buy(case):
    kwargs = {}
    if case == "fallback":
        kwargs = dict(source="mock", requested="yahoo")
    elif case == "short":
        kwargs = dict(daily=_daily(np.full(5, 100.0), pd.Timestamp("2026-12-02")))
    else:
        kwargs = dict(daily=OSError("timeout"))
    eng, _, _ = _engine(**kwargs)
    s = eng.run_cycle()
    assert s["order"] is None and s["orders_blocked"] is None
    assert s["skipped"].startswith("BUY not sent: 1d technical consensus not available (")
    assert s["skipped"].endswith(") with RATING_FILTER=not_sell")
    assert s["rating_filter"]["allowed"] is False
    assert eng.status()["rating_filter"]["error"]
    if case == "error":
        assert "OSError: timeout" in s["skipped"]
    if case == "fallback":
        assert "fallback" in s["skipped"]


def test_exit_sell_and_bot_stop_pass_with_strong_sell(monkeypatch):
    import core.engine

    eng, clock, daily = _engine(risk_stop_loss_pct=5.0)
    assert eng.run_cycle()["order"]["side"] == "BUY"                     # neutral consensus: it enters
    assert len(daily.calls) == 1
    eng2, _, daily2 = _engine()
    assert eng2.run_cycle()["order"]["side"] == "BUY"
    strong = {**SELL_RATING, "label": "strong_sell", "label_text": "strong sell", "score": -0.8}
    monkeypatch.setattr(core.engine, "technical_rating", lambda data: dict(strong))
    eng._rating_cache = None
    # In position with signal 1: HOLD, filter not called.
    s = eng.run_cycle()
    assert s["action"] == "HOLD" and "rating_filter" not in s and len(daily.calls) == 1
    # Bot stop: cycle price 10% below the entry.
    last = eng.fetcher.data.index[-1]
    eng.fetcher.data.loc[last, ["close", "low"]] = [90.0, 89.5]
    s = eng.run_cycle()
    assert s["order"]["side"] == "SELL" and s["order"]["status"] == "filled"
    assert s["order"].get("reason") == "risk_stop_loss" and len(daily.calls) == 1
    # Signal exit with another position open.
    eng2._rating_cache = None
    nxt = _hourly(0, n=61)                       # one more candle and signal 0: it is evaluated again
    eng2.fetcher.data = nxt
    eng2.clock = lambda: nxt.index[-1] + pd.Timedelta(minutes=30)
    s = eng2.run_cycle()
    assert s["order"]["side"] == "SELL" and s["order"]["status"] == "filled" and len(daily2.calls) == 1
    # Flat with target 0: no download.
    s = eng2.run_cycle()
    assert s["order"] is None and len(daily2.calls) == 1 and "rating_filter" not in s


def test_daily_rating_is_cached_for_15_minutes(monkeypatch):
    from core.engine import RATING_FILTER_TTL

    assert RATING_FILTER_TTL == 900
    _sell(monkeypatch)
    eng, clock, daily = _engine()
    start = clock["now"]
    eng.run_cycle()
    clock["now"] = start + pd.Timedelta(minutes=10)
    s = eng.run_cycle()
    assert len(daily.calls) == 1 and s["skipped"] == SELL_NOTE
    clock["now"] = start + pd.Timedelta(minutes=16)
    eng.run_cycle()
    assert len(daily.calls) == 2


def test_filter_stays_out_of_the_risk_chain():
    # The filter is called last, only for a BUY that would go out: it is not in the risk chain
    # (which runs before the candle-quality block and the wait for the cross).
    from core.pipeline import ChainedRisk, DataGuard, ProtectionRisk

    eng, _, _ = _engine(risk_stop_loss_pct=5.0)
    assert isinstance(eng.risk, ChainedRisk) and [type(m) for m in eng.risk.managers] == [DataGuard, ProtectionRisk]
    assert isinstance(eng.rating_filter, RatingFilter) and eng.rating_filter.mode == "not_sell"
    eng2, _, _ = _engine()
    assert isinstance(eng2.risk, DataGuard) and isinstance(eng2.rating_filter, RatingFilter)


def test_filter_waits_for_the_quality_block():
    eng, clock, daily = _engine(data_quality_block=True)
    data = eng.fetcher.data
    bad = data.index[-2]                                     # last candle closed: high < low
    data.loc[bad, ["high", "low"]] = [99.0, 101.0]
    s = eng.run_cycle()
    assert s["order"] is None and s["orders_blocked"] and "rating_filter" not in s
    assert daily.calls == [] and eng.status()["rating_filter"]["last"] is None


def test_filter_waits_for_a_new_cross():
    eng, _, daily = _engine(entry_after_new_cross=True)
    s = eng.run_cycle()
    assert s["order"] is None and "ENTRY_AFTER_NEW_CROSS" in s["skipped"]
    assert daily.calls == [] and "rating_filter" not in s


def test_rating_fetcher_is_lazy_and_separate():
    from core.engine import TradingEngine

    eng = TradingEngine(replace(Settings(), data_source="mock"))
    assert eng._rating_fetcher is None
    f = eng.rating_fetcher
    assert f is eng.rating_fetcher and f is not eng.fetcher and f.source == "mock" and f.cache_ttl_seconds == 300


def test_settings_normalize_rating_filter_also_when_built_by_hand():
    assert replace(Settings(), rating_filter=" Not_Sell ").rating_filter == "not_sell"
    with pytest.raises(ValueError) as e:
        replace(Settings(), rating_filter=" Sell ")
    assert str(e.value).endswith("received ' Sell '")


@pytest.mark.parametrize("score,text", [(-0.238095, "−0.238"), (0.095238, "+0.095"), (0.0, "0.000"),
                                        (0.5, "+0.500"), (-1.0, "−1.000"), (None, "n.d.")])
def test_score_text_has_three_decimals(score, text):
    flt = RatingFilter("buy", lambda: {**SELL_RATING, "label": "sell", "score": score})
    assert flt.review(Target("SPY", 1.0), _ctx(0.0)).note == \
        f"BUY not sent: 1d technical consensus “sell” (balance {text}) with RATING_FILTER=buy"


# ------------------------------------------------------------ The bot and the backtest
@pytest.mark.parametrize("mode", ["not_sell", "buy"])
def test_bot_matches_backtest_with_rating_filter(mode):
    """The bot with RATING_FILTER and the event-driven backtest with rating_filter, bar by bar: same orders."""
    from backtest.event_driven import run_event_backtest
    from core.engine import TradingEngine
    from core.pipeline import NoRisk
    from strategy.quant_model import MovingAverageCrossover, StrategyParams
    from tests.test_event_driven import _ReplayFetcher
    from utils.data_fetcher import generate_mock_ohlcv

    data = generate_mock_ohlcv("SPY", "2y", "1d").iloc[:300].copy()
    params = StrategyParams(short_window=5, long_window=20, fee_bps=5, slippage_bps=5, execution="close")
    strat = MovingAverageCrossover(params)
    now = {"t": data.index[0]}
    clock = lambda: now["t"]  # noqa: E731
    fetcher = _ReplayFetcher(data, clock=clock)
    rating = _ReplayFetcher(data, clock=clock)
    cfg = replace(Settings(), symbol="SPY", data_source="mock", data_interval="1d", data_period="1y",
                  initial_capital=10_000.0, fee_bps=5.0, slippage_bps=5.0, rating_filter=mode,
                  position_size_pct=100.0, trade_quantity=0.0)
    broker = PaperBroker(initial_cash=10_000.0, fee_bps=5, slippage_bps=5)
    engine = TradingEngine(cfg, strategy=strat, fetcher=fetcher, broker=broker, risk=NoRisk(),
                           clock=clock, rating_fetcher=rating)
    ev = run_event_backtest(MovingAverageCrossover(replace(params, rating_filter=mode)), data, symbol="SPY",
                            strict=True, rating_daily=data)
    t0 = strat.warmup_bars()
    bars = []
    for t in range(t0, len(data)):
        fetcher.t = rating.t = t
        now["t"] = data.index[t] + pd.Timedelta(days=1, minutes=2)
        sent = len(broker.orders)
        engine.run_cycle()
        bars += [data.index[t]] * (len(broker.orders) - sent)
    orders = broker.orders[:len(ev.trades)]
    assert ev.metrics["rating_skipped_buys"] >= 1, "the check only makes sense if at least one BUY was skipped"
    assert len(orders) >= 2
    assert bars[:len(orders)] == list(ev.trades.index)
    assert [o.side for o in orders] == ev.trades["side"].tolist()
    assert [o.price for o in orders] == ev.trades["price"].tolist()
    assert [o.quantity for o in orders] == ev.trades["quantity"].tolist()
