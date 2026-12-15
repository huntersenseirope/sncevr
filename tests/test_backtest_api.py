# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Backtest with the bot's configuration, also intraday (server/API part)."""

from dataclasses import replace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main
import utils.data_fetcher as df_mod
from config import Settings
from core.engine import TradingEngine
from strategy.metrics import bars_per_year, effective_bars_per_year, infer_market
from utils.data_fetcher import (
    BACKTEST_INTERVALS,
    BACKTEST_PERIODS,
    MAX_BACKTEST_BARS,
    DataInfo,
    MarketDataFetcher,
    check_backtest_range,
    check_bar_count,
    generate_mock_ohlcv,
)
from web import static_api

BOT_ENV = ("SYMBOL", "DATA_INTERVAL", "DATA_PERIOD", "INITIAL_CAPITAL", "FEE_BPS", "SLIPPAGE_BPS",
           "SHORT_WINDOW", "LONG_WINDOW", "POSITION_SIZE_PCT")


@pytest.fixture
def frozen_now(monkeypatch):
    """Frozen time: the intraday mock series ends «now», and the API and the static site generate it at two moments."""
    monkeypatch.setattr(df_mod, "utc_now", lambda: pd.Timestamp("2026-11-27 13:37:11"))
    main.engine.fetcher.clear_cache()
    yield
    main.engine.fetcher.clear_cache()


# ------------------------------------------------------------------ Intraday
def test_intraday_labels_are_unique(frozen_now):
    q = {"symbol": "BTC-USD", "interval": "5m", "period": "5d", "short_window": 10, "long_window": 30}
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 200, r.text
    body = r.json()
    labels = [p["date"] for p in body["equity_curve"]]
    assert len(labels) == 5 * 288 - 29                       # 1440 5-minute bars minus the warm-up
    assert len(set(labels)) == len(labels)
    assert all("T" in d for d in labels) and labels == sorted(labels)
    assert labels[-1] == "2026-11-27T13:35:00"
    trade_dates = [t["date"] for t in body["trades"]]
    assert len(trade_dates) > 5 and len(set(trade_dates)) == len(trade_dates)
    assert set(trade_dates) <= set(labels)
    for rt in body["round_trips"]:
        assert "T" in rt["entry_time"]
    assert body["interval"] == "5m" and body["period"] == "5d"
    assert body["metrics"]["bars_per_year"] == 365 * 288     # crypto 24/7 a 5 minutes


@pytest.mark.parametrize("symbol,interval,expected", [
    ("BTC-USD", "1h", 365 * 24), ("BTC-USD", "1d", 365), ("SPY", "1d", 252), ("SPY", "1wk", 52),
    ("BTC-USD", "1wk", 52), ("SPY", "1mo", 12),
])
def test_annualization_follows_interval_and_market(symbol, interval, expected):
    q = {"symbol": symbol, "interval": interval, "period": "2y", "short_window": 2, "long_window": 5}
    with TestClient(main.app) as client:
        body = client.get("/api/backtest", params=q).json()
        costs = client.get("/api/backtest/costs", params=q).json()
    assert body["metrics"]["bars_per_year"] == expected == bars_per_year(interval, infer_market(symbol))
    assert costs["rows"][0]["bars_per_year"] == expected
    assert static_api.backtest(q, None)["metrics"]["bars_per_year"] == expected


@pytest.mark.parametrize("symbol,interval,period", [("SPY", "5m", "5d"), ("SPY", "1h", "1mo"), ("EURUSD=X", "15m", "5d")])
def test_mock_intraday_stocks_are_annualized_from_the_dates(frozen_now, symbol, interval, period):
    # The intraday mock is continuous 24/7; the exchange factor (252 × 78 at 5 minutes) would make 5
    # days of bars count as almost a month. With the mock series the factor is measured from the dates.
    q = {"symbol": symbol, "interval": interval, "period": period, "short_window": 5, "long_window": 20}
    data = generate_mock_ohlcv(symbol, period, interval)
    measured = effective_bars_per_year(data.index[19:])        # from the first evaluated bar
    table = bars_per_year(interval, infer_market(symbol))
    assert measured > 1.2 * table
    with TestClient(main.app) as client:
        body = client.get("/api/backtest", params=q).json()
        costs = client.get("/api/backtest/costs", params=q).json()
    assert body["data_source"] == "mock"
    assert body["metrics"]["bars_per_year"] == measured
    assert costs["rows"][0]["bars_per_year"] == measured
    assert static_api.backtest(q, None)["metrics"] == body["metrics"]
    # The years counted by the factor are the curve's calendar ones.
    span_days = (pd.Timestamp(body["equity_curve"][-1]["date"]) - pd.Timestamp(body["equity_curve"][0]["date"])).days
    assert len(body["equity_curve"]) / measured * 365.25 == pytest.approx(span_days, abs=1.5)
    # With real data (non-mock source) the exchange factor stays.
    from utils.data_fetcher import backtest_bars_per_year
    assert backtest_bars_per_year(symbol, interval, "yahoo") == table
    assert backtest_bars_per_year(symbol, interval, "snapshot") == table
    assert backtest_bars_per_year("BTC-USD", interval, "mock") == bars_per_year(interval, "crypto")


@pytest.mark.parametrize("now", ["2026-11-28 10:00", "2026-11-29 23:59", "2026-11-18 12:00", "2026-11-30 00:00",
                                 "2026-11-27 09:00"])
def test_mock_weekly_monthly_and_weekend_series(monkeypatch, now):
    # Saturday, Sunday, mid-month, end of month, Friday: the series always has the expected number of bars
    # (pandas 3.0 gave one date fewer when the end does not fall on the frequency's anchor).
    monkeypatch.setattr(df_mod, "utc_now", lambda: pd.Timestamp(now))
    today = pd.Timestamp(now).normalize()
    daily = generate_mock_ohlcv("SPY", "1y", "1d")
    assert len(daily) == 252 and daily.index[-1].dayofweek < 5 and today - daily.index[-1] <= pd.Timedelta(days=2)
    crypto = generate_mock_ohlcv("BTC-USD", "1y", "1d")
    assert len(crypto) == 365 and crypto.index[-1] == today
    weekly = generate_mock_ohlcv("SPY", "2y", "1wk")
    assert len(weekly) == 504 // 5 and (weekly.index.dayofweek == 4).all()
    assert pd.Timedelta(days=0) <= today - weekly.index[-1] < pd.Timedelta(days=7)
    assert 1.8 <= (weekly.index[-1] - weekly.index[0]).days / 365.25 <= 2.05       # two years, not ten
    monthly = generate_mock_ohlcv("SPY", "1y", "1mo")
    assert len(monthly) == 12 and monthly.index.is_month_end.all()
    assert 0.85 <= (monthly.index[-1] - monthly.index[0]).days / 365.25 <= 1.0     # one year, not twenty-one
    longest = generate_mock_ohlcv("SPY", "max", "1mo")                             # before: Out of bounds timestamp
    assert len(longest) == 5000 // 21 and longest.index.is_monotonic_increasing
    for frame in (daily, crypto, weekly, monthly, longest):
        assert frame.index.is_unique and not frame.isna().any().any()
    assert len(generate_mock_ohlcv("SPY", "1d", "1mo")) == 1                       # never zero bars


def test_daily_mock_series_did_not_change():
    # The daily series hold the README's numbers and many tests: same prices as before.
    spy = generate_mock_ohlcv("SPY", "2y", "1d")
    btc = generate_mock_ohlcv("BTC-USD", "2y", "1d")
    assert len(spy) == 504 and len(btc) == 730
    assert spy["close"].iloc[-1] == pytest.approx(99.93624046931724, rel=1e-12)
    assert btc["close"].iloc[-1] == pytest.approx(181.74886415524244, rel=1e-12)


# ------------------------------------------------------- Bot defaults
def test_defaults_follow_bot_config(monkeypatch):
    # Without parameters: the bot's symbol, interval, period, capital, commissions and slippage.
    with TestClient(main.app) as client:
        body = client.get("/api/backtest").json()
        costs = client.get("/api/backtest/costs").json()
        cfg = main.settings
        assert body["symbol"] == costs["symbol"] == cfg.symbol.upper()
        assert body["interval"] == costs["interval"] == cfg.data_interval
        assert body["period"] == costs["period"] == cfg.data_period
        p = body["metrics"]["params"]
        assert (p["initial_capital"], p["fee_bps"], p["slippage_bps"]) == (cfg.initial_capital, cfg.fee_bps, cfg.slippage_bps)
        assert (p["short_window"], p["long_window"]) == (cfg.short_window, cfg.long_window)
        assert body["metrics"]["initial_capital"] == cfg.initial_capital

        # Another bot configuration changes the defaults, without touching the request.
        other = replace(cfg, symbol="ETH-USD", data_interval="1h", data_period="1mo", initial_capital=2_500.0,
                        fee_bps=7.0, slippage_bps=3.0, short_window=5, long_window=15)
        monkeypatch.setattr(main, "settings", other)
        body = client.get("/api/backtest").json()
        costs = client.get("/api/backtest/costs").json()
        assert (body["symbol"], body["interval"], body["period"]) == ("ETH-USD", "1h", "1mo")
        assert (costs["symbol"], costs["interval"], costs["period"]) == ("ETH-USD", "1h", "1mo")
        p = body["metrics"]["params"]
        assert (p["initial_capital"], p["fee_bps"], p["slippage_bps"]) == (2_500.0, 7.0, 3.0)
        assert (p["short_window"], p["long_window"]) == (5, 15)
        assert body["metrics"]["bars_per_year"] == 365 * 24
        assert costs["rows"][0]["effective_cost_bps"] == 10.0 and costs["rows"][0]["total_slippage_bps"] == 3.0
        # Explicit parameters always win over the defaults.
        mine = client.get("/api/backtest", params={"symbol": "SPY", "interval": "1d", "period": "2y",
                                                   "initial_capital": 500, "slippage_bps": 0}).json()
        assert (mine["symbol"], mine["interval"], mine["period"]) == ("SPY", "1d", "2y")
        assert mine["metrics"]["params"]["initial_capital"] == 500 and mine["metrics"]["params"]["slippage_bps"] == 0


