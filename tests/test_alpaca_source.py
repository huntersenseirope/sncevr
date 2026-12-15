# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
Alpaca as a second source of market data: Basic plan, IEX feed, `DATA_SOURCE=alpaca`.
Everything with a fake server in place of `utils.data_fetcher._alpaca_request`, fake clock and waits, sentinel
keys: no network, no Alpaca account.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main
import utils.data_fetcher as df_mod
from config import Settings
from core.engine import TradingEngine
from core.pipeline import NoRisk
from execution.broker import PaperBroker
from tests.conftest import FixedSignal
from utils import data_health
from utils.candle_checks import IEX_SOURCE, validate_ohlcv
from utils.data_fetcher import (
    ALPACA_SOURCE,
    DataFetchError,
    DataInfo,
    MarketDataFetcher,
    alpaca_route,
    fetch_alpaca,
    generate_mock_ohlcv,
    order_block_reason,
)

ROOT = Path(__file__).resolve().parent.parent
KEY_ID, SECRET = "SENTINEL-KEY-ID-7f3a", "SENTINEL-SECRET-91bc"
NOW = pd.Timestamp("2026-12-16 15:00:00")          # a Wednesday


# ------------------------------------------------------------------ Helpers
def _bar(ts, close=100.0, volume=1000) -> dict:
    ts = pd.Timestamp(ts)
    return {"t": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "o": close, "h": close + 1, "l": close - 1, "c": close,
            "v": volume, "n": 5, "vw": close}


def _page(bars, token=None) -> tuple:
    return 200, {}, json.dumps({"bars": bars, "next_page_token": token, "symbol": "SPY"}).encode()


class FakeAlpaca:
    """Replaces `_alpaca_request`: records the calls and gives the responses in order (or a single one, always)."""

    def __init__(self, *responses, always=None):
        self.responses = list(responses)
        self.always = always
        self.calls: list[dict] = []

    def __call__(self, url, params, headers, timeout=30):
        self.calls.append({"url": url, "params": dict(params), "headers": dict(headers)})
        if self.always is not None:
            return self.always
        return self.responses.pop(0)


class Clock:
    """Fake clock and waits: `sleep` advances the clock, so the limiter can be tested without waiting."""

    def __init__(self):
        self.t = 1000.0
        self.sleeps: list[float] = []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(float(seconds))
        self.t += float(seconds)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(df_mod, "_clock", c.now)
    monkeypatch.setattr(df_mod, "_sleep", c.sleep)
    monkeypatch.setattr(df_mod, "_ALPACA_LIMITER", df_mod._RateLimiter(df_mod.ALPACA_MAX_REQUESTS_PER_MINUTE, 60.0))
    return c


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY_ID", KEY_ID)
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", SECRET)


@pytest.fixture
def server(monkeypatch, clock, keys):
    """Empty fake server: the tests fill it with `server.responses` or `server.always`."""
    fake = FakeAlpaca()
    monkeypatch.setattr(df_mod, "_alpaca_request", fake)
    monkeypatch.setattr(df_mod, "utc_now", lambda: NOW)
    return fake


def _no_alpaca(monkeypatch) -> FakeAlpaca:
    """Server that must never be called: if it happens, `calls` fills up and the test fails."""
    fake = FakeAlpaca()

    def boom(url, params, headers, timeout=30):
        fake.calls.append(url)
        raise AssertionError("unexpected call to Alpaca")

    monkeypatch.setattr(df_mod, "_alpaca_request", boom)
    return fake


def _yahoo(monkeypatch, sig=None):
    """Fake Yahoo: the symbol's mock series (with the `sig` column for FixedSignal, if requested)."""
    calls = []

    def fake(symbol, period="2y", interval="1d"):
        calls.append((symbol, period, interval))
        df = generate_mock_ohlcv(symbol, period, interval)
        if sig is not None:
            df["sig"] = sig
        return df

    monkeypatch.setattr(df_mod, "fetch_yahoo", fake)
    return calls


