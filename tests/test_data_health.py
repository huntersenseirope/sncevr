# free signals: https://194-242-56-10.sslip.io/m/gh
"""Health of the data sources: provenance, order blocking and checks (QTS 2 integration)."""

import json
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import utils.data_fetcher as df_mod
from config import Settings
from core.engine import TradingEngine
from execution.broker import PaperBroker
from utils import data_health
from utils.data_fetcher import MarketDataFetcher, generate_mock_ohlcv


def _yahoo_down(*_args, **_kwargs):
    raise df_mod.DataFetchError("Yahoo blocked in the test")


def _engine(source: str) -> TradingEngine:
    cfg = replace(Settings(), data_source=source, symbol="BTC-USD", data_interval="5m", data_period="5d")
    return TradingEngine(cfg, fetcher=MarketDataFetcher(source=source),
                         broker=PaperBroker(initial_cash=10_000, fee_bps=5))


# ------------------------------------------------------------ Provenance
def test_fetcher_reports_fallback(monkeypatch):
    monkeypatch.setattr(df_mod, "fetch_yahoo", _yahoo_down)
    f = MarketDataFetcher(source="yahoo")
    data, info = f.get_ohlcv_with_info("BTC-USD", "5d", "5m")
    assert len(data) > 0
    assert info.source == "mock" and info.requested_source == "yahoo"
    assert info.fallback is True
    assert any("Yahoo" in w for w in info.warnings)
    assert info.last_bar == data.index[-1].isoformat()
    assert f.last_info is info
    # The same provenance comes from the cache.
    _, cached = f.get_ohlcv_with_info("BTC-USD", "5d", "5m")
    assert cached.fallback is True


def test_fetcher_reports_explicit_mock_without_fallback():
    _, info = MarketDataFetcher(source="mock").get_ohlcv_with_info("SPY", "1y", "1d")
    assert info.source == "mock" and info.fallback is False


# ------------------------------------------------ Bot needed: no order
def test_bot_sends_no_orders_on_mock_fallback(monkeypatch):
    monkeypatch.setattr(df_mod, "fetch_yahoo", _yahoo_down)
    eng = _engine("yahoo")
    for _ in range(3):
        eng.fetcher.clear_cache()
        sig = eng.run_cycle()
        assert sig["action"] == "HOLD" and sig["order"] is None
        assert "mock" in sig["orders_blocked"]
    assert eng.broker.orders == []
    assert eng.status()["data"]["fallback"] is True


def test_bot_sends_no_orders_on_stale_data(monkeypatch):
    old = generate_mock_ohlcv("BTC-USD", "5d", "5m")
    old.index = old.index - pd.Timedelta(days=3)
    monkeypatch.setattr(df_mod, "fetch_yahoo", lambda *a, **k: old.copy())
    eng = _engine("yahoo")
    sig = eng.run_cycle()
    assert sig["order"] is None and "stale" in sig["orders_blocked"]
    assert eng.broker.orders == []


def test_bot_trades_with_explicit_mock():
    eng = _engine("mock")
    sig = eng.run_cycle()
    assert sig["orders_blocked"] is None


# --------------------------------------------------------- Frame check
def _frame(n=30, end=None, freq="D"):
    idx = pd.date_range(end=end or pd.Timestamp.now().normalize(), periods=n, freq=freq)
    close = np.linspace(100, 110, n)
    return pd.DataFrame({"open": close, "high": close + 1, "low": close - 1,
                         "close": close, "volume": 1.0}, index=idx)


def test_check_frame_reasons():
    now = pd.Timestamp.now()
    assert data_health.check_frame(_frame(), "1d", now)["status"] == "healthy"
    assert data_health.check_frame(pd.DataFrame(), "1d", now)["reason"] == "empty_frame"
    bad = _frame()
    bad.iloc[3, bad.columns.get_loc("high")] = 0.5
    assert data_health.check_frame(bad, "1d", now)["reason"] in {"invalid_prices_or_volume", "ohlc_order"}
    nan = _frame()
    nan.iloc[2, 0] = np.nan
    assert data_health.check_frame(nan, "1d", now)["reason"] == "nonfinite_values"
    stale = _frame(end=now.normalize() - pd.Timedelta(days=30))
    assert data_health.check_frame(stale, "1d", now)["status"] == "stale"
    future = _frame(end=now.normalize() + pd.Timedelta(days=5))
    assert data_health.check_frame(future, "1d", now)["reason"] == "future_bar"