def test_default_period_is_the_one_the_bot_really_uses(monkeypatch):
    # DATA_PERIOD too long for the interval: the bot reduces it (clamp_period), and so does the default.
    monkeypatch.setattr(main, "settings", replace(main.settings, data_interval="5m", data_period="2y"))
    with TestClient(main.app) as client:
        body = client.get("/api/backtest", params={"symbol": "BTC-USD"})
        assert body.status_code == 200, body.text
        assert (body.json()["period"], body.json()["interval"]) == ("60d", "5m")
        # Asked explicitly together, the same period and interval are an error.
        assert client.get("/api/backtest", params={"period": "2y", "interval": "5m"}).status_code == 422


# ------------------------------------- Missing period and interval
DASHBOARD_TODAY = {"symbol": "SPY", "short_window": "20", "long_window": "50", "period": "2y"}


def test_request_of_the_current_dashboard_still_works():
    # Today's dashboard sends symbol, windows and period=2y, without interval: daily candles.
    with TestClient(main.app) as client:
        for path, fn in (("/api/backtest", static_api.backtest), ("/api/backtest/costs", static_api.costs)):
            r = client.get(path, params=DASHBOARD_TODAY)
            assert r.status_code == 200, (path, r.text)
            body = r.json()
            assert (body["symbol"], body["interval"], body["period"]) == ("SPY", "1d", "2y")
            assert body == client.get(path, params={**DASHBOARD_TODAY, "interval": "1d"}).json()
            assert fn(DASHBOARD_TODAY, None) == body
        bt = client.get("/api/backtest", params=DASHBOARD_TODAY).json()
    assert bt["metrics"]["bars_per_year"] == 252 and len(bt["equity_curve"]) == 504 - 49
    assert all("T" not in p["date"] for p in bt["equity_curve"])              # daily bars
    # Also on the published snapshot (site without a server).
    daily = generate_mock_ohlcv("SPY", "5y", "1d")
    daily.index.name = "date"
    snap = static_api.backtest(DASHBOARD_TODAY, daily.round(6).to_csv())
    assert (snap["interval"], snap["data_source"]) == ("1d", "snapshot")


@pytest.mark.parametrize("bot,q,expected", [
    # (interval, period) of the bot; request; (interval, period) used
    (("5m", "5d"), {}, ("5m", "5d")),
    (("5m", "2y"), {}, ("5m", "60d")),                       # reduced as the bot does
    (("1h", "60d"), {}, ("1h", "60d")),
    (("5m", "5d"), {"period": "1y"}, ("1d", "1y")),          # period only: daily
    (("1h", "60d"), {"period": "5d"}, ("1d", "5d")),
    (("1h", "60d"), {"interval": "1m"}, ("1m", "7d")),       # interval only: the bot's period, reduced
    (("1d", "5y"), {"interval": "5m"}, ("5m", "60d")),
    (("1d", "5y"), {"interval": "1h"}, ("1h", "2y")),
    (("5m", "60d"), {"interval": "1wk"}, ("1wk", "60d")),    # no limit for the weekly ones
    (("5m", "5d"), {"interval": "1h", "period": "1mo"}, ("1h", "1mo")),
])
def test_missing_period_or_interval(monkeypatch, bot, q, expected):
    from utils.data_fetcher import resolve_backtest_range

    assert resolve_backtest_range(q.get("period"), q.get("interval"), bot[1], bot[0]) == (expected[1], expected[0])
    monkeypatch.setattr(main, "settings", replace(main.settings, data_interval=bot[0], data_period=bot[1]))
    monkeypatch.setattr(static_api, "DEFAULT_INTERVAL", bot[0])
    monkeypatch.setattr(static_api, "DEFAULT_PERIOD", bot[1])
    params = {"symbol": "BTC-USD", "short_window": "2", "long_window": "3", **q}
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=params)
    assert r.status_code == 200, r.text
    assert (r.json()["interval"], r.json()["period"]) == expected
    mine = static_api.backtest(params, None)
    assert (mine["interval"], mine["period"]) == expected


def test_only_interval_with_a_short_bot_period_is_a_plain_422(monkeypatch):
    # Bot at 5 minutes over 5 days, request with interval=1wk alone: the period stays 5d (one
    # weekly bar). It is not a 500 and the message does not cite values the request did not have.
    from utils.data_fetcher import resolve_backtest_range

    assert resolve_backtest_range(None, "1wk", "5d", "5m") == ("5d", "1wk")
    monkeypatch.setattr(main, "settings", replace(main.settings, data_interval="5m", data_period="5d"))
    params = {"symbol": "BTC-USD", "short_window": "2", "long_window": "3", "interval": "1wk"}
    with TestClient(main.app) as client:
        for path, fn in (("/api/backtest", static_api.backtest), ("/api/backtest/costs", static_api.costs)):
            r = client.get(path, params=params)
            assert r.status_code == 422, r.text
            detail = r.json()["detail"]
            assert "Insufficient data" in detail and "5d" not in detail and "DATA_" not in detail
            with pytest.raises(ValueError) as exc:
                fn(params, None)
            assert str(exc.value) == detail


@pytest.mark.parametrize("bot,q,needle,absent", [
    # The message never cites a value the request did not contain, except saying it is the bot's.
    (("90m", "60d"), {}, "The bot's interval (DATA_INTERVAL=90m) is not among the backtest ones", None),
    (("2m", "5d"), {}, "The bot's interval (DATA_INTERVAL=2m) is not among the backtest ones", None),
    (("5m", "3d"), {}, "The bot's period (DATA_PERIOD=3d) is not among the backtest ones", None),
    (("5m", "3d"), {"interval": "1h"}, "The bot's period (DATA_PERIOD=3d) is not among the backtest ones", None),
    (("90m", "3d"), {"interval": "7m"}, "Invalid interval: '7m'", "DATA_"),
    (("90m", "3d"), {"period": "9y"}, "Invalid period: '9y'", "DATA_"),
    (("90m", "60d"), {"interval": "5m", "period": "2y"}, "at most 60 days", "90m"),
])
def test_errors_never_blame_values_the_request_did_not_send(monkeypatch, bot, q, needle, absent):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_interval=bot[0], data_period=bot[1]))
    monkeypatch.setattr(static_api, "DEFAULT_INTERVAL", bot[0])
    monkeypatch.setattr(static_api, "DEFAULT_PERIOD", bot[1])
    params = {"symbol": "BTC-USD", **q}
    with TestClient(main.app) as client:
        for path, fn in (("/api/backtest", static_api.backtest), ("/api/backtest/costs", static_api.costs)):
            r = client.get(path, params=params)
            assert r.status_code == 422, r.text
            detail = r.json()["detail"]
            assert needle in detail and (absent is None or absent not in detail), detail
            with pytest.raises(ValueError) as exc:
                fn(params, None)
            assert str(exc.value) == detail
        # A bot with a disallowed interval does not prevent explicit backtests.
        ok = client.get("/api/backtest", params={"symbol": "BTC-USD", "interval": "1d", "period": "1y"})
        assert ok.status_code == 200
        if bot[1] in BACKTEST_PERIODS:
            assert client.get("/api/backtest", params={"symbol": "BTC-USD", "period": "1y"}).status_code == 200


def test_static_defaults_match_settings(monkeypatch):
    for name in BOT_ENV:
        monkeypatch.delenv(name, raising=False)
    cfg = Settings()
    assert static_api.DEFAULT_SYMBOL == cfg.symbol
    assert static_api.DEFAULT_INTERVAL == cfg.data_interval
    assert static_api.DEFAULT_PERIOD == cfg.data_period
    assert static_api.INITIAL_CAPITAL == cfg.initial_capital
    assert static_api.DEFAULT_FEE_BPS == cfg.fee_bps
    assert static_api.DEFAULT_SLIPPAGE_BPS == cfg.slippage_bps
    assert static_api.DEFAULT_POSITION_SIZE_PCT == cfg.position_size_pct
    assert (static_api.DEFAULT_SHORT_WINDOW, static_api.DEFAULT_LONG_WINDOW) == (cfg.short_window, cfg.long_window)
    # And parse_params really uses them.
    symbol, period, interval, strat = static_api.parse_params({})
    assert (symbol, period, interval) == (cfg.symbol, cfg.data_period, cfg.data_interval)
    assert (strat.initial_capital, strat.fee_bps, strat.slippage_bps) == (cfg.initial_capital, cfg.fee_bps, cfg.slippage_bps)
    assert (strat.short_window, strat.long_window) == (cfg.short_window, cfg.long_window)
    assert strat.position_size_pct == cfg.position_size_pct