def _cfg(**changes) -> Settings:
    base = dict(symbol="SPY", data_source="mock", data_interval="1d", data_period="1y", initial_capital=10_000.0,
                fee_bps=0.0, slippage_bps=0.0, position_size_pct=100.0, trade_quantity=0.0)
    return replace(Settings(), **{**base, **changes})


# ------------------------------------------------------------------ a) without DATA_SOURCE=alpaca everything as before
def test_without_alpaca_nothing_calls_alpaca_and_datainfo_is_unchanged(monkeypatch):
    fake = _no_alpaca(monkeypatch)
    yahoo_calls = _yahoo(monkeypatch)
    for source in ("yahoo", "mock"):
        _, info = MarketDataFetcher(source=source).get_ohlcv_with_info("SPY", "1y", "1d")
        assert info.requested_source == source and info.fallback is False and info.mock_fallback is False
        assert set(info.to_dict()) == {"symbol", "interval", "requested_source", "source", "rows", "last_bar",
                                       "fetched_at", "warnings", "fallback"}
    assert yahoo_calls == [("SPY", "1y", "1d")] and fake.calls == []
    monkeypatch.delenv("DATA_SOURCE", raising=False)
    monkeypatch.delenv("DATA_FALLBACK", raising=False)
    assert Settings().data_source == "yahoo" and Settings().data_fallback is None


def test_a_yahoo_failure_still_falls_back_to_mock_and_blocks_orders(monkeypatch):
    fake = _no_alpaca(monkeypatch)
    monkeypatch.setattr(df_mod, "fetch_yahoo", lambda *a, **k: (_ for _ in ()).throw(DataFetchError("down")))
    _, info = MarketDataFetcher(source="yahoo", fallback="yahoo").get_ohlcv_with_info("SPY", "1y", "1d")
    assert (info.requested_source, info.source) == ("yahoo", "mock") and info.mock_fallback is True
    assert "mock" in order_block_reason(info) and fake.calls == []


# ------------------------------------------------------------------ b) two pages
def test_two_pages_become_one_sorted_utc_frame(server):
    d = pd.Timestamp("2026-12-10 05:00")
    page1 = [_bar(d + pd.Timedelta(days=2), 102), _bar(d, 100), _bar(d + pd.Timedelta(days=3), 103)]
    page2 = [_bar(d + pd.Timedelta(days=1), 101), _bar(d + pd.Timedelta(days=3), 130)]       # one duplicate
    server.responses = [_page(page1, "tok2"), _page(page2)]
    data = fetch_alpaca("SPY", "1mo", "1d", now=NOW)
    assert list(data.columns) == df_mod.OHLCV_COLUMNS and data.index.tz is None and data.index.is_monotonic_increasing
    assert len(data) == 4 and data.index.is_unique and data["close"].tolist() == [100, 101, 102, 130]
    first, second = server.calls
    assert first["url"] == "https://data.alpaca.markets/v2/stocks/SPY/bars" and "page_token" not in first["params"]
    assert second["params"]["page_token"] == "tok2"
    for call in server.calls:
        assert call["params"]["feed"] == "iex" and call["params"]["timeframe"] == "1Day"
        assert call["params"]["adjustment"] == "all" and call["params"]["sort"] == "asc"
        assert call["params"]["limit"] == 10000
        assert call["headers"]["APCA-API-KEY-ID"] == KEY_ID and call["headers"]["APCA-API-SECRET-KEY"] == SECRET
    assert first["params"]["start"] == "2026-11-16T00:00:00Z"        # 1mo = 30 calendar days


def test_intraday_has_no_adjustment_and_brk_b_is_translated(server):
    server.responses = [_page([_bar("2026-12-16 14:30", 100)])]
    data = fetch_alpaca("BRK-B", "5d", "5m", now=NOW)
    call = server.calls[0]
    assert call["url"].endswith("/BRK.B/bars") and call["params"]["timeframe"] == "5Min"
    assert "adjustment" not in call["params"] and len(data) == 1


