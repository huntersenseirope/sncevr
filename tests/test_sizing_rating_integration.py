# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
Volatility sizing
(`SIZER=volatility`) and technical consensus filter (`RATING_FILTER`) switched on together in the bot, bot and backtest
with the defaults equal to the earlier commit 6371886, exact parity between API and site without a server for
`/api/backtest?sizer=volatility` and `/api/rating`, new modules in the static site without server imports.
Only mock or constructed data: no network calls.
"""

from __future__ import annotations

import ast
import json
import math
import os
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from config import Settings
from tests.test_rating_filter import SELL_NOTE, _engine, _hourly, _sell
from tools import build_static_site
from web import static_api

ROOT = Path(__file__).resolve().parent.parent
VOL = dict(sizer="volatility", sizer_risk_pct=1.0, sizer_atr_mult=2.0, sizer_atr_window=14, position_size_pct=100.0)


def _record(eng):
    """Records the order of the consensus-filter and sizer calls in the engine's cycle."""
    calls = []
    review, size, view = eng.rating_filter.review, eng.sizer.size, eng.sizer.market_view

    def rec(name, f):
        def wrapped(*a, **k):
            calls.append(name)
            return f(*a, **k)
        return wrapped

    eng.rating_filter.review = rec("filter", review)
    eng.sizer.size = rec("size", size)
    eng.sizer.market_view = rec("market_view", view)
    return calls


# ------------------------------------------------ SIZER=volatility and RATING_FILTER together
def test_volatility_sizer_and_rating_filter_together_allowed_buy_uses_the_atr_quantity():
    # Hourly candles with highs and lows at ±0.5 from the constant close: true range 1, ATR(14) = 1. Risk 1% of 10,000
    # with stop at 2 × ATR → 100 / 2 = 50 units (below the 100% cash cap). Flat daily consensus: neutral.
    eng, _, daily = _engine(mode="not_sell", **VOL)
    assert type(eng.sizer).__name__ == "VolatilitySizer" and eng.rating_filter is not None
    calls = _record(eng)
    s = eng.run_cycle()
    assert calls == ["filter", "market_view", "size"], "first the filter, then the volatility and the sizing"
    assert s["order"]["side"] == "BUY" and s["order"]["status"] == "filled" and s["order"]["quantity"] == 50.0
    assert s["rating_filter"]["allowed"] is True and s["skipped"] is None and len(daily.calls) == 1
    st = eng.status()
    assert st["params"]["sizer"] == "volatility" and st["params"]["risk_pct"] == 1.0
    assert st["params"]["atr_mult"] == 2.0 and st["params"]["atr_window"] == 14
    assert st["rating_filter"]["mode"] == "not_sell" and st["rating_filter"]["last"]["label"] == "neutral"


def test_denied_buy_computes_and_sends_nothing(monkeypatch):
    _sell(monkeypatch)
    eng, _, daily = _engine(mode="not_sell", **VOL)
    calls = _record(eng)
    s = eng.run_cycle()
    assert calls == ["filter"], "BUY denied: no ATR or quantity"
    assert s["order"] is None and s["action"] == "HOLD" and s["orders_blocked"] is None
    assert s["skipped"] == SELL_NOTE and s["risk_note"] == SELL_NOTE
    assert eng.broker.orders == [] and eng.broker.get_position("SPY") == 0 and len(daily.calls) == 1