def test_api_and_static_accept_the_same_intervals_and_periods():
    assert BACKTEST_INTERVALS == ("1m", "5m", "15m", "30m", "60m", "1h", "1d", "1wk", "1mo")
    assert {"1d", "5d", "7d", "60d", "1mo", "2y", "ytd", "max"} <= set(BACKTEST_PERIODS)
    assert static_api.PERIODS == set(BACKTEST_PERIODS)
    assert set(static_api._OFFSETS) == set(BACKTEST_PERIODS) - {"ytd", "max"}


# Serverless site equal to the API
@pytest.mark.parametrize("q", [
    {"symbol": "BTC-USD", "interval": "5m", "period": "5d", "short_window": "10", "long_window": "30",
     "initial_capital": "2500", "slippage_bps": "5", "fee_bps": "8"},
    {"symbol": "SPY", "interval": "1h", "period": "1mo", "short_window": "5", "long_window": "20"},
    {"symbol": "SPY", "interval": "1mo", "period": "max", "short_window": "5", "long_window": "20"},
    {"symbol": "EURUSD=X", "interval": "30m", "period": "7d"},
    {"symbol": "SPY", "period": "1y"},                         # the period only: daily
    {"symbol": "ETH-USD", "interval": "15m"},                  # the interval only: the bot's period
    {"symbol": "ETH-USD", "interval": "1m", "period": "1d", "short_window": "20", "long_window": "50",
     "execution": "close"},
    {"symbol": "QQQ", "interval": "1wk", "period": "2y", "short_window": "4", "long_window": "12"},
    {},                                                        # all the defaults
])
def test_static_matches_api_intraday_mock(frozen_now, monkeypatch, q):
    for name in BOT_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(main, "settings", Settings())          # Settings defaults, like the static site
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=q)
        rc = client.get("/api/backtest/costs", params=q)
    assert r.status_code == 200 and rc.status_code == 200, (r.text, rc.text)
    api, api_costs = r.json(), rc.json()
    mine, mine_costs = static_api.backtest(q, None), static_api.costs(q, None)
    assert mine == api
    assert mine_costs == api_costs
    assert api["data_source"] == "mock" and api_costs["data_source"] == "mock"
    assert api["interval"] == q.get("interval", "1d" if "period" in q else "5m")
    assert api["period"] == q.get("period", "5d")
    assert api["metrics"]["params"]["initial_capital"] == float(q.get("initial_capital", 10_000))
    assert len(api["equity_curve"]) > 20


def test_static_intraday_ignores_the_daily_snapshot(frozen_now):
    daily = generate_mock_ohlcv("SPY", "5y", "1d")
    daily.index.name = "date"
    csv = daily.round(6).to_csv()
    q = {"symbol": "SPY", "short_window": "5", "long_window": "20"}
    # The snapshot is daily: it applies only to interval=1d; otherwise a mock series, declared.
    assert static_api.backtest({**q, "interval": "1d", "period": "1y"}, csv)["data_source"] == "snapshot"
    intraday = static_api.backtest({**q, "interval": "15m", "period": "5d"}, csv)
    assert intraday["data_source"] == "mock" and "T" in intraday["equity_curve"][0]["date"]
    assert static_api.costs({**q, "interval": "1wk", "period": "2y"}, csv)["data_source"] == "mock"
    # Short periods on the daily snapshot: only the last bars remain, too few for the SMA 20.
    with pytest.raises(ValueError, match="Insufficient data"):
        static_api.backtest({**q, "interval": "1d", "period": "5d"}, csv)
    short = static_api.backtest({**q, "interval": "1d", "period": "60d"}, csv)
    first, last = pd.Timestamp(short["metrics"]["data_start"]), pd.Timestamp(short["equity_curve"][-1]["date"])
    assert pd.Timedelta(days=55) <= last - first <= pd.Timedelta(days=60)


# Errors: 422
@pytest.mark.parametrize("q,needle", [
    ({"interval": "2m"}, "Invalid interval"),
    ({"interval": "5M"}, "Invalid interval"),
    ({"interval": ""}, "Invalid interval"),
    ({"interval": " 5m"}, "Invalid interval"),
    ({"interval": "3mo"}, "Invalid interval"),
    ({"period": "3w"}, "Invalid period"),
    ({"period": " 5d"}, "Invalid period"),
    ({"interval": "1m", "period": "1mo"}, "at most 7 days"),
    ({"interval": "1m", "period": "60d"}, "at most 7 days"),
    ({"interval": "5m", "period": "2y"}, "at most 60 days"),
    ({"interval": "15m", "period": "3mo"}, "at most 60 days"),
    ({"interval": "1h", "period": "5y"}, "at most 2 years"),
    ({"interval": "60m", "period": "max"}, "at most 2 years"),
    ({"interval": "1d", "period": "1d"}, "Insufficient data"),
    ({"interval": "1mo", "period": "1mo"}, "Insufficient data"),
])
def test_bad_interval_422(q, needle):
    base = {"symbol": "BTC-USD", "short_window": "20", "long_window": "50", "interval": "5m", "period": "5d", **q}
    with TestClient(main.app) as client:
        for path, fn in (("/api/backtest", static_api.backtest), ("/api/backtest/costs", static_api.costs)):
            r = client.get(path, params=base)
            assert r.status_code == 422, (path, r.status_code, r.text)
            detail = r.json()["detail"]
            assert isinstance(detail, str) and needle in detail, detail
            # The static site rejects the same request with the same message.
            with pytest.raises(ValueError) as exc:
                fn(base, None)
            assert str(exc.value) == detail


@pytest.mark.parametrize("value", ["0", "0.99", "1e-9", "-100", "nan", "inf", "abc", "1e13", ""])
def test_bad_initial_capital_422(value):
    q = {"symbol": "SPY", "interval": "1d", "period": "2y", "initial_capital": value}
    with TestClient(main.app) as client:
        assert client.get("/api/backtest", params=q).status_code == 422
        assert client.get("/api/backtest/costs", params=q).status_code == 422
    with pytest.raises(ValueError, match="initial_capital"):
        static_api.backtest(q, None)
    with pytest.raises(ValueError, match="initial_capital"):
        static_api.costs(q, None)


def test_initial_capital_scales_the_equity_not_the_returns():
    q = {"symbol": "SPY", "interval": "1d", "period": "2y", "short_window": "10", "long_window": "30"}
    with TestClient(main.app) as client:
        a = client.get("/api/backtest", params={**q, "initial_capital": "10000"}).json()
        b = client.get("/api/backtest", params={**q, "initial_capital": "250"}).json()
    assert a["metrics"]["total_return_pct"] == b["metrics"]["total_return_pct"]
    assert b["metrics"]["initial_capital"] == 250 and a["metrics"]["initial_capital"] == 10_000
    assert b["equity_curve"][-1]["equity"] == pytest.approx(a["equity_curve"][-1]["equity"] / 40, abs=0.01)
    assert b["equity_curve"][-1]["benchmark"] == pytest.approx(a["equity_curve"][-1]["benchmark"] / 40, abs=0.01)


def test_too_many_bars_422(monkeypatch):
    n = MAX_BACKTEST_BARS + 1
    big = generate_mock_ohlcv("OLD", "max", "1d").iloc[:1]
    big = pd.concat([big] * n)
    big.index = pd.date_range("1900-01-01", periods=n, freq="D", name="date")
    info = DataInfo(symbol="OLD", interval="1d", requested_source="mock", source="mock", rows=n,
                    last_bar=big.index[-1].isoformat(), fetched_at=0.0)
    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", lambda *a, **k: (big.copy(), info))
    q = {"symbol": "OLD", "interval": "1d", "period": "max", "short_window": "20", "long_window": "50"}
    with TestClient(main.app) as client:
        for path in ("/api/backtest", "/api/backtest/costs"):
            r = client.get(path, params=q)
            assert r.status_code == 422, (path, r.status_code)
            detail = r.json()["detail"]
            assert "Too many bars" in detail and str(n) in detail and str(MAX_BACKTEST_BARS) in detail
            assert "period=max" in detail and "interval=1d" in detail
    # Same limit and same message in the static site, on the published snapshot.
    csv = big.to_csv()
    for fn in (static_api.backtest, static_api.costs):
        with pytest.raises(ValueError) as exc:
            fn(q, csv)
        assert str(exc.value) == detail
    # The limit is included: 20,000 bars pass.
    check_bar_count(MAX_BACKTEST_BARS, "max", "1d")
    with pytest.raises(ValueError, match="Too many bars"):
        check_bar_count(n, "max", "1d")


