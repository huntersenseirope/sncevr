# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""GET /api/trades, /api/profit, /api/daily and status["fitness"] with simulated orders. No network."""

import csv
import io
import time
from dataclasses import replace
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import core.engine as engine_module
import main
from config import Settings
from core.engine import TradingEngine
from utils.data_fetcher import generate_mock_ohlcv
from web import static_api, studies

PATHS = ("/api/trades", "/api/profit", "/api/daily")


def _cfg(**changes):
    return replace(Settings(), data_source="mock", symbol="BTC-USD", data_interval="1h", data_period="60d",
                   fee_bps=10.0, slippage_bps=0.0, **changes)


def _fill(eng, pairs=3):
    """`pairs` round trips, one a day, plus an open trade; one equity row after each order."""
    steps = []
    for i in range(pairs):
        steps += [("BUY", 1, 100 + i, f"2026-05-{i + 1:02d}T01:00:00+00:00"),
                  ("SELL", 1, 110 + i, f"2026-05-{i + 1:02d}T02:00:00+00:00")]
    steps.append(("BUY", 1, 120, f"2026-05-{pairs + 1:02d}T01:00:00+00:00"))
    for side, qty, price, stamp in steps:
        order = eng.broker.place_order("BTC-USD", side, qty, price, timestamp=stamp)
        eng.broker.last_prices["BTC-USD"] = float(price)
        _record(eng, {"evaluated_at": stamp, "close": float(price), "action": side, "data_source": "yahoo",
                      "order": order.to_dict()})


def _record(eng, signal):
    class _Info:
        mock_fallback = False

    eng._record_equity(signal, _Info())


@pytest.fixture
def bot(monkeypatch):
    eng = TradingEngine(_cfg())
    monkeypatch.setattr(main, "engine", eng)
    return eng


@pytest.fixture
def client():
    with TestClient(main.app) as c:
        yield c


def test_trades_are_paginated_newest_first(bot, client):
    _fill(bot)
    page = client.get("/api/trades", params={"limit": 2}).json()
    assert (page["total"], page["closed"], page["open"], page["limit"], page["offset"]) == (4, 3, 1, 2, 0)
    assert page["symbol"] == "BTC-USD" and page["source"] == "memory" and page["reserve"] is False
    assert [t["status"] for t in page["trades"]] == ["open", "closed"]
    assert page["trades"][1]["entry_price"] == 102
    rest = client.get("/api/trades", params={"limit": 2, "offset": 2}).json()["trades"]
    assert [t["entry_price"] for t in rest] == [101, 100]
    assert client.get("/api/trades", params={"offset": 99}).json()["trades"] == []


@pytest.mark.parametrize(("path", "params"), [("/api/trades", {"limit": 0}), ("/api/trades", {"limit": 501}),
                                              ("/api/trades", {"offset": -1}), ("/api/daily", {"days": 0}),
                                              ("/api/daily", {"days": 366})])
def test_limits_are_422(bot, client, path, params):
    assert client.get(path, params=params).status_code == 422


def test_profit_equals_the_status_account(bot, client):
    _fill(bot)
    account = client.get("/api/status").json()["account"]
    out = client.get("/api/profit").json()
    for key in ("equity", "pnl", "realized_pnl", "unrealized_pnl"):
        assert out[key] == account[key], key
    assert out["initial_capital"] == bot.cfg.initial_capital and out["num_trades"] == 7
    assert out["total_return_pct"] == pytest.approx((account["equity"] / bot.cfg.initial_capital - 1) * 100)
    assert out["buy_and_hold_return_pct"] == pytest.approx((120 / 100 - 1) * 100)
    assert out["fees"] == pytest.approx(sum(o["quantity"] * o["price"] * 0.001 for o in account["orders"]))
    assert out["cycles"] == 7 and out["mock_cycles"] == 0 and out["first"].startswith("2026-05-01")
    assert out["stats"]["round_trips"] == 3 and out["stats"]["open_trades"] == 1
    assert out["stats"]["win_rate_pct"] == 100.0