def test_start_of_ytd_max_and_clamped_periods(server):
    server.always = _page([_bar("2026-12-16 14:30")])
    fetch_alpaca("SPY", "ytd", "1d", now=NOW)
    fetch_alpaca("SPY", "max", "1d", now=NOW)
    fetch_alpaca("SPY", "2y", "5m", now=NOW)                  # too long for 5m: 60 days, like Yahoo
    assert [c["params"]["start"] for c in server.calls] == ["2026-01-01T00:00:00Z", "2016-01-01T00:00:00Z",
                                                            "2026-10-17T15:00:00Z"]


def test_no_bars_and_http_errors_are_declared_errors(server):
    server.responses = [(200, {}, json.dumps({"bars": None, "next_page_token": None}).encode())]
    with pytest.raises(DataFetchError, match="no bar"):
        fetch_alpaca("SPY", "1mo", "1d", now=NOW)
    server.responses = [(403, {"x": SECRET}, b'{"message": "forbidden."}' + b"x" * 500)]
    with pytest.raises(DataFetchError) as err:
        fetch_alpaca("SPY", "1mo", "1d", now=NOW)
    assert "403" in str(err.value) and len(str(err.value)) < 320 and SECRET not in str(err.value)
    server.responses = [_page([_bar("2026-12-16 14:30")], "again")] * df_mod.ALPACA_MAX_PAGES
    with pytest.raises(DataFetchError, match="pages"):
        fetch_alpaca("SPY", "1mo", "1d", now=NOW)