def test_every_allowed_combination_answers_200_or_422(frozen_now):
    # No combination of interval and period must end in a 500 or a 502.
    def in_range(period, interval):
        try:
            check_backtest_range(period, interval)
            return True
        except ValueError:
            return False

    seen = set()
    with TestClient(main.app, raise_server_exceptions=False) as client:
        for interval in BACKTEST_INTERVALS:
            ok = [p for p in BACKTEST_PERIODS if in_range(p, interval)]
            assert ok, interval
            # All the out-of-limit combinations, plus the shortest and the longest period allowed.
            for period in [p for p in BACKTEST_PERIODS if p not in ok] + [ok[0], ok[-1]]:
                r = client.get("/api/backtest", params={"symbol": "BTC-USD", "interval": interval, "period": period,
                                                        "short_window": 2, "long_window": 3})
                assert r.status_code in (200, 422), (interval, period, r.status_code, r.text[:200])
                if period not in ok:
                    assert r.status_code == 422, (interval, period)
                elif r.status_code == 200:
                    assert 0 < len(r.json()["equity_curve"]) <= MAX_BACKTEST_BARS
                seen.add(r.status_code)
    assert seen == {200, 422}


# ---------------------------------------------------- State for the dashboard
def test_status_params_describe_the_bot_config():
    cfg = replace(Settings(), data_source="mock", symbol="ETH-USD", data_interval="1h", data_period="60d",
                  initial_capital=2_500.0, position_size_pct=40.0, slippage_bps=6.0, fee_bps=9.0,
                  short_window=8, long_window=21)
    params = TradingEngine(cfg, fetcher=MarketDataFetcher(source="mock")).status()["params"]
    assert params == {"short_window": 8, "long_window": 21, "fee_bps": 9.0, "slippage_bps": 6.0,
                      "initial_capital": 2_500.0, "position_size_pct": 40.0, "trade_quantity": 0.0,
                      "sizer": "percent", "risk_pct": 1.0, "atr_mult": 2.0, "atr_window": 14,
                      "interval": "1h", "period": "60d"}
    # The period is what the bot really uses (reduced if too long for the interval).
    clamped = TradingEngine(replace(cfg, data_interval="5m", data_period="2y"),
                            fetcher=MarketDataFetcher(source="mock")).status()
    assert clamped["params"]["period"] == "60d" and clamped["data_period"] == "2y"


def test_status_params_work_as_backtest_query():
    # «Use the bot's configuration»: the params of /api/status, passed as they are, are a valid request.
    with TestClient(main.app) as client:
        status = client.get("/api/status").json()
        q = {"symbol": status["symbol"], **status["params"]}
        assert "position_size_pct" in q
        r = client.get("/api/backtest", params=q)
        assert r.status_code == 200, r.text
        assert r.json()["metrics"] == client.get("/api/backtest").json()["metrics"]
    assert static_api.backtest({k: str(v) for k, v in q.items()}, None)["interval"] == status["params"]["interval"]


@pytest.mark.parametrize("pct, shown", [(150.0, 100.0), (100.0, 100.0), (37.5, 37.5), (-5.0, 0.0), (0.0, 0.0)])
def test_status_position_size_is_the_share_the_bot_really_invests(pct, shown):
    # The bot limits POSITION_SIZE_PCT to [0, 100] (PercentOfCashSizer): /api/status gives that share, not the
    # raw value, so the params passed to /api/backtest do not give 422 (with 150 it used to happen).
    cfg = replace(Settings(), data_source="mock", position_size_pct=pct, trade_quantity=0.0)
    params = TradingEngine(cfg, fetcher=MarketDataFetcher(source="mock")).status()["params"]
    assert params["position_size_pct"] == shown and params["trade_quantity"] == 0.0


@pytest.mark.parametrize("qty, shown", [(0.0, 0.0), (2.5, 2.5), (-3.0, 0.0)])
def test_status_says_whether_the_bot_buys_a_fixed_quantity(qty, shown):
    # trade_quantity > 0: the bot always buys that quantity (FixedQuantitySizer); otherwise 0 = unused,
    # as sizer_from_settings does (NaN and values ≤ 0 do not activate the fixed quantity).
    cfg = replace(Settings(), data_source="mock", position_size_pct=60.0, trade_quantity=qty)
    engine = TradingEngine(cfg, fetcher=MarketDataFetcher(source="mock"))
    params = engine.status()["params"]
    assert params["trade_quantity"] == shown and params["position_size_pct"] == 60.0
    assert (type(engine.sizer).__name__ == "FixedQuantitySizer") == (shown > 0)


