# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
Stop and target levels of every trade (`trade_levels` of /api/backtest): what the price chart draws is
what the engines checked. Mock or hand-built data, no network.
"""

import itertools

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import backtest.event_driven as event_driven
import main
import strategy.quant_model as quant_model
import utils.data_fetcher as df_mod
from strategy.quant_model import BaseStrategy, MovingAverageCrossover, StrategyParams
from web import static_api
from web.report import _num, backtest_response

TAIL = {"symbol": "SPY", "interval": "1d", "period": "2y", "data_source": "mock"}
ENGINES = ("vectorized", "events")
LEVELS = (
    {"stop_loss_pct": 3},
    {"take_profit_pct": 4},
    {"trailing_pct": 4},
    {"trailing_channel_bars": 30},
    {"stop_loss_pct": 6, "take_profit_pct": 8, "trailing_pct": 5},
    {"stop_loss_pct": 5, "take_profit_pct": 10, "trailing_pct": 6, "trailing_channel_bars": 10},
)


class Column(BaseStrategy):
    """Long while the `want` column is 1; evaluated from bar `WARMUP`."""

    WARMUP = 0

    def warmup_bars(self):
        return self.WARMUP

    def generate_signals(self, data):
        out = data.copy()
        out["signal"] = out["want"].astype(int)
        out["position"] = out["signal"].diff().fillna(0)
        return out


def mock(symbol: str) -> pd.DataFrame:
    data = df_mod.generate_mock_ohlcv(symbol, "2y", "1d", sigma=0.45)
    data.iloc[40::17, data.columns.get_loc("open")] = np.nan
    return data


def run(strategy, data, engine):
    return backtest_response(strategy, data, 252, dict(TAIL), engine)


def per_bar(item: dict) -> list:
    """The stop of every bar of the trade, from the steps."""
    steps, out, level = dict((p, v) for p, v in item["stop"]), [], None
    for k in range(item["first"], item["last"] + 1):
        level = steps.get(k, level)
        out.append(level)
    return out


@pytest.mark.parametrize("engine,execution,slippage", list(itertools.product(ENGINES, ("next_open", "close"), (0, 20))))
def test_levels_are_the_ones_the_engine_checked(monkeypatch, engine, execution, slippage):
    seen = []
    real = quant_model._bar_exit

    def spy(o, h, l, stop_fixed, trail, target, **kw):
        active = [v for v in (stop_fixed, trail, kw.get("channel")) if v is not None]
        seen.append((h, l, _num(max(active)) if active else None, None if target is None else _num(target)))
        return real(o, h, l, stop_fixed, trail, target, **kw)

    monkeypatch.setattr(quant_model, "_bar_exit", spy)
    monkeypatch.setattr(event_driven, "_bar_exit", spy)
    trades = 0
    for symbol, levels in itertools.product(("SPY", "BTC-USD", "XYZ"), LEVELS):
        data = mock(symbol)
        params = StrategyParams(short_window=5, long_window=20, execution=execution, slippage_bps=slippage, **levels)
        seen.clear()
        body = run(MovingAverageCrossover(params), data, engine)
        items, t0 = body["trade_levels"], len(data) - len(body["bars"])
        assert len(items) == len(body["round_trips"])
        _, hi, lo = quant_model.exit_bars(*(data[k].to_numpy(float)[t0:] for k in ("close", "open", "high", "low")))
        want = [(hi[k], lo[k], stop, item["target"]) for item in items
                for k, stop in zip(range(item["first"], item["last"] + 1), per_bar(item))]
        assert seen == want, (symbol, levels)
        for item in items:
            values = [v for _, v in item["stop"]]
            assert all(a != b for a, b in zip(values, values[1:])), "a new step only when the level changes"
        trades += len(items)
    assert trades > 100


def hand(n: int, want_from: int = 1, **columns) -> pd.DataFrame:
    base = {"open": [100.0] * n, "high": [101.0] * n, "low": [99.0] * n, "close": [100.0] * n,
            "want": [int(i >= want_from) for i in range(n)]}
    base.update(columns)
    return pd.DataFrame(base, index=pd.bdate_range("2025-01-06", periods=n))


def changed(n: int, at: int, value: float, fill: float) -> list:
    return [value if i == at else fill for i in range(n)]


@pytest.mark.parametrize("engine", ENGINES)
def test_a_gap_below_the_stop_keeps_the_line_at_the_level(engine):
    data = hand(8, open=changed(8, 4, 90.0, 100.0), low=changed(8, 4, 88.0, 99.0))
    body = run(Column(StrategyParams(stop_loss_pct=5)), data, engine)
    assert body["round_trips"][0]["exit_reason"] == "stop_loss" and body["round_trips"][0]["exit_price"] == 90.0
    assert body["trade_levels"] == [{"first": 2, "last": 4, "stop": [[2, 95.0]], "target": None}]


@pytest.mark.parametrize("engine", ENGINES)
def test_an_exit_on_the_entry_bar_is_a_one_bar_trade(engine):
    data = hand(6, low=changed(6, 2, 90.0, 99.0))
    body = run(Column(StrategyParams(stop_loss_pct=5, take_profit_pct=20)), data, engine)
    assert body["trade_levels"] == [{"first": 2, "last": 2, "stop": [[2, 95.0]], "target": 120.0}]


@pytest.mark.parametrize("engine", ENGINES)
def test_an_open_trade_reaches_the_last_bar_and_has_no_stop_with_only_a_target(engine):
    body = run(Column(StrategyParams(take_profit_pct=20)), hand(7), engine)
    assert body["round_trips"][0]["status"] == "open"
    assert body["trade_levels"] == [{"first": 2, "last": 6, "stop": [], "target": 120.0}]


@pytest.mark.parametrize("engine", ENGINES)
def test_with_close_execution_the_check_starts_the_bar_after_the_purchase(engine):
    data = hand(8, want=[0, 1, 1, 1, 1, 0, 0, 0])
    body = run(Column(StrategyParams(stop_loss_pct=5, execution="close")), data, engine)
    assert body["round_trips"][0]["entry_time"] == body["bars"][1]["date"]
    assert body["trade_levels"] == [{"first": 2, "last": 5, "stop": [[2, 95.0]], "target": None}]


@pytest.mark.parametrize("engine", ENGINES)
def test_the_channel_uses_the_lows_of_the_warm_up(engine):
    class Late(Column):
        WARMUP = 4

    data = hand(11, want_from=4, low=[90.0] * 4 + [99 + i / 100 for i in range(4, 11)])
    body = run(Late(StrategyParams(trailing_channel_bars=5)), data, engine)
    assert body["trade_levels"] == [{"first": 1, "last": 6, "stop": [[1, 90.0], [5, 99.04], [6, 99.05]], "target": None}]


@pytest.mark.parametrize("engine", ENGINES)
def test_without_exit_levels_the_key_is_absent(engine):
    assert "trade_levels" not in run(Column(StrategyParams()), hand(8), engine)


@pytest.mark.parametrize("engine", ENGINES)
def test_the_api_and_the_static_site_give_the_same_levels(monkeypatch, engine):
    monkeypatch.setattr(df_mod, "utc_now", lambda: pd.Timestamp("2026-11-27 13:37:11"))
    main.engine.fetcher.clear_cache()
    q = {"symbol": "SPY", "period": "2y", "short_window": "10", "long_window": "30", "engine": engine,
         "stop_loss_pct": "5", "take_profit_pct": "10", "trailing_pct": "6", "trailing_channel_bars": "20"}
    with TestClient(main.app) as client:
        response = client.get("/api/backtest", params=q)
    main.engine.fetcher.clear_cache()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["trade_levels"] and static_api.backtest(q, None) == body
