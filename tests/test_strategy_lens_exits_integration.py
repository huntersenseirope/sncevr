"""
Strategy by name, lens in the API and in the site and strategy exits in the bot,
together.

- With the bot defaults, /api/status, /api/backtest and the site without a server are those of the earlier commit 1cd0334:
  reference fingerprint below, computed with the code of 1cd0334 (git archive) and with this one on the same
  mock data with fixed dates; the only new key of /api/status is `strategy_exits` (null).
- STRATEGY=rsi_macd_fuzzy with STOP_LOSS_PCT/TAKE_PROFIT_PCT: the bot uses RSI/MACD and applies the stops with the
  event-driven backtest's rule with `execution="close"`, order by order.
- /api/backtest with strategy=rsi_macd_fuzzy, stops and lens=5m on mock data = static_api, reason «not market».
- /api/strategies = static_api.strategies(); the static site's files without server imports.

Only mock or constructed data: no network calls. The project's imports are inside the functions: so
`fingerprint()` also runs on the code of 1cd0334 (see its docstring) to redo the fingerprint.
"""

from __future__ import annotations

import hashlib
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

ROOT = Path(__file__).resolve().parent.parent

# ------------------------------------------------ Fingerprint of the defaults (1cd0334)
REF_NOW = pd.Timestamp("2026-12-11 15:00:00")
REF_QUERY = {"symbol": "SPY", "interval": "1d", "period": "2y", "short_window": "20", "long_window": "50",
             "initial_capital": "10000", "fee_bps": "5", "slippage_bps": "0", "execution": "next_open",
             "position_size_pct": "100"}
VARIANTS = {
    "vectorized": {},
    "events": {"engine": "events"},
    "fixed": {"engine": "events", "trade_quantity": "3"},
    "stops": {"stop_loss_pct": "3", "take_profit_pct": "6", "trailing_pct": "4"},
    "stops_events": {"stop_loss_pct": "3", "take_profit_pct": "6", "engine": "events"},
    "size60": {"position_size_pct": "60", "slippage_bps": "5"},
    "breakdown": {"costs_breakdown": "true", "stop_loss_pct": "2"},
}
METRIC_KEYS = ("total_return_pct", "cagr_pct", "sharpe_ratio", "max_drawdown_pct", "final_equity", "num_trades",
               "buy_and_hold_return_pct")
STATUS_VALUES = ("strategy", "strategy_params", "params")
# New keys outside the fingerprint, the fields from before stay those of 1cd0334.
RELATIVE_KEYS = ("relative_metrics", "risk_profile", "monthly_summary")
# candle_quality has two new keys (anomalous candles); the reference values do not change.
SUSPICIOUS_KEYS = ("suspicious_bars", "last_suspicious_bar")


# The two new fields of the parameter dataclasses (off) appear in the parameters echo; for
# the comparison with the 1cd0334 fingerprint they are removed, like RELATIVE_KEYS.
NEW_PARAM_FIELDS = ("rating_filter", "trailing_channel_bars")


def _without_new_fields(x):
    if isinstance(x, dict):
        return {k: (_strip_fields(v) if k in ("params", "strategy_params") and isinstance(v, dict)
                    else _without_new_fields(v)) for k, v in x.items()}
    if isinstance(x, list):
        return [_without_new_fields(v) for v in x]
    return x


def _strip_fields(params: dict) -> dict:
    return {k: v for k, v in params.items() if k not in NEW_PARAM_FIELDS}


def _without_new_keys(body: dict) -> dict:
    """The /api/backtest response without the new keys (RELATIVE_KEYS), of the anomalous candles (SUSPICIOUS_KEYS),
    the fields, assumptions.approvals and trade_levels."""
    out = {k: v for k, v in body.items() if k not in (*RELATIVE_KEYS, "trade_levels")}
    quality = (out.get("assumptions") or {}).get("candle_quality")
    if isinstance(quality, dict):
        out["assumptions"] = {**out["assumptions"],
                              "candle_quality": {k: v for k, v in quality.items() if k not in SUSPICIOUS_KEYS}}
    if isinstance(out.get("assumptions"), dict):
        out["assumptions"] = {k: v for k, v in out["assumptions"].items() if k != "approvals"}
    return _without_new_fields(out)