@pytest.mark.parametrize("field", ["position_size_pct", "trade_quantity"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_sizing_never_reaches_status(field, value):
    # Settings rejects non-finite share and quantity at startup; the functions of /api/status keep anyway
    # a protection for hand-built configurations (NaN = 0, share limited to [0, 100]).
    with pytest.raises(ValueError, match="finite number"):
        replace(Settings(), data_source="mock", **{field: value})
    from core.engine import _fixed_quantity, _share_pct
    assert _share_pct(value) == (100.0 if value == float("inf") else 0.0)
    assert _fixed_quantity(value) == 0.0


def test_status_params_with_an_oversized_share_still_work_as_backtest_query(monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, position_size_pct=150.0))
    monkeypatch.setattr(main.engine, "cfg", replace(main.engine.cfg, position_size_pct=150.0, trade_quantity=0.0))
    with TestClient(main.app) as client:
        status = client.get("/api/status").json()
        assert status["params"]["position_size_pct"] == 100.0 and status["params"]["trade_quantity"] == 0.0
        q = {"symbol": status["symbol"], **status["params"]}
        r = client.get("/api/backtest", params=q)
        assert r.status_code == 200, r.text
        assert r.json()["metrics"]["params"]["position_size_pct"] == 100.0
        assert client.get("/api/backtest/costs", params=q).status_code == 200
    # The site without a server also accepts the state's params as they are (trade_quantity included).
    assert static_api.backtest({k: str(v) for k, v in q.items()}, None)["metrics"]["params"]["position_size_pct"] == 100.0


# ------------------------------------------------- Position size
def test_backtest_defaults_to_bot_position_size(monkeypatch):
    # Without position_size_pct the backtest invests the bot's share (POSITION_SIZE_PCT), limited to [0, 100].
    q = {"symbol": "SPY", "period": "2y", "interval": "1d", "short_window": 10, "long_window": 30}
    with TestClient(main.app) as client:
        whole = client.get("/api/backtest", params=q).json()
        assert whole["metrics"]["params"]["position_size_pct"] == 100.0
        monkeypatch.setattr(main, "settings", replace(main.settings, position_size_pct=40.0))
        bot = client.get("/api/backtest", params=q).json()
        assert bot["metrics"]["params"]["position_size_pct"] == 40.0
        assert bot["metrics"] == client.get("/api/backtest", params={**q, "position_size_pct": 40}).json()["metrics"]
        assert bot["metrics"]["total_return_pct"] != whole["metrics"]["total_return_pct"]
        assert bot["metrics"]["buy_and_hold_return_pct"] == whole["metrics"]["buy_and_hold_return_pct"]
        assert bot["round_trips"][0]["quantity"] == pytest.approx(whole["round_trips"][0]["quantity"] * 0.4, rel=1e-5)
        # The explicit request wins over the bot's configuration.
        assert client.get("/api/backtest", params={**q, "position_size_pct": 100}).json()["metrics"] == whole["metrics"]
        costs = client.get("/api/backtest/costs", params=q).json()
        assert costs["rows"] == client.get("/api/backtest/costs", params={**q, "position_size_pct": 40}).json()["rows"]
        # Above 100% the bot invests everything (same limit as `_buy_quantity`).
        monkeypatch.setattr(main, "settings", replace(main.settings, position_size_pct=250.0))
        assert client.get("/api/backtest", params=q).json()["metrics"] == whole["metrics"]
        # A bot that does not invest (0 or less) has no default backtest: the share must be given.
        for none in (0.0, -5.0):
            monkeypatch.setattr(main, "settings", replace(main.settings, position_size_pct=none))
            for path in ("/api/backtest", "/api/backtest/costs"):
                r = client.get(path, params=q)
                assert r.status_code == 422 and r.json()["detail"] == "the bot does not invest: set position_size_pct"
                assert client.get(path, params={**q, "position_size_pct": 25}).status_code == 200


@pytest.mark.parametrize("bad", ["0", "-1", "100.01", "101", "nan", "inf", "abc", ""])
def test_position_size_out_of_range_is_rejected(bad):
    q = {"symbol": "SPY", "period": "2y", "interval": "1d", "short_window": 10, "long_window": 30,
         "position_size_pct": bad}
    with TestClient(main.app) as client:
        for path, fn in (("/api/backtest", static_api.backtest), ("/api/backtest/costs", static_api.costs)):
            assert client.get(path, params=q).status_code == 422, bad
            with pytest.raises(ValueError):
                fn({k: str(v) for k, v in q.items()}, None)


# -------------------------------------------------------------- Fetcher cache
def test_fetcher_cache_is_bounded_and_drops_expired_entries(monkeypatch):
    clock = {"t": 1_000.0}
    monkeypatch.setattr(df_mod.time, "monotonic", lambda: clock["t"])
    f = MarketDataFetcher(source="mock", cache_ttl_seconds=100, max_cache_entries=4)
    for i in range(10):
        clock["t"] += 1
        f.get_ohlcv(f"SYM{i}", "1mo", "1d")
        assert len(f._cache) <= 4
    # The most recent stay; the stalest left to make room.
    assert {k[0] for k in f._cache} == {"SYM6", "SYM7", "SYM8", "SYM9"}
    f.get_ohlcv("SYM9", "1mo", "1d")                           # already in cache: no extra entry
    assert len(f._cache) == 4
    # All expired: at the next insertion they disappear, even if the cap is not reached.
    clock["t"] += 1_000
    f.get_ohlcv("NEW", "1mo", "1d")
    assert {k[0] for k in f._cache} == {"NEW"}
    assert MarketDataFetcher(source="mock").max_cache_entries == df_mod.MAX_CACHE_ENTRIES <= 64


def test_backtest_requests_cannot_grow_the_cache_without_limit():
    main.engine.fetcher.clear_cache()
    with TestClient(main.app) as client:
        for i in range(df_mod.MAX_CACHE_ENTRIES + 15):
            assert client.get("/api/backtest", params={"symbol": f"S{i}", "period": "1y"}).status_code == 200
    assert len(main.engine.fetcher._cache) <= df_mod.MAX_CACHE_ENTRIES
    main.engine.fetcher.clear_cache()


# ------------------------------------------------------------- Symbol with spaces
@pytest.mark.parametrize("symbol,status", [
    (" SPY ", 200), ("SPY", 200), (" ", 422), ("   ", 422), ("", 422),
    ("X" * 20, 200), ("X" * 21, 422), (" " + "X" * 19, 200), (" " + "X" * 20, 422),
])
def test_symbol_spaces_are_handled_the_same_way(symbol, status):
    # API and site without a server: same allowed length (from 1 to 20 characters, spaces included),
    # spaces at the edges removed, a symbol of only spaces rejected; the response reports the cleaned symbol.
    q = {"symbol": symbol, "period": "1y", "short_window": "5", "long_window": "20"}
    with TestClient(main.app) as client:
        for path, fn in (("/api/backtest", static_api.backtest), ("/api/backtest/costs", static_api.costs)):
            r = client.get(path, params=q)
            assert r.status_code == status, r.text
            if status == 200:
                assert r.json()["symbol"] == symbol.strip().upper()
                assert fn(q, None) == r.json()
            else:
                with pytest.raises(ValueError):
                    fn(q, None)


# ------------------------------------------- Backtest assumptions and data fingerprint
ASSUMPTION_KEYS = {"data_source", "data_warning", "period_start", "period_end", "data_start", "warmup_bars", "bars",
                   "execution", "fee_bps", "slippage_bps", "sizing", "stops", "annualization", "initial_capital",
                   "engine", "dataset_sha256", "dataset_rows", "candle_quality", "approvals"}


def _hand_ohlcv(unit: str = "ns") -> pd.DataFrame:
    """Five bars written by hand: the fingerprint does not depend on the mock generator or on the pandas version."""
    idx = pd.DatetimeIndex(["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08"]).as_unit(unit)
    return pd.DataFrame({"open": [10.0, 10.5, 11.0, 10.75, 11.25], "high": [11.0, 11.0, 11.5, 11.0, 12.0],
                         "low": [9.5, 10.0, 10.5, 10.25, 11.0], "close": [10.5, 10.75, 11.25, 10.5, 11.75],
                         "volume": [1000, 1200, 900, 1100, 1500]}, index=idx)


def test_backtest_answer_lists_its_assumptions():
    q = {"symbol": "SPY", "period": "2y", "short_window": "10", "long_window": "30", "fee_bps": "7",
         "slippage_bps": "3", "position_size_pct": "40", "stop_loss_pct": "5"}
    with TestClient(main.app) as client:
        body = client.get("/api/backtest", params=q).json()
    a, m = body["assumptions"], body["metrics"]
    assert set(a) == ASSUMPTION_KEYS
    # Mock data (the tests do not use the network): the warning is on.
    assert a["data_source"] == "mock" and a["data_warning"] is True
    assert (a["period_start"], a["period_end"], a["data_start"]) == (m["start"], m["end"], m["data_start"])
    assert a["warmup_bars"] == m["warmup_bars"] == 29 and a["bars"] == m["bars"]
    assert a["dataset_rows"] == m["bars"] + m["warmup_bars"]
    assert a["execution"]["mode"] == "next_open" and "next bar's open" in a["execution"]["rule"]
    assert (a["fee_bps"], a["slippage_bps"], a["initial_capital"]) == (7.0, 3.0, 10_000.0)
    assert a["sizing"] == {"sizer": "percent", "position_size_pct": 40.0, "trade_quantity_modeled": False}
    assert a["stops"] == {"stop_loss_pct": 5.0, "take_profit_pct": None, "trailing_pct": None}
    assert a["annualization"] == {"bars_per_year": 252, "method": "market"}
    assert a["engine"] == "vectorized"
    assert len(a["dataset_sha256"]) == 64 and int(a["dataset_sha256"], 16) >= 0


def test_assumptions_say_how_the_year_was_measured(frozen_now):
    # Intraday mock series of a stock: the factor is not the exchange one, it is measured from the dates.
    q = {"symbol": "SPY", "interval": "5m", "period": "5d", "short_window": "10", "long_window": "30"}
    with TestClient(main.app) as client:
        body = client.get("/api/backtest", params=q).json()
    bpy = body["metrics"]["bars_per_year"]
    assert body["assumptions"]["annualization"] == {"bars_per_year": bpy, "method": "measured"}
    q["execution"] = "close"
    rule = static_api.backtest(q, None)["assumptions"]["execution"]
    assert rule["mode"] == "close" and "only useful for comparison" in rule["rule"]


@pytest.mark.parametrize("source,warning", [("mock", True), ("yahoo", False), ("snapshot", False)])
def test_data_warning_follows_the_source(source, warning):
    from strategy.quant_model import MovingAverageCrossover, StrategyParams
    from web.report import backtest_assumptions

    data = generate_mock_ohlcv("SPY", "1y", "1d")
    result = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20)).backtest(data, bars_per_year=252)
    a = backtest_assumptions(result, {"data_source": source}, 252, data)
    assert a["data_source"] == source and a["data_warning"] is warning


def test_yahoo_fallback_to_mock_is_flagged(monkeypatch):
    # Yahoo does not answer and the fetcher falls back to the mock series: the response says so with the warning.
    real = main.engine.fetcher.get_ohlcv_with_info

    def fallback(symbol, period, interval):
        data, info = real(symbol, period, interval)
        return data, replace(info, requested_source="yahoo", source="mock")

    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", fallback)
    with TestClient(main.app) as client:
        a = client.get("/api/backtest", params={"symbol": "SPY", "period": "1y"}).json()["assumptions"]
    assert a["data_source"] == "mock" and a["data_warning"] is True


def test_dataset_fingerprint_is_canonical():
    from web.report import dataset_sha256

    data = _hand_ohlcv()
    # Fixed value: the same with pandas 2 and 3 (and in Pyodide), whatever the index's unit.
    assert dataset_sha256(data) == GOLDEN_SHA256
    for unit in ("us", "ms", "s"):
        assert dataset_sha256(_hand_ohlcv(unit)) == GOLDEN_SHA256, unit
    # Integer or float volume, columns in another order, extra columns, -0.0: same fingerprint.
    same = data.astype({"volume": "float64"})[["close", "volume", "open", "low", "high"]].assign(extra=1)
    assert dataset_sha256(same) == GOLDEN_SHA256
    # After a round in CSV (like the static site's snapshot) the data are the same, and so is the fingerprint.
    import io
    back = pd.read_csv(io.StringIO(data.to_csv()), index_col=0, parse_dates=True)
    assert dataset_sha256(back) == GOLDEN_SHA256
    # A different price, one bar fewer or a different date change the fingerprint.
    changed = data.copy()
    changed.iloc[2, 3] = 11.26
    shifted = data.copy()
    shifted.index = shifted.index + pd.Timedelta(hours=1)
    assert len({dataset_sha256(x) for x in (data, changed, data.iloc[:-1], shifted)}) == 4
    # Time zone: the UTC instant counts; an index without a time zone counts as UTC.
    utc = data.tz_localize("UTC")
    assert dataset_sha256(utc) == dataset_sha256(utc.tz_convert("Europe/Rome")) == GOLDEN_SHA256
    assert dataset_sha256(data.tz_localize("Europe/Rome")) != GOLDEN_SHA256
    # NaN with another bit content and -0.0: same fingerprint as the canonical NaN and 0.
    import numpy as np
    a, b = data.copy(), data.copy()
    other_nan = np.frombuffer(np.array([0x7FF8000000000001], dtype="<u8").tobytes(), dtype="<f8")[0]
    a.iloc[0, 4], b.iloc[0, 4] = np.nan, other_nan
    assert dataset_sha256(a) == dataset_sha256(b)
    a.iloc[1, 4], b.iloc[1, 4] = 0.0, -0.0
    assert dataset_sha256(a) == dataset_sha256(b)


GOLDEN_SHA256 = "f42741c8714810ccf7d6fab085c7c0b4d14962abe7dde40203be9c44483fdda5"


def test_same_dataset_gives_the_same_fingerprint_and_the_same_result():
    q = {"symbol": "SPY", "period": "2y", "short_window": "10", "long_window": "30"}
    with TestClient(main.app) as client:
        first = client.get("/api/backtest", params=q).json()
        main.engine.fetcher.clear_cache()
        again = client.get("/api/backtest", params=q).json()
        other = client.get("/api/backtest", params={**q, "symbol": "QQQ"}).json()
    assert first == again
    assert other["assumptions"]["dataset_sha256"] != first["assumptions"]["dataset_sha256"]