def test_filter_never_blocks_exits_or_the_bot_stop_with_the_volatility_sizer(monkeypatch):
    import core.engine

    # Entry with neutral consensus (50 units), then «strong sell» consensus: the bot's stop and the signal exit
    # go out, the filter is not consulted and the sizer is not needed.
    eng, _, daily = _engine(mode="not_sell", risk_stop_loss_pct=5.0, **VOL)
    assert eng.run_cycle()["order"]["quantity"] == 50.0
    strong = {"label": "strong_sell", "label_text": "strong sell", "score": -0.8, "bar": "2026-12-08T00:00:00"}
    monkeypatch.setattr(core.engine, "technical_rating", lambda data: dict(strong))
    eng._rating_cache = None
    calls = _record(eng)
    last = eng.fetcher.data.index[-1]
    eng.fetcher.data.loc[last, ["close", "low"]] = [90.0, 89.5]
    s = eng.run_cycle()
    assert s["order"]["side"] == "SELL" and s["order"]["status"] == "filled" and s["order"]["quantity"] == 50.0
    assert s["order"].get("reason") == "risk_stop_loss" and calls == [] and len(daily.calls) == 1
    eng2, _, daily2 = _engine(mode="buy", **VOL)
    monkeypatch.setattr(core.engine, "technical_rating", lambda data: dict(strong, label="strong_buy", label_text="strong buy",
                                                                            score=0.8))
    assert eng2.run_cycle()["order"]["side"] == "BUY"
    monkeypatch.setattr(core.engine, "technical_rating", lambda data: dict(strong))
    eng2._rating_cache = None
    calls2 = _record(eng2)
    nxt = _hourly(0, n=61)
    eng2.fetcher.data = nxt
    eng2.clock = lambda: nxt.index[-1] + pd.Timedelta(minutes=30)
    s = eng2.run_cycle()
    assert s["order"]["side"] == "SELL" and s["order"]["status"] == "filled" and calls2 == [] and len(daily2.calls) == 1
    assert "rating_filter" not in s


# ------------------------------------------------ Defaults: as in the earlier commit 6371886
# Fingerprint computed with the code of 6371886 (git archive) and with this one, on the same mock data with fixed dates
# (utc_now = REF_NOW: the mock series ends «now»): byte-for-byte identical in the same environment. Here the numbers are
# compared within relative 1e-12 (pandas and numpy of other versions).
REF_NOW = pd.Timestamp("2026-12-09 15:00:00")
REF_QUERY = {"symbol": "SPY", "interval": "1d", "period": "2y", "short_window": "20", "long_window": "50",
             "initial_capital": "10000", "fee_bps": "5", "slippage_bps": "0", "execution": "next_open",
             "position_size_pct": "100"}