def test_daily_rows_count_the_trades_closed_each_day(bot, client):
    _fill(bot)
    out = client.get("/api/daily").json()
    assert out["days"] == 30 and [r["date"] for r in out["rows"]] == [f"2026-05-0{i}" for i in range(1, 5)]
    assert [r["trades"] for r in out["rows"]] == [1, 1, 1, 0] and all(r["complete"] for r in out["rows"])
    second = out["rows"][1]
    assert second["start_equity"] == out["rows"][0]["end_equity"]
    assert second["return_pct"] == pytest.approx((second["end_equity"] / second["start_equity"] - 1) * 100)
    assert [r["date"] for r in client.get("/api/daily", params={"days": 2}).json()["rows"]] == [
        "2026-05-03", "2026-05-04"]


def test_an_empty_account(bot, client):
    assert client.get("/api/trades").json()["trades"] == []
    assert client.get("/api/daily").json()["rows"] == []
    out = client.get("/api/profit").json()
    assert out["first"] is None and out["buy_and_hold_return_pct"] is None and out["num_trades"] == 0


def test_no_key_is_needed_and_reserve_is_the_backup_server(bot, client, monkeypatch):
    assert bot.cfg is not None and main.settings.control_api_key
    for path in PATHS:
        assert client.get(path).status_code == 200, path
    monkeypatch.setattr(main, "relay", object())
    for path in PATHS:
        assert client.get(path).json()["reserve"] is True, path


def test_archive_source(tmp_path, monkeypatch, client):
    stamps = iter(f"2026-06-10T{i:02d}:00:00+00:00" for i in range(24))
    monkeypatch.setattr(engine_module, "_now", lambda: next(stamps))
    eng = TradingEngine(_cfg(state_db_path=str(tmp_path / "bot.db")))
    monkeypatch.setattr(main, "engine", eng)
    for _ in range(3):
        eng.run_cycle()
    for path in PATHS:
        assert client.get(path).json()["source"] == "state_db", path
    assert client.get("/api/daily").json()["rows"][0]["cycles"] == 3
    assert client.get("/api/profit").json()["cycles"] == 3


def test_status_has_the_fitness_and_never_computes_it(bot, client):
    def no_download(cfg):
        raise AssertionError("a status request must not download")

    bot.results.fetcher_factory = no_download
    for _ in range(20):
        out = client.get("/api/status").json()["fitness"]
    assert out["state"] == "insufficient data" and out["note"] == "course rule, unproven"
    assert out["computed_at"] is None and "while the bot is running" in out["reason"]


def test_the_background_task_refreshes_only_while_the_bot_runs(bot, monkeypatch):
    calls = []
    monkeypatch.setattr(main, "FITNESS_TICK_SECONDS", 0.01)
    monkeypatch.setattr(bot.results, "refresh_fitness", lambda: calls.append(1))
    monkeypatch.setattr(TradingEngine, "is_running", property(lambda self: self.ticking))
    bot.ticking = False
    with TestClient(main.app):
        time.sleep(0.1)
        assert calls == []
        bot.ticking = True
        time.sleep(0.2)
        bot.ticking = False
    assert calls


# ------------------------------------------------------------------ Study
STUDY = {"symbol": "SPY", "period": "2y", "interval": "1d", "short_window": "10", "long_window": "30"}
STRATEGIES = [STUDY, {"symbol": "SPY", "period": "2y", "interval": "1d", "strategy": "rsi_macd_fuzzy"},
              {"symbol": "SPY", "period": "2y", "interval": "1d", "strategy": "volatility_breakout"}]