# ------------------------------------------------- Buy & Hold metrics
BENCH_KEYS = {"total_return_pct", "cagr_pct", "annual_volatility_pct", "sharpe_ratio", "max_drawdown_pct"}


def test_backtest_answer_has_the_buy_and_hold_metrics():
    with TestClient(main.app) as client:
        body = client.get("/api/backtest", params={"symbol": "SPY", "period": "2y"}).json()
    b, m = body["benchmark_metrics"], body["metrics"]
    assert set(b) == BENCH_KEYS
    assert b["total_return_pct"] == m["buy_and_hold_return_pct"]
    # Recomputation by hand from the response's Buy & Hold curve (same rounding to 2 decimals).
    bench = pd.Series([p["benchmark"] for p in body["equity_curve"]])
    assert b["max_drawdown_pct"] == pytest.approx((bench / bench.cummax() - 1).min() * 100, abs=0.02)
    assert b["max_drawdown_pct"] < 0 and b["annual_volatility_pct"] > 0


def test_always_invested_strategy_equals_buy_and_hold():
    # Signal always 1 and no warm-up: the strategy buys on bar 1 like Buy & Hold,
    # with the same commission, and never sells. The metrics must coincide.
    from strategy.quant_model import StrategyParams
    from tests.conftest import FixedSignal
    from web.report import benchmark_metrics

    data = generate_mock_ohlcv("SPY", "2y", "1d").assign(sig=1)
    result = FixedSignal(StrategyParams(fee_bps=5, slippage_bps=2)).backtest(data, bars_per_year=252)
    b, m = benchmark_metrics(result), result.metrics
    assert {k: m[k] for k in BENCH_KEYS} == b


def test_strategy_in_cash_has_a_smaller_drawdown_than_buy_and_hold():
    from strategy.quant_model import StrategyParams
    from tests.conftest import FixedSignal
    from web.report import benchmark_metrics

    data = generate_mock_ohlcv("SPY", "2y", "1d").assign(sig=0)
    result = FixedSignal(StrategyParams()).backtest(data, bars_per_year=252)
    b = benchmark_metrics(result)
    assert result.metrics["max_drawdown_pct"] == 0.0 > b["max_drawdown_pct"]
    assert result.metrics["annual_volatility_pct"] == 0.0 < b["annual_volatility_pct"]


# ------------------------------------------- Event-driven engine in /api/backtest
EVENT_Q = {"symbol": "SPY", "period": "2y", "short_window": "10", "long_window": "30"}


def test_backtest_with_the_event_engine_uses_the_paper_broker_orders():
    with TestClient(main.app) as client:
        vec = client.get("/api/backtest", params=EVENT_Q).json()
        ev = client.get("/api/backtest", params={**EVENT_Q, "engine": "events", "trade_quantity": "0"}).json()
    assert vec["assumptions"]["engine"] == "vectorized" and ev["assumptions"]["engine"] == "events"
    assert ev["metrics"]["engine"] == "events" and ev["metrics"]["strict"] is False
    # Same keys as the vectorized response, plus rejected and skipped orders; no order_id (random uuids).
    assert set(vec) | {"rejected", "skipped", "rejected_total", "skipped_total"} == set(ev)
    assert ev["trades"] and set(ev["trades"][0]) == {"date", "side", "price", "quantity", "fee", "reason"}
    assert all("order_id" not in r for r in ev["trades"] + ev["rejected"])
    assert set(ev["round_trips"][0]) == set(vec["round_trips"][0])
    # Cash share (trade_quantity 0): same orders as the vectorized one, on the same dates.
    assert [(t["date"], t["side"]) for t in ev["trades"]] == [(t["date"], t["side"]) for t in vec["trades"]]
    assert ev["assumptions"]["sizing"] == {"sizer": "percent", "position_size_pct": 100.0, "trade_quantity": 0.0,
                                           "trade_quantity_modeled": True}
    assert vec["assumptions"]["sizing"] == {"sizer": "percent", "position_size_pct": 100.0,
                                            "trade_quantity_modeled": False}
    assert len(ev["equity_curve"]) == len(vec["equity_curve"]) and ev["benchmark_metrics"].keys() == vec["benchmark_metrics"].keys()
    # Indicator warm-up: same ratio in the two engines, on the same data.
    assert ev["warmup"] == vec["warmup"] and vec["warmup"]["ready_bar"] == 29
    assert set(vec["warmup"]["indicators"]) == {"sma_short", "sma_long"}


def test_event_engine_with_a_fixed_quantity():
    with TestClient(main.app) as client:
        ev = client.get("/api/backtest", params={**EVENT_Q, "engine": "events", "trade_quantity": "3"}).json()
    assert {t["quantity"] for t in ev["trades"]} == {3.0}
    assert ev["metrics"]["sizing"] == "fixed" and ev["metrics"]["trade_quantity"] == 3.0
    assert ev["assumptions"]["sizing"] == {"sizer": "fixed", "position_size_pct": None, "trade_quantity": 3.0,
                                           "trade_quantity_modeled": True}


@pytest.mark.parametrize("q", [
    {"engine": "vectorized", "trade_quantity": "2"},       # fixed quantity: the vectorized one does not model it
    {"engine": "vectorised"}, {"engine": "AUTO"},
    {"engine": "events", "trade_quantity": "-1"},
    {"engine": "events", "trade_quantity": "nan"},
    {"engine": "events", "trade_quantity": "inf"},
    {"engine": "events", "trade_quantity": "x"},
    {"engine": "Events"}, {"engine": " events"}, {"engine": ""},
])
def test_api_and_static_reject_the_same_engine_requests(q):
    params = {**EVENT_Q, **q}
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=params)
    assert r.status_code == 422, r.text
    with pytest.raises(ValueError):
        static_api.backtest(params, None)


def test_engine_and_quantity_do_not_change_the_costs_table():
    # Cost sensitivity: always with the vectorized engine, even if the request carries engine and quantity.
    with TestClient(main.app) as client:
        plain = client.get("/api/backtest/costs", params=EVENT_Q).json()
        with_engine = client.get("/api/backtest/costs", params={**EVENT_Q, "engine": "events", "trade_quantity": "2"}).json()
    assert plain == with_engine


def test_event_engine_default_quantity_is_the_bot_one_only_for_the_bot_market(monkeypatch):
    # The bot's TRADE_QUANTITY holds for its symbol and its candles: 2 BTC are not 2 SPY shares.
    monkeypatch.setattr(main, "settings", replace(main.settings, symbol="SPY", data_interval="1d", trade_quantity=2.0))
    with TestClient(main.app) as client:
        ev = client.get("/api/backtest", params={**EVENT_Q, "engine": "events"}).json()
        other = client.get("/api/backtest", params={**EVENT_Q, "symbol": "QQQ", "engine": "events"}).json()
        weekly = client.get("/api/backtest", params={**EVENT_Q, "interval": "1wk", "engine": "events"}).json()
        vec = client.get("/api/backtest", params=EVENT_Q)
    assert {t["quantity"] for t in ev["trades"]} == {2.0} and ev["metrics"]["sizing"] == "fixed"
    assert other["metrics"]["sizing"] == weekly["metrics"]["sizing"] == "percent"
    assert other["metrics"]["trade_quantity"] == weekly["metrics"]["trade_quantity"] == 0.0
    # Without engine or trade_quantity: everything as before, vectorized, the bot's quantity does not enter.
    assert vec.status_code == 200 and vec.json()["assumptions"]["engine"] == "vectorized"
    assert vec.json()["assumptions"]["sizing"]["trade_quantity_modeled"] is False


@pytest.mark.parametrize("q, engine", [({}, "vectorized"), ({"trade_quantity": "0"}, "vectorized"),
                                       ({"trade_quantity": "2"}, "events"), ({"engine": "auto", "trade_quantity": "2"}, "events"),
                                       ({"engine": "auto"}, "vectorized"), ({"engine": "events"}, "events")])
def test_auto_engine_uses_events_when_a_fixed_quantity_is_asked(q, engine):
    params = {**EVENT_Q, **q}
    with TestClient(main.app) as client:
        api = client.get("/api/backtest", params=params).json()
    mine = static_api.backtest(params, None)
    assert api["assumptions"]["engine"] == mine["assumptions"]["engine"] == engine
    assert mine == api


def test_status_params_with_a_fixed_quantity_are_a_valid_backtest_query():
    # A bot with TRADE_QUANTITY: the params of /api/status, passed as they are, are again a valid
    # request (auto engine → events); before the auto engine they gave 422.
    with TestClient(main.app) as client:
        status = client.get("/api/status").json()
        # As a bot with TRADE_QUANTITY=0.5 would say it: quantity and sizing (sizer) together.
        q = {"symbol": status["symbol"], **status["params"], "trade_quantity": 0.5, "sizer": "fixed"}
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 200, r.text
    assert r.json()["assumptions"]["engine"] == "events" and r.json()["metrics"]["trade_quantity"] == 0.5