REFERENCE = json.loads(r"""{
 "api": {
  "events": {
   "assumptions": {
    "annualization": {
     "bars_per_year": 252,
     "method": "market"
    },
    "bars": 455,
    "candle_quality": {
     "bars": 504,
     "calendar": {
      "holidays_through": 2027,
      "label": "NYSE/Nasdaq",
      "name": "XNYS"
     },
     "errors": [],
     "gaps": 0,
     "high_below_low": 0,
     "interval": "1d",
     "last_bad_bar": null,
     "market": "stocks",
     "nonpositive_prices": 0,
     "ok": true,
     "warnings": [],
     "zero_volume": 0
    },
    "data_source": "mock",
    "data_start": "2025-01-03",
    "data_warning": true,
    "dataset_rows": 504,
    "dataset_sha256": "fa1e63bffdb18d85fe6fb5efb3ddf947bec15b5551f5d569684018245d213b7f",
    "engine": "events",
    "execution": {
     "mode": "next_open",
     "rule": "Signal computed at the bar's close; order executed at the next bar's open (no look-ahead), with commission and slippage on every position change."
    },
    "fee_bps": 5.0,
    "initial_capital": 10000.0,
    "period_end": "2026-12-09",
    "period_start": "2025-03-13",
    "sizing": {
     "position_size_pct": 100.0,
     "trade_quantity": 0.0,
     "trade_quantity_modeled": true
    },
    "slippage_bps": 0.0,
    "stops": {
     "stop_loss_pct": null,
     "take_profit_pct": null,
     "trailing_pct": null
    },
    "warmup_bars": 49
   },
   "metrics": {
    "buy_and_hold_return_pct": 13.96,
    "cagr_pct": 0.59,
    "exposure_pct": 49.01,
    "final_equity": 10106.38,
    "max_drawdown_pct": -14.48,
    "num_trades": 9,
    "round_trips": 4,
    "sharpe_ratio": 0.112,
    "sortino_ratio": 0.161,
    "total_return_pct": 1.06,
    "win_rate_pct": 25.0
   },
   "trades_count": 9,
   "trades_ends": [
    {
     "date": "2025-06-02",
     "fee": 4.9975,
     "price": 86.6046,
     "quantity": 115.409645,
     "reason": "signal",
     "side": "BUY"
    },
    {
     "date": "2026-09-04",
     "fee": 4.7928,
     "price": 94.7862,
     "quantity": 101.128288,
     "reason": "signal",
     "side": "BUY"
    }
   ]
  },
  "fixed": {
   "assumptions": {
    "annualization": {
     "bars_per_year": 252,
     "method": "market"
    },
    "bars": 455,
    "candle_quality": {
     "bars": 504,
     "calendar": {
      "holidays_through": 2027,
      "label": "NYSE/Nasdaq",
      "name": "XNYS"
     },
     "errors": [],
     "gaps": 0,
     "high_below_low": 0,
     "interval": "1d",
     "last_bad_bar": null,
     "market": "stocks",
     "nonpositive_prices": 0,
     "ok": true,
     "warnings": [],
     "zero_volume": 0
    },
    "data_source": "mock",
    "data_start": "2025-01-03",
    "data_warning": true,
    "dataset_rows": 504,
    "dataset_sha256": "fa1e63bffdb18d85fe6fb5efb3ddf947bec15b5551f5d569684018245d213b7f",
    "engine": "events",
    "execution": {
     "mode": "next_open",
     "rule": "Signal computed at the bar's close; order executed at the next bar's open (no look-ahead), with commission and slippage on every position change."
    },
    "fee_bps": 5.0,
    "initial_capital": 10000.0,
    "period_end": "2026-12-09",
    "period_start": "2025-03-13",
    "sizing": {
     "position_size_pct": null,
     "trade_quantity": 3.0,
     "trade_quantity_modeled": true
    },
    "slippage_bps": 0.0,
    "stops": {
     "stop_loss_pct": null,
     "take_profit_pct": null,
     "trailing_pct": null
    },
    "warmup_bars": 49
   },
   "metrics": {
    "buy_and_hold_return_pct": 13.96,
    "cagr_pct": 0.03,
    "exposure_pct": 49.01,
    "final_equity": 10004.82,
    "max_drawdown_pct": -0.48,
    "num_trades": 9,
    "round_trips": 4,
    "sharpe_ratio": 0.066,
    "sortino_ratio": 0.095,
    "total_return_pct": 0.05,
    "win_rate_pct": 25.0
   },
   "trades_count": 9,
   "trades_ends": [
    {
     "date": "2025-06-02",
     "fee": 0.1299,
     "price": 86.6046,
     "quantity": 3.0,
     "reason": "signal",
     "side": "BUY"
    },
    {
     "date": "2026-09-04",
     "fee": 0.1422,
     "price": 94.7862,
     "quantity": 3.0,
     "reason": "signal",
     "side": "BUY"
    }
   ]
  },
  "vectorized": {
   "assumptions": {
    "annualization": {
     "bars_per_year": 252,
     "method": "market"
    },
    "bars": 455,
    "candle_quality": {
     "bars": 504,
     "calendar": {
      "holidays_through": 2027,
      "label": "NYSE/Nasdaq",
      "name": "XNYS"
     },
     "errors": [],
     "gaps": 0,
     "high_below_low": 0,
     "interval": "1d",
     "last_bad_bar": null,
     "market": "stocks",
     "nonpositive_prices": 0,
     "ok": true,
     "warnings": [],
     "zero_volume": 0
    },
    "data_source": "mock",
    "data_start": "2025-01-03",
    "data_warning": true,
    "dataset_rows": 504,
    "dataset_sha256": "fa1e63bffdb18d85fe6fb5efb3ddf947bec15b5551f5d569684018245d213b7f",
    "engine": "vectorized",
    "execution": {
     "mode": "next_open",
     "rule": "Signal computed at the bar's close; order executed at the next bar's open (no look-ahead), with commission and slippage on every position change."
    },
    "fee_bps": 5.0,
    "initial_capital": 10000.0,
    "period_end": "2026-12-09",
    "period_start": "2025-03-13",
    "sizing": {
     "position_size_pct": 100.0,
     "trade_quantity_modeled": false
    },
    "slippage_bps": 0.0,
    "stops": {
     "stop_loss_pct": null,
     "take_profit_pct": null,
     "trailing_pct": null
    },
    "warmup_bars": 49
   },
   "metrics": {
    "buy_and_hold_return_pct": 13.96,
    "cagr_pct": 0.59,
    "exposure_pct": 49.01,
    "final_equity": 10106.37,
    "max_drawdown_pct": -14.48,
    "num_trades": 9,
    "round_trips": 4,
    "sharpe_ratio": 0.112,
    "sortino_ratio": 0.161,
    "total_return_pct": 1.06,
    "win_rate_pct": 25.0
   },
   "trades_count": 9,
   "trades_ends": [
    {
     "date": "2025-06-02",
     "price": 86.6046,
     "side": "BUY"
    },
    {
     "date": "2026-09-04",
     "price": 94.7862,
     "side": "BUY"
    }
   ]
  }
 },
 "bot": {
  "cash": 2.2854543203720823e-05,
  "orders": [
   [
    "BUY",
    87.01785455266156,
    114.861513
   ],
   [
    "SELL",
    83.09158714812935,
    114.861513
   ],
   [
    "BUY",
    92.18538716376966,
    103.427305
   ],
   [
    "SELL",
    91.51069781410207,
    103.427305
   ],
   [
    "BUY",
    97.47358446224888,
    97.003152
   ]
  ],
  "position": 97.003152,
  "signal_keys": [
   "action",
   "close",
   "crossover",
   "data_source",
   "evaluated_at",
   "order",
   "orders_blocked",
   "signal",
   "signal_bar_close",
   "signal_key",
   "signal_reused",
   "skipped",
   "sma_long",
   "sma_short",
   "timestamp"
  ]
 },
 "event": {
  "equity_last": 10106.380923415118,
  "trades": [
   [
    "2025-06-02 00:00:00",
    "BUY",
    86.6045677278359,
    115.409645
   ],
   [
    "2025-06-26 00:00:00",
    "SELL",
    83.15768060057239,
    115.409645
   ],
   [
    "2025-07-15 00:00:00",
    "BUY",
    92.34046913645234,
    103.828864
   ],
   [
    "2025-09-25 00:00:00",
    "SELL",
    91.44179546798397,
    103.828864
   ],
   [
    "2025-11-28 00:00:00",
    "BUY",
    97.61227433040428,
    97.168192
   ],
   [
    "2026-03-18 00:00:00",
    "SELL",
    103.0730466477997,
    97.168192
   ],
   [
    "2026-05-25 00:00:00",
    "BUY",
    103.20428788259805,
    96.94763
   ],
   [
    "2026-06-02 00:00:00",
    "SELL",
    98.97260826388303,
    96.94763
   ],
   [
    "2026-09-04 00:00:00",
    "BUY",
    94.78623354356758,
    101.128288
   ]
  ]
 }
}""")