def test_missing_keys_name_only_the_variables(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY_ID", "")
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", "")
    with pytest.raises(DataFetchError) as err:
        df_mod.alpaca_keys()
    assert "ALPACA_API_KEY_ID" in str(err.value) and "ALPACA_API_SECRET_KEY" in str(err.value)


# ------------------------------------------------------------------ c) 429, fallback, limiter
def test_429_waits_1_2_4_then_fails(server, clock):
    server.always = (429, {"Retry-After": "30"}, b"slow down")
    with pytest.raises(DataFetchError, match=r"429.*3 waits"):
        fetch_alpaca("SPY", "1mo", "1d", now=NOW)
    assert clock.sleeps == [1.0, 2.0, 4.0] and len(server.calls) == 4


def test_429_then_success_does_not_fail(server, clock):
    server.responses = [(429, {}, b""), _page([_bar("2026-12-15 05:00")])]
    assert len(fetch_alpaca("SPY", "1mo", "1d", now=NOW)) == 1 and clock.sleeps == [1.0]


def test_429_with_yahoo_fallback_keeps_the_orders(server, monkeypatch):
    server.always = (429, {}, b"")
    _yahoo(monkeypatch, sig=1)
    eng = TradingEngine(_cfg(data_source="alpaca", data_fallback="yahoo"), strategy=FixedSignal(_params()),
                        fetcher=MarketDataFetcher(source="alpaca", fallback="yahoo"), broker=PaperBroker())
    signal = eng.run_cycle()
    info = eng.last_data_info
    assert (info.requested_source, info.source) == (ALPACA_SOURCE, "yahoo")
    assert info.fallback is True and info.mock_fallback is False and order_block_reason(info) is None
    assert any("fallback to Yahoo" in w for w in info.warnings)
    assert signal["orders_blocked"] is None and signal["action"] == "BUY" and signal["data_source"] == "yahoo"
    assert eng.status()["data"]["fallback"] is True


def test_429_without_fallback_uses_mock_and_blocks_the_orders(server, monkeypatch):
    server.always = (429, {}, b"")
    yahoo_calls = _yahoo(monkeypatch)
    eng = TradingEngine(_cfg(data_source="alpaca"), fetcher=MarketDataFetcher(source="alpaca"), broker=PaperBroker())
    signal = eng.run_cycle()
    info = eng.last_data_info
    assert (info.requested_source, info.source, info.mock_fallback) == (ALPACA_SOURCE, "mock", True)
    assert "mock" in signal["orders_blocked"] and signal["action"] == "HOLD" and yahoo_calls == []


def test_alpaca_and_yahoo_both_down_fall_back_to_mock(server, monkeypatch):
    server.always = (500, {}, b"boom")
    monkeypatch.setattr(df_mod, "fetch_yahoo", lambda *a, **k: (_ for _ in ()).throw(DataFetchError("down")))
    _, info = MarketDataFetcher(source="alpaca", fallback="yahoo").get_ohlcv_with_info("SPY", "1y", "1d")
    assert (info.requested_source, info.source, info.mock_fallback) == (ALPACA_SOURCE, "mock", True)
    assert len(info.warnings) == 2 and order_block_reason(info)


def test_limiter_makes_the_201st_request_wait_even_with_two_fetchers(server, clock):
    server.always = _page([_bar("2026-12-15 05:00")])
    a, b = MarketDataFetcher(source="alpaca"), MarketDataFetcher(source="alpaca")
    for i in range(100):
        a.get_ohlcv_with_info("SPY", "1mo", "1d", use_cache=False)
        b.get_ohlcv_with_info("SPY", "1mo", "1d", use_cache=False)
    assert len(server.calls) == 200 and clock.sleeps == []
    a.get_ohlcv_with_info("SPY", "1mo", "1d", use_cache=False)
    assert len(server.calls) == 201 and clock.sleeps == [60.0]
    clock.t += 120
    b.get_ohlcv_with_info("SPY", "1mo", "1d", use_cache=False)
    assert clock.sleeps == [60.0]


def test_one_limiter_per_process():
    assert df_mod.ALPACA_MAX_REQUESTS_PER_MINUTE == 200 and df_mod.ALPACA_429_DELAYS == (1.0, 2.0, 4.0)
    assert isinstance(df_mod._ALPACA_LIMITER, df_mod._RateLimiter) and df_mod.ALPACA_MAX_PAGES == 50


def _params():
    from strategy.quant_model import StrategyParams

    return StrategyParams(short_window=1, long_window=2, fee_bps=0.0, slippage_bps=0.0)


# ------------------------------------------------------------------ d) configuration
def test_settings_need_the_keys_only_with_alpaca(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY_ID", "")
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", "")
    monkeypatch.setenv("DATA_SOURCE", "alpaca")
    with pytest.raises(ValueError) as err:
        Settings()
    assert str(err.value) == ("DATA_SOURCE=alpaca requires ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY "
                              "(environment variables only)")
    monkeypatch.setenv("ALPACA_API_KEY_ID", KEY_ID)
    with pytest.raises(ValueError, match="ALPACA_API_SECRET_KEY"):
        Settings()
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", SECRET)
    cfg = Settings()
    assert cfg.data_source == "alpaca" and cfg.broker == "paper"
    assert KEY_ID not in repr(cfg) and SECRET not in json.dumps(asdict(cfg), default=str)


def test_invalid_source_and_fallback_fail_at_startup(monkeypatch):
    monkeypatch.setenv("DATA_SOURCE", "foo")
    with pytest.raises(ValueError, match="DATA_SOURCE"):
        Settings()
    monkeypatch.setenv("DATA_SOURCE", "mock")
    monkeypatch.setenv("DATA_FALLBACK", "mock")
    with pytest.raises(ValueError, match="DATA_FALLBACK"):
        Settings()
    monkeypatch.setenv("DATA_FALLBACK", " Yahoo ")
    assert Settings().data_fallback == "yahoo"
    monkeypatch.setenv("DATA_FALLBACK", "")
    assert Settings().data_fallback is None
    with pytest.raises(ValueError):
        MarketDataFetcher(source="foo")
    with pytest.raises(ValueError):
        MarketDataFetcher(source="alpaca", fallback="mock")


def test_broker_keys_are_a_different_pair(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "broker-key")
    monkeypatch.setenv("ALPACA_API_KEY_ID", "")
    monkeypatch.setenv("DATA_SOURCE", "alpaca")
    with pytest.raises(ValueError):
        Settings()


# ------------------------------------------------------------------ e) symbols that stay on Yahoo
@pytest.mark.parametrize("symbol,interval", [("BTC-USD", "5m"), ("EURUSD=X", "1h"), ("ENI.MI", "1d"), ("^GSPC", "1d"),
                                             ("SPY", "1wk"), ("SPY", "1mo"), ("7203.T", "1d")])
def test_other_symbols_and_intervals_stay_on_yahoo_with_a_note(monkeypatch, symbol, interval):
    fake = _no_alpaca(monkeypatch)
    monkeypatch.setenv("ALPACA_API_KEY_ID", KEY_ID)
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", SECRET)
    _yahoo(monkeypatch)
    period = "5d" if interval.endswith("m") else "1y"
    _, info = MarketDataFetcher(source="alpaca").get_ohlcv_with_info(symbol, period, interval)
    assert (info.requested_source, info.source) == ("yahoo", "yahoo") and info.fallback is False
    assert any("DATA_SOURCE=alpaca" in w and "Yahoo" in w for w in info.warnings) and order_block_reason(info) is None
    assert fake.calls == [] and alpaca_route(symbol, interval) is not None


def test_eligible_symbols_route_to_alpaca():
    for symbol, interval in (("SPY", "1d"), ("AAPL", "1m"), ("BRK-B", "1h"), ("QQQ", "30m"), ("SPY", "60m")):
        assert alpaca_route(symbol, interval) is None, (symbol, interval)


def test_eligible_symbol_answered_by_alpaca_keeps_orders(server, monkeypatch):
    yahoo_calls = _yahoo(monkeypatch)
    server.always = _page([_bar(NOW.normalize() - pd.Timedelta(days=1, hours=-5))])
    _, info = MarketDataFetcher(source="alpaca").get_ohlcv_with_info("SPY", "1mo", "1d")
    assert (info.requested_source, info.source, info.fallback) == (ALPACA_SOURCE, ALPACA_SOURCE, False)
    assert yahoo_calls == [] and order_block_reason(info, NOW) is None


# ------------------------------------------------------------------ f) IEX gaps
def _iex_minutes(skip=("2026-12-16 15:20",)) -> pd.DataFrame:
    idx = pd.date_range("2026-12-16 14:30", "2026-12-16 15:30", freq="min")
    idx = idx.difference(pd.DatetimeIndex(skip))
    close = 100 + 0.02 * np.sin(np.arange(len(idx)))
    return pd.DataFrame({"open": close, "high": close + 0.05, "low": close - 0.05, "close": close, "volume": 100.0},
                        index=idx)


def test_iex_missing_minutes_are_a_warning_not_a_block(server):
    assert IEX_SOURCE == ALPACA_SOURCE
    data = _iex_minutes()
    iex = validate_ohlcv(data, "1m", "stocks", symbol="SPY", source=ALPACA_SOURCE)
    yahoo = validate_ohlcv(data, "1m", "stocks", symbol="SPY", source="yahoo")
    assert iex["gaps"] == yahoo["gaps"] == 1 and iex["ok"] is True
    assert any("minute without trades on IEX" in w and "2026-12-16T15:19:00" in w and "2026-12-16T15:21:00" in w
               for w in iex["warnings"])
    assert not any("IEX" in w for w in yahoo["warnings"]) and any("gap" in w for w in yahoo["warnings"])
    # Daily: no change with the source.
    daily = validate_ohlcv(_frame_daily(), "1d", "stocks", symbol="SPY", source=ALPACA_SOURCE)
    assert not any("IEX" in w for w in daily["warnings"])


def _frame_daily():
    idx = pd.bdate_range("2026-11-02", periods=20)
    close = np.linspace(100, 101, len(idx))
    return pd.DataFrame({"open": close, "high": close + 1, "low": close - 1, "close": close, "volume": 1.0}, index=idx)


def test_iex_gaps_never_block_with_the_quality_block_on_but_yahoo_gaps_do():
    eng = TradingEngine(_cfg(data_interval="1m", data_period="1d", data_quality_block=True), strategy=FixedSignal(_params()),
                        fetcher=MarketDataFetcher(source="mock"), broker=PaperBroker(), risk=NoRisk())
    data = _iex_minutes()
    closed = data.iloc[:-1]
    iex = eng.candle_quality(data, closed, ALPACA_SOURCE)
    assert iex["window"]["recent_gaps"]["gaps"] == 1 and iex["block_reasons"] == []
    assert eng.quality_block(iex) is None
    yahoo = eng.candle_quality(data, closed, "yahoo")
    assert yahoo["block_reasons"] == ["recent_gaps"] and eng.quality_block(yahoo)
    assert eng.candle_quality(data, closed)["block_reasons"] == ["recent_gaps"]


def test_iex_still_blocks_on_bad_prices_with_the_quality_block_on():
    eng = TradingEngine(_cfg(data_interval="1m", data_period="1d", data_quality_block=True), strategy=FixedSignal(_params()),
                        fetcher=MarketDataFetcher(source="mock"), broker=PaperBroker(), risk=NoRisk())
    data = _iex_minutes(skip=())
    data.iloc[-2, data.columns.get_loc("high")] = 1.0                      # high < low
    quality = eng.candle_quality(data, data.iloc[:-1], ALPACA_SOURCE)
    assert quality["block_reasons"] == ["candle_errors"]


# ------------------------------------------------------------------ g) the keys do not appear
def test_keys_never_appear_in_logs_info_errors_or_status(server, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    server.responses = [(401, {"APCA-API-KEY-ID": KEY_ID}, b'{"message": "forbidden."}'), (429, {}, b""),
                        (429, {}, b""), (429, {}, b""), (429, {}, b""), _page([_bar("2026-12-15 05:00")])]
    texts = []
    f = MarketDataFetcher(source="alpaca", fallback="yahoo")
    _yahoo(monkeypatch)
    for _ in range(2):
        data, info = f.get_ohlcv_with_info("SPY", "1mo", "1d", use_cache=False)
        texts.append(json.dumps(info.to_dict()))
    data, info = f.get_ohlcv_with_info("SPY", "1mo", "1d", use_cache=False)
    texts.append(json.dumps(info.to_dict()))
    for exc_call in (lambda: fetch_alpaca("SPY", "1mo", "1d", now=NOW),):
        server.always = (429, {}, b"")
        with pytest.raises(DataFetchError) as err:
            exc_call()
        texts.append(str(err.value))
    texts.append(caplog.text)
    for text in texts:
        assert KEY_ID not in text and SECRET not in text


def test_status_and_data_health_show_the_source_and_no_keys(server, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    server.always = _page([_bar(pd.Timestamp("2026-12-15 05:00") - pd.Timedelta(days=i)) for i in range(60)])
    fetcher = MarketDataFetcher(source="alpaca")
    monkeypatch.setattr(main.engine, "fetcher", fetcher)
    monkeypatch.setattr(main.engine, "symbol", "SPY")
    monkeypatch.setattr(main.engine, "cfg", replace(main.engine.cfg, symbol="SPY", data_interval="1d", data_period="3mo"))
    monkeypatch.setattr(main, "settings", replace(main.settings, symbol="SPY", data_interval="1d", data_period="3mo"))
    with TestClient(main.app) as client:
        health = client.get("/api/data-health")
        run = client.post("/api/bot/run-once", headers={"X-API-Key": "test-key"})
        status = client.get("/api/status")
    for response in (health, status, run):
        assert KEY_ID not in response.text and SECRET not in response.text
    body = health.json()
    assert body["source"] == "alpaca-iex" and body["requested_source"] == "alpaca-iex" and body["fallback"] is False
    st = status.json()
    assert st["data"]["source"] == "alpaca-iex" and st["last_data_source_used"] == "alpaca-iex"
    assert run.status_code == 200 and run.json()["data_source"] == "alpaca-iex"
    assert KEY_ID not in caplog.text and SECRET not in caplog.text


# ------------------------------------------------------------------ --compare
def _frame_for(closes, start="2026-12-01") -> pd.DataFrame:
    idx = pd.bdate_range(start, periods=len(closes))
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1.0}, index=idx)


def test_compare_lists_days_and_differences():
    yahoo = _frame_for([100, 101, 102, 103])
    alpaca = _frame_for([100, 101.5, 102])
    out = data_health.compare("SPY", "1mo", "1d", yahoo=lambda *a: yahoo, alpaca=lambda *a: alpaca)
    assert out["ok"] is True and out["symbol"] == "SPY" and out["interval"] == "1d"
    days = {d["date"]: d for d in out["days"]}
    assert days["2026-12-02"]["yahoo_bars"] == 1 and days["2026-12-02"]["alpaca_bars"] == 1
    assert days["2026-12-02"]["diff_pct"] == pytest.approx(100 * 0.5 / 101)
    assert days["2026-12-04"]["alpaca_bars"] == 0 and days["2026-12-04"]["alpaca_close"] is None
    assert days["2026-12-04"]["diff_pct"] is None
    assert out["totals"]["yahoo_bars"] == 4 and out["totals"]["alpaca_bars"] == 3 and out["totals"]["days"] == 4
    assert out["totals"]["common_days"] == 3


def test_compare_intraday_groups_by_day():
    idx = pd.date_range("2026-12-15 14:30", periods=6, freq="1h")
    frame = pd.DataFrame({"open": 1.0, "high": 2.0, "low": 0.5, "close": np.arange(6) + 100.0, "volume": 1.0}, index=idx)
    out = data_health.compare("SPY", "5d", "1h", yahoo=lambda *a: frame, alpaca=lambda *a: frame)
    assert out["totals"]["yahoo_bars"] == out["totals"]["alpaca_bars"] == 6
    assert all(d["diff_pct"] == 0 for d in out["days"])


def test_compare_command_exit_codes_and_no_keys(monkeypatch, capsys, keys):
    yahoo, alpaca = _frame_for([100, 101]), _frame_for([100, 101])
    monkeypatch.setattr(df_mod, "fetch_yahoo", lambda *a, **k: yahoo)
    monkeypatch.setattr(df_mod, "fetch_alpaca", lambda *a, **k: alpaca)
    assert data_health.main(["--compare", "SPY", "--period", "5d", "--interval", "1d"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["ok"] is True and KEY_ID not in out
    def down(*a, **k):
        raise DataFetchError("Alpaca: too many requests (429) after 3 waits")

    monkeypatch.setattr(df_mod, "fetch_alpaca", down)
    assert data_health.main(["--compare", "SPY"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False and "429" in report["errors"]["alpaca"] and report["errors"]["yahoo"] is None
    monkeypatch.setattr(df_mod, "fetch_alpaca", lambda *a, **k: alpaca)
    monkeypatch.setattr(df_mod, "fetch_yahoo", down)
    assert data_health.main(["--compare", "SPY"]) == 1
    capsys.readouterr()


def test_compare_with_missing_keys_fails_without_leaking(monkeypatch, capsys):
    monkeypatch.setenv("ALPACA_API_KEY_ID", "")
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", "")
    monkeypatch.setattr(df_mod, "fetch_yahoo", lambda *a, **k: _frame_for([100, 101]))
    assert data_health.main(["--compare", "SPY"]) == 1
    assert "ALPACA_API_KEY_ID" in json.loads(capsys.readouterr().out)["errors"]["alpaca"]


# ------------------------------------------------------------------ Site without a server and contracts
def test_importing_the_fetcher_does_not_load_the_network_modules():
    code = "import sys; import utils.data_fetcher; print('urllib.request' in sys.modules, 'config' in sys.modules)"
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env,
                         cwd=ROOT).stdout.split()
    assert out == ["False", "False"]


def test_static_site_files_are_unchanged():
    import tools.build_static_site as build

    assert "utils/data_fetcher.py" in build.PY_FILES and "utils/data_health.py" not in build.PY_FILES
    assert "config.py" not in build.PY_FILES


def test_the_engine_passes_the_fallback_to_both_fetchers(keys):
    eng = TradingEngine(_cfg(data_source="alpaca", data_fallback="yahoo"), strategy=FixedSignal(_params()),
                        broker=PaperBroker(), risk=NoRisk())
    assert (eng.fetcher.source, eng.fetcher.fallback) == ("alpaca", "yahoo")
    assert eng.rating_fetcher.fallback == "yahoo"
    eng = TradingEngine(_cfg(data_source="alpaca"), strategy=FixedSignal(_params()), broker=PaperBroker(), risk=NoRisk())
    assert eng.fetcher.fallback is None