# ------------------------------------------------- Event-driven backtest: no noise in the bot's logs
def test_event_backtest_does_not_fill_the_bot_log():
    import uuid

    from execution.broker import PaperBroker
    from utils.logger import get_logger, memory_handler

    def after(mark):
        logs = [r["message"] for r in memory_handler.get_logs(limit=500)]
        assert mark in logs, "the sentinel row left the log"
        return logs[logs.index(mark) + 1:]

    mark = f"sentinel {uuid.uuid4()}"
    get_logger("quant.test").warning(mark)
    with TestClient(main.app) as client:
        # Huge quantity: every BUY is rejected (WARNING) or skipped; share: orders executed (INFO).
        huge = client.get("/api/backtest", params={**EVENT_Q, "engine": "events", "trade_quantity": "1000000"}).json()
        share = client.get("/api/backtest", params={**EVENT_Q, "engine": "events"}).json()
    assert huge["metrics"]["rejected_orders"] > 0 and share["trades"]
    assert not [m for m in after(mark) if "[PAPER]" in m], "the event backtest does not write to the bot's log"
    # The bot's broker, in the same process, keeps writing (executed and rejected).
    broker = PaperBroker(initial_cash=1000)
    broker.place_order("SPY", "BUY", 1, 10.0)
    broker.place_order("SPY", "BUY", 1000, 10.0)
    paper = [m for m in after(mark) if "[PAPER]" in m]
    assert len(paper) == 2 and "rejected" in paper[1], paper


def test_event_backtest_orders_carry_the_real_symbol_and_long_lists_are_cut():
    params = {**EVENT_Q, "engine": "events", "trade_quantity": "1000000"}
    with TestClient(main.app) as client:
        api = client.get("/api/backtest", params=params).json()
    reasons = {r["reason"] for r in api["skipped"]}
    assert any("SPY" in r for r in reasons) and not any("ASSET" in r for r in reasons), reasons
    # Only the first 50 skipped and rejected orders, with the total (the page uses the count).
    total = api["metrics"]["skipped_buys"] + api["metrics"]["skipped_sells"]
    assert api["skipped_total"] == total > 50 and len(api["skipped"]) == 50
    assert api["rejected_total"] == api["metrics"]["rejected_orders"] == len(api["rejected"]) >= 1
    assert static_api.backtest(params, None) == api


def test_big_answers_are_compressed():
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=EVENT_Q, headers={"Accept-Encoding": "gzip"})
        small = client.get("/health", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers.get("content-encoding") == "gzip"
    assert "content-encoding" not in small.headers, "below 1024 bytes no compression"


def test_static_default_quantity_matches_settings(monkeypatch):
    for name in ("TRADE_QUANTITY", "SIZER", "SIZER_RISK_PCT", "SIZER_ATR_MULT", "SIZER_ATR_WINDOW"):
        monkeypatch.delenv(name, raising=False)
    cfg = Settings()
    assert static_api.DEFAULT_TRADE_QUANTITY == cfg.trade_quantity == 0.0
    # Sizing: same defaults as Settings without variables.
    assert static_api.DEFAULT_SIZER == cfg.sizer == "auto"
    assert static_api.DEFAULT_RISK_PCT == cfg.sizer_risk_pct == 1.0
    assert static_api.DEFAULT_ATR_MULT == cfg.sizer_atr_mult == 2.0
    assert static_api.DEFAULT_ATR_WINDOW == cfg.sizer_atr_window == 14


# ------------------------------------------------------ Bars for the price chart
@pytest.mark.parametrize("engine", ["vectorized", "events"])
def test_backtest_answer_has_the_bars_for_the_price_chart(engine):
    with TestClient(main.app) as client:
        body = client.get("/api/backtest", params={**EVENT_Q, "engine": engine}).json()
    bars, curve = body["bars"], body["equity_curve"]
    # One bar per curve point, from the first evaluated bar, with OHLC and the two averages.
    assert [b["date"] for b in bars] == [p["date"] for p in curve]
    assert set(bars[0]) == {"date", "open", "high", "low", "close", "sma_short", "sma_long"}
    data = generate_mock_ohlcv("SPY", "2y", "1d").iloc[-len(bars):]
    assert [b["close"] for b in bars] == pytest.approx(data["close"].tolist(), rel=1e-7)
    assert all(b["low"] <= min(b["open"], b["close"]) and b["high"] >= max(b["open"], b["close"]) for b in bars)
    assert all(b["sma_short"] is not None and b["sma_long"] is not None for b in bars)
    sma10 = generate_mock_ohlcv("SPY", "2y", "1d")["close"].rolling(10).mean().iloc[-len(bars):]
    assert [b["sma_short"] for b in bars] == pytest.approx(sma10.tolist(), rel=1e-7)



# ------------------------------------------- Stops with the event-driven engine
@pytest.mark.parametrize("stops", [{"stop_loss_pct": "5"}, {"take_profit_pct": "8"}, {"trailing_pct": "4"},
                                   {"stop_loss_pct": "3", "take_profit_pct": "6", "trailing_pct": "5"},
                                   {"stop_loss_pct": "2", "execution": "close"},
                                   {"stop_loss_pct": "2", "trade_quantity": "3"}])
def test_event_engine_with_stops_matches_api_and_static(stops):
    params = {**EVENT_Q, "engine": "events", **stops}
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=params)
    assert r.status_code == 200, r.text
    api = r.json()
    assert static_api.backtest(params, None) == api
    m, a = api["metrics"], api["assumptions"]
    assert a["engine"] == "events" and "exit_reasons" in m
    asked = {k: float(v) for k, v in stops.items() if k.endswith("_pct")}
    assert {k: v for k, v in a["stops"].items() if v is not None} == asked
    assert sum(m["exit_reasons"].values()) == sum(t["status"] == "closed" for t in api["round_trips"])
    assert {t["exit_reason"] for t in api["round_trips"] if t["status"] == "closed"} <= set(m["exit_reasons"])


def test_risk_stop_reason_is_the_same_in_pipeline_and_strategy():
    from core.pipeline import RISK_STOP_REASON as pipeline_reason
    from strategy.quant_model import EVENT_EXIT_REASONS, RISK_STOP_REASON as strategy_reason

    assert pipeline_reason == strategy_reason == "risk_stop_loss" and strategy_reason in EVENT_EXIT_REASONS


# ------------------------------------------- Cost breakdown
COST_KEYS = {"method", "initial_capital", "fee_bps", "slippage_bps", "gross_pnl", "fees", "slippage", "net_pnl",
             "gross_return_pct", "fees_pct", "slippage_pct", "net_return_pct"}


def _adds_up(cb: dict) -> None:
    """gross − commissions − slippage = net, in currency and in %, with relative tolerance 1e-9."""
    import math

    for gross, fees, slip, net in (("gross_pnl", "fees", "slippage", "net_pnl"),
                                   ("gross_return_pct", "fees_pct", "slippage_pct", "net_return_pct")):
        scale = max(abs(cb[gross]), abs(cb[fees]), abs(cb[slip]), abs(cb[net]))
        assert math.isclose(cb[gross] - cb[fees] - cb[slip], cb[net], rel_tol=1e-9, abs_tol=1e-9 * scale), cb
    assert math.isclose(cb["net_pnl"], cb["initial_capital"] * cb["net_return_pct"] / 100, rel_tol=1e-9, abs_tol=1e-9)


@pytest.mark.parametrize("engine", ["vectorized", "events"])
@pytest.mark.parametrize("extra", [{}, {"stop_loss_pct": "3", "trailing_pct": "5"}, {"execution": "close"},
                                   {"position_size_pct": "40"}])
def test_costs_breakdown_adds_up(engine, extra):
    q = {**EVENT_Q, "fee_bps": "7", "slippage_bps": "3", "engine": engine, "costs_breakdown": "true", **extra}
    with TestClient(main.app) as client:
        body = client.get("/api/backtest", params=q).json()
    cb, m = body["costs_breakdown"], body["metrics"]
    assert set(cb) == COST_KEYS
    _adds_up(cb)
    assert (cb["fee_bps"], cb["slippage_bps"], cb["initial_capital"]) == (7.0, 3.0, 10_000.0)
    # The net is the backtest's result: final equity − capital.
    assert cb["net_pnl"] == pytest.approx(m["final_equity"] - m["initial_capital"], abs=0.006)
    assert cb["net_return_pct"] == pytest.approx(m["total_return_pct"], abs=0.006)
    # The gross is the same backtest without costs.
    gross = client_get_backtest({**q, "fee_bps": "0", "slippage_bps": "0"})
    assert cb["gross_pnl"] == pytest.approx(gross["metrics"]["final_equity"] - 10_000.0, abs=0.006)
    assert gross["costs_breakdown"]["fees"] == gross["costs_breakdown"]["slippage"] == 0.0
    if not extra.get("stop_loss_pct"):   # without stops the positions do not change: the costs only subtract
        assert cb["fees"] > 0 and cb["slippage"] > 0 and cb["gross_pnl"] > cb["net_pnl"]
    assert static_api.backtest(q, None) == body


def client_get_backtest(q: dict) -> dict:
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 200, r.text
    return r.json()


def test_costs_breakdown_without_slippage_puts_everything_in_the_fees():
    cb = client_get_backtest({**EVENT_Q, "fee_bps": "10", "slippage_bps": "0", "costs_breakdown": "1"})["costs_breakdown"]
    _adds_up(cb)
    assert cb["slippage"] == cb["slippage_pct"] == 0.0 and cb["fees"] > 0