class _Replay:
    def __init__(self, data, clock):
        self.data, self.t, self.clock, self.last_source_used = data, 0, clock, "mock"

    def get_ohlcv_with_info(self, symbol, period, interval):
        from utils.data_fetcher import DataInfo

        df = self.data.iloc[: self.t + 1].copy()
        return df, DataInfo(symbol=symbol, interval=interval, requested_source="mock", source="mock", rows=len(df),
                            last_bar=df.index[-1].isoformat(),
                            fetched_at=(self.clock() - pd.Timestamp(0)).total_seconds())


def _close(a, b, path=""):
    """
    Comparison with tolerance. `dataset_sha256` is checked only as a 64-hex-digit fingerprint: it is the hash of the
    exact bytes of the fake data, and numpy computes exp with different instructions depending on the CPU (AVX512 or AVX2),
    so the last bit changes from one machine to another. The algorithm has its own test on hand-written data
    (GOLDEN_SHA256 in tests/test_backtest_api.py). Absolute tolerance 1e-9: the residual cash is of the order of 1e-5.
    """
    if isinstance(a, dict):
        assert set(a) == set(b), (path, sorted(set(a) ^ set(b)))
        for k in a:
            if k == "dataset_sha256" and isinstance(a[k], str):
                assert isinstance(b[k], str) and re.fullmatch(r"[0-9a-f]{64}", b[k]), (path, k, b[k])
                continue
            _close(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert len(a) == len(b), (path, len(a), len(b))
        for i, (x, y) in enumerate(zip(a, b)):
            _close(x, y, f"{path}[{i}]")
    elif isinstance(a, float) and isinstance(b, (int, float)) and not isinstance(b, bool):
        assert math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-9), (path, a, b)
    else:
        assert a == b, (path, a, b)