def _canon(x):
    """
    Numbers at 10 significant digits and at most 8 decimals (pandas and numpy of other versions), sorted keys. `dataset_sha256` is
    replaced with a placeholder (it must still be a 64-hex-digit fingerprint): it is the hash of the exact
    bytes of the fake data, and numpy computes exp with different instructions depending on the CPU (AVX512 or AVX2), so
    the last bit changes from one machine to another. The fingerprint algorithm has its own test on hand-written data
    (GOLDEN_SHA256 in tests/test_backtest_api.py).
    """
    if isinstance(x, dict):
        return {str(k): ("<sha256>" if k == "dataset_sha256" and isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v)
                         else _canon(v)) for k, v in sorted(x.items(), key=lambda kv: str(kv[0]))}
    if isinstance(x, (list, tuple)):
        return [_canon(v) for v in x]
    if isinstance(x, float):
        # Also at 8 decimals: the residuals of the order of 1e-5 (the cash at the end of the run) change at the seventh digit with the last bit.
        return x if not math.isfinite(x) else float(f"{round(x, 8):.10g}")
    return x


def _digest(x) -> str:
    return hashlib.sha256(json.dumps(_canon(x), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class _Replay:
    """Data up to bar `t`, downloaded «now» for the engine's clock (like `_ReplayFetcher`)."""

    def __init__(self, data, clock):
        self.data, self.t, self.clock, self.last_source_used = data, 0, clock, "mock"

    def get_ohlcv_with_info(self, symbol, period, interval):
        from utils.data_fetcher import DataInfo

        df = self.data.iloc[: self.t + 1].copy()
        return df, DataInfo(symbol=symbol, interval=interval, requested_source="mock", source="mock", rows=len(df),
                            last_bar=df.index[-1].isoformat(),
                            fetched_at=(self.clock() - pd.Timestamp(0)).total_seconds())


def _bot_cycles(cfg, data, strategy=None, risk=None):
    """One cycle per closed daily candle, engine built from the configuration (strategy included)."""
    from core.engine import TradingEngine
    from execution.broker import PaperBroker

    now = {"t": data.index[0]}
    fetcher = _Replay(data, lambda: now["t"])
    broker = PaperBroker(initial_cash=cfg.initial_capital, fee_bps=cfg.fee_bps, slippage_bps=cfg.slippage_bps)
    extra = {"risk": risk} if risk is not None else {}
    eng = TradingEngine(cfg, strategy=strategy, fetcher=fetcher, broker=broker, clock=lambda: now["t"], **extra)
    signals = []
    for t in range(eng.strategy.warmup_bars(), len(data)):
        fetcher.t = t
        now["t"] = data.index[t] + pd.Timedelta(days=1, minutes=2)
        signals.append(eng.run_cycle())
    return eng, broker, signals


# /api/status fields beyond those of the reference
CONTROL_STATUS_KEYS = {"uncertain_symbols", "kill_switch", "fitness"}


def _stable_signal(s: dict) -> dict:
    """The signal without calculation time, order id and time, strategy code fingerprint and closes hash in the key."""
    out = {k: v for k, v in s.items() if k != "evaluated_at"}
    if isinstance(out.get("order"), dict):
        # client_id: identifier like id and timestamp, its values are proven by the new tests.
        out["order"] = {k: v for k, v in out["order"].items() if k not in ("id", "timestamp", "client_id")}
    if isinstance(out.get("signal_key"), dict):
        # `closes` is the hash of the exact bytes of the closes: like `dataset_sha256`, it changes with the CPU (see _canon).
        out["signal_key"] = {k: v for k, v in out["signal_key"].items() if k not in ("code", "closes")}
    return _without_new_fields(out)


def fingerprint() -> dict:
    """
    Fingerprint of the defaults: bot (orders, cash, position, keys and signals per cycle, state), /api/status
    (keys and values of the strategy), /api/backtest and /api/backtest/costs on the VARIANTS and the same
    computations of web/static_api, with `utc_now` = REF_NOW. To redo it on the code of another commit:
        git archive <commit> | tar -x -C /tmp/old
        python -c "import runpy, sys; sys.path.insert(0, '/tmp/old'); runpy.run_path('/tmp/old/tests/conftest.py');
                   import json; print(json.dumps(runpy.run_path('tests/test_strategy_lens_exits_integration.py')['fingerprint']()))"
    (to run in /tmp/old after copying this file into tests/).
    """
    from fastapi.testclient import TestClient

    import main
    import utils.data_fetcher as df_mod
    from config import Settings
    from utils.data_fetcher import generate_mock_ohlcv
    from web import static_api

    real_now = df_mod.utc_now
    df_mod.utc_now = lambda: REF_NOW
    main.engine.fetcher.clear_cache()
    try:
        data = generate_mock_ohlcv("SPY", "1y", "1d")
        cfg = replace(Settings(), symbol="SPY", data_source="mock", data_interval="1d", data_period="1y", short_window=20,
                      long_window=50, fee_bps=5.0, slippage_bps=5.0, initial_capital=10000.0, position_size_pct=100.0,
                      trade_quantity=0.0)
        eng, broker, signals = _bot_cycles(cfg, data)
        st = eng.status()
        bot = {"orders": [[o.side, o.price, o.quantity, o.reason] for o in broker.orders], "cash": broker.cash,
               "position": broker.get_position("SPY"),
               "signal_keys": sorted(set().union(*(set(s) for s in signals))),
               "signals": _digest([_stable_signal(s) for s in signals]),
               "status_keys": sorted(st), "status": _without_new_fields({k: st.get(k) for k in STATUS_VALUES})}
        out = {"bot": bot, "api": {}, "site": {}}
        with TestClient(main.app) as client:
            status = client.get("/api/status").json()
            out["status"] = {"keys": sorted(status), **_without_new_fields({k: status.get(k) for k in STATUS_VALUES})}
            for name, q in VARIANTS.items():
                # New keys outside the fingerprint, the fields from before stay those of 1cd0334.
                body = _without_new_keys(client.get("/api/backtest", params={**REF_QUERY, **q}).json())
                out["api"][name] = {"digest": _digest(body), "metrics": {k: body["metrics"].get(k) for k in METRIC_KEYS},
                                    "keys": sorted(body), "assumption_keys": sorted(body["assumptions"])}
                out["site"][name] = _digest(_without_new_keys(static_api.backtest({**REF_QUERY, **q}, None)))
            costs = client.get("/api/backtest/costs", params=REF_QUERY).json()
            out["api"]["costs"] = {"digest": _digest(_without_new_fields(costs))}
            out["site"]["costs"] = _digest(_without_new_fields(static_api.costs(REF_QUERY, None)))
        return out
    finally:
        df_mod.utc_now = real_now
        main.engine.fetcher.clear_cache()


# Computed with fingerprint() on the code of 1cd0334 (git archive, this file copied into tests/) and equal to that of
# this code except the new key strategy_exits of /api/status and of the bot's status().
REFERENCE = json.loads(r"""{
 "api": {
  "breakdown": {
   "assumption_keys": [
     "annualization", "bars", "candle_quality", "data_source", "data_start", "data_warning", "dataset_rows",
     "dataset_sha256", "engine", "execution", "fee_bps", "initial_capital", "period_end", "period_start",
     "sizing", "slippage_bps", "stops", "warmup_bars"
   ],
   "digest": "23adbef83708f7a21b832ca56a442657b7cdd737212c85d10fa63b4c96bc2b7a",
   "keys": [
     "assumptions", "bars", "benchmark_metrics", "costs_breakdown", "data_source", "equity_curve", "interval",
     "metrics", "monthly_returns", "period", "round_trips", "symbol", "trades", "warmup"
   ],
   "metrics": {
    "buy_and_hold_return_pct": 13.96,
    "cagr_pct": -5.7,
    "final_equity": 8994.11,
    "max_drawdown_pct": -10.06,
    "num_trades": 10,
    "sharpe_ratio": -2.201,
    "total_return_pct": -10.06
   }
  },
  "costs": {
   "digest": "9c9db21074b97cd57bc5bb46bbea1a676aa4620221b5e1636bce9e1058724ef8"
  },
  "events": {
   "assumption_keys": [
     "annualization", "bars", "candle_quality", "data_source", "data_start", "data_warning", "dataset_rows",
     "dataset_sha256", "engine", "execution", "fee_bps", "initial_capital", "period_end", "period_start",
     "sizing", "slippage_bps", "stops", "warmup_bars"
   ],
   "digest": "f6e95c4ec71457d9ac423caf706462299770ce676eeec1c6f72ba2ce77f7372a",
   "keys": [
     "assumptions", "bars", "benchmark_metrics", "costs_breakdown", "data_source", "equity_curve", "interval",
     "metrics", "monthly_returns", "period", "rejected", "rejected_total", "round_trips", "skipped",
     "skipped_total", "symbol", "trades", "warmup"
   ],
   "metrics": {
    "buy_and_hold_return_pct": 13.96,
    "cagr_pct": 0.59,
    "final_equity": 10106.38,
    "max_drawdown_pct": -14.48,
    "num_trades": 9,
    "sharpe_ratio": 0.112,
    "total_return_pct": 1.06
   }
  },
  "fixed": {
   "assumption_keys": [
     "annualization", "bars", "candle_quality", "data_source", "data_start", "data_warning", "dataset_rows",
     "dataset_sha256", "engine", "execution", "fee_bps", "initial_capital", "period_end", "period_start",
     "sizing", "slippage_bps", "stops", "warmup_bars"
   ],
   "digest": "0ef3c19fb330a8eb15956b07c579afd29fc992f5e94ce9a9491630a3a9b7253e",
   "keys": [
     "assumptions", "bars", "benchmark_metrics", "costs_breakdown", "data_source", "equity_curve", "interval",
     "metrics", "monthly_returns", "period", "rejected", "rejected_total", "round_trips", "skipped",
     "skipped_total", "symbol", "trades", "warmup"
   ],
   "metrics": {
    "buy_and_hold_return_pct": 13.96,
    "cagr_pct": 0.03,
    "final_equity": 10004.82,
    "max_drawdown_pct": -0.48,
    "num_trades": 9,
    "sharpe_ratio": 0.066,
    "total_return_pct": 0.05
   }
  },
  "size60": {
   "assumption_keys": [
     "annualization", "bars", "candle_quality", "data_source", "data_start", "data_warning", "dataset_rows",
     "dataset_sha256", "engine", "execution", "fee_bps", "initial_capital", "period_end", "period_start",
     "sizing", "slippage_bps", "stops", "warmup_bars"
   ],
   "digest": "cad06b83b58fb20d8c4b36f60d75f7e422563f277c4de84f9d3847456156a9ba",
   "keys": [
     "assumptions", "bars", "benchmark_metrics", "costs_breakdown", "data_source", "equity_curve", "interval",
     "metrics", "monthly_returns", "period", "round_trips", "symbol", "trades", "warmup"
   ],
   "metrics": {
    "buy_and_hold_return_pct": 13.9,
    "cagr_pct": 0.26,
    "final_equity": 10047.78,
    "max_drawdown_pct": -9.21,
    "num_trades": 9,
    "sharpe_ratio": 0.073,
    "total_return_pct": 0.48
   }
  },
  "stops": {
   "assumption_keys": [
     "annualization", "bars", "candle_quality", "data_source", "data_start", "data_warning", "dataset_rows",
     "dataset_sha256", "engine", "execution", "fee_bps", "initial_capital", "period_end", "period_start",
     "sizing", "slippage_bps", "stops", "warmup_bars"
   ],
   "digest": "1e0a8994eb4e2d6a5f6efea4f9b896f77bc96a861d3d461b8d7c0c91f949413c",
   "keys": [
     "assumptions", "bars", "benchmark_metrics", "costs_breakdown", "data_source", "equity_curve", "interval",
     "metrics", "monthly_returns", "period", "round_trips", "symbol", "trades", "warmup"
   ],
   "metrics": {
    "buy_and_hold_return_pct": 13.96,
    "cagr_pct": -3.64,
    "final_equity": 9352.31,
    "max_drawdown_pct": -8.86,
    "num_trades": 10,
    "sharpe_ratio": -0.676,
    "total_return_pct": -6.48
   }
  },
  "stops_events": {
   "assumption_keys": [
     "annualization", "bars", "candle_quality", "data_source", "data_start", "data_warning", "dataset_rows",
     "dataset_sha256", "engine", "execution", "fee_bps", "initial_capital", "period_end", "period_start",
     "sizing", "slippage_bps", "stops", "warmup_bars"
   ],
   "digest": "65edb09c1a97cb77cdd9d3d46a8d22d976a54b70f94cb4fb8fd4833dcedaa3ea",
   "keys": [
     "assumptions", "bars", "benchmark_metrics", "costs_breakdown", "data_source", "equity_curve", "interval",
     "metrics", "monthly_returns", "period", "rejected", "rejected_total", "round_trips", "skipped",
     "skipped_total", "symbol", "trades", "warmup"
   ],
   "metrics": {
    "buy_and_hold_return_pct": 13.96,
    "cagr_pct": -3.73,
    "final_equity": 9337.3,
    "max_drawdown_pct": -9.01,
    "num_trades": 10,
    "sharpe_ratio": -0.691,
    "total_return_pct": -6.63
   }
  },
  "vectorized": {
   "assumption_keys": [
     "annualization", "bars", "candle_quality", "data_source", "data_start", "data_warning", "dataset_rows",
     "dataset_sha256", "engine", "execution", "fee_bps", "initial_capital", "period_end", "period_start",
     "sizing", "slippage_bps", "stops", "warmup_bars"
   ],
   "digest": "e56b4eaa1e277c3e5a71077cc64365f22a852f7c6cfd6723506f8c5871c3af42",
   "keys": [
     "assumptions", "bars", "benchmark_metrics", "costs_breakdown", "data_source", "equity_curve", "interval",
     "metrics", "monthly_returns", "period", "round_trips", "symbol", "trades", "warmup"
   ],
   "metrics": {
    "buy_and_hold_return_pct": 13.96,
    "cagr_pct": 0.59,
    "final_equity": 10106.37,
    "max_drawdown_pct": -14.48,
    "num_trades": 9,
    "sharpe_ratio": 0.112,
    "total_return_pct": 1.06
   }
  }
 },
 "bot": {
  "cash": 2.961431528092362e-05,
  "orders": [
   ["BUY", 87.06136347993788, 114.804111, null],
   ["SELL", 83.05004135455529, 114.804111, null],
   ["BUY", 92.23147985735154, 103.272294, null],
   ["SELL", 91.46494246519502, 103.272294, null],
   ["BUY", 97.52232125448, 96.760959, null]
  ],
  "position": 96.760959,
  "signal_keys": [
    "action", "close", "crossover", "data_source", "evaluated_at", "order", "orders_blocked", "signal",
    "signal_bar_close", "signal_key", "signal_reused", "skipped", "sma_long", "sma_short", "timestamp"
  ],
  "signals": "0a94a5c5ba629b5055d856605c9b21f2cb05371500a90605278e76f391f7f6d9",
  "status": {
   "params": {
    "atr_mult": 2.0,
    "atr_window": 14,
    "fee_bps": 5.0,
    "initial_capital": 10000.0,
    "interval": "1d",
    "long_window": 50,
    "period": "1y",
    "position_size_pct": 100.0,
    "risk_pct": 1.0,
    "short_window": 20,
    "sizer": "percent",
    "slippage_bps": 5.0,
    "trade_quantity": 0.0
   },
   "strategy": "moving_average_crossover",
   "strategy_params": {
    "execution": "next_open",
    "fee_bps": 5.0,
    "initial_capital": 10000.0,
    "long_window": 50,
    "position_size_pct": 100.0,
    "risk_free_rate": 0.0,
    "short_window": 20,
    "slippage_bps": 5.0,
    "stop_loss_pct": null,
    "take_profit_pct": null,
    "trailing_pct": null
   }
  },
  "status_keys": [
    "account", "cycles", "data", "data_interval", "data_period", "data_source", "last_data_source_used",
    "last_error", "last_run_at", "last_signal", "loop_interval_seconds", "params", "rating_filter", "risk",
    "running", "started_at", "state_db", "strategy", "strategy_params", "symbol"
  ]
 },
 "site": {
  "breakdown": "23adbef83708f7a21b832ca56a442657b7cdd737212c85d10fa63b4c96bc2b7a",
  "costs": "9c9db21074b97cd57bc5bb46bbea1a676aa4620221b5e1636bce9e1058724ef8",
  "events": "f6e95c4ec71457d9ac423caf706462299770ce676eeec1c6f72ba2ce77f7372a",
  "fixed": "0ef3c19fb330a8eb15956b07c579afd29fc992f5e94ce9a9491630a3a9b7253e",
  "size60": "cad06b83b58fb20d8c4b36f60d75f7e422563f277c4de84f9d3847456156a9ba",
  "stops": "1e0a8994eb4e2d6a5f6efea4f9b896f77bc96a861d3d461b8d7c0c91f949413c",
  "stops_events": "65edb09c1a97cb77cdd9d3d46a8d22d976a54b70f94cb4fb8fd4833dcedaa3ea",
  "vectorized": "e56b4eaa1e277c3e5a71077cc64365f22a852f7c6cfd6723506f8c5871c3af42"
 },
 "status": {
  "keys": [
    "account", "cycles", "data", "data_interval", "data_period", "data_source", "last_data_source_used",
    "last_error", "last_run_at", "last_signal", "loop_interval_seconds", "params", "rating_filter", "risk",
    "running", "started_at", "state_db", "strategy", "strategy_params", "symbol"
  ],
  "params": {
   "atr_mult": 2.0,
   "atr_window": 14,
   "fee_bps": 5.0,
   "initial_capital": 10000.0,
   "interval": "5m",
   "long_window": 50,
   "period": "5d",
   "position_size_pct": 100.0,
   "risk_pct": 1.0,
   "short_window": 20,
   "sizer": "percent",
   "slippage_bps": 0.0,
   "trade_quantity": 0.0
  },
  "strategy": "moving_average_crossover",
  "strategy_params": {
   "execution": "next_open",
   "fee_bps": 5.0,
   "initial_capital": 10000.0,
   "long_window": 50,
   "position_size_pct": 100.0,
   "risk_free_rate": 0.0,
   "short_window": 20,
   "slippage_bps": 0.0,
   "stop_loss_pct": null,
   "take_profit_pct": null,
   "trailing_pct": null
  }
 }
}
""")


def _close(a, b, path=""):
    if isinstance(a, dict):
        assert isinstance(b, dict) and set(a) == set(b), (path, sorted(set(a) ^ set(b or {})))
        for k in a:
            _close(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert isinstance(b, list) and len(a) == len(b), (path, a, b)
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


# ------------------------------------------------ 1. Defaults: as before the round (1cd0334)
def test_defaults_bot_status_backtest_and_site_are_the_same_as_the_reference():
    from fastapi.testclient import TestClient

    import main

    got = fingerprint()
    # Only differences allowed: strategy_exits (null with the stops off), now rules (rules file,
    # fingerprint and sources) in /api/status and in status().
    for where in (("status", "keys"), ("bot", "status_keys")):
        ref_keys, new_keys = REFERENCE[where[0]][where[1]], got[where[0]][where[1]]
        # /api/status also has the emergency commands' fields in addition (engine.status() does not).
        extra = {"strategy_exits", "rules"} | (CONTROL_STATUS_KEYS if where == ("status", "keys") else set())
        assert set(new_keys) - set(ref_keys) == extra and not set(ref_keys) - set(new_keys), where
        got[where[0]][where[1]] = ref_keys
    _close(REFERENCE, got)
    # API and site without a server: same response (at 10 significant digits) for every variant, costs included.
    assert got["site"] == {k: v["digest"] for k, v in got["api"].items()}
    with TestClient(main.app) as client:
        assert client.get("/api/status").json()["strategy_exits"] is None
    assert main.engine.exits is None and main.engine.status()["strategy_exits"] is None


@pytest.mark.parametrize("name", ["vectorized", "events"])
def test_defaults_have_the_relative_keys_equal_on_the_api_and_the_site(ref_now, name):
    from fastapi.testclient import TestClient

    import main
    from web import static_api

    q = {**REF_QUERY, **VARIANTS[name]}
    with TestClient(main.app) as client:
        api = client.get("/api/backtest", params=q).json()
    site = static_api.backtest(q, None)
    for key in RELATIVE_KEYS:
        assert isinstance(api.get(key), dict) and api[key] == site[key], key


# ------------------------------------------------ 2. Bot with RSI/MACD and strategy stops = event-driven backtest
TUNED = {"rsi_window": 7, "macd_fast": 5, "macd_slow": 13, "macd_signal": 5, "sto_k": 9, "sto_smooth": 2, "norm_window": 20,
         "sigma": 1.3, "threshold": 0.05}


def test_bot_with_rsi_and_strategy_stops_matches_the_event_backtest_order_by_order(monkeypatch, ref_now):
    from fastapi.testclient import TestClient

    import main
    from backtest.event_driven import run_event_backtest
    from config import Settings
    from core.pipeline import BOT_EXIT_REASONS
    from strategy.rsi_macd import RsiMacdFuzzy, RsiMacdParams
    from utils.data_fetcher import generate_mock_ohlcv

    monkeypatch.setenv("STRATEGY", "rsi_macd_fuzzy")
    monkeypatch.setenv("STRATEGY_PARAMS", json.dumps(TUNED))
    monkeypatch.setenv("STOP_LOSS_PCT", "3")
    monkeypatch.setenv("TAKE_PROFIT_PCT", "6")
    cfg = replace(Settings(), symbol="SPY", data_source="mock", data_interval="1d", data_period="1y", fee_bps=5.0,
                  slippage_bps=5.0, initial_capital=10000.0, position_size_pct=100.0, trade_quantity=0.0)
    assert cfg.strategy == "rsi_macd_fuzzy" and cfg.strategy_params == TUNED
    assert (cfg.stop_loss_pct, cfg.take_profit_pct, cfg.trailing_pct) == (3.0, 6.0, None)
    data = generate_mock_ohlcv("SPY", "1y", "1d")
    eng, broker, signals = _bot_cycles(cfg, data)          # strategy and stops from the configuration alone
    want = RsiMacdParams(**TUNED, initial_capital=10000.0, fee_bps=5.0, slippage_bps=5.0, stop_loss_pct=3.0,
                         take_profit_pct=6.0)
    assert type(eng.strategy) is RsiMacdFuzzy and eng.strategy.params == want and eng.exits is not None
    st = eng.status()
    assert st["strategy"] == "rsi_macd_fuzzy" and st["strategy_exits"]["stop_loss_pct"] == 3.0
    assert st["strategy_exits"]["take_profit_pct"] == 6.0 and st["strategy_exits"]["trailing_pct"] is None
    # The bot's twin: event-driven backtest with execution="close" (order at the close of the signal candle, stop
    # from the candle after the buy's), same parameters, redone bar by bar (strict).
    ev = run_event_backtest(RsiMacdFuzzy(replace(want, execution="close")), data, symbol="SPY", strict=True)
    bars = [s["timestamp"] for s in signals for _ in ([s["order"]] if s.get("order") and s["order"]["status"] == "filled" else [])]
    orders = [o for o in broker.orders]
    assert len(orders) == len(bars)
    pending = ev.metrics["pending_order"]
    n = len(ev.trades)
    assert len(orders) == n + (1 if pending else 0) and (not pending or orders[-1].side == pending)
    assert bars[:n] == [i.isoformat() for i in ev.trades.index]
    assert [o.side for o in orders[:n]] == ev.trades["side"].tolist()
    assert [o.price for o in orders[:n]] == ev.trades["price"].tolist()
    assert [o.quantity for o in orders[:n]] == ev.trades["quantity"].tolist()
    assert [o.reason or "signal" for o in orders[:n]] == ev.trades["reason"].tolist()
    fired = {r for r in ev.trades["reason"] if r in BOT_EXIT_REASONS}
    assert fired, "no strategy exit: the test proves nothing"
    # As the page does («Use the bot's configuration»): strategy, fields and stops of the state sent back to /api/backtest.
    q = {"symbol": "SPY", "interval": "1d", "period": "1y", "strategy": st["strategy"], "fee_bps": "5", "slippage_bps": "5",
         "initial_capital": "10000", "stop_loss_pct": "3", "take_profit_pct": "6",
         **{k: str(st["strategy_params"][k]) for k in TUNED}}
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 200, r.text
    params = r.json()["metrics"]["params"]
    assert {k: params[k] for k in TUNED} == TUNED and params["stop_loss_pct"] == 3.0 and params["take_profit_pct"] == 6.0


# ------------------------------------------------ 3. RSI/MACD with the lens: API = site, reason «not market»
@pytest.mark.parametrize("engine", ["vectorized", "events"])
def test_rsi_backtest_with_the_lens_on_mock_data_is_the_same_on_the_api_and_the_site(ref_now, engine):
    from fastapi.testclient import TestClient

    import main
    from web import static_api
    from web.report import LENS_MOCK_REASON

    q = {**{k: v for k, v in REF_QUERY.items() if k not in ("short_window", "long_window")}, "strategy": "rsi_macd_fuzzy",
         **{k: str(v) for k, v in TUNED.items()}, "stop_loss_pct": "2", "take_profit_pct": "2", "lens": "5m", "engine": engine}
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 200, r.text
    body = r.json()
    assert static_api.backtest(q, None) == body
    lens = body["assumptions"]["lens"]
    assert lens["requested"] == "5m" and lens["used"] is False and lens["reason"] == LENS_MOCK_REASON.format(lens="5m")
    assert body["metrics"]["strategy"] == "rsi_macd_fuzzy" and body["metrics"]["params"]["rsi_window"] == 7
    # Cautious rule: same results as the same request without a lens (which has no lens key).
    without = static_api.backtest({k: v for k, v in q.items() if k != "lens"}, None)
    assert "lens" not in without["assumptions"]
    assert {k: v for k, v in body["metrics"].items() if k != "lens"} == without["metrics"]


def test_rsi_backtest_with_a_real_looking_lens_uses_it(monkeypatch, ref_now):
    """Constructed 5m candles declared as market ones: with RSI/MACD the lens decides the ambiguous bars (target first)."""
    from fastapi.testclient import TestClient

    import main
    from strategy.rsi_macd import RsiMacdFuzzy, RsiMacdParams
    from utils.data_fetcher import DataInfo, generate_mock_ohlcv

    daily = generate_mock_ohlcv("SPY", "2y", "1d")
    # For every day two 5m candles: first the high, then the low (complete and consistent with the day's candle).
    rows = []
    for day, bar in daily.iterrows():
        rows.append((day + pd.Timedelta(hours=14), bar["high"], bar["high"]))
        rows.append((day + pd.Timedelta(hours=14, minutes=5), bar["low"], bar["low"]))
    lens = pd.DataFrame({"high": [r[1] for r in rows], "low": [r[2] for r in rows]}, index=pd.DatetimeIndex([r[0] for r in rows]))
    lens["open"], lens["close"], lens["volume"] = lens["high"], lens["low"], 1.0

    def fetch(symbol, period="2y", interval="1d", use_cache=True):
        frame = daily if interval == "1d" else lens
        return frame.copy(), DataInfo(symbol=symbol.upper(), interval=interval, requested_source="yahoo", source="yahoo",
                                      rows=len(frame), last_bar=None, fetched_at=0.0)

    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", fetch)
    q = {**{k: v for k, v in REF_QUERY.items() if k not in ("short_window", "long_window")}, "strategy": "rsi_macd_fuzzy",
         **{k: str(v) for k, v in TUNED.items()}, "stop_loss_pct": "2", "take_profit_pct": "2", "lens": "5m"}
    with TestClient(main.app) as client:
        body = client.get("/api/backtest", params=q).json()
        plain = client.get("/api/backtest", params={k: v for k, v in q.items() if k != "lens"}).json()
    m, a = body["metrics"], body["assumptions"]["lens"]
    assert a["used"] is True and a["data_source"] == "yahoo" and a["rows"] > 0, a
    assert m["lens"]["used"] is True and m["lens"]["ambiguous_bars"] >= 1, m["lens"]
    assert m["lens"]["resolved"] == m["lens"]["ambiguous_bars"] and m["lens"]["unresolved"] == 0, m["lens"]
    # The ambiguous bars decided by the lens (target first) change the exits compared with the cautious rule.
    reasons = lambda b: [t["exit_reason"] for t in b["round_trips"]]
    assert reasons(body).count("take_profit") > reasons(plain).count("take_profit")
    # Same computation as the direct strategy with the same lens.
    strat = RsiMacdFuzzy(RsiMacdParams(**TUNED, fee_bps=5.0, slippage_bps=0.0, stop_loss_pct=2.0, take_profit_pct=2.0))
    # lens_interval is the interval of the backtest's candles (nominal duration of the bar, like tail["interval"]).
    direct = strat.backtest(daily, bars_per_year=m["bars_per_year"], lens=lens[["high", "low"]], lens_interval="1d")
    assert direct.metrics["lens"] == m["lens"]
    assert math.isclose(direct.metrics["total_return_pct"], m["total_return_pct"], rel_tol=1e-9, abs_tol=1e-9)


# ------------------------------------------------ 4. Strategy catalog: API = site
def test_strategies_endpoint_is_the_static_site_catalog():
    from fastapi.testclient import TestClient

    import main
    from strategy.quant_model import strategy_names
    from web import static_api

    with TestClient(main.app) as client:
        r = client.get("/api/strategies")
    assert r.status_code == 200 and r.json() == static_api.strategies()
    assert [s["name"] for s in r.json()["strategies"]] == list(strategy_names()) == [
        "moving_average_crossover", "rsi_macd_fuzzy", "volatility_breakout"]


# ------------------------------------------------ 5. Site without a server: no server imports
def test_static_site_files_have_no_server_imports_and_run_strategies_and_lens():
    import ast

    from tools import build_static_site

    banned = {"fastapi", "yfinance", "uvicorn", "requests", "httpx", "config", "main", "aiohttp", "urllib3", "starlette"}
    for f in build_static_site.PY_FILES:
        tree = ast.parse((ROOT / f).read_text(encoding="utf-8"))
        top = {a.name.split(".")[0] for n in tree.body if isinstance(n, ast.Import) for a in n.names}
        top |= {n.module.split(".")[0] for n in tree.body if isinstance(n, ast.ImportFrom) and n.module}
        assert not top & banned, (f, top & banned)
    # In an interpreter where the server modules cannot be imported the site gives the catalog, an RSI backtest with stops and
    # lens (reason «not market») and the block of the studies that search for pairs of averages.
    code = """
import sys
for name in ("config", "fastapi", "yfinance", "requests", "httpx", "uvicorn", "main", "starlette"):
    sys.modules[name] = None
from web import static_api
cat = static_api.strategies()
assert [s["name"] for s in cat["strategies"]] == ["moving_average_crossover", "rsi_macd_fuzzy", "volatility_breakout"], cat
q = {"symbol": "SPY", "interval": "1d", "period": "2y", "strategy": "rsi_macd_fuzzy", "rsi_window": "7", "stop_loss_pct": "3", "take_profit_pct": "6",
     "lens": "5m", "engine": "events"}
bt = static_api.backtest(q, None)
assert bt["metrics"]["strategy"] == "rsi_macd_fuzzy" and bt["assumptions"]["lens"]["used"] is False, bt["assumptions"]
print("ok")
"""
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and out.stdout.strip().endswith("ok"), out.stderr[-2000:]