def test_costs_breakdown_is_sequential_and_pure():
    # Pure function (also in the browser): same response as report.costs_breakdown called by hand.
    from strategy.quant_model import MovingAverageCrossover, StrategyParams
    from web.report import costs_breakdown

    data = generate_mock_ohlcv("SPY", "2y", "1d")
    strat = MovingAverageCrossover(StrategyParams(short_window=10, long_window=30, fee_bps=5, slippage_bps=4))
    net = strat.backtest(data, bars_per_year=252)
    cb = costs_breakdown(strat, data, 252, net)
    _adds_up(cb)
    only_fees = MovingAverageCrossover(StrategyParams(short_window=10, long_window=30, fee_bps=5, slippage_bps=0))
    fee_eq = only_fees.backtest(data, bars_per_year=252).equity_curve.iloc[-1]
    assert cb["slippage"] == pytest.approx(fee_eq - net.equity_curve.iloc[-1], rel=1e-12)
    assert "fees" in cb["method"] and "slippage" in cb["method"]


# ------------------------------------------- Monthly returns
def _compound(values) -> float:
    out = 1.0
    for v in values:
        out *= 1 + v / 100
    return out - 1


@pytest.mark.parametrize("engine", ["vectorized", "events"])
@pytest.mark.parametrize("extra", [{}, {"stop_loss_pct": "3"}, {"position_size_pct": "40", "slippage_bps": "5"}])
def test_monthly_returns_compound_to_the_total_return(engine, extra):
    import math

    q = {**EVENT_Q, "engine": engine, **extra}
    body = client_get_backtest(q)
    months, m = body["monthly_returns"], body["metrics"]
    assert months and set(months[0]) == {"month", "return_pct", "benchmark_pct"}
    # Consecutive months, from the month of the first evaluated bar to that of the last.
    assert months[0]["month"] == m["start"][:7] and months[-1]["month"] == m["end"][:7]
    stamps = pd.PeriodIndex([x["month"] for x in months], freq="M")
    assert list(stamps) == list(pd.period_range(stamps[0], stamps[-1], freq="M"))
    # ∏(1 + m) − 1 = total return (the unrounded net of the cost breakdown).
    total = client_get_backtest({**q, "costs_breakdown": "true"})["costs_breakdown"]["net_return_pct"] / 100
    assert math.isclose(_compound(x["return_pct"] for x in months), total, rel_tol=1e-9, abs_tol=1e-12)
    assert _compound(x["benchmark_pct"] for x in months) * 100 == pytest.approx(body["benchmark_metrics"]["total_return_pct"], abs=0.006)
    assert static_api.backtest(q, None) == body


def test_monthly_returns_by_hand():
    from web.report import monthly_returns

    idx = pd.DatetimeIndex(["2025-01-30", "2025-01-31", "2025-02-03", "2025-02-28", "2025-04-01"])
    eq = pd.Series([10_100.0, 10_200.0, 9_000.0, 10_710.0, 10_710.0], index=idx)
    bench = pd.Series([10_000.0, 10_500.0, 10_500.0, 10_500.0, 11_550.0], index=idx)
    rows = monthly_returns(eq, 10_000.0, bench)
    assert [r["month"] for r in rows] == ["2025-01", "2025-02", "2025-04"]   # March without bars: no row
    assert [r["return_pct"] for r in rows] == pytest.approx([2.0, 5.0, 0.0], rel=1e-12)
    assert [r["benchmark_pct"] for r in rows] == pytest.approx([5.0, 0.0, 10.0], rel=1e-12)
    # Time zones (intraday): the month is that of the index's date, as it arrives.
    utc = monthly_returns(pd.Series([10_000.0, 11_000.0], index=pd.DatetimeIndex(
        ["2025-03-31 23:55", "2025-04-01 00:00"], tz="UTC")), 10_000.0)
    assert [r["month"] for r in utc] == ["2025-03", "2025-04"] and utc[1]["benchmark_pct"] is None
    # Non-temporal index (hand-built series) or empty: no months; equity at zero: the month after is None.
    assert monthly_returns(pd.Series([1.0, 2.0]), 1.0) == [] and monthly_returns(eq.iloc[:0], 1.0) == []
    gone = monthly_returns(pd.Series([0.0, 5.0], index=pd.DatetimeIndex(["2025-01-31", "2025-02-28"])), 10.0)
    assert gone[0]["return_pct"] == -100.0 and gone[1]["return_pct"] is None


# ------------------------------------- Candle quality in the assumptions
def test_assumptions_carry_the_candle_quality_of_the_data_used():
    from utils.candle_checks import validate_ohlcv

    body = client_get_backtest({**EVENT_Q})
    q, a = body["assumptions"]["candle_quality"], body["assumptions"]
    data = generate_mock_ohlcv("SPY", "2y", "1d")
    assert q == validate_ohlcv(data, "1d", "stocks", symbol="SPY") and q["bars"] == a["dataset_rows"]
    assert q["calendar"] == {"name": "XNYS", "label": "NYSE/Nasdaq", "holidays_through": 2027}
    assert q["ok"] is True and q["errors"] == [] and q["market"] == "stocks" and q["interval"] == "1d"
    btc = client_get_backtest({**EVENT_Q, "symbol": "BTC-USD", "engine": "events"})["assumptions"]["candle_quality"]
    assert btc["market"] == "crypto"
    assert static_api.backtest({**EVENT_Q, "symbol": "BTC-USD", "engine": "events"}, None)["assumptions"]["candle_quality"] == btc


@pytest.mark.parametrize("symbol,name", [("SPY", "XNYS"), ("7203.T", "XTKS"), ("0700.HK", "XHKG"),
                                         ("EURUSD=X", "FX"), ("ENI.MI", None)])
def test_candle_quality_calendar_is_the_same_in_the_api_and_the_static_site(symbol, name):
    """The exchange calendar of the symbol, the same between API and site without a server (mock data)."""
    q = {**EVENT_Q, "symbol": symbol}
    api = client_get_backtest(q)["assumptions"]["candle_quality"]
    assert api["calendar"]["name"] == name and api["ok"] is True
    assert static_api.backtest(q, None)["assumptions"]["candle_quality"] == api


def test_candle_quality_reports_bad_candles_and_survives_without_the_module(monkeypatch):
    import sys

    from web.report import candle_quality

    data = _hand_ohlcv()
    data.iloc[2, data.columns.get_loc("high")] = 1.0                       # high < low
    q = candle_quality(data, "1d", "SPY")
    assert q["ok"] is False and q["high_below_low"] == 1 and q["errors"]
    # Without an interval, with an interval the check does not know or without the module (site built
    # without utils/candle_checks.py): no check, None, and the backtest goes on.
    assert candle_quality(data, None, "SPY") is None and candle_quality(data, "bogus", "SPY") is None
    monkeypatch.setitem(sys.modules, "utils.candle_checks", None)
    assert candle_quality(data, "1d", "SPY") is None


# ------------------------------------- Cost breakdown only on request
def test_costs_breakdown_is_null_unless_asked(monkeypatch, frozen_now):
    import web.report as report

    calls = []
    real = report.costs_breakdown
    monkeypatch.setattr(report, "costs_breakdown", lambda *a, **k: calls.append(1) or real(*a, **k))
    q = {**EVENT_Q, "fee_bps": "7", "slippage_bps": "3"}
    plain_body = client_get_backtest(q)
    assert plain_body["costs_breakdown"] is None and calls == [], "without the parameter, no extra backtest"
    assert static_api.backtest(q, None) == plain_body and calls == []
    for value in ("false", "0", "no", "off", "False"):
        assert client_get_backtest({**q, "costs_breakdown": value})["costs_breakdown"] is None
        assert static_api.backtest({**q, "costs_breakdown": value}, None)["costs_breakdown"] is None
    for value in ("true", "1", "yes", "on", "TRUE"):
        api = client_get_backtest({**q, "costs_breakdown": value})
        assert api["costs_breakdown"]["fees"] > 0 and static_api.backtest({**q, "costs_breakdown": value}, None) == api
    # The rest of the response does not change.
    assert {k: v for k, v in api.items() if k != "costs_breakdown"} == {k: v for k, v in plain_body.items() if k != "costs_breakdown"}


@pytest.mark.parametrize("value", ["bogus", "2", "", "si", " true", "true ", " false"])
def test_api_and_static_reject_the_same_costs_breakdown_values(value):
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params={**EVENT_Q, "costs_breakdown": value})
    assert r.status_code == 422
    with pytest.raises(ValueError, match="costs_breakdown"):
        static_api.backtest({**EVENT_Q, "costs_breakdown": value}, None)


def test_monthly_returns_with_a_shorter_buy_and_hold():
    from web.report import monthly_returns

    idx = pd.DatetimeIndex(["2025-01-31", "2025-02-28", "2025-03-31"])
    rows = monthly_returns(pd.Series([10_100.0, 10_200.0, 10_302.0], index=idx), 10_000.0, pd.Series([100.0, 110.0]))
    assert [r["return_pct"] for r in rows] == pytest.approx([1.0, 0.990099, 1.0], rel=1e-5)
    # Buy & Hold is missing for the first bar: no IndexError, that month is None; then 100 → 110 = +10%.
    assert rows[0]["benchmark_pct"] is None and rows[1]["benchmark_pct"] is None
    assert rows[2]["benchmark_pct"] == pytest.approx(10.0)