@pytest.fixture
def ref_now(monkeypatch):
    """Mock series with the fingerprint's dates; the API's data cache is emptied before and after."""
    import main
    import utils.data_fetcher as df_mod

    monkeypatch.setattr(df_mod, "utc_now", lambda: REF_NOW)
    main.engine.fetcher.clear_cache()
    yield REF_NOW
    main.engine.fetcher.clear_cache()


def test_defaults_bot_is_the_same_as_the_reference(ref_now):
    from backtest.event_driven import run_event_backtest
    from core.engine import TradingEngine
    from execution.broker import PaperBroker
    from strategy.quant_model import MovingAverageCrossover, StrategyParams
    from utils.data_fetcher import generate_mock_ohlcv

    data = generate_mock_ohlcv("SPY", "1y", "1d")
    cfg = replace(Settings(), symbol="SPY", data_source="mock", data_interval="1d", data_period="1y", short_window=20,
                  long_window=50, fee_bps=5.0, slippage_bps=0.0, initial_capital=10000.0, position_size_pct=100.0,
                  trade_quantity=0.0)
    assert cfg.sizer == "auto" and cfg.rating_filter == "off"
    strat = MovingAverageCrossover(StrategyParams(short_window=20, long_window=50, fee_bps=cfg.fee_bps,
                                                  slippage_bps=cfg.slippage_bps, execution="close"))
    now = {"t": data.index[0]}
    fetcher = _Replay(data, lambda: now["t"])
    broker = PaperBroker(initial_cash=cfg.initial_capital, fee_bps=cfg.fee_bps, slippage_bps=cfg.slippage_bps)
    eng = TradingEngine(cfg, strategy=strat, fetcher=fetcher, broker=broker, clock=lambda: now["t"])
    assert eng.rating_filter is None and type(eng.sizer).__name__ == "PercentOfCashSizer"
    keys = set()
    for t in range(strat.warmup_bars(), len(data)):
        fetcher.t = t
        now["t"] = data.index[t] + pd.Timedelta(days=1, minutes=2)
        keys |= set(eng.run_cycle())
    bot = {"orders": [[o.side, o.price, o.quantity] for o in broker.orders], "cash": broker.cash,
           "position": broker.get_position("SPY"), "signal_keys": sorted(keys)}
    _close(REFERENCE["bot"], bot, "bot")
    assert eng.status()["rating_filter"] is None and eng.status()["params"]["sizer"] == "percent"
    d2 = generate_mock_ohlcv("SPY", "2y", "1d")
    ev = run_event_backtest(MovingAverageCrossover(StrategyParams(short_window=20, long_window=50, fee_bps=5)), d2,
                            symbol="SPY")
    event = {"equity_last": float(ev.equity_curve.iloc[-1]),
             "trades": [[str(i), r.side, float(r.price), float(r.quantity)] for i, r in ev.trades.iterrows()]}
    _close(REFERENCE["event"], event, "event")


@pytest.mark.parametrize("name,q", [("vectorized", {}), ("events", {"engine": "events"}),
                                    ("fixed", {"engine": "events", "trade_quantity": "3"})])
def test_defaults_backtest_api_is_the_same_as_the_reference(ref_now, name, q):
    import main

    keys = ("total_return_pct", "cagr_pct", "sharpe_ratio", "sortino_ratio", "max_drawdown_pct", "final_equity",
            "num_trades", "round_trips", "win_rate_pct", "exposure_pct", "buy_and_hold_return_pct")
    with TestClient(main.app) as client:
        body = client.get("/api/backtest", params={**REF_QUERY, **q}).json()
    # Differences allowed: assumptions.sizing has «sizer» in addition and assumptions has «approvals».
    sizing = dict(body["assumptions"]["sizing"])
    assert sizing.pop("sizer") == ("fixed" if name == "fixed" else "percent")
    assumptions = {k: v for k, v in body["assumptions"].items() if k != "approvals"}
    assert "approvals" in body["assumptions"]
    # Second difference allowed: candle_quality has suspicious_bars and last_suspicious_bar in addition.
    quality = {k: v for k, v in assumptions["candle_quality"].items()
               if k not in ("suspicious_bars", "last_suspicious_bar")}
    got = {"metrics": {k: body["metrics"].get(k) for k in keys},
           "assumptions": {**assumptions, "sizing": sizing, "candle_quality": quality},
           "trades_count": len(body["trades"]), "trades_ends": [body["trades"][0], body["trades"][-1]]}
    _close(REFERENCE["api"][name], got, name)


