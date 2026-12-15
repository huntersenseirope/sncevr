# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""
Strategy by name in the API, in the site without a server, in the studies and in the jobs.

Without `strategy` everything is identical to before; with `strategy=rsi_macd_fuzzy` the results are those of
`RsiMacdFuzzy` built by hand; errors with the same text in the API (422) and in the site. Only mock data.
"""

from __future__ import annotations

import json
from dataclasses import fields, replace

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backtest.event_driven import run_event_backtest
from strategy.quant_model import MovingAverageCrossover, StrategyParams
from strategy.rsi_macd import RsiMacdFuzzy, RsiMacdParams
import utils.data_fetcher as df_mod
from tests.test_jobs import api_jobs, poll_done, post_job  # noqa: F401  (api_jobs is a fixture)
from utils.data_fetcher import DataInfo, backtest_bars_per_year, generate_mock_ohlcv
from web import static_api, studies
from web.report import MA_ONLY_STUDIES, backtest_response, parse_strategy_query, strategies_response

BASE = {"symbol": "SPY", "period": "2y"}
RSI = {**BASE, "strategy": "rsi_macd_fuzzy", "rsi_window": "7", "threshold": "0.05"}
RSI_PARAMS = {"rsi_window": 7, "threshold": 0.05}
STUDY_PATHS = {"holdout": "/api/backtest/holdout", "monte-carlo": "/api/backtest/monte-carlo",
               "signal-study": "/api/backtest/signal-study", "grid": "/api/backtest/grid",
               "multi": "/api/backtest/multi"}


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch):
    """Frozen time: the mock series ends «today», and API, site and the by-hand calculation generate it at different moments
    (across UTC midnight the data would differ)."""
    import main

    monkeypatch.setattr(df_mod, "utc_now", lambda: pd.Timestamp("2026-12-10 23:59:59"))
    main.engine.fetcher.clear_cache()
    yield
    main.engine.fetcher.clear_cache()


def test_the_frozen_clock_is_needed_across_midnight(monkeypatch):
    # Why `frozen_now` is needed: the mock series ends «today», so one second after UTC midnight the
    # by-hand calculation would have different data from what the API already read (parity falsely broken).
    import main

    a = _data()[0]
    monkeypatch.setattr(df_mod, "utc_now", lambda: pd.Timestamp("2026-12-11 00:00:01"))
    main.engine.fetcher.clear_cache()
    b = _data()[0]
    assert a.index[-1] != b.index[-1]
    assert a.index[-1] == pd.Timestamp("2026-12-10")         # with time frozen: always the same series


def _dump(obj) -> str:
    return json.dumps(obj, sort_keys=True, allow_nan=False)


def _get(path: str, params):
    import main

    with TestClient(main.app) as client:
        return client.get(path, params=params)


def _data(symbol="SPY", period="2y", interval="1d"):
    import main

    data, info = main.engine.fetcher.get_ohlcv_with_info(symbol, period, interval)
    bpy = backtest_bars_per_year(symbol, interval, info.source)
    tail = {"symbol": symbol.upper(), "interval": interval, "period": period, "data_source": info.source}
    return data, bpy, tail


def _plain(obj):
    from fastapi.encoders import jsonable_encoder
    return json.loads(json.dumps(jsonable_encoder(obj), allow_nan=False))


# ------------------------------------------------------------------ 4. /api/strategies
def test_strategies_endpoint():
    r = _get("/api/strategies", {})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["default"] == "moving_average_crossover"
    assert [s["name"] for s in body["strategies"]] == ["moving_average_crossover", "rsi_macd_fuzzy",
                                                       "volatility_breakout"]
    ma, rsi, _ = body["strategies"]
    assert ma["label"] == "Moving-average crossover (SMA)" and ma["description"]
    assert ma["studies"] == ["holdout", "monte-carlo", "signal-study", "grid", "multi"]
    assert ma["params"] == [
        {"name": "short_window", "label": "Short SMA", "type": "int", "min": 1, "max": 400,
         "min_open": False, "max_open": False, "default": 20},
        {"name": "long_window", "label": "Long SMA", "type": "int", "min": 2, "max": 500,
         "min_open": False, "max_open": False, "default": 50}]
    assert rsi["label"] == "RSI + MACD + stochastic (fuzzy rules)" and rsi["description"]
    assert rsi["studies"] == ["monte-carlo", "signal-study", "multi"]
    assert MA_ONLY_STUDIES == ("holdout", "grid")
    assert len(rsi["params"]) == 15
    by = {p["name"]: p for p in rsi["params"]}
    defaults = RsiMacdParams()
    for f in fields(RsiMacdParams):
        if f.name in by:
            assert by[f.name]["default"] == getattr(defaults, f.name), f.name
    assert by["sigma"] == {"name": "sigma", "label": "Width of the Gaussians (σ)", "type": "float", "min": 0.0,
                           "max": 10.0, "min_open": True, "max_open": False, "default": 1.0}
    assert by["threshold"]["max_open"] is True and by["rsi_window"]["type"] == "int"
    assert type(by["rsi_window"]["default"]) is int and type(by["rsi_low"]["default"]) is float
    # Site without a server = API with the default configuration.
    assert static_api.strategies() == body
    assert strategies_response(None) == body


def test_strategies_defaults_follow_the_bot(monkeypatch):
    import main

    monkeypatch.setattr(main, "settings", replace(main.settings, short_window=12))
    out = main._strategy_defaults()
    assert out == {"moving_average_crossover": {"short_window": 12, "long_window": main.settings.long_window}}
    body = strategies_response(out)
    assert body["strategies"][0]["params"][0]["default"] == 12


# ------------------------------------------------------------------ 5. Without strategy: identical to before
SAME = [{}, {"engine": "events"}, {"stop_loss_pct": "5", "take_profit_pct": "10", "trailing_pct": "4"},
        {"position_size_pct": "40", "execution": "close"}, {"short_window": "10", "long_window": "30"},
        {"engine": "events", "trade_quantity": "2", "costs_breakdown": "true"}]


@pytest.mark.parametrize("extra", SAME)
def test_without_strategy_the_backtest_is_unchanged(extra):
    import main

    q = {**BASE, **extra}
    a = _get("/api/backtest", q)
    b = _get("/api/backtest", {**q, "strategy": "moving_average_crossover"})
    assert a.status_code == 200 and b.status_code == 200, (a.text, b.text)
    assert a.content == b.content
    # And equal to the response built by hand with the usual MovingAverageCrossover.
    data, bpy, tail = _data()
    cfg = main.settings
    params = StrategyParams(short_window=int(q.get("short_window", cfg.short_window)),
                            long_window=int(q.get("long_window", cfg.long_window)),
                            initial_capital=cfg.initial_capital, fee_bps=cfg.fee_bps,
                            execution=q.get("execution", "next_open"), slippage_bps=cfg.slippage_bps,
                            position_size_pct=float(q.get("position_size_pct", cfg.position_size_pct)),
                            stop_loss_pct=float(q["stop_loss_pct"]) if "stop_loss_pct" in q else None,
                            take_profit_pct=float(q["take_profit_pct"]) if "take_profit_pct" in q else None,
                            trailing_pct=float(q["trailing_pct"]) if "trailing_pct" in q else None)
    engine = q.get("engine", "auto")
    quantity = float(q.get("trade_quantity", 0.0))
    sizing = {"sizer": "auto", "risk_pct": cfg.sizer_risk_pct, "atr_mult": cfg.sizer_atr_mult,
              "atr_window": cfg.sizer_atr_window}
    by_hand = backtest_response(MovingAverageCrossover(params), data, bpy, tail, engine, quantity,
                                q.get("costs_breakdown") == "true", sizing)
    assert _dump(a.json()) == _dump(_plain(by_hand))
    # Site without a server: same response with and without strategy.
    mine = static_api.backtest(q, None)
    assert mine == a.json()
    assert static_api.backtest({**q, "strategy": "moving_average_crossover"}, None) == mine


def test_without_strategy_dataset_and_costs_are_unchanged():
    a = _get("/api/backtest", BASE).json()
    q = {**BASE, "dataset": a["assumptions"]["dataset_sha256"]}
    assert _get("/api/backtest", q).content == _get("/api/backtest", {**q, "strategy": "moving_average_crossover"}).content
    c1 = _get("/api/backtest/costs", BASE)
    c2 = _get("/api/backtest/costs", {**BASE, "strategy": "moving_average_crossover"})
    assert c1.status_code == 200 and c1.content == c2.content
    assert static_api.costs(BASE, None) == c1.json()


def test_parse_params_without_strategy_returns_the_same_object():
    for q in ({}, {"short_window": "10", "long_window": "30", "fee_bps": "2"}, {"execution": "close"}):
        symbol, period, interval, p = static_api.parse_params(q)
        assert type(p) is StrategyParams
    assert static_api.parse_params({})[3] == StrategyParams()


# ------------------------------------------------------------------ 6. RSI from the API = direct RsiMacdFuzzy
def test_rsi_from_the_api_equals_the_direct_strategy():
    import main

    r = _get("/api/backtest", RSI)
    assert r.status_code == 200, r.text
    body = r.json()
    data, bpy, tail = _data()
    cfg = main.settings
    params = RsiMacdParams(**RSI_PARAMS, initial_capital=cfg.initial_capital, fee_bps=cfg.fee_bps,
                           slippage_bps=cfg.slippage_bps, position_size_pct=cfg.position_size_pct)
    direct = RsiMacdFuzzy(params).backtest(data, bars_per_year=bpy)
    want = _plain(direct.to_dict())
    assert body["metrics"]["strategy"] == "rsi_macd_fuzzy"
    assert body["metrics"]["params"] == want["metrics"]["params"]
    for key in ("total_return_pct", "cagr_pct", "sharpe_ratio", "max_drawdown_pct", "num_trades",
                "buy_and_hold_return_pct", "final_equity"):
        assert body["metrics"][key] == want["metrics"][key], key
    assert body["trades"] == want["trades"] and body["equity_curve"] == want["equity_curve"]
    assert body["warmup"] == want["warmup"] and body["warmup"]["ready_bar"] == RsiMacdFuzzy(params).warmup_bars()
    assert body["metrics"]["num_trades"] >= 4
    # The position held at t is the signal of t-1 (no look-ahead), also via the API.
    sig = RsiMacdFuzzy(params).generate_signals(data)["signal"].shift(1).fillna(0).astype(int)
    held = sig.iloc[len(sig) - len(body["equity_curve"]):].tolist()
    assert [p["in_market"] for p in body["equity_curve"]] == held
    # Site = API.
    assert static_api.backtest(RSI, None) == body


def test_rsi_events_engine_equals_run_event_backtest():
    import main

    q = {**RSI, "engine": "events", "execution": "close", "stop_loss_pct": "3"}
    r = _get("/api/backtest", q)
    assert r.status_code == 200, r.text
    body = r.json()
    data, bpy, tail = _data()
    cfg = main.settings
    params = RsiMacdParams(**RSI_PARAMS, initial_capital=cfg.initial_capital, fee_bps=cfg.fee_bps,
                           slippage_bps=cfg.slippage_bps, execution="close", stop_loss_pct=3.0)
    ev = run_event_backtest(RsiMacdFuzzy(params), data, symbol="SPY", bars_per_year=bpy)
    assert [round(float(p), 4) for p in ev.trades["price"]] == [t["price"] for t in body["trades"]]
    assert body["metrics"]["final_equity"] == ev.metrics["final_equity"]
    assert body["metrics"]["engine"] == "events"
    assert static_api.backtest(q, None) == body


def test_rsi_costs_and_bot_defaults(monkeypatch):
    import main

    c = _get("/api/backtest/costs", RSI)
    assert c.status_code == 200, c.text
    assert static_api.costs(RSI, None) == c.json()
    # Defaults of the RSI fields in the API: STRATEGY_PARAMS when the bot uses RSI.
    monkeypatch.setattr(main, "settings", replace(main.settings, strategy="rsi_macd_fuzzy",
                                                  strategy_params={"rsi_window": 9}))
    a = _get("/api/backtest", {**BASE, "strategy": "rsi_macd_fuzzy"}).json()
    assert a["metrics"]["params"]["rsi_window"] == 9
    b = _get("/api/backtest", {**BASE, "strategy": "rsi_macd_fuzzy", "rsi_window": "7"}).json()
    assert b["metrics"]["params"]["rsi_window"] == 7
    # The default strategy stays the moving averages even if the bot uses RSI.
    assert _get("/api/backtest", BASE).json()["metrics"]["params"].get("short_window") == main.settings.short_window
    body = _get("/api/strategies", {}).json()
    assert {p["name"]: p["default"] for p in body["strategies"][1]["params"]}["rsi_window"] == 9


# ------------------------------------------------------------------ 7. Refusals: API 422 = site text
RSI_ALLOWED = str(sorted(["rsi_window", "macd_fast", "macd_slow", "macd_signal", "sto_k", "sto_smooth", "norm_window",
                          "rsi_low", "rsi_med", "rsi_high", "sto_low", "sto_med", "sto_high", "sigma", "threshold"]))
REJECT = [
    ({"strategy": "xyz"}, "strategy must be one of ['moving_average_crossover', 'rsi_macd_fuzzy', 'volatility_breakout'], received 'xyz'"),
    ({"strategy": ""}, "strategy must be one of ['moving_average_crossover', 'rsi_macd_fuzzy', 'volatility_breakout'], received ''"),
    # Over 40 characters: same truncated text in the API and in the site (no length limit in the Query).
    ({"strategy": "x" * 50},
     "strategy must be one of ['moving_average_crossover', 'rsi_macd_fuzzy', 'volatility_breakout'], received '" + "x" * 40 + "…'"),
    ({"strategy": "s" * 200},
     "strategy must be one of ['moving_average_crossover', 'rsi_macd_fuzzy', 'volatility_breakout'], received '" + "s" * 40 + "…'"),
    ({"strategy": "y" * 5000},
     "strategy must be one of ['moving_average_crossover', 'rsi_macd_fuzzy', 'volatility_breakout'], received '" + "y" * 40 + "…'"),
    ({"strategy": "rsi_macd_fuzzy", "short_window": "10"},
     f"unknown parameters for rsi_macd_fuzzy: ['short_window']; allowed: {RSI_ALLOWED}"),
    ({"rsi_window": "7"},
     "unknown parameters for moving_average_crossover: ['rsi_window']; allowed: ['long_window', 'short_window']"),
    ({"strategy": "rsi_macd_fuzzy", "rsi_window": "1"},
     "rsi_window must be between 2 (included) and 200 (included), received 1"),
    ({"strategy": "rsi_macd_fuzzy", "rsi_window": "abc"}, "rsi_window must be an integer, received 'abc'"),
    ({"strategy": "rsi_macd_fuzzy", "rsi_window": "7.5"}, "rsi_window must be an integer, received '7.5'"),
    ({"strategy": "rsi_macd_fuzzy", "sigma": "0"}, "sigma must be between 0 (excluded) and 10 (included), received 0"),
    ({"strategy": "rsi_macd_fuzzy", "sigma": "x"}, "sigma must be a number"),
    ({"strategy": "rsi_macd_fuzzy", "sigma": "nan"}, "sigma must be between 0 (excluded) and 10 (included), received nan"),
    ({"strategy": "rsi_macd_fuzzy", "threshold": "1"},
     "threshold must be between 0 (included) and 1 (excluded), received 1"),
    ({"strategy": "rsi_macd_fuzzy", "macd_fast": "30", "macd_slow": "26"}, "macd_fast must be smaller than macd_slow."),
    ({"strategy": "rsi_macd_fuzzy", "rsi_low": "60"}, "Required: 0 <= rsi_low < rsi_med < rsi_high <= 100."),
    ({"strategy": "rsi_macd_fuzzy", "rsi_window": "1" * 400}, None),
]


@pytest.mark.parametrize(("extra", "text"), REJECT)
def test_api_and_site_reject_with_the_same_text(extra, text):
    q = {**BASE, **extra}
    r = _get("/api/backtest", q)
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    if text is not None:
        assert detail == text
    else:
        assert len(detail) < 200 and "…" in detail
    for fn in (static_api.backtest, static_api.costs):
        with pytest.raises(ValueError) as exc:
            fn(q, None)
        assert str(exc.value) == detail
    assert _get("/api/backtest/costs", q).json()["detail"] == detail


@pytest.mark.parametrize("kind", ["holdout", "monte-carlo", "signal-study", "grid", "multi"])
def test_long_strategy_has_the_same_text_in_studies_jobs_and_site(kind, api_jobs):  # noqa: F811
    # 200 characters: no pydantic 422 (max_length), the same truncated text as the site and the jobs.
    import main

    text = "strategy must be one of ['moving_average_crossover', 'rsi_macd_fuzzy', 'volatility_breakout'], received '" + "s" * 40 + "…'"
    q = {**BASE, "strategy": "s" * 200}
    r = _get(STUDY_PATHS[kind], q)
    assert r.status_code == 422 and r.json()["detail"] == text, r.text
    site = {"monte-carlo": studies.monte_carlo, "signal-study": studies.signal_study}.get(kind) or getattr(studies, kind)
    with pytest.raises(ValueError) as exc:
        site(q, None)
    assert str(exc.value) == text
    api_jobs()
    with TestClient(main.app) as client:
        for job_kind in dict.fromkeys((kind, "backtest")):
            r = post_job(client, job_kind, q)
            assert r.status_code == 422 and r.json()["detail"] == text, r.text


def test_errors_come_after_the_backtest_parameters_and_before_dataset():
    # Wrong strategy and wrong execution: execution first (like the usual SMA windows).
    with pytest.raises(ValueError, match="execution"):
        static_api.backtest({**BASE, "strategy": "xyz", "execution": "vwap"}, None)
    q = {**BASE, "strategy": "xyz", "dataset": "zz"}
    r = _get("/api/backtest", q)
    assert r.status_code == 422 and r.json()["detail"].startswith("strategy must be")
    with pytest.raises(ValueError, match="^strategy must be"):
        static_api.backtest(q, None)


def test_parse_strategy_query_mapped_and_defaults():
    common = {"initial_capital": 1000.0, "fee_bps": 1.0, "execution": "close", "slippage_bps": 0.0,
              "position_size_pct": 100.0}
    p = parse_strategy_query({"short_window": "abc"}, common, mapped={"short_window": 10, "long_window": None},
                             defaults={"moving_average_crossover": {"short_window": 5, "long_window": 40}})
    assert p == StrategyParams(short_window=10, long_window=40, **common)
    p = parse_strategy_query({"strategy": "rsi_macd_fuzzy", "sigma": " 2 "}, common,
                             defaults={"rsi_macd_fuzzy": {"rsi_window": 9}})
    assert p == RsiMacdParams(rsi_window=9, sigma=2.0, **common)
    assert parse_strategy_query({"strategy": None, "rsi_window": None}, common) == StrategyParams(**common)


# ------------------------------------------------------------------ 8. Studies
@pytest.mark.parametrize(("kind", "label"), [("holdout", "The training/test study"), ("grid", "The grid")])
def test_ma_only_studies_reject_rsi(kind, label, api_jobs):  # noqa: F811
    import main

    text = (f"{label} only applies to strategy=moving_average_crossover (it tries moving-average pairs), received "
            "strategy=rsi_macd_fuzzy: with this strategy use the backtest, Monte Carlo, the signal study "
            "or multiple symbols")
    assert text == studies.STUDY_MA_ONLY_TEXT.format(label=label, strategy="rsi_macd_fuzzy")
    r = _get(STUDY_PATHS[kind], RSI)
    assert r.status_code == 422 and r.json()["detail"] == text
    # Before the study's options, like the backtest's parameters.
    r = _get(STUDY_PATHS[kind], {**RSI, "short_windows": "x"})
    assert r.json()["detail"] == text
    with pytest.raises(ValueError) as exc:
        getattr(studies, kind)({**RSI, "short_windows": "x"}, None)
    assert str(exc.value) == text
    # Jobs: synchronous 422, nothing queued.
    api_jobs()
    with TestClient(main.app) as client:
        r = post_job(client, kind, RSI)
        assert r.status_code == 422 and r.json()["detail"] == text
        assert client.get("/api/jobs/stats").json()["queued"] == 0
    with pytest.raises(ValueError, match="only applies"):
        studies.check_study_strategy(kind, RsiMacdParams())
    studies.check_study_strategy(kind, StrategyParams())
    studies.check_study_strategy("monte-carlo", RsiMacdParams())


@pytest.mark.parametrize(("kind", "options"), [("monte-carlo", {"n": "200"}), ("signal-study", {}),
                                               ("multi", {"symbols": "SPY,BTC-USD"})])
def test_other_studies_run_rsi_like_the_direct_strategy(kind, options):
    import main
    from strategy import research

    q = {**RSI, **options}
    r = _get(STUDY_PATHS[kind], q)
    assert r.status_code == 200, r.text
    body = r.json()
    static = {"monte-carlo": studies.monte_carlo, "signal-study": studies.signal_study}.get(kind)
    if static is not None:
        assert _dump(static(q, None)) == _dump(body)
    else:
        assert _dump(studies.multi(q, None)) == _dump(body)
    cfg = main.settings
    params = RsiMacdParams(**RSI_PARAMS, initial_capital=cfg.initial_capital, fee_bps=cfg.fee_bps,
                           slippage_bps=cfg.slippage_bps)
    data, bpy, _ = _data()
    if kind == "monte-carlo":
        rt = RsiMacdFuzzy(params).backtest(data, bars_per_year=bpy).round_trips
        want = research.monte_carlo(rt, n=200, seed=studies.MC_SEED_DEFAULT, method="shuffle", exposure=1.0,
                                    bands=True)
        assert _dump(studies.plain(want)) == _dump({k: v for k, v in body.items() if k in want})
    elif kind == "signal-study":
        want = research.signal_study(RsiMacdFuzzy(params), data, horizons=(1, 5, 20), entry="next_open")
        assert body["events_total"] == len(want["events"]) > 0
    else:
        m = RsiMacdFuzzy(params).backtest(data, bars_per_year=bpy).metrics
        row = body["rows"][0]
        assert row["symbol"] == "SPY" and row["total_return_pct"] == m["total_return_pct"]
        assert row["num_trades"] == m["num_trades"]
        assert set(body["params"]) == {"initial_capital", "fee_bps", "slippage_bps", "execution",
                                       "position_size_pct", "stop_loss_pct", "take_profit_pct", "trailing_pct"}


@pytest.mark.parametrize("name", ["atr_window", "ATR_WINDOW", "atr-window", " Atr-Window ", "ATR_MULT"])
def test_backtest_only_parameters_in_any_spelling_are_ignored_by_the_studies(name, api_jobs):  # noqa: F811
    # As at 1cd0334: the backtest-only parameters, written in any way, do not become «maybe rsi_window?»
    # (GET, jobs and site equal).
    import main

    q = {**BASE, name: "3", "short_windows": "5,10", "long_windows": "30,50"}
    r = _get(STUDY_PATHS["holdout"], q)
    assert r.status_code == 200, r.text
    assert _dump(studies.holdout(q, None)) == _dump(r.json())
    api_jobs()
    with TestClient(main.app) as client:
        job = post_job(client, "grid", q)
        assert job.status_code == 202, job.text
        assert poll_done(client, job.json()["id"])["status"] == "done"


def test_misspelled_rsi_field_gets_a_suggestion():
    detail = _get(STUDY_PATHS["monte-carlo"], {**RSI, "rsi_windw": "7"}).json()["detail"]
    assert detail == "Unknown parameter 'rsi_windw': maybe 'rsi_window'?"
    with pytest.raises(ValueError) as exc:
        studies.monte_carlo({**RSI, "rsi_windw": "7"}, None)
    assert str(exc.value) == detail
    assert "strategy" in studies.BACKTEST_PARAMS


def test_backtest_only_parameters_are_still_ignored_by_the_studies():
    # `atr_window` (backtest sizing) looks like `rsi_window`: it stays ignored as before.
    q = {**BASE, "atr_window": "14", "short_windows": "5,10", "long_windows": "30,50"}
    r = _get(STUDY_PATHS["holdout"], q)
    assert r.status_code == 200, r.text
    assert _dump(studies.holdout(q, None)) == _dump(r.json())
    assert _get(STUDY_PATHS["monte-carlo"], {**RSI, "atr_window": "14"}).status_code == 200


# ------------------------------------------------------------------ 9. Jobs
def test_backtest_job_with_rsi_equals_the_get(api_jobs):  # noqa: F811
    import main

    api_jobs()
    with TestClient(main.app) as client:
        r = post_job(client, "backtest", RSI)
        assert r.status_code == 202, r.text
        st = poll_done(client, r.json()["id"])
        get = client.get("/api/backtest", params=RSI)
        bad = post_job(client, "backtest", {**RSI, "rsi_window": "1"})
    assert st["status"] == "done" and st["result"] == get.json()
    assert st["result"]["metrics"]["params"]["rsi_window"] == 7
    assert bad.status_code == 422 and bad.json()["detail"].startswith("rsi_window must be between 2")


def test_signal_study_job_with_rsi_equals_the_get(api_jobs):  # noqa: F811
    import main

    api_jobs()
    with TestClient(main.app) as client:
        r = post_job(client, "signal-study", RSI)
        assert r.status_code == 202, r.text
        st = poll_done(client, r.json()["id"])
        get = client.get(STUDY_PATHS["signal-study"], params=RSI)
    assert st["status"] == "done" and st["result"] == get.json()


def test_dataset_store_round_trip_with_rsi(monkeypatch):
    import main

    data = generate_mock_ohlcv("SPY", "2y", "1d")
    info = DataInfo(symbol="SPY", interval="1d", requested_source="mock", source="mock", rows=len(data),
                    last_bar=data.index[-1].isoformat(), fetched_at=0.0)
    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", lambda *a, **k: (data.copy(), info))
    a = _get("/api/backtest", RSI).json()
    b = _get("/api/backtest", {**RSI, "dataset": a["assumptions"]["dataset_sha256"]}).json()
    assert a == b
    assert np.isfinite(a["metrics"]["total_return_pct"]) and isinstance(pd.Timestamp(a["metrics"]["end"]), pd.Timestamp)


# ------------------------------------------------------------------ 10. Volatility breakout (string parameter)
VB = {**BASE, "strategy": "volatility_breakout", "squeeze_pct": "20"}
VB_REL = {**BASE, "strategy": "volatility_breakout", "squeeze_mode": " relative ", "bb_window": "10",
          "squeeze_recent": "5", "squeeze_ref": "10", "squeeze_drop_pct": "20"}
VB_MODES = [VB, VB_REL]


def test_breakout_in_the_catalog():
    body = _get("/api/strategies", {}).json()
    vb = body["strategies"][2]
    assert vb["name"] == "volatility_breakout" and vb["label"] == "Breakout after a volatility squeeze"
    assert vb["studies"] == ["monte-carlo", "signal-study", "multi"]
    by = {p["name"]: p for p in vb["params"]}
    assert list(by) == ["bb_window", "bb_k", "squeeze_bars", "squeeze_pct", "channel", "squeeze_mode",
                        "squeeze_recent", "squeeze_ref", "squeeze_drop_pct"]
    assert by["squeeze_mode"] == {"name": "squeeze_mode", "label": "Squeeze mode", "type": "choice",
                                  "choices": ["absolute", "relative"], "default": "absolute"}
    assert by["squeeze_drop_pct"]["min"] == 5.0 and by["squeeze_drop_pct"]["max"] == 95.0
    assert static_api.strategies() == body


@pytest.mark.parametrize("q", VB_MODES, ids=["absolute", "relative"])
def test_breakout_api_equals_site_and_direct_strategy(q):
    import main
    from strategy.quant_model import make_strategy

    r = _get("/api/backtest", q)
    assert r.status_code == 200, r.text
    body = r.json()
    assert static_api.backtest(q, None) == body
    fields_ = {k: v.strip() for k, v in q.items() if k not in ("symbol", "period", "strategy")}
    mode = fields_.pop("squeeze_mode", "absolute")
    cfg = main.settings
    params = make_strategy("volatility_breakout", {
        **{k: float(v) if k.endswith("pct") else int(v) for k, v in fields_.items()}, "squeeze_mode": mode,
        "initial_capital": cfg.initial_capital, "fee_bps": cfg.fee_bps, "slippage_bps": cfg.slippage_bps,
        "position_size_pct": cfg.position_size_pct})
    data, bpy, _ = _data()
    want = _plain(params.backtest(data, bars_per_year=bpy).to_dict())
    assert body["metrics"]["params"] == want["metrics"]["params"] and body["metrics"]["params"]["squeeze_mode"] == mode
    assert body["trades"] == want["trades"] and body["trades"]
    assert body["warmup"]["ready_bar"] == params.warmup_bars()
    costs = _get("/api/backtest/costs", q)
    assert costs.status_code == 200 and static_api.costs(q, None) == costs.json()


@pytest.mark.parametrize("q", VB_MODES, ids=["absolute", "relative"])
@pytest.mark.parametrize(("kind", "options"), [("monte-carlo", {"n": "200"}), ("signal-study", {}),
                                               ("multi", {"symbols": "SPY,BTC-USD"})])
def test_breakout_studies_are_the_same_on_the_site(q, kind, options):
    query = {**q, **options}
    r = _get(STUDY_PATHS[kind], query)
    assert r.status_code == 200, r.text
    site = {"monte-carlo": studies.monte_carlo, "signal-study": studies.signal_study, "multi": studies.multi}[kind]
    assert _dump(site(query, None)) == _dump(r.json())


def test_breakout_job_equals_the_get(api_jobs):  # noqa: F811
    import main

    api_jobs()
    with TestClient(main.app) as client:
        r = post_job(client, "backtest", VB_REL)
        assert r.status_code == 202, r.text
        st = poll_done(client, r.json()["id"])
        get = client.get("/api/backtest", params=VB_REL)
    assert st["status"] == "done" and st["result"] == get.json()


_VB = {"strategy": "volatility_breakout"}
_VB_MODE = "squeeze_mode must be one of ['absolute', 'relative'], received "
VB_REJECT = [
    ({**_VB, "squeeze_mode": "bogus"}, _VB_MODE + "'bogus'"),
    ({**_VB, "squeeze_mode": ""}, _VB_MODE + "''"),
    ({**_VB, "squeeze_mode": "Relative"}, _VB_MODE + "'Relative'"),
    ({**_VB, "squeeze_mode": "r" * 301}, _VB_MODE + "'" + "r" * 40 + "…'"),
    ({**_VB, "bb_window": "1"}, "bb_window must be between 2 (included) and 200 (included), received 1"),
    ({**_VB, "bb_window": "2.5"}, "bb_window must be an integer, received '2.5'"),
    ({**_VB, "bb_k": "0"}, "bb_k must be between 0 (excluded) and 10 (included), received 0"),
    ({**_VB, "squeeze_bars": "201"}, "squeeze_bars must be between 1 (included) and 200 (included), received 201"),
    ({**_VB, "squeeze_pct": "101"}, "squeeze_pct must be between 0 (excluded) and 100 (included), received 101"),
    ({**_VB, "channel": "1"}, "channel must be between 2 (included) and 200 (included), received 1"),
    ({**_VB, "squeeze_recent": "101"}, "squeeze_recent must be between 2 (included) and 100 (included), received 101"),
    ({**_VB, "squeeze_ref": "1"}, "squeeze_ref must be between 2 (included) and 200 (included), received 1"),
    ({**_VB, "squeeze_drop_pct": "96"}, "squeeze_drop_pct must be between 5 (included) and 95 (included), received 96"),
    ({**_VB, "rsi_window": "7"},
     "unknown parameters for volatility_breakout: ['rsi_window']; allowed: ['bb_k', 'bb_window', 'channel', "
     "'squeeze_bars', 'squeeze_drop_pct', 'squeeze_mode', 'squeeze_pct', 'squeeze_recent', 'squeeze_ref']"),
    ({"squeeze_mode": "relative", "channel": "20"},
     "unknown parameters for moving_average_crossover: ['channel', 'squeeze_mode']; allowed: ['long_window', "
     "'short_window']"),
]


@pytest.mark.parametrize(("extra", "text"), VB_REJECT)
def test_breakout_api_and_site_reject_with_the_same_text(extra, text):
    test_api_and_site_reject_with_the_same_text(extra, text)


@pytest.mark.parametrize("kind", ["holdout", "grid"])
def test_breakout_is_refused_by_the_ma_only_studies(kind):
    r = _get(STUDY_PATHS[kind], VB)
    assert r.status_code == 422 and "only applies to strategy=moving_average_crossover" in r.json()["detail"]


# ------------------------------------------------------------------ 11. Bot with the breakout
def _bot(monkeypatch, params: str, strategy: str = "volatility_breakout"):
    from config import Settings

    monkeypatch.setenv("STRATEGY", strategy)
    monkeypatch.setenv("STRATEGY_PARAMS", params)
    return replace(Settings(), data_period="2y", data_interval="1d")


def test_bot_runs_the_breakout(monkeypatch):
    from core.engine import TradingEngine, strategy_log_line
    from strategy.volatility_breakout import VolatilityBreakout

    keys = {}
    for mode in ("absolute", "relative"):
        engine = TradingEngine(_bot(monkeypatch, json.dumps({"squeeze_mode": mode, "bb_window": 10})))
        assert type(engine.strategy) is VolatilityBreakout and engine.strategy.params.squeeze_mode == mode
        line = strategy_log_line(engine)
        assert line.startswith("Bot strategy: 'volatility_breakout', parameters ") and f"squeeze_mode='{mode}'" in line
        keys[mode] = engine.run_cycle()["signal_key"]
        status = engine.status()
        assert status["strategy_params"]["squeeze_mode"] == mode
        json.dumps(_plain(status))
    assert keys["absolute"] != keys["relative"]


@pytest.mark.parametrize(("params", "text"), [
    ('{"squeeze_mode": 1}', "squeeze_mode must be one of ['absolute', 'relative'], received 1"),
    ('{"squeeze_mode": "bogus"}', "squeeze_mode must be one of ['absolute', 'relative'], received 'bogus'"),
    ('{"squeeze_drop_pct": 96}', "squeeze_drop_pct must be between 5 (included) and 95 (included), received 96"),
])
def test_bot_wrong_breakout_parameters_stop_the_startup(monkeypatch, params, text):
    with pytest.raises(ValueError) as exc:
        _bot(monkeypatch, params)
    assert str(exc.value) == f"STRATEGY_PARAMS: {text}"


def test_the_default_strategy_is_unchanged():
    from strategy.quant_model import DEFAULT_STRATEGY

    assert DEFAULT_STRATEGY == "moving_average_crossover"
    assert _get("/api/strategies", {}).json()["default"] == "moving_average_crossover"