@pytest.mark.parametrize("query", STRATEGIES, ids=["sma", "rsi_macd", "volatility_breakout"])
def test_study_api_equals_static_and_matches_the_backtest(client, query):
    res = client.get("/api/backtest/fitness-study", params=query)
    assert res.status_code == 200, res.text
    out = res.json()
    assert studies.fitness_study(query, None) == out
    backtest = client.get("/api/backtest", params=query).json()
    assert out["without_rule"]["final_equity"] == backtest["metrics"]["final_equity"]
    assert out["days"] == len(out["curve"]) >= 61 and out["symbol"] == "SPY" and out["note"] == "course rule, unproven"


def test_study_with_truncated_prices_gives_the_same_earlier_days():
    data = generate_mock_ohlcv("SPY", "2y", "1d")
    params = static_api.parse_params(STUDY)[3]
    full = studies.run_fitness_study(params, data, 252, {})
    cut = studies.run_fitness_study(params, data.iloc[:-50], 252, {})
    assert cut["curve"] == full["curve"][:len(cut["curve"])]


@pytest.mark.parametrize(("extra", "text"), [
    ({"interval": "1wk", "period": "5y"}, "daily or shorter candles"),
    ({"interval": "1mo", "period": "10y"}, "daily or shorter candles"),
    ({"interval": "1d", "period": "3mo"}, "at least 61 evaluated days"),
], ids=["1wk", "1mo", "short"])
def test_study_errors_are_the_same_on_api_and_site(client, extra, text):
    query = {**STUDY, **extra}
    res = client.get("/api/backtest/fitness-study", params=query)
    assert res.status_code == 422 and text in res.json()["detail"], res.text
    with pytest.raises(ValueError) as exc:
        studies.fitness_study(query, None)
    assert str(exc.value) == res.json()["detail"]


# ------------------------------------------------------------------ Without a server
def test_static_site_functions_match_the_api(bot, client):
    _fill(bot)
    status = client.get("/api/status").json()
    rows = client.get("/api/bot/equity", params={"limit": 5000}).json()["rows"]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    text = buf.getvalue()

    def same(a, b):
        drop = {"source", "notes"}
        assert {k: v for k, v in a.items() if k not in drop} == {k: v for k, v in b.items() if k not in drop}

    same(static_api.bot_trades(status, 2, 1), client.get("/api/trades", params={"limit": 2, "offset": 1}).json())
    same(static_api.bot_profit(status, text), client.get("/api/profit").json())
    today = bot._now().date().isoformat()
    daily = static_api.bot_daily(status, text, 30, today)
    same(daily, client.get("/api/daily").json())
    assert daily["source"] == "equity.csv" and daily["notes"] == []
    assert static_api.bot_profit(status, text)["source"] == "status.json"


def test_static_truncated_orders_and_missing_state():
    status = {"symbol": "BTC-USD", "account": {"equity": 10_000.0, "orders": [], "order_counts": {"filled": 80}}}
    out = static_api.bot_profit(status, "")
    assert out["notes"] == [static_api.TRUNCATED_NOTE] and out["num_trades"] == 80
    assert static_api.bot_trades(None)["trades"] == []
    assert static_api.bot_profit(None, None)["equity"] is None


def test_static_fitness_uses_paper_days_only():
    start = date(2026, 1, 1)
    lines = ["timestamp,price,cash,equity,position,action,data_source"]
    equity = 10_000.0
    for i in range(61):
        equity *= 1 + i / 100_000
        lines.append(f"{start + timedelta(days=i)}T00:00:00+00:00,100,0,{equity},1,HOLD,yahoo")
    text = "\n".join(lines)
    out = static_api.bot_fitness(text, 10_000.0, "2026-03-05")
    assert out["state"] == "suitable" and out["paper_days"] == 60 and out["backtest_days"] == 0
    assert out["source"] == "equity.csv" and out["reason"] is None
    short = static_api.bot_fitness("\n".join(lines[:12]), 10_000.0, "2026-03-05")
    assert short["state"] == "insufficient data" and "11 of 60" in short["reason"]