# ------------------------------------------------ Exact parity API ↔ site without a server
@pytest.fixture
def clean_caches():
    """The API's data caches emptied before and after: data with a fixed date must not reach the next tests."""
    import main

    for fetcher in (main.engine.fetcher, main.engine.rating_fetcher):
        fetcher.clear_cache()
    yield
    for fetcher in (main.engine.fetcher, main.engine.rating_fetcher):
        fetcher.clear_cache()


def test_volatility_backtest_and_rating_are_the_same_on_the_api_and_without_server(monkeypatch, clean_caches):
    import main
    import utils.data_fetcher as df_mod

    q = {"symbol": "SPY", "interval": "1d", "period": "2y", "short_window": "20", "long_window": "50",
         "initial_capital": "10000", "fee_bps": "5", "slippage_bps": "5", "execution": "next_open",
         "position_size_pct": "60", "engine": "events", "trade_quantity": "0", "sizer": "volatility",
         "risk_pct": "0.5", "atr_mult": "3", "atr_window": "10"}
    fetched = pd.Timestamp("2026-12-09 13:37:11")
    now = fetched + pd.Timedelta(minutes=3)
    monkeypatch.setattr(df_mod, "utc_now", lambda: fetched)
    monkeypatch.setattr(main.engine, "clock", lambda: now)
    with TestClient(main.app) as client:
        bt = client.get("/api/backtest", params=q)
        rating = client.get("/api/rating", params={"symbol": "SPY", "timeframes": "1d"})
    assert bt.status_code == 200 and rating.status_code == 200, (bt.text, rating.text)
    assert static_api.backtest(q, None) == bt.json()
    assert bt.json()["assumptions"]["sizing"]["sizer"] == "volatility" and bt.json()["assumptions"]["engine"] == "events"
    mine = static_api.rating({"symbol": "SPY", "timeframes": "1d"}, None, now=now, fetched_at=fetched.isoformat() + "+00:00")
    assert json.loads(json.dumps(mine, allow_nan=False)) == rating.json()
    assert rating.json()["pivots"] is not None and rating.json()["timeframes"]["1d"]["available"] is True


# ------------------------------------------------ Site without a server: new modules and imports
def test_static_site_ships_the_rating_modules_without_server_imports():
    for f in ("strategy/rating.py", "web/rating.py"):
        assert f in build_static_site.PY_FILES, f
    banned = {"fastapi", "yfinance", "uvicorn", "requests", "httpx", "config", "main", "aiohttp", "urllib3"}
    for f in build_static_site.PY_FILES:
        tree = ast.parse((ROOT / f).read_text(encoding="utf-8"))
        top = {a.name.split(".")[0] for n in tree.body if isinstance(n, ast.Import) for a in n.names}
        top |= {n.module.split(".")[0] for n in tree.body if isinstance(n, ast.ImportFrom) and n.module}
        assert not top & banned, (f, top & banned)
    # In an interpreter where the server modules cannot be imported, the site computes event-driven backtests with the
    # fixed risk and daily consensus.
    code = """
import sys
for name in ("config", "fastapi", "yfinance", "requests", "httpx", "uvicorn", "main"):
    sys.modules[name] = None
from web import static_api
q = {"symbol": "SPY", "engine": "events", "sizer": "volatility", "risk_pct": "1", "atr_mult": "2", "atr_window": "14"}
bt = static_api.backtest(q, None)
assert bt["assumptions"]["sizing"]["sizer"] == "volatility", bt["assumptions"]["sizing"]
r = static_api.rating({"symbol": "SPY", "timeframes": "1d"}, None)
assert r["timeframes"]["1d"]["available"] is True, r["timeframes"]["1d"]
print("ok")
"""
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and out.stdout.strip().endswith("ok"), out.stderr[-2000:]