def test_command_fails_when_yahoo_is_down(monkeypatch, capsys):
    monkeypatch.setattr(df_mod, "fetch_yahoo", _yahoo_down)
    code = data_health.main(["--inline"])
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert report["ok"] is False
    assert {r["symbol"] for r in report["sources"]} == set(data_health.CANARY_SYMBOLS)
    assert all(r["status"] == "error" for r in report["sources"])


def test_command_passes_with_healthy_data(monkeypatch, capsys):
    def healthy(symbol, period, interval):
        if interval == "1h":
            return _frame(n=48, end=pd.Timestamp.now(tz="UTC").tz_localize(None).floor("h"), freq="h")
        return _frame()

    monkeypatch.setattr(df_mod, "fetch_yahoo", healthy)
    assert data_health.main(["--inline"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


# ---------------------------------------------------------------- API
def test_api_data_health_reports_mock(monkeypatch):
    import main

    monkeypatch.setattr(df_mod, "fetch_yahoo", _yahoo_down)
    monkeypatch.setattr(main.engine.fetcher, "source", "yahoo")
    main.engine.fetcher.clear_cache()
    try:
        with TestClient(main.app) as client:
            r = client.get("/api/data-health")
            assert r.status_code == 503
            body = r.json()
            assert body["source"] == "mock" and body["fallback"] is True and body["ok"] is False
            run = client.post("/api/bot/run-once", headers={"X-API-Key": "test-key"}).json()
            assert run["order"] is None
    finally:
        main.engine.fetcher.clear_cache()


def test_api_data_health_ok_with_mock_source():
    import main

    with TestClient(main.app) as client:
        r = client.get("/api/data-health")
        assert r.status_code == 200
        assert r.json()["source"] == "mock" and r.json()["ok"] is True


def test_status_keeps_bot_block_after_a_backtest(monkeypatch):
    # The dashboard backtest uses the same fetcher (1d): it must not hide the bot's block.
    monkeypatch.setattr(df_mod, "fetch_yahoo", _yahoo_down)
    eng = _engine("yahoo")
    eng.run_cycle()
    assert eng.status()["data"]["orders_blocked"]
    monkeypatch.setattr(df_mod, "fetch_yahoo", lambda *a, **k: generate_mock_ohlcv("SPY", "2y", "1d"))
    eng.fetcher.get_ohlcv("SPY", "2y", "1d")          # like /api/backtest
    status = eng.status()["data"]
    assert status["symbol"] == "BTC-USD" and status["orders_blocked"]


def test_api_data_health_says_when_the_data_are_not_enough(monkeypatch):
    # Fewer than bars_needed closed candles (the strategy's warmup_bars() + 1): the bot neither evaluates nor sends orders, and /api/data-health
    # says so with the same rule as the engine (503, so the check with curl -f after the deploy fails).
    import main

    real = main.engine.fetcher.get_ohlcv_with_info
    need = main.engine.bars_needed

    def few(symbol, period, interval):
        data, info = real(symbol, period, interval)
        return data.iloc[-(need - 1):], info

    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", few)
    with TestClient(main.app) as client:
        r = client.get("/api/data-health")
    body = r.json()
    assert r.status_code == 503 and body["ok"] is False
    assert body["orders_blocked"].startswith("insufficient data: ") and f"{need} needed" in body["orders_blocked"]
    assert body["closed_bars"] < need and body["bars_needed"] == need == main.engine.strategy.warmup_bars() + 1


def test_api_data_health_with_enough_data_is_unchanged():
    import main

    with TestClient(main.app) as client:
        body = client.get("/api/data-health").json()
    need = main.engine.bars_needed
    assert body["ok"] is True and body["orders_blocked"] is None
    assert body["closed_bars"] >= need and body["bars_needed"] == need


@pytest.mark.parametrize("bad", ["empty", "duplicates"])
def test_api_data_health_without_usable_data_is_503_not_an_error(monkeypatch, bad):
    import main

    real = main.engine.fetcher.get_ohlcv_with_info

    def broken(symbol, period, interval):
        data, info = real(symbol, period, interval)
        if bad == "empty":
            return data.iloc[0:0], replace(info, rows=0, last_bar=None)
        return pd.concat([data, data.iloc[-1:]]), info

    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", broken)
    with TestClient(main.app) as client:
        r = client.get("/api/data-health")
    assert r.status_code == 503 and r.json()["ok"] is False and r.json()["orders_blocked"], r.json()


# ------------------------------------------- A single rule per cycle and /api/data-health
def test_api_data_health_uses_the_engine_data_readiness(monkeypatch):
    import main

    seen = []

    def readiness(data, info):
        seen.append(len(data))
        return data.iloc[:3], "insufficient data: 3 closed candles, 99 needed: no order"

    monkeypatch.setattr(main.engine, "data_readiness", readiness)
    with TestClient(main.app) as client:
        r = client.get("/api/data-health")
    body = r.json()
    assert seen and r.status_code == 503 and body["closed_bars"] == 3
    assert body["orders_blocked"] == "insufficient data: 3 closed candles, 99 needed: no order"


class _Fixed:
    last_source_used = "mock"

    def __init__(self, data, now):
        self.data, self.now = data, now

    def pin(self, *a):
        pass

    def get_ohlcv_with_info(self, symbol, period, interval):
        fetched = (self.now - pd.Timestamp(0)).total_seconds()
        return self.data.copy(), df_mod.DataInfo(symbol=symbol, interval=interval, requested_source="mock",
                                                 source="mock", rows=len(self.data),
                                                 last_bar=self.data.index[-1].isoformat(), fetched_at=fetched)


@pytest.mark.parametrize("extra, code", [(1, 200), (0, 503)])
def test_api_data_health_with_rsi_macd_before_the_first_cycle(monkeypatch, extra, code):
    # Before every cycle the minimum is warmup_bars() + 1 closed candles (the backtest's rule). With the
    # RSI/MACD guard aligned to that minimum the cycle evaluates with the same
    # data; here only /api/data-health is checked, which does not call the strategy.
    import main
    from strategy.rsi_macd import RsiMacdFuzzy

    strat = RsiMacdFuzzy()
    closed = strat.warmup_bars() + extra
    data = generate_mock_ohlcv("BTC-USD", "60d", "1h").iloc[-(closed + 1):]     # the last one forming
    now = data.index[-1] + pd.Timedelta(minutes=30)
    cfg = replace(Settings(), data_source="mock", symbol="BTC-USD", data_interval="1h", data_period="60d")
    eng = TradingEngine(cfg, strategy=strat, fetcher=_Fixed(data, now), broker=PaperBroker(), clock=lambda: now)
    monkeypatch.setattr(main, "engine", eng)
    monkeypatch.setattr(main, "settings", cfg)
    with TestClient(main.app) as client:
        r = client.get("/api/data-health")
    body = r.json()
    assert r.status_code == code and body["closed_bars"] == closed
    assert body["bars_needed"] == strat.warmup_bars() + 1
    if code == 503:
        assert body["orders_blocked"] == (f"insufficient data: {closed} closed candles, "
                                          f"{closed + 1} needed: no order")
    else:
        assert body["orders_blocked"] is None and body["ok"] is True


def test_api_data_health_is_503_while_the_archive_suspends_the_orders(monkeypatch, tmp_path):
    import main

    monkeypatch.setattr(type(main.engine), "store_block", property(lambda self: "archive bot.db unreadable"))
    with TestClient(main.app) as client:
        r = client.get("/api/data-health")
    body = r.json()
    assert r.status_code == 503 and body["ok"] is False and "archive bot.db" in body["orders_blocked"]
